# -*- coding: utf-8 -*-
"""
=====================================================================
AutoGen 审校智能体适配层
---------------------------------------------------------------------
在 LangGraph 工作流末尾增加一个独立的 AutoGen AgentChat AssistantAgent：
输入用户问题、草稿回答、工具证据摘要与知识库片段，让审校智能体输出修订后的
最终回答。可选依赖未安装或调用失败时返回原草稿（不阻塞主流程）。

依赖（可选，见 requirements.txt）：
  autogen-agentchat / autogen-core / autogen-ext / openai / tiktoken
=====================================================================
"""

import asyncio
import importlib.metadata
import threading
import time

import llm_agent

MAX_EVIDENCE_CHARS = 7000
MAX_KB_CHARS = 3000


def _pkg_version(*names):
    for name in names:
        try:
            return importlib.metadata.version(name)
        except Exception:
            continue
    return ""


def status():
    """检查 AutoGen 可选依赖是否可用（不联网）。"""
    result = {
        "installed": False,
        "ready": False,
        "version": _pkg_version("autogen-agentchat", "autogen_agentchat"),
        "framework": "AutoGen AgentChat AssistantAgent",
        "error": "",
    }
    try:
        import autogen_core  # noqa: F401
        import autogen_agentchat  # noqa: F401
        from autogen_agentchat.agents import AssistantAgent  # noqa: F401
        from autogen_core.models import ModelInfo  # noqa: F401
        from autogen_ext.models.openai import OpenAIChatCompletionClient  # noqa: F401
        result["installed"] = True
        result["ready"] = True
    except Exception as e:
        result["installed"] = bool(result["version"])
        result["error"] = "%s: %s" % (e.__class__.__name__, str(e)[:180])
    return result


def _openai_base_url(base_url):
    base = str(base_url or "").strip().rstrip("/")
    low = base.lower()
    if low.endswith("/chat/completions"):
        base = base[:-len("/chat/completions")].rstrip("/")
    return base


def _model_info():
    return {
        "vision": False,
        "function_calling": True,
        "json_output": False,
        "family": "unknown",
        "structured_output": False,
        "multiple_system_messages": False,
    }


def _run_coro(coro):
    """在同步代码里执行异步协程（服务线程没有事件循环；若有则放到子线程）。"""
    try:
        asyncio.get_running_loop()
        running = True
    except RuntimeError:
        running = False
    if not running:
        return asyncio.run(coro)
    box = {}

    def runner():
        try:
            box["value"] = asyncio.run(coro)
        except BaseException as e:  # noqa: BLE001
            box["error"] = e

    t = threading.Thread(target=runner, daemon=True)
    t.start()
    t.join()
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _run_autogen_task(cfg, system_message, task):
    """真正调用 AutoGen AgentChat 的 AssistantAgent 执行一次任务，返回文本。"""
    async def _go():
        from autogen_agentchat.agents import AssistantAgent
        from autogen_ext.models.openai import OpenAIChatCompletionClient

        base_url = _openai_base_url(cfg.get("base_url"))
        if not base_url:
            raise ValueError("未配置 API 地址")
        api_key = str(cfg.get("api_key") or "").strip() or "local-not-needed"
        max_tokens = max(64, min(int(cfg.get("max_tokens") or 1800), 4096))
        timeout = max(10.0, min(float(cfg.get("timeout") or 90), 300.0))
        client = OpenAIChatCompletionClient(
            model=str(cfg.get("model") or ""),
            base_url=base_url,
            api_key=api_key,
            model_info=_model_info(),
            temperature=0.2,
            max_tokens=max_tokens,
            timeout=timeout,
            max_retries=1,
        )
        try:
            agent = AssistantAgent(
                name="football_reviewer",
                model_client=client,
                system_message=system_message,
                model_client_stream=False,
            )
            res = await agent.run(task=task)
            msgs = getattr(res, "messages", None) or []
            if not msgs:
                return ""
            content = getattr(msgs[-1], "content", "")
            if isinstance(content, list):
                parts = []
                for it in content:
                    if isinstance(it, dict):
                        parts.append(str(it.get("text") or it.get("content") or ""))
                    else:
                        parts.append(str(it))
                content = "".join(parts)
            return str(content or "").strip()
        finally:
            try:
                await client.close()
            except Exception:
                pass

    return _run_coro(_go())


