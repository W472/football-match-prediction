# -*- coding: utf-8 -*-
"""web_server HTTP 层单元测试：知识库 / AI 状态 / 配置 / 对话接口的路由与错误映射。

不联网、不写真实数据：在 127.0.0.1 临时端口启动服务，mock 底层模块函数。
"""

import json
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
import llm_agent  # noqa: E402
import web_server  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
