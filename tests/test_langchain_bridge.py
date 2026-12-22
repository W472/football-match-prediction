# -*- coding: utf-8 -*-
"""langchain_bridge.py 单元测试：状态探针、BaseRetriever 适配、RunnableLambda 检索、
LCEL 检索问答链与依赖缺失时的标准库降级。

不联网、不写索引：mock knowledge_base.search / knowledge_base.build_context /
llm_agent.chat_completion。
"""

import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import knowledge_base  # noqa: E402
import langchain_bridge  # noqa: E402
import llm_agent  # noqa: E402


def make_cfg(**kw):
    cfg = {"base_url": "http://127.0.0.1:9/v1", "model": "mock-model",
           "api_key": "test-key", "temperature": 0.3, "max_tokens": 512}
    cfg.update(kw)
    return cfg


HITS = [
    {"id": "01.md#0", "doc": "01.md", "title": "模型与概率口径",
     "heading": "模型与概率口径 / 公平赔率", "score": 2.3,
     "snippet": "公平赔率 = 1 ÷ 概率，不含抽水。", "text": "长正文不应泄漏"},
    {"id": "02.md#1", "doc": "02.md", "title": "低分片段",
     "heading": "低分片段", "score": 0.2, "snippet": "不相关内容"},
]
FAKE_RAG = {
    "query": "公平赔率怎么算？",
    "hits": [{"doc": "01.md", "title": "模型与概率口径",
              "heading": "模型与概率口径 / 公平赔率", "score": 2.3,
              "snippet": "公平赔率 = 1 ÷ 概率，不含抽水。", "text": "长正文"}],
    "context": "[知识库资料 1] 《模型与概率口径》\n公平赔率 = 1 ÷ 概率，不含抽水。",
    "citations": [{"n": 1, "doc": "01.md", "title": "模型与概率口径"}],
}

EXPECTED_READY = bool(langchain_bridge._HAS_LANGCHAIN)


