# -*- coding: utf-8 -*-
"""web_server HTTP 层单元测试：知识库 / AI 状态 / 配置 / 对话接口的路由与错误映射。

不联网、不写真实数据：在 127.0.0.1 临时端口启动服务，mock 底层模块函数。
"""

import datetime
import json
import math
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import agent_graph  # noqa: E402
import knowledge_base  # noqa: E402
import langchain_bridge  # noqa: E402
import llm_agent  # noqa: E402
import multimodal  # noqa: E402
import web_server  # noqa: E402

# 合法 1x1 PNG data URL（仅用于通过魔数与大小校验）
PNG_DATA_URL = (
    "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ"
    "AAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


class QuietHandler(web_server.Handler):
    def log_message(self, fmt, *args):
        pass


class WebApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def _raw(self, path, body=None, method=None):
        url = "http://127.0.0.1:%d%s" % (self.port, path)
        data = None
        headers = {}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(
            url, data=data, headers=headers,
            method=method or ("POST" if body is not None else "GET"))
        try:
            with self.opener.open(req, timeout=10) as resp:
                return resp.status, resp.read().decode("utf-8"), dict(resp.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace"), dict(e.headers)

    def _json(self, path, body=None, method=None):
        status, raw, headers = self._raw(path, body=body, method=method)
        try:
            data = json.loads(raw)
        except ValueError:
            data = raw
        return status, data, headers

    # ---------------- 知识库接口 ----------------
    def test_kb_status_and_docs(self):
        fake_status = {"docs": 3, "chunks": 5, "builtAt": "2026-01-01 00:00:00",
                       "stale": False}
        fake_docs = [{"id": "01.md", "title": "模型", "editable": True,
                      "readonly": False, "chars": 100, "chunks": 2}]
        with mock.patch.object(knowledge_base, "status",
                               return_value=fake_status) as m_status:
            code, data, headers = self._json("/api/kb/status")
        m_status.assert_called_once_with()
        self.assertEqual(code, 200)
        self.assertEqual(data, fake_status)
        self.assertEqual(headers.get("Cache-Control"), "no-store")

        with mock.patch.object(knowledge_base, "status",
                               return_value=fake_status) as m_status, \
                mock.patch.object(knowledge_base, "list_docs", return_value=fake_docs):
            code, data, _ = self._json("/api/kb/docs")
        m_status.assert_called_once_with(light=True)
        self.assertEqual(code, 200)
        self.assertEqual(data["docs"], fake_docs)
        self.assertEqual(data["status"], fake_status)

    def test_kb_doc_and_error_mapping(self):
        doc = {"id": "01.md", "title": "模型", "content": "# 模型",
               "readonly": False, "editable": True, "chars": 3}
        with mock.patch.object(knowledge_base, "get_doc", return_value=doc) as m_get:
            code, data, _ = self._json("/api/kb/doc?id=01.md")
        m_get.assert_called_once_with("01.md")
        self.assertEqual((code, data), (200, doc))

        with mock.patch.object(knowledge_base, "get_doc",
                               side_effect=ValueError("知识库文档不存在：x.md")):
            code, data, _ = self._json("/api/kb/doc?id=x.md")
        self.assertEqual(code, 400)
        self.assertEqual(data, {"error": "知识库文档不存在：x.md"})

    def test_kb_search(self):
        fake_hits = [{"id": "01.md#0", "doc": "01.md", "title": "模型",
                      "heading": "模型 / 公平赔率", "score": 2.3,
                      "snippet": "公平赔率...", "text": "不应返回的正文"}]
        with mock.patch.object(knowledge_base, "search",
                               return_value=fake_hits) as m_search:
            code, data, _ = self._json(
                "/api/kb/search?q=%E5%85%AC%E5%B9%B3%E8%B5%94%E7%8E%87&k=3")
        m_search.assert_called_once_with("公平赔率", top_k=3)
        self.assertEqual(code, 200)
        self.assertEqual(data["query"], "公平赔率")
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["hits"][0], {
            "id": "01.md#0", "doc": "01.md", "title": "模型",
            "heading": "模型 / 公平赔率", "score": 2.3, "snippet": "公平赔率...",
        })
        self.assertNotIn("text", data["hits"][0])

        with mock.patch.object(knowledge_base, "search", return_value=[]) as m_search:
            code, data, _ = self._json("/api/kb/search?q=")
        m_search.assert_not_called()
        self.assertEqual(code, 200)
        self.assertEqual(data, {"query": "", "count": 0, "hits": []})

        with mock.patch.object(knowledge_base, "search", return_value=[]) as m_search:
            self._json("/api/kb/search?q=abc&k=oops")
        m_search.assert_called_once_with("abc", top_k=5)

    def test_kb_add_delete_rebuild(self):
        st = {"docs": 4, "chunks": 8}
        added = {"ok": True, "id": "新文档.md", "title": "新文档",
                 "readonly": False, "chars": 12, "chunks": 1, "rebuilt": True}
        with mock.patch.object(knowledge_base, "upsert_doc",
                               return_value=added) as m_up, \
                mock.patch.object(knowledge_base, "status", return_value=st):
            code, data, _ = self._json("/api/kb/add", {
                "title": "新文档", "content": "足够长的正文内容"})
        m_up.assert_called_once_with("新文档", "足够长的正文内容", doc_id=None)
        self.assertEqual(code, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["id"], "新文档.md")
        self.assertEqual(data["status"], st)

        with mock.patch.object(knowledge_base, "upsert_doc",
                               return_value=added) as m_up, \
                mock.patch.object(knowledge_base, "status", return_value=st):
            code, data, _ = self._json("/api/kb/add", {
                "id": "新文档.md", "title": "新文档", "content": "更新后的足够长正文"})
        m_up.assert_called_once_with("新文档", "更新后的足够长正文", doc_id="新文档.md")

        with mock.patch.object(knowledge_base, "upsert_doc",
                               side_effect=ValueError("文档内容太短（至少 10 个字）")):
            code, data, _ = self._json("/api/kb/add", {"title": "短", "content": "短"})
        self.assertEqual(code, 400)
        self.assertEqual(data, {"error": "文档内容太短（至少 10 个字）"})

        with mock.patch.object(knowledge_base, "delete_doc",
                               return_value={"ok": True, "id": "新文档.md",
                                             "recycledTo": "x"}) as m_del, \
                mock.patch.object(knowledge_base, "status", return_value=st):
            code, data, _ = self._json("/api/kb/delete", {"id": "新文档.md"})
        m_del.assert_called_once_with("新文档.md")
        self.assertEqual(code, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["status"], st)

        with mock.patch.object(knowledge_base, "rebuild", return_value=st) as m_rb:
            code, data, _ = self._json("/api/kb/rebuild", {})
        m_rb.assert_called_once_with()
        self.assertEqual((code, data), (200, st))

    # ---------------- AI 状态 / 配置 / 对话 ----------------
    def test_ai_status_and_config(self):
        stack = {"langgraph": {"ready": True}, "autogen": {"ready": True},
                 "rag": {"ready": True}, "default_engine": "langgraph"}
        pub = {"preset": "deepseek", "model": "deepseek-chat", "configured": False,
               "engine": "auto", "rag_enabled": True, "engine_options": []}
        with mock.patch.object(agent_graph, "stack_status", return_value=stack):
            code, data, _ = self._json("/api/ai/status")
        self.assertEqual((code, data), (200, stack))

        with mock.patch.object(llm_agent, "public_config", return_value=dict(pub)), \
                mock.patch.object(agent_graph, "stack_status", return_value=stack):
            code, data, _ = self._json("/api/ai/config")
        self.assertEqual(code, 200)
        self.assertEqual(data["model"], "deepseek-chat")
        self.assertNotIn("api_key", data)
        self.assertEqual(data["stack"], stack)

    def test_ai_chat_validation_errors(self):
        with mock.patch.object(llm_agent, "load_config",
                               return_value={"base_url": "", "model": "", "api_key": ""}):
            code, data, _ = self._json("/api/ai/chat", {
                "messages": [{"role": "user", "content": "你好"}]})
        self.assertEqual(code, 400)
        self.assertIn("还没配置大模型", data["error"])

        with mock.patch.object(llm_agent, "load_config",
                               return_value={"base_url": "http://127.0.0.1:9/v1",
                                             "model": "m", "api_key": "k"}):
            code, data, _ = self._json("/api/ai/chat", {"messages": []})
        self.assertEqual(code, 400)
        self.assertIn("messages", data["error"])

    def test_ai_chat_stream_ndjson_and_sync_json(self):
        cfg = {"base_url": "http://127.0.0.1:9/v1", "model": "mock",
               "api_key": "k", "engine": "builtin", "rag_enabled": True}
        calls = []

        def fake_run_chat(messages, tool_specs, registry, on_event=None,
                          config=None, context=None, engine=None):
            calls.append({"messages": messages, "config": config,
                          "context": context, "engine": engine})
            if on_event:
                on_event({"type": "workflow_start", "engine": "builtin"})
                on_event({"type": "rag_start", "query": "你好"})
                on_event({"type": "rag_end", "hits": []})
                on_event({"type": "final", "content": "流式回答"})
            return {"content": "流式回答", "engine": "builtin"}

        with mock.patch.object(llm_agent, "load_config", return_value=cfg), \
                mock.patch.object(web_server.agent_tools, "build_tools",
                                  return_value=([], {})), \
                mock.patch.object(agent_graph, "run_chat", side_effect=fake_run_chat):
            status, raw, headers = self._raw("/api/ai/chat", {
                "messages": [{"role": "user", "content": "你好"}],
                "context": {"tab": "ai"}})
        self.assertEqual(status, 200)
        self.assertIn("application/x-ndjson", headers.get("Content-Type", ""))
        lines = [json.loads(x) for x in raw.strip().splitlines() if x.strip()]
        self.assertEqual([x["type"] for x in lines],
                         ["workflow_start", "rag_start", "rag_end", "final"])
        self.assertEqual(lines[-1]["content"], "流式回答")
        self.assertEqual(calls[-1]["context"], {"tab": "ai"})
        self.assertEqual(calls[-1]["config"], cfg)
        self.assertIsNone(calls[-1]["engine"])

        # stream=False 走同步 JSON
        with mock.patch.object(llm_agent, "load_config", return_value=cfg), \
                mock.patch.object(web_server.agent_tools, "build_tools",
                                  return_value=([], {})), \
                mock.patch.object(agent_graph, "run_chat",
                                  side_effect=fake_run_chat) as m_run:
            code, data, _ = self._json("/api/ai/chat", {
                "messages": [{"role": "user", "content": "你好"}],
                "stream": False, "engine": "builtin"})
        self.assertEqual(code, 200)
        self.assertEqual(data, {"content": "流式回答", "engine": "builtin"})
        self.assertEqual(m_run.call_args.kwargs["engine"], "builtin")
        self.assertIsNone(m_run.call_args.kwargs.get("on_event"))

    # ---------------- 模型表现接口 ----------------
    def test_model_performance_endpoint(self):
        fake = {"n": 60, "acc1x2": 0.55, "cached": True}
        with mock.patch.object(web_server, "model_performance",
                               return_value=fake) as m_perf:
            code, data, _ = self._json(
                "/api/model/performance?file=%E6%95%B0%E6%8D%AE.csv"
                "&halfLife=180&ridge=0.2&maxTests=40")
        m_perf.assert_called_once_with({"dataFile": "数据.csv", "halfLife": "180",
                                        "ridge": "0.2", "maxTests": "40"})
        self.assertEqual((code, data), (200, fake))

        with mock.patch.object(web_server, "model_performance",
                               side_effect=ValueError("评分模式没有历史比赛，无法回测")):
            code, data, _ = self._json("/api/model/performance?file=ratings")
        self.assertEqual(code, 400)
        self.assertIn("评分模式", data["error"])

    def test_model_performance_cache_and_clamp(self):
        ds = {"path": "p", "mtime": 111.0,
              "info": {"file": "数据/球队数据库.csv"}}
        bt = {"n": 20, "startDate": "a", "endDate": "b",
              "acc1x2": 0.5, "ll1x2": 1.0, "brier1x2": 0.6,
              "accOU": 0.6, "llOU": 0.7, "brierOU": 0.5,
              "accScore1": 0.1, "accScore3": 0.3, "score11Base": 0.12,
              "accBtts": 0.6, "accHcap": 0.5, "llBase": 1.1,
              "improvement": 0.09, "calibration": [],
              "experts": {"applied": False}, "elapsedMs": 12,
              "records": [1, 2]}
        with mock.patch.object(web_server, "_PERF_CACHE", {}), \
                mock.patch.object(web_server, "resolve_data", return_value="p.csv"), \
                mock.patch.object(web_server, "load_dataset", return_value=ds), \
                mock.patch.object(web_server, "run_backtest",
                                  return_value=bt) as m_bt:
            a = web_server.model_performance({"dataFile": "数据/球队数据库.csv"})
            b = web_server.model_performance({"dataFile": "数据/球队数据库.csv"})
            c = web_server.model_performance({
                "dataFile": "数据/球队数据库.csv", "halfLife": 9999,
                "ridge": 5, "maxTests": 999})
        self.assertEqual(m_bt.call_count, 2)
        self.assertFalse(a["cached"])
        self.assertTrue(b["cached"])
        self.assertEqual(b["n"], 20)
        self.assertEqual(a["recordsCount"], 2)
        self.assertNotIn("records", a)
        self.assertEqual(a["maxTests"], 60)
        self.assertEqual(a["halfLife"], 120.0)
        self.assertEqual(a["ridge"], 0.16)
        self.assertEqual(m_bt.call_args_list[0], mock.call({
            "dataFile": "数据/球队数据库.csv", "halfLife": 120.0,
            "ridge": 0.16, "maxTests": 60}))
        self.assertEqual(c["halfLife"], 3000.0)
        self.assertEqual(c["ridge"], 1.0)
        self.assertEqual(c["maxTests"], 150)

    # ---------------- 模型评测 / 漂移 / 模型卡 / 注册中心接口 ----------------
    def test_model_card_benchmark_drift_get_endpoints(self):
        fake = {"ok": True}
        with mock.patch.object(web_server, "model_card", return_value=fake) as m_card:
            code, data, _ = self._json(
                "/api/model/card?file=%E6%95%B0%E6%8D%AE.csv"
                "&halfLife=180&ridge=0.2&maxTests=40")
        m_card.assert_called_once_with({"dataFile": "数据.csv", "halfLife": "180",
                                        "ridge": "0.2", "maxTests": "40"})
        self.assertEqual((code, data), (200, fake))

        with mock.patch.object(web_server, "model_benchmark", return_value=fake) as m_bench:
            code, data, _ = self._json("/api/model/benchmark?file=x.csv")
        m_bench.assert_called_once_with({"dataFile": "x.csv", "halfLife": "",
                                         "ridge": "", "maxTests": ""})
        self.assertEqual((code, data), (200, fake))

        with mock.patch.object(web_server, "model_drift", return_value=fake) as m_drift:
            code, data, _ = self._json("/api/model/drift")
        m_drift.assert_called_once_with({"dataFile": "", "halfLife": "",
                                         "ridge": "", "maxTests": ""})
        self.assertEqual((code, data), (200, fake))

        with mock.patch.object(web_server, "model_benchmark",
                               side_effect=ValueError("评分模式没有历史比赛，无法回测")):
            code, data, _ = self._json("/api/model/benchmark?file=ratings")
        self.assertEqual(code, 400)
        self.assertIn("评分模式", data["error"])

    def test_model_card_benchmark_drift_post_endpoints(self):
        fake = {"ok": True}
        with mock.patch.object(web_server, "model_benchmark", return_value=fake) as m_bench:
            code, data, _ = self._json("/api/model/benchmark", {"maxTests": 40})
        m_bench.assert_called_once_with({"maxTests": 40})
        self.assertEqual((code, data), (200, fake))

        with mock.patch.object(web_server, "model_card", return_value=fake) as m_card:
            code, data, _ = self._json("/api/model/card", {"halfLife": 60})
        m_card.assert_called_once_with({"halfLife": 60})
        self.assertEqual((code, data), (200, fake))

        with mock.patch.object(web_server, "model_drift", return_value=fake) as m_drift:
            code, data, _ = self._json("/api/model/drift", {})
        m_drift.assert_called_once_with({})
        self.assertEqual((code, data), (200, fake))

    def test_model_registry_endpoints(self):
        fake_list = {"registry": {"versions": []}, "champion": None, "count": 0}
        with mock.patch.object(web_server, "model_registry_list",
                               return_value=fake_list) as m_list:
            code, data, _ = self._json("/api/model/registry")
        m_list.assert_called_once_with()
        self.assertEqual((code, data), (200, fake_list))

        reg = {"version": {"id": "v1"}, "championId": "v1"}
        with mock.patch.object(web_server, "model_registry_register",
                               return_value=reg) as m_reg:
            code, data, _ = self._json("/api/model/registry", {"label": "快照 A"})
        m_reg.assert_called_once_with({"label": "快照 A"})
        self.assertEqual((code, data), (200, reg))

        with mock.patch.object(web_server, "model_registry_champion",
                               return_value=reg) as m_ch:
            code, data, _ = self._json("/api/model/registry/champion", {"id": "v1"})
        m_ch.assert_called_once_with({"id": "v1"})
        self.assertEqual((code, data), (200, reg))

        with mock.patch.object(web_server, "model_registry_delete",
                               return_value=reg) as m_del:
            code, data, _ = self._json("/api/model/registry/delete", {"id": "v1"})
        m_del.assert_called_once_with({"id": "v1"})
        self.assertEqual((code, data), (200, reg))

        with mock.patch.object(web_server, "model_registry_champion",
                               side_effect=ValueError("缺少版本 id")):
            code, data, _ = self._json("/api/model/registry/champion", {})
        self.assertEqual(code, 400)
        self.assertIn("缺少版本 id", data["error"])

    def _eval_ds(self, n=400, teams=10):
        base = datetime.date(2026, 1, 1)
        ms = [{"date": base + datetime.timedelta(days=i),
               "home": "T%d" % (i % teams),
               "away": "T%d" % ((i + 1) % teams),
               "hg": 1, "ag": 0} for i in range(n)]
        return {"path": "p.csv", "mtime": 1.0,
                "info": {"file": "数据/球队数据库.csv", "name": "球队数据库",
                         "matches": n, "teams": teams,
                         "from": "2026-01-01", "to": ms[-1]["date"].isoformat()},
                "matches": ms}

    def test_earliest_start(self):
        self.assertEqual(web_server._earliest_start(None), "")
        self.assertEqual(web_server._earliest_start([]), "")
        self.assertEqual(web_server._earliest_start([
            {"date": datetime.date(2026, 1, 1), "home": "A", "away": "B"}]), "")
        ds = self._eval_ds(400, 10)  # min_train = min(200, max(60, 80)) = 80
        self.assertEqual(web_server._earliest_start(ds["matches"]),
                         ds["matches"][80]["date"].isoformat())
        ds2 = self._eval_ds(400, 20)  # min_train = min(200, 160) = 160
        self.assertEqual(web_server._earliest_start(ds2["matches"]),
                         ds2["matches"][160]["date"].isoformat())

    def test_model_eval_req(self):
        ds = self._eval_ds(40, 4)
        with mock.patch.object(web_server, "resolve_data", return_value="p.csv") as m_res, \
                mock.patch.object(web_server, "load_dataset", return_value=ds) as m_ds, \
                mock.patch.object(web_server, "_earliest_start", return_value="2026-01-05"):
            with self.assertRaises(ValueError):
                web_server._model_eval_req({"dataFile": web_server.RATINGS_KEY})
            with self.assertRaises(ValueError):
                web_server._model_eval_req({"dataFile": web_server.MANUAL_KEY})
            out = web_server._model_eval_req({})
        self.assertEqual(out, (ds, "数据/球队数据库.csv", 120.0, 0.16, 150, "2026-01-05"))
        m_ds.assert_called_once_with("p.csv")
        m_res.assert_called_once_with("数据/球队数据库.csv")

        with mock.patch.object(web_server, "resolve_data", return_value="p.csv"), \
                mock.patch.object(web_server, "load_dataset", return_value=ds), \
                mock.patch.object(web_server, "_earliest_start", return_value="auto") as m_es:
            out2 = web_server._model_eval_req({
                "dataFile": "数据/x.csv", "halfLife": 9999, "ridge": 5,
                "maxTests": 999, "start": " 2026-02-01 "})
        self.assertEqual(out2[1:], ("数据/x.csv", 3000.0, 1.0, 150, "2026-02-01"))
        m_es.assert_not_called()

        with mock.patch.object(web_server, "manual_dataset", return_value=ds) as m_man:
            out3 = web_server._model_eval_req({"dataFile": web_server.MANUAL_KEY,
                                               "matches": [{"x": 1}]})
        m_man.assert_called_once_with({"matches": [{"x": 1}]})
        self.assertEqual(out3[1], web_server.MANUAL_KEY)
        self.assertEqual(out3[4], 150)

    def test_model_benchmark_cache_and_payload(self):
        self.assertEqual(web_server.MODEL_VERSION, 6)
        ds = self._eval_ds(400, 10)
        start = ds["matches"][80]["date"].isoformat()
        records = [{"date": "2026-12-01", "probs": [0.5, 0.25, 0.25], "actual": 0}]
        summary = {"n": 150, "metrics": {"acc1x2": 0.5}, "ci95": {},
                   "significance": {"pValue": 0.01}}
        bt = {"records": records, "experts": {"applied": False, "markets": {}}}
        with mock.patch.object(web_server, "_BENCH_CACHE", {}), \
                mock.patch.object(web_server, "resolve_data", return_value="p.csv"), \
                mock.patch.object(web_server, "load_dataset", return_value=ds), \
                mock.patch.object(web_server, "run_backtest", return_value=bt) as m_bt, \
                mock.patch.object(web_server.model_ops, "summarize",
                                  return_value=summary) as m_sum:
            a = web_server.model_benchmark({})
            b = web_server.model_benchmark({})
        self.assertEqual(m_bt.call_count, 1)
        m_sum.assert_called_once_with(records, n_boot=240)
        self.assertFalse(a["cached"])
        self.assertTrue(b["cached"])
        self.assertEqual(a["n"], 150)
        self.assertEqual(a["maxTests"], 150)
        self.assertEqual(a["evalStart"], start)
        self.assertEqual(a["modelVersion"], web_server.MODEL_VERSION)
        self.assertEqual(a["halfLife"], 120.0)
        self.assertEqual(a["ridge"], 0.16)
        self.assertIn("Bootstrap", a["note"])
        self.assertEqual(m_bt.call_args, mock.call({
            "dataFile": "数据/球队数据库.csv", "halfLife": 120.0,
            "ridge": 0.16, "maxTests": 150, "start": start}))

    def test_model_card_fields(self):
        ds = self._eval_ds(40, 4)
        model = {
            "model": "Dixon-Coles Poisson", "mu": -0.3, "home_adv": 0.17,
            "rho": -0.01, "draw_boost": 1.0, "n_matches": 40,
            "league_avg_goals": 2.7, "ref_date": "2026-02-09",
            "fitted_at": "2026-02-10 00:00:00", "loglik": -80.0,
            "attack": {"A": 0.1, "B": -0.1},
            "defense": {"A": -0.1, "B": 0.1},
            "param_se": {"mu": 0.02, "home_adv": 0.03,
                         "attack": {"A": 0.2, "B": 0.1},
                         "defense": {"A": 0.25, "B": 0.15}},
            "home_away_split": False, "ridge": 0.16,
        }
        with mock.patch.object(web_server, "_BENCH_CACHE", {}), \
                mock.patch.object(web_server, "resolve_data", return_value="p.csv"), \
                mock.patch.object(web_server, "load_dataset", return_value=ds), \
                mock.patch.object(web_server, "get_model",
                                  return_value=(model, False)) as m_gm, \
                mock.patch.object(web_server, "experts_status", return_value={
                    "trained": True, "trainedAt": "2026-02-10 00:00:00",
                    "markets": {"total": {}}, "ai": {"trained": False}}):
            card = web_server.model_card({})
        m_gm.assert_called_once_with(ds, 120.0, 0.16)
        self.assertEqual(card["model"], "Dixon-Coles Poisson")
        self.assertEqual(card["modelVersion"], web_server.MODEL_VERSION)
        self.assertEqual(card["structure"]["nMatches"], 40)
        self.assertEqual(card["structure"]["nTeams"], 2)
        self.assertEqual(card["structure"]["homeAdvMult"], round(math.exp(0.17), 3))
        self.assertEqual(card["hyperparams"]["halfLife"], 120.0)
        self.assertEqual(card["hyperparams"]["ridge"], 0.16)
        self.assertFalse(card["hyperparams"]["homeAwaySplit"])
        unc = card["uncertainty"]
        self.assertEqual(unc["method"], "laplace-diagonal-fisher")
        self.assertEqual(unc["paramSe"], {"mu": 0.02, "home_adv": 0.03,
                                           "avgAttack": 0.15, "avgDefense": 0.2})
        self.assertEqual(unc["mostUncertainAttack"],
                         [{"team": "A", "se": 0.2}, {"team": "B", "se": 0.1}])
        self.assertEqual(unc["mostUncertainDefense"],
                         [{"team": "A", "se": 0.25}, {"team": "B", "se": 0.15}])
        self.assertTrue(card["experts"]["trained"])
        self.assertFalse(card["experts"]["aiTrained"])
        self.assertIsNone(card["benchmark"])
        self.assertIn("模型卡", card["note"])

    def test_model_drift_cache_and_payload(self):
        ds = self._eval_ds(40, 4)
        ds["matches"] = []
        bench = {"n": 100, "metrics": {}, "monthly": [], "reliability": {}}
        report = {"status": {"level": "ok", "label": "健康", "warnings": 0},
                  "alerts": [], "data": {}}
        model = {"model": "Dixon-Coles"}
        with mock.patch.object(web_server, "_DRIFT_CACHE", {}), \
                mock.patch.object(web_server, "resolve_data", return_value="p.csv"), \
                mock.patch.object(web_server, "load_dataset", return_value=ds), \
                mock.patch.object(web_server, "model_benchmark",
                                  return_value=bench) as m_bench, \
                mock.patch.object(web_server, "get_model",
                                  return_value=(model, False)), \
                mock.patch.object(web_server.model_ops, "drift_report",
                                  return_value=dict(report)) as m_dr:
            a = web_server.model_drift({})
            b = web_server.model_drift({})
        self.assertEqual(m_bench.call_count, 1)
        self.assertEqual(m_dr.call_count, 1)
        self.assertEqual(m_dr.call_args, mock.call([], summary=bench, model=model))
        self.assertEqual(m_bench.call_args, mock.call({
            "dataFile": "数据/球队数据库.csv", "halfLife": 120.0,
            "ridge": 0.16, "maxTests": 150}))
        self.assertFalse(a["cached"])
        self.assertTrue(b["cached"])
        self.assertEqual(a["dataFile"], "数据/球队数据库.csv")
        self.assertEqual(a["maxTests"], 150)
        self.assertEqual(a["modelVersion"], web_server.MODEL_VERSION)
        self.assertEqual(b["status"]["level"], "ok")

    def test_model_registry_helpers(self):
        with mock.patch.object(web_server.model_ops, "load_registry",
                               return_value={"versions": [{"id": "v1", "champion": True}],
                                             "championId": "v1", "updatedAt": "t"}) as m_load:
            out = web_server.model_registry_list()
        m_load.assert_called_once_with()
        self.assertEqual(out["count"], 1)
        self.assertEqual(out["champion"]["id"], "v1")
        self.assertEqual(out["modelVersion"], web_server.MODEL_VERSION)
        self.assertIn("storage", out)

        with mock.patch.object(web_server.model_ops, "set_champion",
                               return_value={"ok": True, "championId": "v2"}) as m_set:
            out = web_server.model_registry_champion({"id": " v2 "})
        m_set.assert_called_once_with("v2")
        self.assertEqual(out["modelVersion"], web_server.MODEL_VERSION)

        with mock.patch.object(web_server.model_ops, "delete_version",
                               return_value={"ok": True, "deleted": "v2"}) as m_del:
            out = web_server.model_registry_delete({"id": "v2"})
        m_del.assert_called_once_with("v2")
        self.assertEqual(out["deleted"], "v2")

    def test_model_registry_register_snapshot(self):
        ds = self._eval_ds(400, 10)
        start = ds["matches"][80]["date"].isoformat()
        bench = {"n": 150,
                 "metrics": {"n": 150, "acc1x2": 0.5, "ll1x2": 0.99,
                             "brier1x2": 0.59, "ece1x2": 0.05, "accOU": 0.64,
                             "llOU": 0.64, "accBtts": 0.58, "accHcap": 0.53,
                             "improvement": 0.08, "extra": 1},
                 "ci95": {"ll1x2": {"low": 0.9}}, "significance": {"pValue": 0.01}}
        model = {"model": "Dixon-Coles", "rho": -0.01, "draw_boost": 1.0,
                 "n_matches": 400, "attack": {"A": 0.1, "B": -0.1},
                 "home_away_split": False}
        with mock.patch.object(web_server, "resolve_data", return_value="p.csv"), \
                mock.patch.object(web_server, "load_dataset", return_value=ds), \
                mock.patch.object(web_server, "model_benchmark",
                                  return_value=bench) as m_bench, \
                mock.patch.object(web_server, "get_model",
                                  return_value=(model, False)), \
                mock.patch.object(web_server.model_ops, "data_fingerprint",
                                  return_value="fp123") as m_fp, \
                mock.patch.object(web_server.model_ops, "register_version",
                                  return_value={"version": {"id": "v1"},
                                                "championId": "v1"}) as m_reg:
            out = web_server.model_registry_register({"label": " 基线 v6 ",
                                                      "notes": "说明"})
        self.assertEqual(out["modelVersion"], web_server.MODEL_VERSION)
        self.assertEqual(out["version"]["id"], "v1")
        m_fp.assert_called_once_with(ds["matches"])
        self.assertEqual(m_bench.call_args, mock.call({
            "dataFile": "数据/球队数据库.csv", "halfLife": 120.0,
            "ridge": 0.16, "maxTests": 150, "start": start}))
        entry = m_reg.call_args[0][0]
        self.assertEqual(entry["label"], "基线 v6")
        self.assertEqual(entry["notes"], "说明")
        self.assertEqual(entry["dataFile"], "数据/球队数据库.csv")
        self.assertEqual(entry["fingerprint"], "fp123")
        self.assertEqual(entry["modelVersion"], web_server.MODEL_VERSION)
        self.assertEqual(entry["params"], {
            "halfLife": 120.0, "ridge": 0.16, "rho": -0.01, "drawBoost": 1.0,
            "nMatches": 400, "nTeams": 2, "homeAwaySplit": False})
        self.assertEqual(entry["metrics"]["ll1x2"], 0.99)
        self.assertNotIn("extra", entry["metrics"])
        self.assertEqual(entry["ci95"], {"ll1x2": {"low": 0.9}})
        self.assertEqual(entry["significance"], {"pValue": 0.01})
        self.assertEqual(entry["benchmarkN"], 150)
        self.assertEqual(entry["maxTests"], 150)
        self.assertEqual(entry["createdBy"], "web")

        with mock.patch.object(web_server, "resolve_data", return_value="p.csv"), \
                mock.patch.object(web_server, "load_dataset", return_value=ds), \
                mock.patch.object(web_server, "model_benchmark", return_value=bench), \
                mock.patch.object(web_server, "get_model", return_value=(model, False)), \
                mock.patch.object(web_server.model_ops, "data_fingerprint", return_value="fp"), \
                mock.patch.object(web_server.model_ops, "register_version",
                                  return_value={"version": {"id": "v2"}}) as m_reg2:
            web_server.model_registry_register({})
        entry2 = m_reg2.call_args[0][0]
        self.assertTrue(entry2["label"].startswith("模型快照 "))
        self.assertEqual(entry2["notes"], "")

    def test_ai_chat_stream_llm_error_event(self):
        cfg = {"base_url": "http://127.0.0.1:9/v1", "model": "mock",
               "api_key": "k", "engine": "builtin", "rag_enabled": True}

        def boom(*args, **kwargs):
            raise llm_agent.LLMError("模型接口鉴权失败（401）：API Key 不对")

        with mock.patch.object(llm_agent, "load_config", return_value=cfg), \
                mock.patch.object(web_server.agent_tools, "build_tools",
                                  return_value=([], {})), \
                mock.patch.object(agent_graph, "run_chat", side_effect=boom):
            status, raw, _ = self._raw("/api/ai/chat", {
                "messages": [{"role": "user", "content": "你好"}]})
        self.assertEqual(status, 200)
        lines = [json.loads(x) for x in raw.strip().splitlines() if x.strip()]
        self.assertEqual(lines[-1]["type"], "error")
        self.assertIn("401", lines[-1]["error"])

    # ---------------- AI 能力栈：提示词 / 术语库 / LangChain / 多模态 ----------------
    def test_ai_prompts_endpoints(self):
        code, data, _ = self._json("/api/ai/prompts")
        self.assertEqual(code, 200)
        self.assertEqual(data["query"], "")
        self.assertEqual(data["total"], 10)
        self.assertEqual(len(data["items"]), 10)
        self.assertEqual(data["stats"]["total"], 10)
        self.assertEqual(data["stats"]["version"], "prompt-lib-v1")
        self.assertEqual(len(data["categories"]), 5)
        ids = {x["id"] for x in data["items"]}
        for tid in ("agent_system", "rag_qa", "review_system",
                    "vision_caption", "glossary_explain"):
            self.assertIn(tid, ids)
        for item in data["items"]:
            for key in ("id", "name", "version", "category",
                        "categoryLabel", "variables", "preview", "content",
                        "chars", "estimatedTokens"):
                self.assertIn(key, item)

        code, data, _ = self._json("/api/ai/prompts?category=rag")
        self.assertEqual(code, 200)
        self.assertEqual(data["category"], "rag")
        self.assertEqual(data["total"], 2)
        self.assertEqual({x["id"] for x in data["items"]},
                         {"kb_context_rule", "rag_qa"})
        self.assertTrue(all(x["category"] == "rag" for x in data["items"]))

        code, data, _ = self._json("/api/ai/prompts?q=vision")
        self.assertEqual(code, 200)
        self.assertEqual(data["query"], "vision")
        self.assertEqual({x["id"] for x in data["items"]},
                         {"vision_system", "vision_caption",
                          "vision_injection"})

    def test_ai_prompt_preview_endpoint(self):
        code, data, _ = self._json("/api/ai/prompts/preview", {
            "id": "rag_qa",
            "variables": {"context": "资料X", "question": "问题Y"}})
        self.assertEqual(code, 200)
        self.assertEqual(data["id"], "rag_qa")
        self.assertEqual(data["version"], "v1")
        self.assertEqual(data["category"], "rag")
        self.assertEqual(data["categoryLabel"], "RAG 检索")
        self.assertEqual(data["variables"], ["context", "question"])
        self.assertIn("资料X", data["content"])
        self.assertIn("问题Y", data["content"])
        self.assertNotIn("{context}", data["content"])
        self.assertNotIn("{question}", data["content"])
        self.assertEqual(data["chars"], len(data["content"]))
        self.assertGreater(data["estimatedTokens"], 0)

        # template 别名 + None 变量视为空串（其余变量沿用 sample）
        code, data, _ = self._json("/api/ai/prompts/preview", {
            "template": "vision_caption", "variables": {"question": None}})
        self.assertEqual(code, 200)
        self.assertEqual(data["id"], "vision_caption")
        self.assertNotIn("{question}", data["content"])
        self.assertIn("用户问题（可能为空）：\n", data["content"])

        for body, expect in (({}, "缺少模板 id"),
                             ({"id": "nope"}, "未知提示词模板")):
            code, data, _ = self._json("/api/ai/prompts/preview", body)
            self.assertEqual(code, 400, body)
            self.assertIn(expect, data["error"])

    def test_ai_glossary_endpoint(self):
        code, data, _ = self._json("/api/ai/glossary")
        self.assertEqual(code, 200)
        self.assertEqual(data["total"], 57)
        self.assertEqual(len(data["items"]), 57)
        self.assertEqual(data["stats"]["total"], 57)
        self.assertEqual(len(data["categories"]), 8)
        self.assertNotIn("detail", data)

        code, data, _ = self._json("/api/ai/glossary?q=RAG")
        self.assertEqual(code, 200)
        self.assertEqual(data["query"], "RAG")
        self.assertGreater(data["total"], 0)
        self.assertEqual(data["items"][0]["id"], "rag")

        code, data, _ = self._json("/api/ai/glossary?category=langchain")
        self.assertEqual(code, 200)
        self.assertEqual(data["category"], "langchain")
        self.assertEqual(data["total"], 8)
        self.assertTrue(all(x["category"] == "langchain"
                            for x in data["items"]))

        code, data, _ = self._json("/api/ai/glossary?limit=3")
        self.assertEqual(code, 200)
        self.assertEqual(data["total"], 3)
        self.assertEqual(len(data["items"]), 3)

        code, data, _ = self._json("/api/ai/glossary?limit=oops")
        self.assertEqual(code, 200)
        self.assertEqual(data["total"], 57)

        code, data, _ = self._json("/api/ai/glossary?term=RAG")
        self.assertEqual(code, 200)
        detail = data["detail"]
        self.assertTrue(detail["found"])
        self.assertEqual(detail["term"]["id"], "rag")
        self.assertIn("### 检索增强生成", detail["markdown"])

        code, data, _ = self._json(
            "/api/ai/glossary?term=%E4%B8%8D%E5%AD%98%E5%9C%A8xyz")
        self.assertEqual(code, 400)
        self.assertIn("术语库里没有找到", data["error"])

    def test_ai_langchain_rag_endpoint(self):
        fake = {"answer": "公平赔率 = 1 ÷ 概率。[来源: 模型与概率口径]",
                "question": "公平赔率怎么算？", "engine": "langchain-lcel",
                "langchain": True, "error": "", "ms": 5,
                "context": "", "hits": [], "citations": []}
        with mock.patch.object(langchain_bridge, "rag_qa",
                               return_value=fake) as m_rag:
            code, data, _ = self._json("/api/ai/langchain/rag", {
                "question": " 公平赔率怎么算？ ", "context": "ctx"})
        m_rag.assert_called_once_with("公平赔率怎么算？", context="ctx")
        self.assertEqual((code, data), (200, fake))

        with mock.patch.object(langchain_bridge, "rag_qa",
                               return_value=fake) as m_rag:
            code, data, _ = self._json("/api/ai/langchain/rag",
                                       {"q": "多模态是什么"})
        m_rag.assert_called_once_with("多模态是什么", context=None)
        self.assertEqual((code, data), (200, fake))

        with mock.patch.object(langchain_bridge, "rag_qa") as m_rag:
            code, data, _ = self._json("/api/ai/langchain/rag",
                                       {"question": "   "})
        m_rag.assert_not_called()
        self.assertEqual(code, 400)
        self.assertIn("缺少问题（question）", data["error"])

    def test_ai_chat_rejects_invalid_images(self):
        cfg = {"base_url": "http://127.0.0.1:9/v1", "model": "mock",
               "api_key": "k", "engine": "builtin", "rag_enabled": True}
        msg = [{"role": "user", "content": "看图"}]
        cases = [
            (["not-a-data-url"], "图片格式不对"),
            (["data:image/bmp;base64,Qk0="], "不支持的图片格式"),
            (["data:image/png;base64,aGVsbG8="], "不一致"),
            (["data:image/png;base64," + "A" * 10] * 5, "一次最多上传 4 张图片"),
            ("abc", "images 必须是图片 data URL 数组"),
        ]
        for images, expect in cases:
            with self.subTest(images=images), \
                    mock.patch.object(llm_agent, "load_config", return_value=cfg), \
                    mock.patch.object(web_server.agent_tools, "build_tools",
                                      return_value=([], {})):
                code, data, _ = self._json("/api/ai/chat", {
                    "messages": msg, "images": images, "stream": False})
            self.assertEqual(code, 400)
            self.assertIn(expect, data["error"])

        # 流式路径同样先校验图片
        with mock.patch.object(llm_agent, "load_config", return_value=cfg), \
                mock.patch.object(web_server.agent_tools, "build_tools",
                                  return_value=([], {})):
            code, data, _ = self._json("/api/ai/chat", {
                "messages": msg, "images": ["not-a-data-url"]})
        self.assertEqual(code, 400)
        self.assertIn("图片格式不对", data["error"])

    def test_ai_chat_stream_with_images(self):
        cfg = {"base_url": "http://127.0.0.1:9/v1", "model": "mock",
               "api_key": "k", "engine": "builtin", "rag_enabled": True}
        calls = []
        mm_calls = []

        def fake_process_images(images, question="", config=None, on_event=None):
            mm_calls.append({"images": images, "question": question,
                             "config": config,
                             "has_event": on_event is not None})
            if on_event:
                on_event({"type": "vision_start", "count": 1,
                          "model": "vision-model"})
                on_event({"type": "vision_end", "count": 1, "ok": 1,
                          "failed": 0, "model": "vision-model", "ms": 30,
                          "error": "",
                          "items": [{"index": 1, "ok": True, "chars": 12,
                                     "ms": 30, "error": ""}]})
            return {
                "enabled": True, "count": 1, "model": "vision-model",
                "ms": 30, "error": "",
                "items": [{
                    "index": 1, "ok": True,
                    "description": "图里是曼城 vs 阿森纳", "chars": 12,
                    "model": "vision-model", "ms": 30, "error": "",
                    "image": {},
                }],
                "context": ("【用户上传了 1 张图片，以下是由视觉模型转述的图片内容"
                            "（仅供理解用户意图，实时数据仍以本地工具返回为准）】\n"
                            "【图片 1】图里是曼城 vs 阿森纳"),
            }

        def fake_run_chat(messages, tool_specs, registry, on_event=None,
                          config=None, context=None, engine=None):
            calls.append({"messages": messages, "config": config,
                          "context": context, "engine": engine})
            if on_event:
                on_event({"type": "workflow_start", "engine": "builtin"})
                on_event({"type": "rag_start", "query": "看图"})
                on_event({"type": "rag_end", "hits": []})
                on_event({"type": "final", "content": "图文回答"})
            return {"content": "图文回答", "engine": "builtin"}

        with mock.patch.object(llm_agent, "load_config", return_value=cfg), \
                mock.patch.object(web_server.agent_tools, "build_tools",
                                  return_value=([], {})), \
                mock.patch.object(multimodal, "process_images",
                                  side_effect=fake_process_images), \
                mock.patch.object(agent_graph, "run_chat",
                                  side_effect=fake_run_chat):
            status, raw, headers = self._raw("/api/ai/chat", {
                "messages": [{"role": "user", "content": "看图"}],
                "images": [PNG_DATA_URL]})
        self.assertEqual(status, 200)
        self.assertIn("application/x-ndjson", headers.get("Content-Type", ""))
        lines = [json.loads(x) for x in raw.strip().splitlines() if x.strip()]
        self.assertEqual([x["type"] for x in lines],
                         ["vision_start", "vision_end", "workflow_start",
                          "rag_start", "rag_end", "final"])
        self.assertEqual(lines[-1]["content"], "图文回答")

        self.assertEqual(len(mm_calls), 1)
        self.assertTrue(mm_calls[0]["has_event"])
        self.assertEqual(mm_calls[0]["images"], [PNG_DATA_URL])
        self.assertEqual(mm_calls[0]["question"], "看图")
        self.assertEqual(mm_calls[0]["config"], cfg)

        injected = calls[-1]["messages"][-1]["content"]
        self.assertIn("图里是曼城 vs 阿森纳", injected)
        self.assertIn("用户问题：看图", injected)
        self.assertEqual(calls[-1]["config"], cfg)
        self.assertIsNone(calls[-1]["engine"])
        self.assertEqual(calls[-1]["context"], {})

    def test_ai_chat_sync_with_images(self):
        cfg = {"base_url": "http://127.0.0.1:9/v1", "model": "mock",
               "api_key": "k", "engine": "builtin", "rag_enabled": True}
        calls = []
        mm_calls = []

        def fake_process_images(images, question="", config=None, on_event=None):
            mm_calls.append({"images": images, "question": question,
                             "config": config, "on_event": on_event})
            return {
                "enabled": True, "count": 1, "model": "vision-model",
                "ms": 30, "error": "",
                "items": [{
                    "index": 1, "ok": True,
                    "description": "图里是曼城 vs 阿森纳", "chars": 12,
                    "model": "vision-model", "ms": 30, "error": "",
                    "image": {"width": 1, "height": 1, "bytes": 10,
                              "format": "png", "compressed": False},
                }],
                "context": "【用户上传了 1 张图片】\n【图片 1】图里是曼城 vs 阿森纳",
            }

        def fake_run_chat(messages, tool_specs, registry, on_event=None,
                          config=None, context=None, engine=None):
            calls.append({"messages": messages, "config": config,
                          "context": context, "engine": engine})
            return {"content": "图文回答", "engine": "builtin"}

        with mock.patch.object(llm_agent, "load_config", return_value=cfg), \
                mock.patch.object(web_server.agent_tools, "build_tools",
                                  return_value=([], {})), \
                mock.patch.object(multimodal, "process_images",
                                  side_effect=fake_process_images), \
                mock.patch.object(agent_graph, "run_chat",
                                  side_effect=fake_run_chat) as m_run:
            code, data, _ = self._json("/api/ai/chat", {
                "messages": [{"role": "user", "content": "看图"}],
                "images": [PNG_DATA_URL], "stream": False,
                "engine": "builtin"})
        self.assertEqual(code, 200)
        self.assertEqual(data["content"], "图文回答")
        self.assertEqual(data["engine"], "builtin")
        self.assertEqual(data["multimodal"], {
            "enabled": True, "count": 1, "model": "vision-model", "ms": 30,
            "error": "",
            "items": [{"index": 1, "ok": True, "chars": 12, "ms": 30,
                       "error": "",
                       "image": {"width": 1, "height": 1, "bytes": 10,
                                 "format": "png", "compressed": False}}],
        })

        self.assertEqual(len(mm_calls), 1)
        self.assertIsNone(mm_calls[0]["on_event"])
        self.assertEqual(mm_calls[0]["question"], "看图")
        self.assertEqual(mm_calls[0]["images"], [PNG_DATA_URL])
        self.assertEqual(mm_calls[0]["config"], cfg)
        self.assertIsNone(m_run.call_args.kwargs.get("on_event"))
        self.assertEqual(m_run.call_args.kwargs["engine"], "builtin")

        injected = calls[-1]["messages"][-1]["content"]
        self.assertIn("图里是曼城 vs 阿森纳", injected)
        self.assertIn("用户问题：看图", injected)

    def test_ai_chat_stream_vision_error_event(self):
        cfg = {"base_url": "http://127.0.0.1:9/v1", "model": "mock",
               "api_key": "k", "engine": "builtin", "rag_enabled": True}

        def boom(images, question="", config=None, on_event=None):
            raise multimodal.ImageError(
                "多模态图片理解已在模型配置中关闭（vision_enabled=false）")

        with mock.patch.object(llm_agent, "load_config", return_value=cfg), \
                mock.patch.object(web_server.agent_tools, "build_tools",
                                  return_value=([], {})), \
                mock.patch.object(multimodal, "process_images", side_effect=boom), \
                mock.patch.object(agent_graph, "run_chat") as m_run:
            status, raw, _ = self._raw("/api/ai/chat", {
                "messages": [{"role": "user", "content": "看图"}],
                "images": [PNG_DATA_URL]})
        self.assertEqual(status, 200)
        lines = [json.loads(x) for x in raw.strip().splitlines() if x.strip()]
        self.assertEqual(lines, [{
            "type": "error",
            "error": "多模态图片理解已在模型配置中关闭（vision_enabled=false）"}])
        m_run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
