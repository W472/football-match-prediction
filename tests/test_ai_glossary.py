# -*- coding: utf-8 -*-
"""ai_glossary.py 单元测试：术语库结构完整性、分类统计、搜索排序、
精确 / 模糊解释归一、Markdown 模板渲染与知识库 08 文档同步。
"""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import ai_glossary  # noqa: E402


DOC_PATH = os.path.join(ROOT, "知识库", "08-AI名词解释与术语表.md")


class AIGlossaryTest(unittest.TestCase):
    def test_stats_and_categories(self):
        st = ai_glossary.stats()
        self.assertEqual(st["total"], 57)
        self.assertEqual(st["total"], len(ai_glossary._TERMS))
        self.assertEqual(st["total"], len(ai_glossary._TERM_MAP))
        self.assertGreater(st["chars"], 5000)

        cats = ai_glossary.list_categories()
        self.assertEqual([c["id"] for c in cats],
                         ["prompt", "llm", "rag", "agent", "langchain",
                          "multimodal", "tuning", "ops"])
        self.assertEqual([c["count"] for c in cats],
                         [6, 7, 8, 9, 8, 5, 4, 10])
        self.assertEqual(sum(c["count"] for c in cats), st["total"])
        self.assertEqual(st["categories"], cats)
        for c in cats:
            self.assertTrue(c["label"])
            self.assertTrue(c["description"])
            self.assertGreater(c["count"], 0)

    def test_terms_integrity(self):
        cat_ids = {c["id"] for c in ai_glossary.CATEGORIES}
        ids = set()
        for t in ai_glossary._TERMS:
            for key in ("id", "term", "en", "category", "aliases",
                        "definition", "detail", "inSystem", "related"):
                self.assertIn(key, t, t.get("id"))
            self.assertNotIn(t["id"], ids)
            ids.add(t["id"])
            self.assertIn(t["category"], cat_ids)
            self.assertTrue(t["term"])
            self.assertTrue(t["en"])
            self.assertTrue(t["definition"])
            self.assertTrue(t["detail"])
            self.assertTrue(t["inSystem"])
            self.assertIsInstance(t["aliases"], list)
            self.assertIsInstance(t["related"], list)
            for rid in t["related"]:
                self.assertIn(rid, ids | {x["id"] for x in ai_glossary._TERMS},
                              "%s 的相关术语 %s 不存在" % (t["id"], rid))
            self.assertNotIn(t["id"], t["related"])

    def test_get_term_variants(self):
        keys = ["RAG", "Agent", "Prompt", "LangChain", "LCEL", "Embedding",
                "Function Calling", "多模态", "Bootstrap", "Diebold-Mariano",
                "LLM", "LangGraph", "提示词", "向量数据库", "Function Calling"]
        for key in keys:
            term = ai_glossary.get_term(key)
            self.assertIsNotNone(term, key)
            self.assertIn("categoryLabel", term)
            self.assertIn("inSystem", term)

        rag_ids = {ai_glossary.get_term(k)["id"]
                   for k in ("rag", "RAG", "Retrieval-Augmented Generation",
                             "检索增强生成")}
        self.assertEqual(rag_ids, {"rag"})
        rag = ai_glossary.get_term("RAG")
        self.assertEqual(rag["term"], "检索增强生成")
        self.assertEqual(rag["category"], "rag")
        self.assertEqual(rag["categoryLabel"], "RAG 与检索")
        self.assertEqual(ai_glossary.get_term("prompt-engineering")["id"],
                         "prompt-engineering")
        self.assertEqual(ai_glossary.get_term("  lcel "),
                         ai_glossary.get_term("lcel"))
        self.assertEqual(ai_glossary.get_term("Function Calling")["id"],
                         "function-calling")

        self.assertIsNone(ai_glossary.get_term(""))
        self.assertIsNone(ai_glossary.get_term(None))
        self.assertIsNone(ai_glossary.get_term("不存在的术语xyz"))

    def test_search_terms(self):
        rows = ai_glossary.search_terms()
        self.assertEqual(len(rows), 57)
        self.assertTrue(all("categoryLabel" in x for x in rows))
        # 无关键词时保持分类顺序：第一条属于 prompt 分类
        self.assertEqual(rows[0]["category"], "prompt")

        hits = ai_glossary.search_terms("rag")
        self.assertEqual(hits[0]["id"], "rag")
        self.assertEqual(hits[0]["category"], "rag")
        self.assertTrue(all("rag" in (
            x["id"] + x["term"] + x["en"] + " ".join(x["aliases"]) +
            x["definition"] + x["detail"] + x["inSystem"] +
            " ".join(x["related"]) + x["category"]
        ).lower() for x in hits))

        rag_cat = ai_glossary.search_terms(category="rag")
        self.assertEqual(len(rag_cat), 8)
        self.assertTrue(all(x["category"] == "rag" for x in rag_cat))
        self.assertEqual(len(ai_glossary.search_terms(category="all")), 57)
        self.assertEqual(ai_glossary.search_terms(category="nope"), [])

        self.assertEqual(len(ai_glossary.search_terms(limit=3)), 3)
        self.assertEqual(len(ai_glossary.search_terms(limit=9999)), 57)
        self.assertEqual(len(ai_glossary.search_terms(limit="oops")), 57)
        self.assertEqual(len(ai_glossary.search_terms(limit=0)), 1)

        bridge_hits = [x["id"] for x in ai_glossary.search_terms("langchain_bridge")]
        self.assertIn("retriever", bridge_hits)
        self.assertEqual(ai_glossary.search_terms("bm25", category="ops"), [])
        self.assertEqual(ai_glossary.search_terms("绝对不存在的关键词xyz"), [])

    def test_explain_term_variants(self):
        out = ai_glossary.explain_term("RAG")
        self.assertTrue(out["found"])
        self.assertEqual(out["matchedBy"], "exact")
        self.assertEqual(out["query"], "RAG")
        self.assertEqual(out["term"]["id"], "rag")
        md = out["markdown"]
        self.assertIn("### 检索增强生成（Retrieval-Augmented Generation）", md)
        self.assertIn("在本系统中的应用：", md)
        self.assertIn("相关术语：", md)
        self.assertTrue(out["related"])
        for rel in out["related"]:
            self.assertEqual(set(rel), {"id", "term", "en"})
            self.assertTrue(rel["term"])
            self.assertTrue(rel["en"])

        exact_cases = [("Prompt", "prompt"), ("Agent", "agent"),
                       ("LangChain", "langchain"), ("Embedding", "embedding"),
                       ("Bootstrap", "bootstrap"), ("多模态", "multimodal"),
                       ("LCEL", "lcel")]
        for q, tid in exact_cases:
            res = ai_glossary.explain_term(q)
            self.assertEqual(res["matchedBy"], "exact", q)
            self.assertEqual(res["term"]["id"], tid, q)

        fuzzy_cases = [("什么是多模态？", "multimodal"),
                       ("解释一下 LCEL", "lcel"),
                       ("Function Calling 是什么意思", "function-calling"),
                       ("什么是rag", "rag"),
                       ("介绍一下 LangChain", "langchain")]
        for q, tid in fuzzy_cases:
            res = ai_glossary.explain_term(q)
            self.assertTrue(res["found"], q)
            self.assertEqual(res["term"]["id"], tid, q)
            self.assertEqual(res["matchedBy"], "search", q)
            self.assertIn("### ", res["markdown"])
            self.assertIn("在本系统中的应用：", res["markdown"])

    def test_explain_term_errors(self):
        with self.assertRaises(ValueError) as cm:
            ai_glossary.explain_term("")
        self.assertIn("缺少要解释的 AI 术语", str(cm.exception))
        with self.assertRaises(ValueError):
            ai_glossary.explain_term(None)
        with self.assertRaises(ValueError) as cm:
            ai_glossary.explain_term("量子纠缠假说xyz")
        self.assertIn("术语库里没有找到", str(cm.exception))
        self.assertIn("explain_ai_term", str(cm.exception))

    def test_format_term(self):
        md = ai_glossary.format_term(ai_glossary.get_term("lcel"))
        self.assertIn("### LangChain 表达式语言（LCEL）", md)
        self.assertIn("LangChain 表达式语言", md)
        self.assertEqual(md, ai_glossary.explain_term("lcel")["markdown"])

        rag_md = ai_glossary.format_term("rag")
        self.assertIn("### 检索增强生成", rag_md)
        self.assertIn("RAG", rag_md)
        self.assertIn("BM25", rag_md)

        with self.assertRaises(ValueError):
            ai_glossary.format_term(None)
        with self.assertRaises(ValueError):
            ai_glossary.format_term({})
        with self.assertRaises(ValueError):
            ai_glossary.format_term("不存在的术语xyz")

    def test_knowledge_doc_synced(self):
        self.assertTrue(os.path.isfile(DOC_PATH))
        with open(DOC_PATH, "r", encoding="utf-8") as f:
            text = f.read()
        self.assertGreater(len(text), 4000)
        for word in ("检索增强生成", "LangChain", "多模态", "提示词模板",
                     "Bootstrap", "explain_ai_term"):
            self.assertIn(word, text)
        for c in ai_glossary.CATEGORIES:
            self.assertIn(c["label"], text, c["id"])
        for t in ai_glossary._TERMS:
            self.assertIn(t["term"], text, t["id"])


if __name__ == "__main__":
    unittest.main()
