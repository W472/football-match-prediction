# -*- coding: utf-8 -*-
"""agent_graph.py 单元测试：工作流节点顺序、事件协议、RAG 注入、引擎解析、AutoGen 审校。

不联网、不依赖真实大模型：mock llm_agent.run_agent / knowledge_base.build_context /
autogen_agents.review_answer。
"""

import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import agent_graph  # noqa: E402
import autogen_agents  # noqa: E402
import knowledge_base  # noqa: E402
import llm_agent  # noqa: E402


FAKE_CONTEXT = (
    "[知识库资料 1] 《模型与概率口径》 / 模型与概率口径 / 公平赔率\n"
    "公平赔率 = 1 ÷ 概率，不包含抽水。"
)
FAKE_RAG = {
    "query": "公平赔率怎么算？",
    "hits": [{
        "id": "01-模型与概率.md#0",
        "doc": "01-模型与概率.md",
        "title": "模型与概率口径",
        "heading": "模型与概率口径 / 公平赔率",
        "score": 2.345,
        "snippet": "公平赔率 = 1 ÷ 概率，不包含抽水。",
        "text": "公平赔率 = 1 ÷ 概率，不包含抽水。",
    }],
    "context": FAKE_CONTEXT,
    "citations": [{
        "n": 1, "doc": "01-模型与概率.md", "title": "模型与概率口径",
        "heading": "模型与概率口径 / 公平赔率", "score": 2.345,
    }],
}
DRAFT = "公平赔率 = 1 ÷ 概率（不含抽水）。[来源: 模型与概率口径]"
TRACE = [{"step": 1, "name": "search_knowledge_base",
          "arguments": '{"query": "公平赔率"}', "ok": True, "ms": 12,
          "error": "", "preview": '{"count": 1}'}]


def make_cfg(**kw):
    cfg = {
        "base_url": "http://127.0.0.1:9/v1",
        "model": "mock-model",
        "api_key": "test-key",
        "temperature": 0.4,
        "max_tokens": 256,
        "max_steps": 2,
        "timeout": 10,
        "engine": "builtin",
        "rag_enabled": True,
    }
    cfg.update(kw)
    return cfg


class FakeAgent:
    """替代 llm_agent.run_agent：记录入参并发出旧协议事件 + 内层 final。"""

    def __init__(self, content=DRAFT, trace=None):
        self.content = content
        self.trace = trace if trace is not None else list(TRACE)
        self.calls = []

    def __call__(self, user_messages, tool_specs, registry, on_event=None,
                 config=None, context=None, extra_system=None):
        self.calls.append({
            "messages": user_messages, "tool_specs": tool_specs,
            "registry": registry, "config": config, "context": context,
            "extra_system": extra_system,
        })
        if on_event:
            on_event({"type": "llm_start", "step": 1, "maxSteps": 2})
            on_event({"type": "tool_start", "step": 1, "id": "c1",
                      "name": "search_knowledge_base",
                      "arguments": '{"query": "公平赔率"}'})
            on_event({"type": "tool_end", "step": 1, "id": "c1",
                      "name": "search_knowledge_base", "ok": True, "ms": 12,
                      "error": "", "preview": '{"count": 1}'})
            on_event({"type": "final", "content": self.content, "steps": 1,
                      "trace": self.trace,
                      "usage": {"prompt_tokens": 5, "completion_tokens": 7,
                                "total_tokens": 12},
                      "model": "mock-model"})
        return {
            "content": self.content, "steps": 1, "trace": self.trace,
            "usage": {"prompt_tokens": 5, "completion_tokens": 7,
                      "total_tokens": 12},
            "model": "mock-model", "maxSteps": 2,
        }


