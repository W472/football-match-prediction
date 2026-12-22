# -*- coding: utf-8 -*-
"""
=====================================================================
LangChain 桥接层（langchain-core 可选依赖，缺失自动降级）
---------------------------------------------------------------------
把系统已有的本地能力封装成 LangChain 组件，真正跑在请求链路上：

  - FootballKBRetriever(BaseRetriever)：把 knowledge_base.search（BM25F）
    适配为 LangChain Retriever，返回 langchain_core.documents.Document；
  - retrieve_context：用 RunnableLambda 包装 knowledge_base.build_context，
    供 agent_graph 的 retrieve 节点调用（未安装 langchain-core 时回退普通函数）；
  - rag_qa：LCEL 链 ChatPromptTemplate | RunnableLambda(LLM) | StrOutputParser，
    基于 prompt_templates 的 rag_qa 模板做检索增强问答；
  - status()/prewarm()：能力栈状态，供 /api/ai/status 展示版本与组件。

依赖（可选，见 requirements.txt）：langchain-core>=1.0
=====================================================================
"""

import importlib.metadata
import threading
import time

import knowledge_base
import llm_agent
import prompt_templates

try:
    from langchain_core.documents import Document  # type: ignore
    from langchain_core.output_parsers import StrOutputParser  # type: ignore
    from langchain_core.prompts import ChatPromptTemplate  # type: ignore
    from langchain_core.retrievers import BaseRetriever  # type: ignore
    from langchain_core.runnables import RunnableLambda  # type: ignore
    _LANGCHAIN_IMPORT_ERROR = ""
    _HAS_LANGCHAIN = True
except Exception as _e:  # pragma: no cover - 可选依赖缺失时的兜底
    Document = StrOutputParser = ChatPromptTemplate = BaseRetriever = RunnableLambda = None  # type: ignore
    _LANGCHAIN_IMPORT_ERROR = "%s: %s" % (_e.__class__.__name__, str(_e)[:180])
    _HAS_LANGCHAIN = False

COMPONENTS = ["ChatPromptTemplate", "RunnableLambda", "StrOutputParser",
              "BaseRetriever", "Document"]
CHAIN_DESC = "rag_qa: ChatPromptTemplate | RunnableLambda(llm_agent.chat_completion) | StrOutputParser"


def _version():
    for name in ("langchain-core", "langchain_core"):
        try:
            return importlib.metadata.version(name)
        except Exception:
            continue
    return ""


_STATUS_CACHE = None
_STATUS_LOCK = threading.Lock()


def _probe_status():
    result = {
        "installed": bool(_version()),
        "ready": False,
        "version": _version(),
        "framework": "LangChain LCEL (langchain-core)",
        "components": list(COMPONENTS),
        "chain": CHAIN_DESC,
        "error": "",
    }
    if _HAS_LANGCHAIN:
        try:
            # 冒烟验证 LCEL 管道可组装、可执行：Prompt → Runnable → StrOutputParser
            probe = (ChatPromptTemplate.from_template("ping {x}")
                     | RunnableLambda(lambda v: v.to_string())
                     | StrOutputParser())
            if probe.invoke({"x": "ok"}) != "Human: ping ok":
                raise RuntimeError("LCEL 探针输出异常")
            result["installed"] = True
            result["ready"] = True
        except Exception as e:
            result["error"] = "%s: %s" % (e.__class__.__name__, str(e)[:180])
    else:
        result["error"] = _LANGCHAIN_IMPORT_ERROR or "langchain-core 未安装"
    return result


def status(light=False):
    """检查 LangChain（langchain-core）是否可用（不联网，结果进程内缓存）。"""
    global _STATUS_CACHE
    cached = _STATUS_CACHE
    if cached is not None:
        return dict(cached)
    if light and _HAS_LANGCHAIN:
        version = _version()
        return {
            "installed": bool(version),
            "ready": True,
            "version": version,
            "framework": "LangChain LCEL (langchain-core)",
            "components": list(COMPONENTS),
            "chain": CHAIN_DESC,
            "error": "",
        }
    with _STATUS_LOCK:
        if _STATUS_CACHE is None:
            _STATUS_CACHE = _probe_status()
        return dict(_STATUS_CACHE)


def prewarm():
    """服务启动时后台调用：提前填充状态缓存。"""
    try:
        return status()
    except Exception:
        return None


