# -*- coding: utf-8 -*-
"""agent_tools 工具层单元测试：工具清单结构与知识库检索工具。"""

import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import agent_tools  # noqa: E402
import knowledge_base  # noqa: E402


EXPECTED_TOOLS = [
    "analyze_match", "get_team", "compare_teams", "get_match_intel",
    "search_teams", "list_fixtures", "get_standings", "get_player_stats",
    "get_leagues", "get_data_overview", "search_knowledge_base",
]


class AgentToolsTest(unittest.TestCase):
    def test_build_tools_structure(self):
        specs, registry = agent_tools.build_tools()
        self.assertEqual(len(specs), 11)
        self.assertEqual(len(registry), 11)
        names = [s["function"]["name"] for s in specs]
        self.assertEqual(sorted(names), sorted(EXPECTED_TOOLS))
        self.assertEqual(set(registry.keys()), set(names))
        for spec in specs:
            self.assertEqual(spec.get("type"), "function")
            fn = spec["function"]
            self.assertTrue(fn.get("description"))
            params = fn.get("parameters") or {}
            self.assertEqual(params.get("type"), "object")
            self.assertIsInstance(params.get("properties"), dict)
            self.assertIsInstance(params.get("required", []), list)
        self.assertIn("search_knowledge_base", registry)
        self.assertIs(registry["search_knowledge_base"],
                      agent_tools.t_search_knowledge_base)

    def test_search_knowledge_base_tool(self):
        fake_hits = [
            {"id": "01#0", "doc": "01-模型与概率.md", "title": "模型与概率口径",
             "heading": "模型与概率口径 / 公平赔率", "score": 2.345,
             "snippet": "公平赔率 = 1 ÷ 概率", "text": "长正文"},
            {"id": "01#1", "doc": "01-模型与概率.md", "title": "模型与概率口径",
             "heading": "模型与概率口径 / 返还率", "score": 1.2,
             "snippet": "返还率说明", "text": "..."},
        ]
        with mock.patch.object(knowledge_base, "search",
                               return_value=fake_hits) as m_search:
            out = agent_tools.t_search_knowledge_base({"query": "  公平赔率  ",
                                                       "top_k": 99})
        m_search.assert_called_once_with("公平赔率", top_k=8)
        self.assertEqual(out["query"], "公平赔率")
        self.assertEqual(out["count"], 2)
        self.assertEqual(len(out["hits"]), 2)
        h0 = out["hits"][0]
        self.assertEqual(h0["title"], "模型与概率口径")
        self.assertEqual(h0["heading"], "模型与概率口径 / 公平赔率")
        self.assertEqual(h0["score"], 2.345)
        self.assertEqual(h0["snippet"], "公平赔率 = 1 ÷ 概率")
        self.assertEqual(h0["ref"], "[来源: 模型与概率口径]")
        self.assertNotIn("text", h0)
        self.assertNotIn("doc", h0)
        self.assertIn("本地知识库", out["note"])

    def test_search_knowledge_base_top_k_clamped(self):
        with mock.patch.object(knowledge_base, "search", return_value=[]) as m_search:
            out0 = agent_tools.t_search_knowledge_base({"query": "赔率", "top_k": 0})
            out_bad = agent_tools.t_search_knowledge_base({"query": "赔率", "top_k": "abc"})
            out_none = agent_tools.t_search_knowledge_base({"query": "赔率"})
        self.assertEqual(m_search.call_args_list[0], mock.call("赔率", top_k=1))
        self.assertEqual(m_search.call_args_list[1], mock.call("赔率", top_k=4))
        self.assertEqual(m_search.call_args_list[2], mock.call("赔率", top_k=4))
        self.assertEqual(out0["count"], 0)
        self.assertEqual(out_bad["hits"], [])
        self.assertIn("没有找到相关内容", out_none["note"])

    def test_search_knowledge_base_requires_query(self):
        with self.assertRaises(ValueError):
            agent_tools.t_search_knowledge_base({"query": "   "})
        with self.assertRaises(ValueError):
            agent_tools.t_search_knowledge_base({})
        with self.assertRaises(ValueError):
            agent_tools.t_search_knowledge_base({"query": ""})


if __name__ == "__main__":
    unittest.main()
