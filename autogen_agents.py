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
import prompt_templates

MAX_EVIDENCE_CHARS = 7000
MAX_KB_CHARS = 3000


def _pkg_version(*names):
    for name in names:
        try:
            return importlib.metadata.version(name)
        except Exception:
            continue
    return ""


_STATUS_CACHE = None
_STATUS_LOCK = threading.Lock()


def _probe_status():
    """真实导入 AutoGen 依赖并返回状态（首次调用耗时数秒，由 prewarm 后台预热）。"""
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


def status(light=False):
    """检查 AutoGen 可选依赖是否可用（不联网）。

    真实导入结果缓存在进程内，避免每次状态查询都重复 import 拖慢接口。
    light=True 不触发真实导入：有缓存用缓存，没有则只查包元数据，
    供 /api/ai/status 等展示接口使用，保证首次访问也不会被 import 阻塞。
    """
    global _STATUS_CACHE
    cached = _STATUS_CACHE
    if cached is not None:
        return dict(cached)
    if light:
        version = _pkg_version("autogen-agentchat", "autogen_agentchat")
        return {
            "installed": bool(version),
            "ready": False,
            "version": version,
            "framework": "AutoGen AgentChat AssistantAgent",
            "error": "",
        }
    with _STATUS_LOCK:
        if _STATUS_CACHE is None:
            _STATUS_CACHE = _probe_status()
        return dict(_STATUS_CACHE)


def prewarm():
    """服务启动时后台调用：提前完成 AutoGen 依赖导入并填充状态缓存。"""
    try:
        return status()
    except Exception:
        return None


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


def _plan_lines(plan):
    """把编排层的意图/计划摘要格式化为审校提示的一段文本。"""
    if not isinstance(plan, dict):
        return ""
    label = str(plan.get("label") or plan.get("intent") or "").strip()
    steps = [str(x).strip() for x in (plan.get("steps") or []) if str(x).strip()]
    tools = [str(x).strip() for x in (plan.get("tools") or []) if str(x).strip()]
    if not label and not steps and not tools:
        return ""
    lines = []
    if label:
        lines.append("意图：" + label)
    if tools:
        lines.append("建议工具：" + "、".join(tools))
    for i, s in enumerate(steps[:6], 1):
        lines.append("%d. %s" % (i, s))
    return "\n".join(lines)[:1200]


def _build_prompt(question, draft, evidence, kb_context, plan=None):
    sections = []
    kb = str(kb_context or "").strip()
    if kb:
        sections.append("【知识库资料（方法论/口径参考）】\n" + kb[:MAX_KB_CHARS])
    plan_txt = _plan_lines(plan)
    if plan_txt:
        sections.append("【本轮分析计划与关注点】\n" + plan_txt)
    return prompt_templates.render("review_task", {
        "question": str(question or "")[:1500],
        "evidence": str(evidence or "")[:MAX_EVIDENCE_CHARS],
        "kb_plan_sections": "".join(s + "\n\n" for s in sections),
        "draft": str(draft or "")[:9000],
    })


REVIEW_SYSTEM_MESSAGE = prompt_templates.render("review_system")


def review_answer(question, draft, trace=None, kb_context="", config=None, plan=None):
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
    task = _build_prompt(question, draft, evidence, kb_context, plan=plan)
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