# ---------------------------------------------------------------------
# Retriever：本地 BM25F 知识库 → LangChain BaseRetriever
# ---------------------------------------------------------------------
def _hit_to_doc(hit):
    """把 knowledge_base.search 的命中项规整为 {page_content, metadata} 字典。"""
    h = hit if isinstance(hit, dict) else {}
    meta = {
        "id": h.get("id") or "",
        "doc": h.get("doc") or "",
        "title": h.get("title") or "",
        "heading": h.get("heading") or "",
        "score": h.get("score"),
    }
    return {"page_content": str(h.get("snippet") or h.get("text") or ""), "metadata": meta}


def _search_docs(query, top_k=4, min_score=0.35, doc_id=""):
    q = str(query or "").strip()
    if not q:
        return []
    try:
        k = max(1, min(12, int(top_k)))
    except (TypeError, ValueError):
        k = 4
    hits = knowledge_base.search(q, top_k=k) or []
    out = []
    for h in hits:
        if not isinstance(h, dict):
            continue
        try:
            score = float(h.get("score") or 0)
        except (TypeError, ValueError):
            score = 0.0
        if doc_id and h.get("doc") != doc_id:
            continue
        if score < float(min_score or 0):
            continue
        out.append(_hit_to_doc(h))
    return out


if _HAS_LANGCHAIN:
    class FootballKBRetriever(BaseRetriever):
        """LangChain BaseRetriever 适配器：调用本地 knowledge_base.search（BM25F）。"""

        top_k: int = 4
        min_score: float = 0.35
        doc_id: str = ""

        def _get_relevant_documents(self, query, *, run_manager=None):
            rows = _search_docs(query, top_k=self.top_k,
                                min_score=self.min_score, doc_id=self.doc_id)
            return [Document(page_content=r["page_content"], metadata=r["metadata"])
                    for r in rows]
else:
    class FootballKBRetriever:  # type: ignore[no-redef]
        """langchain-core 缺失时的降级实现：接口与 BaseRetriever 一致，返回普通字典。"""

        def __init__(self, top_k=4, min_score=0.35, doc_id=""):
            self.top_k = top_k
            self.min_score = min_score
            self.doc_id = doc_id

        def invoke(self, query, config=None, **kwargs):
            return self.get_relevant_documents(query)

        def get_relevant_documents(self, query):
            return _search_docs(query, top_k=self.top_k,
                                min_score=self.min_score, doc_id=self.doc_id)


def get_retriever(top_k=4, min_score=0.35, doc_id=""):
    """构造知识库 Retriever（LangChain 可用时返回 FootballKBRetriever#type=BaseRetriever）。"""
    return FootballKBRetriever(top_k=int(top_k), min_score=float(min_score),
                               doc_id=str(doc_id or ""))


def retrieve_documents(query, top_k=4, min_score=0.35):
    """检索并返回统一结构的文档列表：[{pageContent, metadata}]。"""
    retriever = get_retriever(top_k=top_k, min_score=min_score)
    try:
        docs = retriever.invoke(query)
    except Exception:
        docs = retriever.get_relevant_documents(query)
    out = []
    for d in docs or []:
        if isinstance(d, dict):
            out.append({"pageContent": d.get("page_content") or "",
                        "metadata": dict(d.get("metadata") or {})})
        else:
            out.append({"pageContent": str(getattr(d, "page_content", "") or ""),
                        "metadata": dict(getattr(d, "metadata", {}) or {})})
    return out


# ---------------------------------------------------------------------
# 上下文检索：RunnableLambda 包装 knowledge_base.build_context
# ---------------------------------------------------------------------
def _make_context_runnable(top_k=4):
    try:
        k = max(1, min(12, int(top_k)))
    except (TypeError, ValueError):
        k = 4

    def _run(query):
        out = knowledge_base.build_context(str(query or ""), top_k=k)
        if isinstance(out, dict):
            out = dict(out)
            out["retriever"] = "langchain-runnable" if _HAS_LANGCHAIN else "stdlib-fallback"
        return out

    if _HAS_LANGCHAIN:
        return RunnableLambda(_run)

    class _PlainRunnable:
        def invoke(self, value, config=None, **kwargs):
            return _run(value)

    return _PlainRunnable()


