# -*- coding: utf-8 -*-
"""prompt_templates.py 单元测试：模板清单、分类 / 搜索、渲染、Token 估算与模块集成。

纯标准库、不联网：验证提示词模板工程的对外契约，以及它被
llm_agent / autogen_agents / ai_glossary / agent_graph 真实使用的口径。
"""

import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import agent_graph  # noqa: E402
import ai_glossary  # noqa: E402
import autogen_agents  # noqa: E402
import llm_agent  # noqa: E402
import prompt_templates  # noqa: E402


TEMPLATE_IDS = ["agent_system", "plan_hint", "kb_context_rule", "rag_qa",
                "review_system", "review_task", "vision_system",
                "vision_caption", "vision_injection", "glossary_explain"]


class PromptTemplatesTest(unittest.TestCase):
    def test_stats_and_categories(self):
        st = prompt_templates.stats()
        self.assertEqual(st["version"], "prompt-lib-v1")
        self.assertEqual(st["version"], prompt_templates.LIB_VERSION)
        self.assertEqual(st["total"], 10)
        self.assertEqual(len(st["categories"]), 5)
        counts = {c["id"]: c["count"] for c in st["categories"]}
        self.assertEqual(counts, {"agent": 2, "rag": 2, "review": 2,
                                  "multimodal": 3, "glossary": 1})
        self.assertEqual(sum(counts.values()), st["total"])
        self.assertGreater(st["chars"], 1000)
        self.assertGreater(st["estimatedTokens"], 300)
        self.assertEqual(st["placeholders"], sorted(st["placeholders"]))
        for name in ("context", "question", "lines", "count", "descriptions",
                     "term", "related", "draft", "evidence", "kb_plan_sections"):
            self.assertIn(name, st["placeholders"])

    def test_list_templates_fields_and_order(self):
        items = prompt_templates.list_templates()
        self.assertEqual(len(items), 10)
        self.assertEqual([x["id"] for x in items], [
            "agent_system", "plan_hint", "kb_context_rule", "rag_qa",
            "review_system", "review_task", "vision_caption",
            "vision_injection", "vision_system", "glossary_explain",
        ])
        by_id = {x["id"]: x for x in items}
        for tid in TEMPLATE_IDS:
            self.assertIn(tid, by_id)
            item = by_id[tid]
            for key in ("id", "name", "version", "category", "categoryLabel",
                        "description", "tags", "variables", "sample", "chars",
                        "estimatedTokens", "preview", "content"):
                self.assertIn(key, item)
            self.assertTrue(item["name"])
            self.assertTrue(item["description"])
            self.assertIsInstance(item["tags"], list)
            self.assertIsInstance(item["variables"], list)
            self.assertGreater(item["chars"], 10)
            self.assertGreater(item["estimatedTokens"], 0)
            self.assertTrue(item["preview"])
            self.assertEqual(len(item["sample"]), len(item["variables"]))
            for var in item["variables"]:
                self.assertIn(var, item["sample"])
                self.assertNotIn("{%s}" % var, item["preview"])
            if not item["variables"]:
                self.assertEqual(item["preview"], item["content"])

    def test_list_templates_filters(self):
        self.assertEqual({x["id"] for x in
                          prompt_templates.list_templates(category="agent")},
                         {"agent_system", "plan_hint"})
        self.assertEqual({x["id"] for x in
                          prompt_templates.list_templates(category="rag")},
                         {"kb_context_rule", "rag_qa"})
        self.assertEqual({x["id"] for x in
                          prompt_templates.list_templates(category="review")},
                         {"review_system", "review_task"})
        self.assertEqual({x["id"] for x in
                          prompt_templates.list_templates(category="multimodal")},
                         {"vision_system", "vision_caption", "vision_injection"})
        self.assertEqual([x["id"] for x in
                          prompt_templates.list_templates(category="glossary")],
                         ["glossary_explain"])
        self.assertEqual(len(prompt_templates.list_templates(category="all")), 10)
        self.assertEqual(prompt_templates.list_templates(category="nope"), [])

        # 关键字不区分大小写，匹配 id / 名称 / 描述 / 标签 / 正文
        self.assertEqual({x["id"] for x in prompt_templates.list_templates(q="Vision")},
                         {"vision_system", "vision_caption", "vision_injection"})
        self.assertIn("rag_qa",
                      {x["id"] for x in prompt_templates.list_templates(q="LCEL")})
        self.assertEqual(prompt_templates.list_templates(q="不存在的关键词xyz"), [])

    def test_get_template(self):
        rag = prompt_templates.get_template("rag_qa")
        self.assertEqual(rag["id"], "rag_qa")
        self.assertEqual(rag["category"], "rag")
        self.assertEqual(rag["categoryLabel"], "RAG 检索")
        self.assertEqual(rag["variables"], ["context", "question"])
        self.assertIn("公平赔率怎么算？", rag["preview"])
        self.assertIn("{context}", rag["content"])
        self.assertEqual(rag["chars"], len(rag["content"]))
        self.assertEqual(rag["estimatedTokens"],
                         prompt_templates.estimate_tokens(rag["content"]))

        gi = prompt_templates.get_template("vision_injection")
        self.assertEqual(gi["variables"], ["count", "descriptions"])
        self.assertEqual(gi["category"], "multimodal")
        self.assertIn("用户上传了 1 张图片", gi["preview"])

        glossary = prompt_templates.get_template("glossary_explain")
        self.assertIn("RAG", glossary["preview"])
        self.assertIn("相关术语", glossary["preview"])
        self.assertIn("在本系统中的应用", glossary["preview"])

        with self.assertRaises(prompt_templates.TemplateNotFound):
            prompt_templates.get_template("nope")
        with self.assertRaises(prompt_templates.TemplateNotFound):
            prompt_templates.get_template("")
        self.assertTrue(issubclass(prompt_templates.TemplateNotFound, ValueError))

    def test_render(self):
        out = prompt_templates.render("rag_qa", {"context": "资料X", "question": "问题Y"})
        self.assertIn("资料X", out)
        self.assertIn("问题Y", out)
        self.assertNotIn("{context}", out)
        self.assertNotIn("{question}", out)

        # 默认非严格模式：未提供变量保留原样；None 视为空串
        partial = prompt_templates.render("rag_qa", {"context": None})
        self.assertIn("{question}", partial)
        self.assertNotIn("{context}", partial)
        self.assertIn("【检索资料】\n\n", partial)

        # strict=True：缺变量抛 ValueError 且指出变量名
        with self.assertRaises(ValueError) as cm:
            prompt_templates.render("rag_qa", {"context": "c"}, strict=True)
        self.assertIn("question", str(cm.exception))
        with self.assertRaises(ValueError) as cm:
            prompt_templates.render("review_task", {}, strict=True)
        for var in ("question", "evidence", "kb_plan_sections", "draft"):
            self.assertIn(var, str(cm.exception))

        with self.assertRaises(prompt_templates.TemplateNotFound):
            prompt_templates.render("nope")

        # 每个模板用示例变量严格渲染后不残留占位符
        for tpl in prompt_templates._TEMPLATES:
            rendered = prompt_templates.render(tpl["id"], tpl["sample"], strict=True)
            self.assertTrue(rendered.strip())
            for var in tpl["variables"]:
                self.assertNotIn("{%s}" % var, rendered, tpl["id"])

    def test_render_brace_escape(self):
        fake = {"id": "_escape_demo", "content": "a {{x}} {y} {{z}}"}
        with mock.patch.dict(prompt_templates._TEMPLATE_MAP, {"_escape_demo": fake}):
            out = prompt_templates.render("_escape_demo", {"y": "Y"})
        self.assertEqual(out, "a {x} Y {z}")
        with mock.patch.dict(prompt_templates._TEMPLATE_MAP, {"_escape_demo": fake}):
            keep = prompt_templates.render("_escape_demo", {})
        self.assertEqual(keep, "a {x} {y} {z}")

    def test_estimate_tokens(self):
        est = prompt_templates.estimate_tokens
        self.assertEqual(est(""), 0)
        self.assertEqual(est(None), 0)
        self.assertEqual(est("中文四字"), 4)
        self.assertEqual(est("abcd"), 1)
        self.assertEqual(est("ab"), 1)
        self.assertEqual(est("abcde"), 2)
        self.assertEqual(est("你好 world"), 4)

    def test_module_integration(self):
        self.assertEqual(llm_agent.PROMPT_VERSION, "agent-v4")
        self.assertEqual(llm_agent.DEFAULT_SYSTEM_PROMPT,
                         prompt_templates.render("agent_system"))
        self.assertIn("explain_ai_term", llm_agent.DEFAULT_SYSTEM_PROMPT)
        self.assertIn("多模态", llm_agent.DEFAULT_SYSTEM_PROMPT)
        self.assertEqual(autogen_agents.REVIEW_SYSTEM_MESSAGE,
                         prompt_templates.render("review_system"))
        self.assertEqual(agent_graph.KB_EXTRA_RULE,
                         prompt_templates.render("kb_context_rule"))
        self.assertIn("来源", agent_graph.KB_EXTRA_RULE)

        md = ai_glossary.explain_term("RAG")["markdown"]
        self.assertIn("### 检索增强生成（Retrieval-Augmented Generation）", md)
        self.assertIn("在本系统中的应用：", md)
        self.assertIn("相关术语：", md)


if __name__ == "__main__":
    unittest.main()
