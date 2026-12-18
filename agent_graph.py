# -*- coding: utf-8 -*-
"""
=====================================================================
AI 编排层：LangGraph 工作流 + RAG 检索 + AutoGen 审校
---------------------------------------------------------------------
流程节点：
  retrieve  —— RAG 知识库检索（knowledge_base.build_context），拼装引用上下文
  agent     —— 复用 llm_agent.run_agent 的多步 function calling 工具循环
  review    —— 可选：AutoGen 审校智能体核对证据并输出最终回答

引擎：
  auto      —— 有 langgraph 则走 LangGraph，否则回退标准库顺序流程
  langgraph —— 强制 LangGraph StateGraph（缺依赖时报错）
  autogen   —— LangGraph + AutoGen 审校（缺依赖时报错）
  builtin   —— 标准库顺序流程（RAG 仍可用）

事件（NDJSON）：
  新增 workflow_start / rag_start / rag_end / review_start / review_end；
  llm_start / tool_start / tool_end / final / error 与旧接口保持兼容。
=====================================================================
"""

import importlib.metadata
import time
from typing import TypedDict

import autogen_agents
import knowledge_base
import llm_agent

try:
    from langgraph.graph import StateGraph, START, END  # type: ignore
    _LANGGRAPH_IMPORT_ERROR = ""
    _HAS_LANGGRAPH = True
except Exception as _e:  # pragma: no cover - 依赖缺失时的兜底
    StateGraph = START = END = None  # type: ignore
    _LANGGRAPH_IMPORT_ERROR = "%s: %s" % (_e.__class__.__name__, str(_e)[:180])
    _HAS_LANGGRAPH = False


class ChatState(TypedDict, total=False):
    messages: list
    query: str
    context: dict
    config: dict
    engine: str
    requested_engine: str
    rag_enabled: bool
    rag: dict
    kb_context: str
    extra_system: str
    agent_result: dict
    answer: str
    trace: list
    review: dict


# ---------------------------------------------------------------------
# 能力状态 / 引擎解析
# ---------------------------------------------------------------------
def _version(*names):
    for name in names:
        try:
            return importlib.metadata.version(name)
        except Exception:
            continue
    return ""


def langgraph_status():
    err = _LANGGRAPH_IMPORT_ERROR
    if _HAS_LANGGRAPH:
        try:
            from langgraph.graph import StateGraph as _SG  # noqa: F401
        except Exception as e:  # pragma: no cover
            err = "%s: %s" % (e.__class__.__name__, str(e)[:180])
            return {"installed": bool(_version("langgraph")), "ready": False,
                    "version": _version("langgraph"), "error": err}
        return {"installed": True, "ready": True, "version": _version("langgraph"),
                "error": ""}
    return {"installed": bool(_version("langgraph")), "ready": False,
            "version": _version("langgraph"), "error": err}


def stack_status():
    lg = langgraph_status()
    ag = autogen_agents.status()
    try:
        kb = knowledge_base.status(light=True)
        rag = {
            "ready": True,
            "docs": kb.get("docs", 0),
            "chunks": kb.get("chunks", 0),
            "builtAt": kb.get("builtAt", ""),
            "stale": bool(kb.get("stale")),
            "rerank": kb.get("rerank", ""),
        }
    except Exception as e:
        rag = {"ready": False, "error": "%s: %s" % (e.__class__.__name__, str(e)[:180])}
    default_engine = "langgraph" if lg.get("ready") else "builtin"
    return {
        "langgraph": lg,
        "autogen": ag,
        "rag": rag,
        "default_engine": default_engine,
        "engines": [dict(x) for x in llm_agent.ENGINE_OPTIONS],
        "architecture": "LangGraph(StateGraph) retrieve→agent[→review(AutoGen)] + RAG(BM25)",
    }


def resolve_engine(requested, config=None):
    raw = str(requested if requested is not None
              else ((config or {}).get("engine") or "auto")).strip().lower()
    if raw not in {x["id"] for x in llm_agent.ENGINE_OPTIONS}:
        raw = "auto"
    if raw == "auto":
        return "langgraph" if langgraph_status().get("ready") else "builtin"
    if raw == "langgraph":
        st = langgraph_status()
        if not st.get("ready"):
            raise llm_agent.LLMError(
                "当前选择了 LangGraph 引擎，但未安装或无法加载 langgraph：%s。"
                "请运行 pip install -r requirements.txt，或把编排引擎切换为「自动 / 经典循环」。"
                % (st.get("error") or "未安装"))
        return "langgraph"
    if raw == "autogen":
        st = autogen_agents.status()
        if not st.get("ready"):
            raise llm_agent.LLMError(
                "当前选择了 AutoGen 审校模式，但 AutoGen 可选依赖不可用：%s。"
                "请运行 pip install -r requirements.txt，或切换回 LangGraph / 经典循环。"
                % (st.get("error") or "未安装"))
        return "autogen"
    return "builtin"