def retrieve_context(query, top_k=4):
    """供编排器 retrieve 节点调用：返回 build_context 结构（含 hits/context/citations）。"""
    runnable = _make_context_runnable(top_k=top_k)
    out = runnable.invoke(str(query or ""))
    return out if isinstance(out, dict) else {"query": str(query or ""), "hits": [],
                                              "context": "", "citations": []}


# ---------------------------------------------------------------------
# LCEL 链：检索增强问答
# ---------------------------------------------------------------------
def _prompt_to_messages(prompt_value):
    """ChatPromptValue → OpenAI 兼容 messages。"""
    msgs = []
    try:
        pv = prompt_value.to_messages()
    except Exception:
        pv = []
    for m in pv:
        mtype = str(getattr(m, "type", "") or "")
        role = {"system": "system", "human": "user", "ai": "assistant"}.get(mtype, "user")
        content = getattr(m, "content", "")
        if isinstance(content, list):
            content = "".join(str(x.get("text") or "") if isinstance(x, dict)
                              else str(x) for x in content)
        msgs.append({"role": role, "content": str(content or "")})
    if not msgs:
        text = str(prompt_value or "")
        if hasattr(prompt_value, "to_string"):
            try:
                text = prompt_value.to_string()
            except Exception:
                pass
        msgs.append({"role": "user", "content": text})
    return msgs


def build_rag_qa_chain(config=None):
    """构建 LCEL 链：ChatPromptTemplate | RunnableLambda(LLM) | StrOutputParser。"""
    if not _HAS_LANGCHAIN:
        raise RuntimeError("langchain-core 未安装：%s"
                           % (_LANGCHAIN_IMPORT_ERROR or "请运行 pip install -r requirements.txt"))
    template = prompt_templates.render("rag_qa")
    prompt = ChatPromptTemplate.from_template(template)
    cfg = config or llm_agent.load_config()

    def _call_llm(prompt_value):
        res = llm_agent.chat_completion(_prompt_to_messages(prompt_value),
                                        config=cfg, allow_tools=False)
        return str(res.get("content") or "")

    return prompt | RunnableLambda(_call_llm) | StrOutputParser()


def rag_qa(question, context=None, config=None):
    """用 LCEL 链回答概念 / 口径问题；context 为空时先经 Retriever 检索知识库。"""
    q = str(question or "").strip()
    if not q:
        raise ValueError("缺少问题（question）")
    t0 = time.time()
    ctx_text = str(context or "").strip()
    hits, citations = [], []
    if not ctx_text:
        out = retrieve_context(q, top_k=4)
        ctx_text = str(out.get("context") or "")
        citations = out.get("citations") or []
        hits = [{"doc": h.get("doc") or "", "title": h.get("title") or "",
                 "heading": h.get("heading") or "", "score": h.get("score"),
                 "snippet": h.get("snippet") or ""}
                for h in (out.get("hits") or []) if isinstance(h, dict)]
    context_for_prompt = ctx_text or "（知识库没有检索到相关资料，请如实说明资料不足）"
    engine = "stdlib-fallback"
    answer = ""
    error = ""
    if _HAS_LANGCHAIN:
        try:
            chain = build_rag_qa_chain(config)
            answer = str(chain.invoke({"context": context_for_prompt,
                                       "question": q}) or "").strip()
            engine = "langchain-lcel"
        except llm_agent.LLMError:
            raise
        except Exception as e:
            error = "%s: %s" % (e.__class__.__name__, str(e)[:180])
    if engine != "langchain-lcel":
        prompt_text = prompt_templates.render("rag_qa", {
            "context": context_for_prompt,
            "question": q,
        })
        res = llm_agent.chat_completion([{"role": "user", "content": prompt_text}],
                                        config=config or llm_agent.load_config(),
                                        allow_tools=False)
        answer = str(res.get("content") or "").strip()
    return {
        "answer": answer,
        "question": q,
        "context": ctx_text,
        "hits": hits,
        "citations": citations,
        "engine": engine,
        "langchain": bool(_HAS_LANGCHAIN),
        "version": status().get("version", ""),
        "error": error,
        "ms": int(round((time.time() - t0) * 1000)),
    }


if __name__ == "__main__":
    import json
    print(json.dumps(status(), ensure_ascii=False, indent=2))
