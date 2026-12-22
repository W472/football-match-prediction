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
    "get_leagues", "get_data_overview", "get_model_performance",
    "get_model_benchmark", "get_model_drift", "search_knowledge_base",
    "explain_ai_term",
]


class AgentToolsTest(unittest.TestCase):
    def test_build_tools_structure(self):
        specs, registry = agent_tools.build_tools()
        self.assertEqual(len(specs), 15)
        self.assertEqual(len(registry), 15)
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
        self.assertIs(registry["get_model_performance"],
                      agent_tools.t_get_model_performance)
        self.assertIs(registry["get_model_benchmark"],
                      agent_tools.t_get_model_benchmark)
        self.assertIs(registry["get_model_drift"],
                      agent_tools.t_get_model_drift)
        self.assertIs(registry["explain_ai_term"],
                      agent_tools.t_explain_ai_term)
        self.assertEqual(agent_tools.tool_names()[-1], "explain_ai_term")

    def test_get_model_performance_tool(self):
        calls = []

        class FakeWS:
            DB_FILE = "C:/tmp/team_db.csv"

            @staticmethod
            def rel_name(p):
                return "数据/球队数据库.csv"

            @staticmethod
            def model_performance(req):
                calls.append(req)
                return {"n": 60, "acc1x2": 0.55, "cached": False}

        with mock.patch.object(agent_tools, "_ws", return_value=FakeWS):
            out0 = agent_tools.t_get_model_performance({})
            out_hi = agent_tools.t_get_model_performance({"max_tests": 999})
            out_lo = agent_tools.t_get_model_performance({"max_tests": 1})
            out_bad = agent_tools.t_get_model_performance({"max_tests": "abc"})
        self.assertEqual(calls[0], {"dataFile": "数据/球队数据库.csv", "maxTests": 60})
        self.assertEqual(calls[1]["maxTests"], 150)
        self.assertEqual(calls[2]["maxTests"], 20)
        self.assertEqual(calls[3]["maxTests"], 60)
        self.assertEqual(out0["n"], 60)
        self.assertIn("时间前向滚动", out0["note"])
        self.assertIsNot(out0, out_hi)

    def test_get_model_benchmark_and_drift_tools(self):
        calls = []

        class FakeWS:
            DB_FILE = "C:/tmp/team_db.csv"

            @staticmethod
            def rel_name(p):
                return "数据/球队数据库.csv"

            @staticmethod
            def model_benchmark(req):
                calls.append(("bench", req))
                return {"n": 150, "significance": {"pValue": 0.01}}

            @staticmethod
            def model_drift(req):
                calls.append(("drift", req))
                return {"status": {"level": "ok"}}

        with mock.patch.object(agent_tools, "_ws", return_value=FakeWS):
            b0 = agent_tools.t_get_model_benchmark({})
            b_hi = agent_tools.t_get_model_benchmark({"max_tests": 999})
            b_lo = agent_tools.t_get_model_benchmark({"max_tests": 1})
            b_bad = agent_tools.t_get_model_benchmark({"max_tests": "abc"})
            d0 = agent_tools.t_get_model_drift({})
            d_hi = agent_tools.t_get_model_drift({"max_tests": 999})
        self.assertEqual(calls[0], ("bench", {
            "dataFile": "数据/球队数据库.csv", "maxTests": 150}))
        self.assertEqual(calls[1][1]["maxTests"], 150)
        self.assertEqual(calls[2][1]["maxTests"], 20)
        self.assertEqual(calls[3][1]["maxTests"], 150)
        self.assertEqual(calls[4], ("drift", {
            "dataFile": "数据/球队数据库.csv", "maxTests": 150}))
        self.assertEqual(calls[5][1]["maxTests"], 150)
        self.assertIn("Bootstrap", b0["note"])
        self.assertIn("Diebold-Mariano", b0["note"])
        self.assertIn("漂移", d0["note"])
        self.assertIn("status", d0)
        self.assertIsNot(b0, b_hi)
        self.assertIsNot(d0, d_hi)
        self.assertEqual(b_lo["n"], 150)
        self.assertEqual(b_bad["n"], 150)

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
