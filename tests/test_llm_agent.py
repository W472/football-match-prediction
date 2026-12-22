# -*- coding: utf-8 -*-
"""llm_agent.py 单元测试：提示词计划注入与并行工具执行。"""

import os
import sys
import threading
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import llm_agent  # noqa: E402


CFG = {
    "base_url": "http://127.0.0.1:9/v1",
    "model": "mock-model",
    "api_key": "k",
    "temperature": 0.4,
    "max_tokens": 256,
    "max_steps": 4,
    "timeout": 10,
}


class LlmAgentTest(unittest.TestCase):
    def test_prompt_version_and_sections(self):
        self.assertEqual(llm_agent.PROMPT_VERSION, "agent-v4")
        prompt = llm_agent.DEFAULT_SYSTEM_PROMPT
        for text in ("【数据真实性红线】", "【工具路由】", "【分析口径】",
                     "【回答要求】", "get_model_performance", "search_teams",
                     "get_model_benchmark", "get_model_drift", "公平赔率"):
            self.assertIn(text, prompt)

    def test_plan_prompt_and_sys_prompt_injection(self):
        plan = {
            "intent": "match_analysis", "label": "比赛建模分析",
            "steps": ["确认对阵", "调用 analyze_match"],
            "tools": ["analyze_match", "get_team"],
        }
        txt = llm_agent._plan_prompt(plan)
        self.assertIn("【本轮分析计划", txt)
        self.assertIn("意图：比赛建模分析", txt)
        self.assertIn("建议工具：analyze_match、get_team", txt)
        self.assertIn("1. 确认对阵", txt)
        self.assertIn("2. 调用 analyze_match", txt)
        self.assertEqual(llm_agent._plan_prompt(None), "")
        self.assertEqual(llm_agent._plan_prompt({}), "")
        self.assertEqual(llm_agent._plan_prompt("bad"), "")

        cfg = dict(CFG, system_prompt="", _plan=plan)
        sp = llm_agent._sys_prompt(cfg, {"home": "曼城"}, extra_system="KB补充")
        self.assertIn("页面当前主队：曼城", sp)
        self.assertIn("意图：比赛建模分析", sp)
        self.assertIn("【补充资料 / 工作流要求】\nKB补充", sp)
        sp_plain = llm_agent._sys_prompt(dict(CFG, system_prompt=""), {})
        self.assertNotIn("【本轮分析计划", sp_plain)

    def test_run_agent_parallel_tool_calls(self):
        state = {"active": 0, "peak": 0}
        lock = threading.Lock()
        executed = []

        def slow_tool(args):
            with lock:
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
            time.sleep(0.12)
            with lock:
                state["active"] -= 1
                executed.append(args.get("x"))
            return {"x": args.get("x")}

        responses = [
            {"content": "", "toolCalls": [
                {"id": "c1", "name": "slow", "arguments": '{"x": 1}'},
                {"id": "c2", "name": "slow", "arguments": '{"x": 2}'},
                {"id": "c3", "name": "slow", "arguments": '{"x": 1}'},
                {"id": "c4", "name": "missing", "arguments": "{}"},
                {"id": "c5", "name": "slow", "arguments": "not-json"},
            ], "usage": {}, "model": "mock-model"},
            {"content": "最终回答", "toolCalls": [],
             "usage": {"total_tokens": 3}, "model": "mock-model"},
        ]
        it = iter(responses)
        events = []
        with mock.patch.object(llm_agent, "chat_completion",
                               side_effect=lambda *a, **k: next(it)), \
                mock.patch.object(llm_agent, "ensure_ready",
                                  side_effect=lambda c: c):
            res = llm_agent.run_agent(
                [{"role": "user", "content": "hi"}],
                [{"type": "function"}], {"slow": slow_tool},
                on_event=events.append, config=dict(CFG))
        self.assertEqual(res["content"], "最终回答")
        self.assertEqual(res["steps"], 2)
        # 相同 (工具名, 参数) 去重：slow(1) 只执行一次，slow(2) 一次
        self.assertEqual(sorted(executed), [1, 2])
        self.assertEqual(state["peak"], 2)
        self.assertEqual([t["name"] for t in res["trace"]],
                         ["slow", "slow", "slow", "missing", "slow"])
        self.assertEqual([t["ok"] for t in res["trace"]],
                         [True, True, True, False, False])
        self.assertIn("未知工具", res["trace"][3]["error"])
        self.assertIn("参数解析失败", res["trace"][4]["error"])
        starts = [e for e in events if e["type"] == "tool_start"]
        ends = [e for e in events if e["type"] == "tool_end"]
        self.assertEqual(len(starts), 5)
        self.assertEqual(len(ends), 5)
        last_start = max(i for i, e in enumerate(events)
                         if e["type"] == "tool_start")
        first_end = min(i for i, e in enumerate(events)
                        if e["type"] == "tool_end")
        self.assertLess(last_start, first_end)
        # 工具消息按模型返回顺序回填
        tool_msgs = [m for m in res["trace"]]
        self.assertEqual(tool_msgs[0]["arguments"], '{"x": 1}')
        self.assertEqual(tool_msgs[1]["arguments"], '{"x": 2}')

    def test_run_agent_single_tool_and_final_direct(self):
        def ok_tool(args):
            return {"echo": args.get("v")}

        responses = [
            {"content": "", "toolCalls": [
                {"id": "a1", "name": "echo", "arguments": '{"v": 7}'},
            ], "usage": {}, "model": "mock-model"},
            {"content": "答完了", "toolCalls": [], "usage": {}, "model": "mock-model"},
        ]
        it = iter(responses)
        with mock.patch.object(llm_agent, "chat_completion",
                               side_effect=lambda *a, **k: next(it)), \
                mock.patch.object(llm_agent, "ensure_ready",
                                  side_effect=lambda c: c):
            res = llm_agent.run_agent(
                [{"role": "user", "content": "hi"}], [], {"echo": ok_tool},
                config=dict(CFG))
        self.assertEqual(res["content"], "答完了")
        self.assertEqual(res["trace"][0]["ok"], True)
        self.assertIn('"echo": 7', res["trace"][0]["preview"])


if __name__ == "__main__":
    unittest.main()