# ---------------------------------------------------------------------
# RAG / 工作流节点
# ---------------------------------------------------------------------
def _latest_query(history):
    user_msgs = [m.get("content") or "" for m in history if m.get("role") == "user"]
    if not user_msgs:
        return ""
    q = str(user_msgs[-1]).strip()
    if len(q) < 12 and len(user_msgs) > 1:
        q = (str(user_msgs[-2]).strip() + " " + q).strip()
    return q[:1200]


def _public_rag(rag):
    """去掉长正文，仅保留给前端/结果展示的摘要。"""
    if not isinstance(rag, dict):
        return {}
    hits = []
    for h in rag.get("hits") or []:
        hits.append({
            "doc": h.get("doc") or "",
            "title": h.get("title") or "",
            "heading": h.get("heading") or "",
            "score": h.get("score"),
            "snippet": h.get("snippet") or "",
        })
    return {
        "enabled": bool(rag.get("enabled")),
        "query": rag.get("query") or "",
        "hits": hits,
        "citations": rag.get("citations") or [],
        "ms": rag.get("ms", 0),
        "error": rag.get("error") or "",
    }


KB_EXTRA_RULE = (
    "以下是从本地知识库检索到的参考资料（仅用于概念、口径、方法论与系统使用说明；"
    "实时数据如比分、概率、积分榜、伤停仍必须以本地工具返回为准）。\n"
    "引用规范：使用了某条资料时在相关结论后用 [来源: 文档标题] 标注；"
    "资料没有覆盖的内容不要编造，明确说明资料不足。\n\n"
)


def _make_nodes(emit, tool_specs, registry):
    def node_retrieve(state):
        query = str(state.get("query") or "").strip()
        enabled = bool(state.get("rag_enabled", True))
        t0 = time.time()
        emit({"type": "rag_start", "query": query[:200], "enabled": enabled})
        rag = {"enabled": enabled, "query": query, "hits": [], "citations": [],
               "ms": 0, "error": ""}
        kb_context = ""
        if enabled and query:
            try:
                out = knowledge_base.build_context(query, top_k=4)
                rag["hits"] = out.get("hits") or []
                rag["citations"] = out.get("citations") or []
                kb_context = out.get("context") or ""
            except Exception as e:
                rag["error"] = "%s: %s" % (e.__class__.__name__, str(e)[:200])
        rag["ms"] = int(round((time.time() - t0) * 1000))
        pub = _public_rag(rag)
        emit({
            "type": "rag_end",
            "enabled": enabled,
            "query": query[:200],
            "ms": pub["ms"],
            "hits": pub["hits"],
            "citations": pub["citations"],
            "error": pub["error"],
        })
        extra = (KB_EXTRA_RULE + kb_context) if kb_context.strip() else ""
        return {"rag": rag, "kb_context": kb_context, "extra_system": extra}

    def node_agent(state):
        captured = {}

        def forward(ev):
            if isinstance(ev, dict) and ev.get("type") == "final":
                captured["final"] = ev
                return
            emit(ev)

        res = llm_agent.run_agent(
            state.get("messages") or [],
            tool_specs,
            registry,
            on_event=forward,
            config=state.get("config"),
            context=state.get("context") or {},
            extra_system=state.get("extra_system") or "",
        )
        return {
            "agent_result": res,
            "answer": str(res.get("content") or ""),
            "trace": res.get("trace") or [],
        }

    def node_review(state):
        cfg = state.get("config") or {}
        emit({"type": "review_start", "engine": "autogen",
              "model": cfg.get("model") or ""})
        r = autogen_agents.review_answer(
            state.get("query") or "",
            state.get("answer") or "",
            trace=state.get("trace") or [],
            kb_context=state.get("kb_context") or "",
            config=cfg,
        )
        pub = {
            "engine": "autogen",
            "ok": bool(r.get("ok")),
            "changed": bool(r.get("changed")),
            "ms": int(r.get("ms") or 0),
            "model": r.get("model") or "",
            "error": r.get("error") or "",
        }
        emit({"type": "review_end", "ok": pub["ok"], "changed": pub["changed"],
              "ms": pub["ms"], "model": pub["model"], "error": pub["error"]})
        answer = state.get("answer") or ""
        if r.get("ok") and str(r.get("answer") or "").strip():
            answer = str(r.get("answer")).strip()
        return {"review": pub, "answer": answer}

    return {"retrieve": node_retrieve, "agent": node_agent, "review": node_review}