class AgentGraphTest(unittest.TestCase):
    def _run(self, messages=None, cfg=None, engine=None, rag_ret=None,
             rag_side_effect=None, fake_agent=None):
        events = []
        agent = fake_agent or FakeAgent()
        msgs = messages or [{"role": "user", "content": "公平赔率怎么算？"}]
        if rag_side_effect is not None:
            rag_patch = mock.patch.object(knowledge_base, "build_context",
                                          side_effect=rag_side_effect)
        else:
            rag_patch = mock.patch.object(
                knowledge_base, "build_context",
                return_value=rag_ret if rag_ret is not None else FAKE_RAG)
        agent_patch = mock.patch.object(llm_agent, "run_agent", side_effect=agent)
        with rag_patch as m_rag, agent_patch as m_agent:
            res = agent_graph.run_chat(msgs, [], {}, on_event=events.append,
                                       config=cfg or make_cfg(), engine=engine)
        return res, events, agent, m_rag, m_agent

    # ---------------- 工作流 / RAG ----------------
    def test_builtin_workflow_with_rag(self):
        res, events, agent, m_rag, m_agent = self._run(cfg=make_cfg(engine="builtin"))
        types = [e["type"] for e in events]
        self.assertEqual(types[0], "workflow_start")
        self.assertEqual(events[0]["engine"], "builtin")
        self.assertEqual(events[0]["nodes"], ["retrieve", "agent"])
        self.assertEqual(events[0]["framework"], "standard sequential flow")
        self.assertTrue(events[0]["rag"])
        self.assertIn("rag_start", types)
        self.assertIn("rag_end", types)
        self.assertLess(types.index("workflow_start"), types.index("rag_start"))
        self.assertLess(types.index("rag_start"), types.index("rag_end"))
        self.assertLess(types.index("rag_end"), types.index("llm_start"))
        self.assertEqual(types.count("final"), 1)
        self.assertEqual(types[-1], "final")

        m_rag.assert_called_once_with("公平赔率怎么算？", top_k=4)
        m_agent.assert_called_once()
        self.assertEqual(len(agent.calls), 1)
        extra = agent.calls[0]["extra_system"]
        self.assertTrue(extra.startswith(agent_graph.KB_EXTRA_RULE))
        self.assertIn(FAKE_CONTEXT, extra)
        self.assertEqual(agent.calls[0]["context"], {})

        rag_end = next(e for e in events if e["type"] == "rag_end")
        self.assertTrue(rag_end["enabled"])
        self.assertEqual(rag_end["query"], "公平赔率怎么算？")
        self.assertEqual(len(rag_end["hits"]), 1)
        self.assertEqual(rag_end["citations"][0]["title"], "模型与概率口径")
        self.assertNotIn("text", rag_end["hits"][0])

        self.assertEqual(res["content"], DRAFT)
        self.assertEqual(res["engine"], "builtin")
        self.assertEqual(res["requestedEngine"], "builtin")
        self.assertEqual(res["steps"], 1)
        self.assertEqual(res["model"], "mock-model")
        self.assertEqual(res["workflow"], {
            "nodes": ["retrieve", "agent"], "langgraph": False,
            "framework": "standard sequential flow",
        })
        self.assertTrue(res["rag"]["enabled"])
        self.assertEqual(res["rag"]["citations"][0]["doc"], "01-模型与概率.md")
        self.assertNotIn("text", res["rag"]["hits"][0])
        self.assertEqual(res["review"], {})

        final = events[-1]
        self.assertEqual(final["content"], DRAFT)
        self.assertEqual(final["engine"], "builtin")
        self.assertEqual(final["rag"]["citations"][0]["title"], "模型与概率口径")
        self.assertEqual(final["workflow"]["nodes"], ["retrieve", "agent"])
        self.assertEqual(final["usage"], {"prompt_tokens": 5, "completion_tokens": 7,
                                          "total_tokens": 12})

    def test_rag_disabled_skips_retrieval(self):
        res, events, agent, m_rag, _ = self._run(
            cfg=make_cfg(engine="builtin", rag_enabled=False))
        m_rag.assert_not_called()
        rag_start = next(e for e in events if e["type"] == "rag_start")
        rag_end = next(e for e in events if e["type"] == "rag_end")
        self.assertFalse(rag_start["enabled"])
        self.assertFalse(rag_end["enabled"])
        self.assertEqual(rag_end["hits"], [])
        self.assertFalse(res["rag"]["enabled"])
        self.assertEqual(res["rag"]["hits"], [])
        self.assertEqual(agent.calls[0]["extra_system"], "")

    def test_rag_error_degrades_gracefully(self):
        res, events, agent, m_rag, _ = self._run(
            rag_side_effect=RuntimeError("索引损坏"))
        self.assertEqual(res["content"], DRAFT)
        self.assertIn("索引损坏", res["rag"]["error"])
        self.assertEqual(res["rag"]["hits"], [])
        rag_end = next(e for e in events if e["type"] == "rag_end")
        self.assertIn("索引损坏", rag_end["error"])
        self.assertEqual(agent.calls[0]["extra_system"], "")
        self.assertEqual([e["type"] for e in events].count("final"), 1)

    def test_short_followup_query_expanded(self):
        msgs = [
            {"role": "user", "content": "请解释公平赔率的计算口径以及和概率的换算关系"},
            {"role": "assistant", "content": "公平赔率 = 1 ÷ 概率。"},
            {"role": "user", "content": "那返还率呢"},
        ]
        res, events, agent, m_rag, _ = self._run(messages=msgs,
                                                cfg=make_cfg(engine="builtin"))
        self.assertEqual(m_rag.call_args[0][0],
                         "请解释公平赔率的计算口径以及和概率的换算关系 那返还率呢")
        self.assertEqual(res["content"], DRAFT)

    def test_latest_query_rules(self):
        self.assertEqual(agent_graph._latest_query([]), "")
        self.assertEqual(agent_graph._latest_query(
            [{"role": "user", "content": " 你好 "}]), "你好")
        long_q = "赔" * 1500
        hist = [{"role": "user", "content": long_q},
                {"role": "assistant", "content": "ok"},
                {"role": "user", "content": "继续"}]
        q = agent_graph._latest_query(hist)
        self.assertEqual(len(q), 1200)
        self.assertTrue(q.startswith("赔" * 100))

    def test_empty_messages_raises_llm_error(self):
        with self.assertRaises(llm_agent.LLMError):
            agent_graph.run_chat([], [], {}, config=make_cfg())
        with self.assertRaises(llm_agent.LLMError):
            agent_graph.run_chat([{"role": "assistant", "content": "x"}], [], {},
                                 config=make_cfg())

    # ---------------- 引擎解析 ----------------
    def test_resolve_engine(self):
        lg_ready = {"installed": True, "ready": True, "version": "test", "error": ""}
        lg_missing = {"installed": False, "ready": False, "version": "",
                      "error": "no langgraph"}
        ag_ready = {"installed": True, "ready": True, "version": "test",
                    "framework": "x", "error": ""}
        ag_missing = {"installed": False, "ready": False, "version": "",
                      "framework": "x", "error": "no autogen"}
        with mock.patch.object(agent_graph, "langgraph_status", return_value=lg_ready), \
                mock.patch.object(autogen_agents, "status", return_value=ag_ready):
            self.assertEqual(agent_graph.resolve_engine("auto"), "langgraph")
            self.assertEqual(agent_graph.resolve_engine("langgraph"), "langgraph")
            self.assertEqual(agent_graph.resolve_engine("autogen"), "autogen")
            self.assertEqual(agent_graph.resolve_engine("builtin"), "builtin")
            # 非法引擎值按 auto 处理
            self.assertEqual(agent_graph.resolve_engine("不存在的引擎"), "langgraph")
            self.assertEqual(
                agent_graph.resolve_engine(None, {"engine": "builtin"}), "builtin")
            self.assertEqual(agent_graph.resolve_engine(None, {}), "langgraph")
        with mock.patch.object(agent_graph, "langgraph_status", return_value=lg_missing), \
                mock.patch.object(autogen_agents, "status", return_value=ag_missing):
            self.assertEqual(agent_graph.resolve_engine("auto"), "builtin")
            self.assertEqual(agent_graph.resolve_engine("builtin"), "builtin")
            with self.assertRaises(llm_agent.LLMError):
                agent_graph.resolve_engine("langgraph")
            with self.assertRaises(llm_agent.LLMError):
                agent_graph.resolve_engine("autogen")

    # ---------------- 意图规划 / 质量自检 ----------------
    def test_build_plan_intents(self):
        cases = [
            ("模型回测准不准", "model_performance"),
            ("模型统计上显著吗", "model_benchmark"),
            ("给我看看 1X2 对数损失的 95% 置信区间", "model_benchmark"),
            ("模型有没有漂移", "model_drift"),
            ("做一次模型健康检查", "model_drift"),
            ("曼城这场伤停和首发怎么样", "match_intel"),
            ("英超射手榜前 10 名", "players"),
            ("请列出英超积分榜前 10 名", "standings"),
            ("对阵表里接下来有哪些比赛", "fixtures"),
            ("对比一下曼城和阿森纳", "team_compare"),
            ("帮我概览一下系统数据有多少场比赛", "data_overview"),
            ("曼城 vs 阿森纳", "match_analysis"),
            ("公平赔率怎么算？", "knowledge"),
            ("曼城的实力和近况", "team_profile"),
            ("什么是 RAG", "ai_glossary"),
            ("解释一下 LangChain LCEL", "ai_glossary"),
            ("提示词工程是什么", "ai_glossary"),
        ]
        for q, intent in cases:
            plan = agent_graph.build_plan(q)
            self.assertEqual(plan["intent"], intent, q)
            self.assertEqual(agent_graph.classify_intent(q), intent)
            for key in ("intent", "label", "steps", "tools", "useRag",
                        "source", "confidence"):
                self.assertIn(key, plan)
            self.assertTrue(plan["steps"])
            self.assertEqual(plan["source"], "rule")
        ctx_plan = agent_graph.build_plan("这个怎么弄", {"home": "曼城", "away": "阿森纳"})
        self.assertEqual(ctx_plan["intent"], "match_analysis")
        self.assertEqual(ctx_plan["source"], "context")
        gen = agent_graph.build_plan("你好")
        self.assertEqual(gen["intent"], "general")
        self.assertEqual(gen["source"], "fallback")
        self.assertEqual(agent_graph.build_plan(None)["intent"], "general")

    def test_new_model_intent_plans(self):
        bench = agent_graph.build_plan("模型统计上显著吗")
        self.assertEqual(bench["intent"], "model_benchmark")
        self.assertEqual(bench["label"], "模型统计评测")
        self.assertIn("get_model_benchmark", bench["tools"])
        self.assertTrue(bench["useRag"])
        drift = agent_graph.build_plan("模型有没有漂移")
        self.assertEqual(drift["intent"], "model_drift")
        self.assertEqual(drift["label"], "模型漂移监控")
        self.assertIn("get_model_drift", drift["tools"])
        self.assertTrue(drift["useRag"])

    def test_ai_glossary_intent_plan(self):
        plan = agent_graph.build_plan("解释一下多模态")
        self.assertEqual(plan["intent"], "ai_glossary")
        self.assertEqual(plan["label"], "AI 名词解释")
        self.assertIn("explain_ai_term", plan["tools"])
        self.assertIn("search_knowledge_base", plan["tools"])
        self.assertTrue(plan["useRag"])
        self.assertEqual(plan["source"], "rule")
        self.assertTrue(plan["steps"])
        for q in ("什么是 RAG", "解释一下 LangChain LCEL", "提示词工程是什么"):
            self.assertEqual(agent_graph.build_plan(q)["intent"], "ai_glossary", q)
        # 新增的 AI 名词解释意图不抢占既有意图
        self.assertEqual(agent_graph.build_plan("模型有没有漂移")["intent"],
                         "model_drift")
        self.assertEqual(agent_graph.build_plan("公平赔率怎么算？")["intent"],
                         "knowledge")
        self.assertEqual(agent_graph.build_plan("曼城 vs 阿森纳")["intent"],
                         "match_analysis")

    def test_plan_and_quality_events(self):
        res, events, agent, m_rag, m_agent = self._run(
            messages=[{"role": "user", "content": "公平赔率怎么算？"}],
            cfg=make_cfg(engine="builtin"))
        types = [e["type"] for e in events]
        self.assertEqual(types[0], "workflow_start")
        self.assertEqual(types[1], "plan")
        self.assertLess(types.index("plan"), types.index("rag_start"))
        self.assertLess(types.index("quality"), types.index("final"))
        self.assertEqual(events[0]["intent"], "knowledge")
        self.assertEqual(events[0]["plan"]["intent"], "knowledge")
        self.assertEqual(events[1]["plan"]["intent"], "knowledge")
        self.assertEqual(res["intent"], "knowledge")
        self.assertEqual(res["plan"]["label"], "模型口径 / 使用说明")
        self.assertEqual(res["quality"]["intent"], "knowledge")
        self.assertTrue(res["quality"]["ok"])
        self.assertEqual(res["quality"]["score"], 100)
        self.assertEqual(res["quality"]["issues"], [])
        self.assertIn("checks", res["quality"])
        # 计划通过 config 的 _plan 私钥传给 agent 系统提示词
        self.assertEqual(agent.calls[0]["config"]["_plan"]["intent"], "knowledge")
        # 不修改调用方传入的原配置字典
        cfg = make_cfg(engine="builtin")
        self._run(cfg=cfg)
        self.assertNotIn("_plan", cfg)
        final = events[-1]
        self.assertEqual(final["plan"]["intent"], "knowledge")
        self.assertEqual(final["quality"]["score"], 100)

    def test_quality_check_flags(self):
        q = agent_graph._quality_check("主队大概率获胜", [],
                                       plan={"intent": "match_analysis"})
        codes = [x["code"] for x in q["issues"]]
        self.assertIn("no_tool", codes)
        self.assertIn("no_risk_note", codes)
        self.assertTrue(q["ok"])
        self.assertLess(q["score"], 100)

        q2 = agent_graph._quality_check("", [], plan={"intent": "general"})
        self.assertFalse(q2["ok"])
        self.assertIn("empty_answer", [x["code"] for x in q2["issues"]])

        q3 = agent_graph._quality_check(
            "结论 [来源: 模型口径] 仅供参考，不构成投注建议",
            [{"name": "get_model_performance", "ok": False}],
            plan={"intent": "knowledge"},
            review={"engine": "autogen", "ok": False}, truncated=True)
        codes3 = [x["code"] for x in q3["issues"]]
        self.assertEqual(sorted(codes3), ["review_failed", "tool_failed", "truncated"])
        self.assertEqual(q3["checks"]["toolFailures"], 1)
        self.assertTrue(q3["checks"]["hasCitation"])
        self.assertTrue(q3["checks"]["hasRiskNote"])

    def test_quality_check_no_citation_issue(self):
        fake = FakeAgent(content="公平赔率就是 1 除以概率。", trace=[])
        res, events, agent, m_rag, m_agent = self._run(fake_agent=fake)
        self.assertEqual(res["intent"], "knowledge")
        codes = [x["code"] for x in res["quality"]["issues"]]
        self.assertEqual(codes, ["no_citation"])
        self.assertEqual(res["quality"]["score"], 92)
        quality_ev = next(e for e in events if e["type"] == "quality")
        self.assertEqual(quality_ev["quality"]["score"], 92)

    def test_langgraph_engine_when_ready(self):
        if not agent_graph.langgraph_status().get("ready"):
            self.skipTest("未安装 langgraph")
        res, events, agent, m_rag, _ = self._run(cfg=make_cfg(engine="langgraph"))
        types = [e["type"] for e in events]
        self.assertEqual(res["engine"], "langgraph")
        self.assertEqual(res["workflow"]["nodes"], ["retrieve", "agent"])
        self.assertTrue(res["workflow"]["langgraph"])
        self.assertEqual(res["workflow"]["framework"], "LangGraph StateGraph")
        self.assertEqual(types[0], "workflow_start")
        self.assertEqual(events[0]["framework"], "LangGraph StateGraph")
        self.assertEqual(types.count("final"), 1)
        self.assertEqual(types[-1], "final")
        self.assertEqual(res["content"], DRAFT)
        self.assertEqual(res["rag"]["citations"][0]["title"], "模型与概率口径")
        self.assertIn("公平赔率", agent.calls[0]["extra_system"])

    # ---------------- AutoGen 审校 ----------------
    def test_autogen_review_success(self):
        review = mock.Mock(return_value={
            "ok": True, "answer": "修订后的最终回答", "changed": True,
            "ms": 34, "model": "mock-model", "error": "",
        })
        ready = {"installed": True, "ready": True, "version": "test",
                 "framework": "fake", "error": ""}
        with mock.patch.object(autogen_agents, "status", return_value=ready), \
                mock.patch.object(autogen_agents, "review_answer", review):
            res, events, agent, m_rag, _ = self._run(cfg=make_cfg(engine="autogen"))
        types = [e["type"] for e in events]
        self.assertEqual(types[0], "workflow_start")
        self.assertEqual(events[0]["engine"], "autogen")
        self.assertEqual(events[0]["nodes"], ["retrieve", "agent", "review"])
        self.assertEqual(types.count("final"), 1)
        self.assertEqual(types[-1], "final")
        self.assertIn("review_start", types)
        self.assertIn("review_end", types)
        self.assertLess(types.index("review_start"), types.index("review_end"))
        self.assertLess(types.index("review_end"), types.index("final"))

        review.assert_called_once()
        args, kwargs = review.call_args
        self.assertEqual(args[0], "公平赔率怎么算？")
        self.assertEqual(args[1], DRAFT)
        self.assertEqual(kwargs["trace"], TRACE)
        self.assertIn("公平赔率", kwargs["kb_context"])
        self.assertEqual(kwargs["config"]["engine"], "autogen")

        self.assertEqual(res["engine"], "autogen")
        self.assertEqual(res["requestedEngine"], "autogen")
        self.assertEqual(res["content"], "修订后的最终回答")
        self.assertEqual(res["workflow"]["nodes"], ["retrieve", "agent", "review"])
        self.assertEqual(res["review"], {
            "engine": "autogen", "ok": True, "changed": True,
            "ms": 34, "model": "mock-model", "error": "",
        })
        final = events[-1]
        self.assertEqual(final["content"], "修订后的最终回答")
        self.assertTrue(final["review"]["ok"])
        self.assertEqual(final["engine"], "autogen")
        if agent_graph.langgraph_status().get("ready"):
            self.assertTrue(res["workflow"]["langgraph"])
            self.assertEqual(res["workflow"]["framework"],
                             "LangGraph StateGraph + AutoGen AgentChat")

    def test_autogen_review_failure_keeps_draft(self):
        review = mock.Mock(return_value={
            "ok": False, "answer": DRAFT, "changed": False, "ms": 5,
            "model": "mock-model", "error": "审校接口超时",
        })
        ready = {"installed": True, "ready": True, "version": "test",
                 "framework": "fake", "error": ""}
        with mock.patch.object(autogen_agents, "status", return_value=ready), \
                mock.patch.object(autogen_agents, "review_answer", review):
            res, events, agent, m_rag, _ = self._run(cfg=make_cfg(engine="autogen"))
        self.assertEqual(res["content"], DRAFT)
        self.assertFalse(res["review"]["ok"])
        self.assertFalse(res["review"]["changed"])
        self.assertEqual(res["review"]["error"], "审校接口超时")
        self.assertEqual(events[-1]["content"], DRAFT)
        review_end = next(e for e in events if e["type"] == "review_end")
        self.assertFalse(review_end["ok"])
        self.assertEqual(review_end["error"], "审校接口超时")

    def test_autogen_review_empty_answer_keeps_draft(self):
        review = mock.Mock(return_value={
            "ok": True, "answer": "   ", "changed": False, "ms": 5,
            "model": "mock-model", "error": "",
        })
        ready = {"installed": True, "ready": True, "version": "test",
                 "framework": "fake", "error": ""}
        with mock.patch.object(autogen_agents, "status", return_value=ready), \
                mock.patch.object(autogen_agents, "review_answer", review):
            res, events, agent, m_rag, _ = self._run(cfg=make_cfg(engine="autogen"))
        self.assertEqual(res["content"], DRAFT)

    # ---------------- 工具函数 / 状态 ----------------
    def test_public_rag_strips_text(self):
        pub = agent_graph._public_rag({
            "enabled": True, "query": "q",
            "hits": [{"doc": "d", "title": "t", "heading": "h", "score": 1.5,
                      "snippet": "s", "text": "长正文", "extra": "x"}],
            "citations": [{"n": 1, "title": "t"}], "ms": 7, "error": "",
        })
        self.assertTrue(pub["enabled"])
        self.assertEqual(pub["hits"][0], {"doc": "d", "title": "t", "heading": "h",
                                          "score": 1.5, "snippet": "s"})
        self.assertEqual(pub["citations"], [{"n": 1, "title": "t"}])
        self.assertEqual(pub["ms"], 7)
        self.assertEqual(agent_graph._public_rag(None), {})
        self.assertEqual(agent_graph._public_rag("bad"), {})

    def test_stack_status(self):
        lg = {"installed": True, "ready": True, "version": "1.0", "error": ""}
        ag = {"installed": True, "ready": True, "version": "0.7",
              "framework": "x", "error": ""}
        kb_st = {"docs": 7, "chunks": 81, "builtAt": "2026-01-01 00:00:00",
                 "stale": False, "rerank": "bm25", "kbDir": "x", "indexFile": "y"}
        with mock.patch.object(agent_graph, "langgraph_status", return_value=lg), \
                mock.patch.object(autogen_agents, "status", return_value=ag), \
                mock.patch.object(knowledge_base, "status", return_value=kb_st) as m_kb:
            st = agent_graph.stack_status()
        m_kb.assert_called_once_with(light=True)
        self.assertEqual(st["langgraph"], lg)
        self.assertEqual(st["autogen"], ag)
        self.assertEqual(st["rag"], {
            "ready": True, "docs": 7, "chunks": 81,
            "builtAt": "2026-01-01 00:00:00", "stale": False, "rerank": "bm25",
        })
        self.assertEqual(st["default_engine"], "langgraph")
        self.assertEqual(len(st["engines"]), 4)
        self.assertIn("LangGraph", st["architecture"])
        self.assertIn("LangChain", st["architecture"])
        self.assertIn("multimodal", st["architecture"])
        self.assertEqual(st["tools"], 15)
        self.assertEqual(st["intents"], 14)
        self.assertIn("ready", st["langchain"])
        self.assertEqual(st["langchain"]["framework"],
                         "LangChain LCEL (langchain-core)")
        self.assertTrue(st["multimodal"]["ready"])
        self.assertEqual(st["multimodal"]["maxImages"], 4)
        self.assertEqual(st["prompts"]["templates"], 10)
        self.assertEqual(st["prompts"]["libraryVersion"], "prompt-lib-v1")
        self.assertEqual(st["prompts"]["promptVersion"],
                         llm_agent.PROMPT_VERSION)
        self.assertEqual(len(st["prompts"]["categories"]), 5)
        self.assertEqual(st["glossary"]["total"], 57)
        self.assertEqual(len(st["glossary"]["categories"]), 8)
        self.assertEqual(st["glossary"]["tool"], "explain_ai_term")

        lg_missing = {"installed": False, "ready": False, "version": "", "error": "x"}
        with mock.patch.object(agent_graph, "langgraph_status", return_value=lg_missing), \
                mock.patch.object(autogen_agents, "status", return_value=ag), \
                mock.patch.object(knowledge_base, "status",
                                  side_effect=RuntimeError("db down")):
            st2 = agent_graph.stack_status()
        self.assertEqual(st2["default_engine"], "builtin")
        self.assertFalse(st2["rag"]["ready"])
        self.assertIn("db down", st2["rag"]["error"])


if __name__ == "__main__":
    unittest.main()