class LangChainBridgeTest(unittest.TestCase):
    # ---------------- 状态 ----------------
    def test_status_and_prewarm(self):
        with mock.patch.object(langchain_bridge, "_STATUS_CACHE", None):
            st = langchain_bridge.status()
            light = langchain_bridge.status(light=True)
            pre = langchain_bridge.prewarm()
        for key in ("installed", "ready", "version", "framework",
                    "components", "chain", "error"):
            self.assertIn(key, st)
        self.assertEqual(st["framework"], "LangChain LCEL (langchain-core)")
        self.assertEqual(st["components"], [
            "ChatPromptTemplate", "RunnableLambda", "StrOutputParser",
            "BaseRetriever", "Document",
        ])
        self.assertIn("ChatPromptTemplate", st["chain"])
        self.assertIn("RunnableLambda", st["chain"])
        self.assertIn("StrOutputParser", st["chain"])
        if EXPECTED_READY:
            self.assertTrue(st["installed"])
            self.assertTrue(st["ready"])
            self.assertTrue(st["version"])
            self.assertEqual(st["error"], "")
        else:
            self.assertFalse(st["ready"])
            self.assertTrue(st["error"])

        self.assertEqual(light["framework"], st["framework"])
        self.assertEqual(light["components"], st["components"])
        self.assertIn("ready", light)
        self.assertTrue(pre is None or isinstance(pre, dict))

    # ---------------- Retriever ----------------
    def test_get_retriever_filters_low_score(self):
        retriever = langchain_bridge.get_retriever(top_k=2, min_score=0.35)
        with mock.patch.object(knowledge_base, "search",
                               return_value=HITS) as m_search:
            docs = retriever.invoke("公平赔率怎么算？")
        m_search.assert_called_once_with("公平赔率怎么算？", top_k=2)
        self.assertEqual(len(docs), 1)
        d0 = docs[0]
        if EXPECTED_READY:
            from langchain_core.documents import Document
            from langchain_core.retrievers import BaseRetriever
            self.assertIsInstance(retriever, BaseRetriever)
            self.assertIsInstance(d0, Document)
            self.assertEqual(d0.page_content, "公平赔率 = 1 ÷ 概率，不含抽水。")
            self.assertEqual(d0.metadata["id"], "01.md#0")
            self.assertEqual(d0.metadata["doc"], "01.md")
            self.assertEqual(d0.metadata["title"], "模型与概率口径")
            self.assertEqual(d0.metadata["heading"], "模型与概率口径 / 公平赔率")
            self.assertEqual(d0.metadata["score"], 2.3)
        else:
            self.assertEqual(d0["page_content"], "公平赔率 = 1 ÷ 概率，不含抽水。")
            self.assertEqual(d0["metadata"]["heading"], "模型与概率口径 / 公平赔率")

    def test_retriever_doc_id_filter_and_fallback_snippet(self):
        hits = [
            {"id": "a#0", "doc": "a.md", "title": "A", "heading": "h",
             "score": "1.8", "text": "只有正文"},
            {"id": "b#0", "doc": "b.md", "title": "B", "heading": "h",
             "score": None, "snippet": "低分"},
        ]
        retriever = langchain_bridge.get_retriever(top_k=9, min_score=0.1, doc_id="a.md")
        with mock.patch.object(knowledge_base, "search",
                               return_value=hits) as m_search:
            docs = retriever.invoke("任意问题")
        m_search.assert_called_once_with("任意问题", top_k=9)
        self.assertEqual(len(docs), 1)
        d0 = docs[0]
        if EXPECTED_READY:
            self.assertEqual(d0.page_content, "只有正文")
            self.assertEqual(d0.metadata["doc"], "a.md")
            self.assertEqual(d0.metadata["score"], "1.8")
        else:
            self.assertEqual(d0["page_content"], "只有正文")
            self.assertEqual(d0["metadata"]["doc"], "a.md")

    def test_retrieve_documents_shapes_and_clamp(self):
        with mock.patch.object(knowledge_base, "search",
                               return_value=HITS) as m_search:
            rows = langchain_bridge.retrieve_documents(" 公平赔率 ", top_k=3,
                                                       min_score=0.1)
        m_search.assert_called_once_with("公平赔率", top_k=3)
        self.assertEqual(rows, [
            {"pageContent": "公平赔率 = 1 ÷ 概率，不含抽水。",
             "metadata": {"id": "01.md#0", "doc": "01.md",
                          "title": "模型与概率口径",
                          "heading": "模型与概率口径 / 公平赔率",
                          "score": 2.3}},
            {"pageContent": "不相关内容",
             "metadata": {"id": "02.md#1", "doc": "02.md",
                          "title": "低分片段", "heading": "低分片段",
                          "score": 0.2}},
        ])
        with mock.patch.object(knowledge_base, "search", return_value=[]) as m_search:
            out = langchain_bridge.retrieve_documents("公平赔率", top_k=999)
            empty = langchain_bridge.retrieve_documents("   ")
        self.assertEqual(out, [])
        self.assertEqual(empty, [])
        self.assertEqual(m_search.call_count, 1)
        m_search.assert_called_once_with("公平赔率", top_k=12)

    # ---------------- 上下文检索 RunnableLambda ----------------
    def test_retrieve_context_marks_engine(self):
        fake = {"query": "公平赔率怎么算？", "hits": [], "context": "ctx",
                "citations": []}
        with mock.patch.object(knowledge_base, "build_context",
                               return_value=fake) as m_bc:
            out = langchain_bridge.retrieve_context("公平赔率怎么算？", top_k=4)
        m_bc.assert_called_once_with("公平赔率怎么算？", top_k=4)
        self.assertEqual(out["context"], "ctx")
        self.assertEqual(out["hits"], [])
        self.assertEqual(out["citations"], [])
        self.assertEqual(
            out["retriever"],
            "langchain-runnable" if EXPECTED_READY else "stdlib-fallback")
        self.assertNotIn("retriever", fake)

    def test_retrieve_context_non_dict_fallback(self):
        with mock.patch.object(knowledge_base, "build_context", return_value=None):
            out = langchain_bridge.retrieve_context("问题X", top_k=2)
        self.assertEqual(out, {"query": "问题X", "hits": [],
                               "context": "", "citations": []})
        with mock.patch.object(knowledge_base, "build_context", return_value="bad"):
            out2 = langchain_bridge.retrieve_context("问题Y", top_k=4)
        self.assertEqual(out2, {"query": "问题Y", "hits": [],
                                "context": "", "citations": []})

    # ---------------- LCEL 检索问答 ----------------
    def test_rag_qa_retrieves_and_calls_llm(self):
        cfg = make_cfg()
        captured = []

        def fake_chat(messages, tools=None, config=None, allow_tools=True):
            captured.append({"messages": messages, "tools": tools,
                             "config": config, "allow_tools": allow_tools})
            return {"content": " 公平赔率 = 1 ÷ 概率。[来源: 模型与概率口径] ",
                    "model": "mock"}

        with mock.patch.object(knowledge_base, "build_context",
                               return_value=FAKE_RAG) as m_bc, \
                mock.patch.object(llm_agent, "chat_completion", side_effect=fake_chat):
            out = langchain_bridge.rag_qa(" 公平赔率怎么算？ ", config=cfg)
        m_bc.assert_called_once_with("公平赔率怎么算？", top_k=4)
        self.assertEqual(len(captured), 1)
        call = captured[0]
        self.assertIsNone(call["tools"])
        self.assertIs(call["allow_tools"], False)
        self.assertEqual(call["config"], cfg)
        prompt_text = "\n".join(str(m.get("content") or "") for m in call["messages"])
        self.assertIn("公平赔率 = 1 ÷ 概率，不含抽水。", prompt_text)
        self.assertIn("公平赔率怎么算？", prompt_text)
        self.assertIn("检索资料", prompt_text)

        self.assertEqual(out["answer"], "公平赔率 = 1 ÷ 概率。[来源: 模型与概率口径]")
        self.assertEqual(out["question"], "公平赔率怎么算？")
        self.assertEqual(out["context"], FAKE_RAG["context"])
        self.assertEqual(out["citations"], FAKE_RAG["citations"])
        self.assertEqual(len(out["hits"]), 1)
        self.assertEqual(out["hits"][0]["title"], "模型与概率口径")
        self.assertNotIn("text", out["hits"][0])
        self.assertEqual(out["engine"],
                         "langchain-lcel" if EXPECTED_READY else "stdlib-fallback")
        self.assertEqual(out["langchain"], EXPECTED_READY)
        self.assertEqual(out["error"], "")
        self.assertIsInstance(out["ms"], int)
        self.assertGreaterEqual(out["ms"], 0)
        self.assertIn("version", out)

    def test_rag_qa_given_context_and_no_hits(self):
        cfg = make_cfg()
        captured = []

        def fake_chat(messages, tools=None, config=None, allow_tools=True):
            captured.append(messages)
            return {"content": "直接回答"}

        with mock.patch.object(knowledge_base, "build_context") as m_bc, \
                mock.patch.object(llm_agent, "chat_completion", side_effect=fake_chat):
            out = langchain_bridge.rag_qa("公平赔率是什么", context="给定资料X",
                                          config=cfg)
        m_bc.assert_not_called()
        self.assertEqual(out["context"], "给定资料X")
        self.assertEqual(out["hits"], [])
        self.assertEqual(out["citations"], [])
        self.assertEqual(out["answer"], "直接回答")
        text = "\n".join(str(m.get("content") or "") for m in captured[-1])
        self.assertIn("给定资料X", text)
        self.assertIn("公平赔率是什么", text)

        empty_rag = {"query": "q", "hits": [], "context": "", "citations": []}
        with mock.patch.object(knowledge_base, "build_context",
                               return_value=empty_rag), \
                mock.patch.object(llm_agent, "chat_completion", side_effect=fake_chat):
            out2 = langchain_bridge.rag_qa("没有资料的问题", config=cfg)
        text2 = "\n".join(str(m.get("content") or "") for m in captured[-1])
        self.assertIn("知识库没有检索到相关资料", text2)
        self.assertEqual(out2["context"], "")
        self.assertEqual(out2["hits"], [])
        self.assertEqual(out2["answer"], "直接回答")

    def test_rag_qa_errors(self):
        cfg = make_cfg()
        with self.assertRaises(ValueError) as cm:
            langchain_bridge.rag_qa("   ", context="ctx", config=cfg)
        self.assertIn("缺少问题（question）", str(cm.exception))
        with self.assertRaises(ValueError):
            langchain_bridge.rag_qa(None, context="ctx", config=cfg)

        def boom(messages, tools=None, config=None, allow_tools=True):
            raise llm_agent.LLMError("模型接口鉴权失败（401）：API Key 不对")

        with mock.patch.object(knowledge_base, "build_context",
                               return_value=dict(FAKE_RAG)), \
                mock.patch.object(llm_agent, "chat_completion", side_effect=boom):
            with self.assertRaises(llm_agent.LLMError) as cm:
                langchain_bridge.rag_qa("公平赔率怎么算？", config=cfg)
        self.assertIn("401", str(cm.exception))

    def test_fallback_without_langchain(self):
        cfg = make_cfg()

        def fake_chat(messages, tools=None, config=None, allow_tools=True):
            self.assertIsNone(tools)
            self.assertIs(allow_tools, False)
            self.assertEqual(config, cfg)
            return {"content": "降级回答"}

        with mock.patch.object(langchain_bridge, "_HAS_LANGCHAIN", False), \
                mock.patch.object(langchain_bridge, "_STATUS_CACHE", None):
            with self.assertRaises(RuntimeError):
                langchain_bridge.build_rag_qa_chain(cfg)
            with mock.patch.object(knowledge_base, "build_context",
                                   return_value=dict(FAKE_RAG)), \
                    mock.patch.object(llm_agent, "chat_completion",
                                      side_effect=fake_chat):
                out = langchain_bridge.rag_qa("公平赔率怎么算？", config=cfg)
                ctx_out = langchain_bridge.retrieve_context("公平赔率怎么算？",
                                                            top_k=2)
        self.assertEqual(out["engine"], "stdlib-fallback")
        self.assertFalse(out["langchain"])
        self.assertEqual(out["answer"], "降级回答")
        self.assertEqual(out["hits"][0]["title"], "模型与概率口径")
        self.assertEqual(ctx_out["retriever"], "stdlib-fallback")
        self.assertEqual(ctx_out["context"], FAKE_RAG["context"])


if __name__ == "__main__":
    unittest.main()