def _run_langgraph(nodes, initial, engine):
    graph = StateGraph(ChatState)
    graph.add_node("retrieve", nodes["retrieve"])
    graph.add_node("agent", nodes["agent"])
    graph.add_edge(START, "retrieve")
    graph.add_edge("retrieve", "agent")
    if engine == "autogen":
        graph.add_node("review", nodes["review"])
        graph.add_edge("agent", "review")
        graph.add_edge("review", END)
    else:
        graph.add_edge("agent", END)
    app = graph.compile()
    return app.invoke(initial)


def _run_sequential(nodes, state, engine):
    cur = dict(state)
    names = ["retrieve", "agent"] + (["review"] if engine == "autogen" else [])
    for name in names:
        upd = nodes[name](cur)
        if isinstance(upd, dict):
            cur.update(upd)
    return cur


def run_chat(messages, tool_specs, registry, on_event=None, config=None,
             context=None, engine=None):
    """统一对话入口：RAG 检索 → Agent 工具循环 →（可选）AutoGen 审校。

    返回值与旧 llm_agent.run_agent 兼容，并附加 engine / rag / review / workflow 字段。
    """
    cfg = llm_agent.ensure_ready(config or llm_agent.load_config())
    history = llm_agent._clean_messages(messages)
    if not history:
        raise llm_agent.LLMError("对话内容不能为空")
    requested = engine if engine is not None else (cfg.get("engine") or "auto")
    resolved = resolve_engine(requested, cfg)
    rag_enabled = bool(cfg.get("rag_enabled", True))

    def emit(ev):
        if on_event:
            try:
                on_event(ev)
            except Exception:
                pass

    nodes = _make_nodes(emit, list(tool_specs or []), dict(registry or {}))
    nodes_order = ["retrieve", "agent"] + (["review"] if resolved == "autogen" else [])
    use_lg = _HAS_LANGGRAPH and resolved in ("langgraph", "autogen")
    emit({
        "type": "workflow_start",
        "engine": resolved,
        "requested": str(requested or "auto"),
        "nodes": nodes_order,
        "rag": rag_enabled,
        "framework": ("LangGraph StateGraph + AutoGen AgentChat"
                      if resolved == "autogen" and use_lg else
                      "LangGraph StateGraph" if use_lg else "standard sequential flow"),
    })
    initial = {
        "messages": messages,
        "query": _latest_query(history),
        "context": context if isinstance(context, dict) else {},
        "config": cfg,
        "engine": resolved,
        "requested_engine": str(requested or "auto"),
        "rag_enabled": rag_enabled,
    }
    if use_lg:
        final_state = _run_langgraph(nodes, initial, resolved)
    else:
        final_state = _run_sequential(nodes, initial, resolved)

    agent_res = dict(final_state.get("agent_result") or {})
    answer = str(final_state.get("answer")
                 or agent_res.get("content") or "").strip()
    trace = final_state.get("trace") or agent_res.get("trace") or []
    rag_pub = _public_rag(final_state.get("rag") or {})
    review_pub = final_state.get("review") or {}
    result = {
        "content": answer,
        "steps": agent_res.get("steps"),
        "trace": trace,
        "usage": agent_res.get("usage") or {},
        "model": agent_res.get("model") or cfg.get("model") or "",
        "maxSteps": agent_res.get("maxSteps"),
        "truncated": bool(agent_res.get("truncated")),
        "engine": resolved,
        "requestedEngine": str(requested or "auto"),
        "workflow": {
            "nodes": nodes_order,
            "langgraph": bool(use_lg),
            "framework": ("LangGraph StateGraph + AutoGen AgentChat"
                          if resolved == "autogen" and use_lg else
                          "LangGraph StateGraph" if use_lg else "standard sequential flow"),
        },
        "rag": rag_pub,
        "review": review_pub,
    }
    emit({
        "type": "final",
        "content": answer,
        "steps": result["steps"],
        "trace": trace,
        "usage": result["usage"],
        "model": result["model"],
        "maxSteps": result["maxSteps"],
        "truncated": result["truncated"],
        "engine": resolved,
        "workflow": result["workflow"],
        "rag": rag_pub,
        "review": review_pub,
    })
    return result


if __name__ == "__main__":
    import json
    print(json.dumps(stack_status(), ensure_ascii=False, indent=2))
