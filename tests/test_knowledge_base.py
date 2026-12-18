# -*- coding: utf-8 -*-
"""knowledge_base.py 单元测试：切分、BM25 检索、RAG 上下文、文档 CRUD、索引缓存。

全部使用临时目录隔离，不读写项目真实知识库与索引文件。
"""

import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import knowledge_base  # noqa: E402


DOC_MODEL = """# 模型与概率口径

## 公平赔率

公平赔率 = 1 ÷ 概率，不包含抽水。

## 返还率

返还率是各选项公平赔率的倒数之和的倒数，用于衡量盘口抽水。

## 胜平负

胜平负概率来自 Dixon-Coles 双泊松模型，按泊松分布与低比分修正计算。
"""

DOC_GUIDE = """# 使用说明

## 启动

运行 python web_server.py 启动本地网页服务。

## 测试

运行 python -m unittest discover -s tests 执行单元测试。
"""

README_MD = """# 示例项目

## 安装

运行 pip install -r requirements.txt 安装可选依赖。
"""


class KnowledgeBaseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.kb_dir = os.path.join(self.root, "知识库")
        os.makedirs(self.kb_dir, exist_ok=True)
        self._write(os.path.join(self.kb_dir, "01-模型与概率.md"), DOC_MODEL)
        self._write(os.path.join(self.kb_dir, "02-使用说明.md"), DOC_GUIDE)
        self.readme = os.path.join(self.root, "README.md")
        self._write(self.readme, README_MD)
        self.index_file = os.path.join(self.root, "数据", "RAG索引.json")
        self.recycle_dir = os.path.join(self.root, "数据", "回收站")
        self.kb = self._new_kb()

    def tearDown(self):
        self.tmp.cleanup()

    def _new_kb(self):
        return knowledge_base.KnowledgeBase(
            kb_dir=self.kb_dir, index_file=self.index_file,
            extra_docs=[self.readme], recycle_dir=self.recycle_dir)

    @staticmethod
    def _write(path, content):
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)

    # ---------------- 文本处理 ----------------
    def test_tokenize_cjk_bigram_and_ascii_words(self):
        toks = knowledge_base.tokenize("公平赔率 EPL 1x2")
        self.assertIn("公平", toks)
        self.assertIn("平赔", toks)
        self.assertIn("赔率", toks)
        self.assertIn("epl", toks)
        self.assertIn("1x2", toks)
        self.assertEqual(knowledge_base.tokenize("球"), ["球"])
        self.assertEqual(knowledge_base.tokenize(""), [])

    def test_chunk_document_heading_path_and_long_split(self):
        text = ("# 总标题\n\n## 小节甲\n\n第一段内容。\n\n第二段内容。\n\n"
                "## 小节乙\n\n" + "长" * 2500)
        chunks = knowledge_base.chunk_document(text, "demo.md", "总标题")
        self.assertGreaterEqual(len(chunks), 3)
        self.assertEqual(chunks[0]["id"], "demo.md#0")
        self.assertEqual(chunks[0]["doc"], "demo.md")
        self.assertEqual(chunks[0]["title"], "总标题")
        self.assertEqual(chunks[0]["heading"], "总标题 / 小节甲")
        self.assertIn("第一段内容。", chunks[0]["text"])
        self.assertIn("第二段内容。", chunks[0]["text"])
        headings = [c["heading"] for c in chunks]
        self.assertIn("总标题 / 小节乙", headings)
        orders = [c["order"] for c in chunks]
        self.assertEqual(orders, list(range(len(chunks))))
        for c in chunks:
            self.assertLessEqual(len(c["text"]), knowledge_base.CHUNK_MAX)
        long_chunks = [c for c in chunks if c["heading"] == "总标题 / 小节乙"]
        self.assertGreaterEqual(len(long_chunks), 2)

    def test_chunk_document_empty_placeholder(self):
        chunks = knowledge_base.chunk_document("", "empty.md", "空文档")
        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0]["id"], "empty.md#0")
        self.assertEqual(chunks[0]["text"], "（空文档）")

    # ---------------- 索引 / 状态 ----------------
    def test_status_list_docs_and_index_file(self):
        st = self.kb.status()
        self.assertEqual(st["docs"], 3)
        self.assertGreaterEqual(st["chunks"], 3)
        self.assertFalse(st["stale"])
        self.assertTrue(st["builtAt"])
        self.assertEqual(st["indexVersion"], knowledge_base.INDEX_VERSION)
        self.assertEqual(st["kbDir"], self.kb_dir)
        self.assertEqual(st["indexFile"], self.index_file)
        self.assertEqual(st["readonlyDocs"], ["README.md"])
        self.assertIn("bm25", st["rerank"])
        self.assertTrue(os.path.isfile(self.index_file))
        with open(self.index_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["version"], knowledge_base.INDEX_VERSION)
        self.assertEqual(len(data["docs"]), 3)
        self.assertTrue(data["signature"])

        docs = self.kb.list_docs()
        self.assertEqual(len(docs), 3)
        ids = [d["id"] for d in docs]
        self.assertIn("01-模型与概率.md", ids)
        self.assertIn("README.md", ids)
        # 只读文档排在最后
        self.assertEqual(docs[-1]["id"], "README.md")
        self.assertTrue(docs[-1]["readonly"])
        self.assertFalse(docs[-1]["editable"])
        writable = [d for d in docs if not d["readonly"]]
        self.assertEqual([d["id"] for d in writable], sorted(d["id"] for d in writable))
        for d in docs:
            self.assertGreater(d["chars"], 0)
            self.assertGreaterEqual(d["chunks"], 1)

    def test_rebuild(self):
        first = self.kb.rebuild()
        self.assertFalse(first["stale"])
        self.assertTrue(os.path.isfile(self.index_file))
        self._write(os.path.join(self.kb_dir, "03-越位规则.md"),
                    "# 越位规则\n\n越位规则与角球战术说明：角球战术常见近点与远点配合。\n")
        st = self.kb.status()
        self.assertEqual(st["docs"], 4)
        self.assertFalse(st["stale"])

    # ---------------- 检索 / RAG ----------------
    def test_search_hits_and_fields(self):
        hits = self.kb.search("公平赔率")
        self.assertTrue(hits)
        top = hits[0]
        self.assertEqual(top["doc"], "01-模型与概率.md")
        self.assertEqual(top["title"], "模型与概率口径")
        self.assertIn("公平赔率", top["heading"])
        self.assertGreaterEqual(top["score"], 0.35)
        for key in ("id", "doc", "title", "heading", "score", "snippet", "text"):
            self.assertIn(key, top)
        self.assertIn("公平赔率", top["text"])
        self.assertEqual(self.kb.search(""), [])
        self.assertEqual(self.kb.search("公平赔率", doc_id="02-使用说明.md"), [])

    def test_search_synonym_expansion(self):
        # 「抽水」通过领域同义词扩展到 公平赔率 / 返还率
        hits = self.kb.search("抽水")
        self.assertTrue(hits)
        self.assertTrue(any(h["doc"] == "01-模型与概率.md" for h in hits))

    def test_search_readonly_extra_doc(self):
        hits = self.kb.search("requirements.txt")
        self.assertTrue(hits)
        self.assertEqual(hits[0]["doc"], "README.md")
        self.assertEqual(hits[0]["title"], "示例项目")

    def test_build_context_and_citations(self):
        out = self.kb.build_context("公平赔率")
        self.assertEqual(out["query"], "公平赔率")
        self.assertTrue(out["hits"])
        self.assertIn("[知识库资料 1]", out["context"])
        self.assertIn("《模型与概率口径》", out["context"])
        self.assertTrue(out["citations"])
        c0 = out["citations"][0]
        self.assertEqual(c0["n"], 1)
        self.assertEqual(c0["doc"], "01-模型与概率.md")
        self.assertEqual(c0["title"], "模型与概率口径")
        self.assertIn("heading", c0)
        self.assertIn("score", c0)
        self.assertNotIn("text", c0)
        empty = self.kb.build_context("   ")
        self.assertEqual(empty["hits"], [])
        self.assertEqual(empty["citations"], [])
        self.assertEqual(empty["context"], "")

    def test_build_context_max_chars(self):
        out = self.kb.build_context("公平赔率 返还率 胜平负 抽水", top_k=4, max_chars=60)
        # 剩余预算不足 120 字时直接停止，不会超预算拼出内容
        self.assertEqual(out["citations"], [])
        self.assertEqual(out["context"], "")

    # ---------------- 文档 CRUD ----------------
    def test_upsert_new_update_and_duplicate(self):
        content = "这是一段足够长的测试内容，讨论越位规则与阵型。"
        res = self.kb.upsert_doc("测试文档", content)
        self.assertTrue(res["ok"])
        self.assertEqual(res["id"], "测试文档.md")
        self.assertFalse(res["readonly"])
        self.assertTrue(res["rebuilt"])
        self.assertGreater(res["chars"], 0)
        self.assertGreaterEqual(res["chunks"], 1)
        path = os.path.join(self.kb_dir, "测试文档.md")
        self.assertTrue(os.path.isfile(path))
        doc = self.kb.get_doc("测试文档.md")
        self.assertEqual(doc["title"], "测试文档")
        self.assertTrue(doc["content"].startswith("# 测试文档\n\n"))
        self.assertIn(content, doc["content"])
        self.assertFalse(doc["readonly"])
        self.assertTrue(doc["editable"])

        # 同名再建 → 自动加 -2
        res2 = self.kb.upsert_doc("测试文档", "另一段足够长的内容，讨论角球与任意球战术。")
        self.assertEqual(res2["id"], "测试文档-2.md")
        self.assertTrue(os.path.isfile(os.path.join(self.kb_dir, "测试文档-2.md")))

        # 指定 id 更新原文档（不产生新文件）
        res3 = self.kb.upsert_doc("测试文档", "更新后的内容足够长，讨论越位规则的新解释。",
                                  doc_id="测试文档.md")
        self.assertEqual(res3["id"], "测试文档.md")
        self.assertEqual(res3["title"], "测试文档")
        doc3 = self.kb.get_doc("测试文档.md")
        self.assertIn("更新后的内容", doc3["content"])
        self.assertNotIn("足够长的测试内容", doc3["content"])
        self.assertEqual(self.kb.status()["docs"], 5)
        hits = self.kb.search("越位规则的新解释", doc_id="测试文档.md")
        self.assertTrue(hits)

    def test_upsert_content_with_own_heading(self):
        res = self.kb.upsert_doc("被忽略的标题", "# 自带头部\n\n自带头部时以正文一级标题为准。")
        self.assertEqual(res["title"], "自带头部")
        doc = self.kb.get_doc(res["id"])
        self.assertTrue(doc["content"].startswith("# 自带头部"))
        self.assertEqual(doc["content"].count("# 自带头部"), 1)

    def test_upsert_safe_filename(self):
        res = self.kb.upsert_doc("测试/非法:名*字? 带空格", "足够长的正文内容，用于验证文件名清洗。")
        self.assertNotIn("/", res["id"])
        for ch in ":*?":
            self.assertNotIn(ch, res["id"])
        self.assertNotIn(" ", res["id"])
        self.assertTrue(res["id"].endswith(".md"))
        self.assertTrue(os.path.isfile(os.path.join(self.kb_dir, res["id"])))

    def test_upsert_validation_errors(self):
        with self.assertRaises(ValueError):
            self.kb.upsert_doc("太短", "太短")
        with self.assertRaises(ValueError):
            self.kb.upsert_doc("标" * 81, "足够长的正文内容足够长的正文内容")
        with self.assertRaises(ValueError):
            self.kb.upsert_doc("太长", "a" * 200001)
        # 只读系统文档不可改
        with self.assertRaises(ValueError):
            self.kb.upsert_doc("改 README", "足够长的正文内容足够长的正文内容",
                               doc_id="README.md")
        with self.assertRaises(ValueError):
            self.kb.get_doc("不存在.md")
        with self.assertRaises(ValueError):
            self.kb.delete_doc("不存在.md")

    def test_delete_doc_moves_to_recycle(self):
        res = self.kb.upsert_doc("待删除", "足够长的正文内容，稍后会被移入回收站。")
        doc_id = res["id"]
        self.assertEqual(self.kb.status()["docs"], 4)
        out = self.kb.delete_doc(doc_id)
        self.assertTrue(out["ok"])
        self.assertEqual(out["id"], doc_id)
        self.assertTrue(os.path.isfile(out["recycledTo"]))
        self.assertTrue(out["recycledTo"].startswith(self.recycle_dir))
        self.assertIn("待删除.md", os.path.basename(out["recycledTo"]))
        self.assertFalse(os.path.exists(os.path.join(self.kb_dir, doc_id)))
        self.assertEqual(self.kb.status()["docs"], 3)
        with self.assertRaises(ValueError):
            self.kb.get_doc(doc_id)
        # 只读文档不能删除
        with self.assertRaises(ValueError):
            self.kb.delete_doc("README.md")

    def test_delete_twice_same_base_gets_unique_recycle_name(self):
        for _ in range(2):
            self.kb.upsert_doc("重复名", "足够长的正文内容，用于测试回收站重名处理。")
            out = self.kb.delete_doc("重复名.md")
            self.assertTrue(os.path.isfile(out["recycledTo"]))
        self.assertEqual(len(os.listdir(self.recycle_dir)), 2)

    # ---------------- 缓存 / 自动重建 ----------------
    def test_index_cache_reused_across_instances(self):
        st1 = self.kb.status()
        self.assertTrue(st1["builtAt"])
        mtime1 = os.path.getmtime(self.index_file)
        kb2 = self._new_kb()
        st2 = kb2.status()
        self.assertEqual(st2["builtAt"], st1["builtAt"])
        self.assertEqual(os.path.getmtime(self.index_file), mtime1)

    def test_external_doc_change_triggers_auto_rebuild(self):
        st1 = self.kb.status()
        self.assertEqual(st1["docs"], 3)
        self._write(os.path.join(self.kb_dir, "03-角球战术.md"),
                    "# 角球战术\n\n## 近点\n\n角球战术中近点掩护和远点包抄的配合思路。\n")
        hits = self.kb.search("角球战术 近点掩护")
        self.assertTrue(hits)
        self.assertEqual(hits[0]["doc"], "03-角球战术.md")
        self.assertEqual(self.kb.status()["docs"], 4)
        self.assertFalse(self.kb.status()["stale"])


if __name__ == "__main__":
    unittest.main()