def _trace_evidence(trace):
    rows = []
    used = 0
    for item in (trace or []):
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        ok = "成功" if item.get("ok") else "失败"
        args = str(item.get("arguments") or "")[:240]
        preview = str(item.get("preview") or "")
        if len(preview) > 1100:
            preview = preview[:1100] + "…"
        block = "- 工具 %s（%s）参数：%s\n  结果：%s" % (name, ok, args, preview)
        if used + len(block) > MAX_EVIDENCE_CHARS:
            break
        rows.append(block)
        used += len(block)
    return "\n".join(rows) or "（本轮没有调用本地工具）"


def _build_prompt(question, draft, evidence, kb_context):
    parts = [
        "请审校下面这份足球分析助手的草稿回答，直接输出修订后的最终回答。",
        "【用户问题】\n" + str(question or "")[:1500],
        "【本地工具证据（唯一实时数据来源）】\n" + str(evidence or "")[:MAX_EVIDENCE_CHARS],
    ]
    if str(kb_context or "").strip():
        parts.append("【知识库资料（方法论/口径参考）】\n"
                     + str(kb_context).strip()[:MAX_KB_CHARS])
    parts.append("【待审校草稿】\n" + str(draft or "")[:9000])
    parts.append(
        "【审校要求】\n"
        "1. 只输出最终中文 Markdown 回答本身，不要写“审校通过”“修订版”等前后缀。\n"
        "2. 不得编造新数字、球队、比赛或工具未返回的信息；概率、赔率、比分、积分等必须与工具证据一致，"
        "证据冲突时以工具证据为准。\n"
        "3. 草稿若遗漏了用户问题的关键部分，用证据补齐；若草稿已经准确完整，可基本保持原样，不要为改而改。\n"
        "4. 若草稿引用了知识库口径，保留或补充 [来源: 文档标题] 形式的引用。\n"
        "5. 保留必要的风险提示：足球是概率事件、没有稳赢、不构成投注建议。"
    )
    return "\n\n".join(parts)


REVIEW_SYSTEM_MESSAGE = (
    "你是足球数据分析系统的独立审校智能体，负责核对草稿与本地工具证据、知识库口径的一致性，"
    "修正错误或遗漏，并输出最终中文 Markdown 回答。只依据给定证据，不编造数据。"
)


def review_answer(question, draft, trace=None, kb_context="", config=None):
    """调用 AutoGen 审校智能体；失败时返回原草稿并标注错误。"""
    cfg = config or llm_agent.load_config()
    draft = str(draft or "").strip()
    t0 = time.time()
    model = str(cfg.get("model") or "")
    if not draft:
        return {"ok": False, "answer": draft, "changed": False, "ms": 0,
                "model": model, "error": "草稿为空，无需审校"}
    st = status()
    if not st.get("ready"):
        return {"ok": False, "answer": draft, "changed": False,
                "ms": int(round((time.time() - t0) * 1000)),
                "model": model, "error": st.get("error") or "AutoGen 可选依赖未安装"}
    evidence = _trace_evidence(trace)
    task = _build_prompt(question, draft, evidence, kb_context)
    try:
        answer = _run_autogen_task(cfg, REVIEW_SYSTEM_MESSAGE, task)
        answer = str(answer or "").strip()
        if not answer:
            raise ValueError("审校智能体返回空内容")
        changed = " ".join(answer.split()) != " ".join(draft.split())
        return {
            "ok": True,
            "answer": answer,
            "changed": changed,
            "ms": int(round((time.time() - t0) * 1000)),
            "model": model,
            "error": "",
        }
    except Exception as e:
        msg = str(e).strip().replace("\n", " ")[:300] or e.__class__.__name__
        return {
            "ok": False,
            "answer": draft,
            "changed": False,
            "ms": int(round((time.time() - t0) * 1000)),
            "model": model,
            "error": msg,
        }


if __name__ == "__main__":
    import json
    print(json.dumps(status(), ensure_ascii=False, indent=2))
