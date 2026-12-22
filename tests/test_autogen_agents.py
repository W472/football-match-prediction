# -*- coding: utf-8 -*-
"""autogen_agents.py 单元测试：提示词组装、失败回退、真实 AutoGen 路径（本机 mock OpenAI）。

真实路径只连接 127.0.0.1 上临时启动的 mock HTTP 服务，不访问外网。
若未安装 autogen 可选依赖则自动跳过真实路径测试。
"""

import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import autogen_agents  # noqa: E402


class _FakeOpenAIHandler(BaseHTTPRequestHandler):
    """最小 OpenAI 兼容 /chat/completions mock 服务。"""

    requests = []

    def log_message(self, fmt, *args):
        pass

    def _send(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def do_GET(self):
        self._send({"object": "list", "data": [{"id": "mock-model", "object": "model"}]})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8", "replace") if length else ""
        try:
            payload = json.loads(raw) if raw else {}
        except ValueError:
            payload = {}
        type(self).requests.append({"path": self.path, "payload": payload})
        self._send({
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "created": 1700000000,
            "model": payload.get("model") or "mock-model",
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": "这是审校后的回答"},
                "finish_reason": "stop",
            }],
            "usage": {"prompt_tokens": 10, "completion_tokens": 6, "total_tokens": 16},
        })


class AutogenAgentsTest(unittest.TestCase):
    def test_openai_base_url(self):
        self.assertEqual(autogen_agents._openai_base_url("https://api.deepseek.com/v1/"),
                         "https://api.deepseek.com/v1")
        self.assertEqual(
            autogen_agents._openai_base_url("https://x.com/v1/chat/completions"),
            "https://x.com/v1")
        self.assertEqual(autogen_agents._openai_base_url(""), "")
        self.assertEqual(autogen_agents._openai_base_url(None), "")

    def test_status_shape(self):
        st = autogen_agents.status()
        for key in ("installed", "ready", "version", "framework", "error"):
            self.assertIn(key, st)
        self.assertIsInstance(st["installed"], bool)
        self.assertIsInstance(st["ready"], bool)
        self.assertIsInstance(st["framework"], str)

    def test_model_info(self):
        info = autogen_agents._model_info()
        self.assertIs(info["vision"], False)
        self.assertIs(info["function_calling"], True)
        self.assertEqual(info["family"], "unknown")

    def test_trace_evidence(self):
        self.assertEqual(autogen_agents._trace_evidence([]),
                         "（本轮没有调用本地工具）")
        trace = [
            {"name": "analyze_match", "ok": True,
             "arguments": '{"home": "A"}', "preview": '{"prob": 0.5}'},
            {"name": "get_team", "ok": False,
             "arguments": "{}", "preview": "error"},
            "bad-item",
        ]
        out = autogen_agents._trace_evidence(trace)
        self.assertIn("工具 analyze_match（成功）", out)
        self.assertIn('参数：{"home": "A"}', out)
        self.assertIn('结果：{"prob": 0.5}', out)
        self.assertIn("工具 get_team（失败）", out)

    def test_trace_evidence_preview_and_total_truncated(self):
        one = autogen_agents._trace_evidence([
            {"name": "t", "ok": True, "arguments": "{}", "preview": "x" * 2000},
        ])
        self.assertIn("x" * 1100 + "…", one)
        self.assertNotIn("x" * 1101, one)
        many = [{"name": "t%d" % i, "ok": True, "arguments": "{}",
                 "preview": "y" * 2000} for i in range(20)]
        out = autogen_agents._trace_evidence(many)
        self.assertLessEqual(len(out), autogen_agents.MAX_EVIDENCE_CHARS)
        self.assertIn("工具 t0", out)
        self.assertNotIn("工具 t19", out)

    def test_build_prompt(self):
        no_kb = autogen_agents._build_prompt("问题Q", "草稿D", "证据E", "")
        self.assertIn("【用户问题】\n问题Q", no_kb)
        self.assertIn("【本地工具证据（唯一实时数据来源）】\n证据E", no_kb)
        self.assertIn("【待审校草稿】\n草稿D", no_kb)
        self.assertIn("【审校要求】", no_kb)
        self.assertNotIn("【知识库资料", no_kb)

        with_kb = autogen_agents._build_prompt("问题Q", "草稿D", "证据E", "知识K")
        self.assertIn("【知识库资料（方法论/口径参考）】\n知识K", with_kb)

    def test_build_prompt_with_plan(self):
        plan = {"intent": "match_analysis", "label": "比赛建模分析",
                "steps": ["确认对阵", "调用 analyze_match", "给出结论"],
                "tools": ["analyze_match", "get_match_intel"]}
        out = autogen_agents._build_prompt("q", "d", "e", "", plan=plan)
        self.assertIn("【本轮分析计划与关注点】", out)
        self.assertIn("意图：比赛建模分析", out)
        self.assertIn("建议工具：analyze_match、get_match_intel", out)
        self.assertIn("1. 确认对阵", out)
        self.assertLess(out.index("【本轮分析计划与关注点】"),
                        out.index("【待审校草稿】"))
        plain = autogen_agents._build_prompt("q", "d", "e", "")
        self.assertNotIn("【本轮分析计划与关注点】", plain)
        self.assertEqual(autogen_agents._plan_lines(None), "")
        self.assertEqual(autogen_agents._plan_lines({}), "")

    def test_review_answer_passes_plan(self):
        plan = {"intent": "match_analysis", "label": "比赛建模分析",
                "steps": ["确认对阵"], "tools": ["analyze_match"]}
        ready = {"ready": True, "error": ""}
        with mock.patch.object(autogen_agents, "status", return_value=ready), \
                mock.patch.object(autogen_agents, "_run_autogen_task",
                                  return_value="修订稿") as m_task:
            out = autogen_agents.review_answer("问题", "草稿",
                                               config={"model": "m1"}, plan=plan)
        self.assertTrue(out["ok"])
        task = m_task.call_args[0][2]
        self.assertIn("【本轮分析计划与关注点】", task)
        self.assertIn("比赛建模分析", task)

    def test_review_answer_empty_draft(self):
        out = autogen_agents.review_answer("q", "   ", config={"model": "m1"})
        self.assertFalse(out["ok"])
        self.assertEqual(out["answer"], "")
        self.assertFalse(out["changed"])
        self.assertEqual(out["error"], "草稿为空，无需审校")
        self.assertEqual(out["model"], "m1")

    def test_review_answer_without_autogen_deps(self):
        with mock.patch.object(autogen_agents, "status",
                               return_value={"ready": False, "error": "ImportError: missing"}):
            out = autogen_agents.review_answer("q", "草稿", config={"model": "m1"})
        self.assertFalse(out["ok"])
        self.assertEqual(out["answer"], "草稿")
        self.assertFalse(out["changed"])
        self.assertIn("missing", out["error"])
        self.assertEqual(out["model"], "m1")
        self.assertIsInstance(out["ms"], int)

    def test_review_answer_success_and_changed(self):
        ready = {"ready": True, "error": ""}
        with mock.patch.object(autogen_agents, "status", return_value=ready), \
                mock.patch.object(autogen_agents, "_run_autogen_task",
                                  return_value="修订后的回答") as m_task:
            out = autogen_agents.review_answer("问题", "原草稿", trace=[], kb_context="",
                                               config={"model": "m1"})
        self.assertTrue(out["ok"])
        self.assertEqual(out["answer"], "修订后的回答")
        self.assertTrue(out["changed"])
        self.assertEqual(out["model"], "m1")
        self.assertEqual(out["error"], "")
        m_task.assert_called_once()
        args = m_task.call_args[0]
        self.assertEqual(args[0], {"model": "m1"})
        self.assertEqual(args[1], autogen_agents.REVIEW_SYSTEM_MESSAGE)
        self.assertIn("原草稿", args[2])

    def test_review_answer_whitespace_unchanged(self):
        ready = {"ready": True, "error": ""}
        with mock.patch.object(autogen_agents, "status", return_value=ready), \
                mock.patch.object(autogen_agents, "_run_autogen_task",
                                  return_value="草稿  回答\n内容"):
            out = autogen_agents.review_answer("问题", "草稿 回答 内容", config={"model": "m1"})
        self.assertTrue(out["ok"])
        self.assertFalse(out["changed"])
        self.assertEqual(out["answer"], "草稿  回答\n内容")

    def test_review_answer_empty_output_falls_back(self):
        ready = {"ready": True, "error": ""}
        with mock.patch.object(autogen_agents, "status", return_value=ready), \
                mock.patch.object(autogen_agents, "_run_autogen_task", return_value="   "):
            out = autogen_agents.review_answer("问题", "原草稿", config={"model": "m1"})
        self.assertFalse(out["ok"])
        self.assertEqual(out["answer"], "原草稿")
        self.assertFalse(out["changed"])
        self.assertIn("空内容", out["error"])

    def test_review_answer_exception_falls_back(self):
        ready = {"ready": True, "error": ""}
        with mock.patch.object(autogen_agents, "status", return_value=ready), \
                mock.patch.object(autogen_agents, "_run_autogen_task",
                                  side_effect=RuntimeError("连接失败\n详细信息")):
            out = autogen_agents.review_answer("问题", "原草稿", config={"model": "m1"})
        self.assertFalse(out["ok"])
        self.assertEqual(out["answer"], "原草稿")
        self.assertFalse(out["changed"])
        self.assertEqual(out["error"], "连接失败 详细信息")

    def test_review_answer_sends_prompt(self):
        ready = {"ready": True, "error": ""}
        trace = [{"name": "analyze_match", "ok": True,
                  "arguments": '{"home": "A", "away": "B"}',
                  "preview": '{"prob": 0.5}'}]
        with mock.patch.object(autogen_agents, "status", return_value=ready), \
                mock.patch.object(autogen_agents, "_run_autogen_task",
                                  return_value="修订稿") as m_task:
            autogen_agents.review_answer("主队胜率？", "初稿", trace=trace,
                                         kb_context="知识片段K", config={"model": "m2"})
        task = m_task.call_args[0][2]
        self.assertIn("主队胜率？", task)
        self.assertIn("初稿", task)
        self.assertIn("知识片段K", task)
        self.assertIn("analyze_match", task)
        self.assertIn("知识库资料", task)
        self.assertIn("【审校要求】", task)

    def test_real_autogen_review_with_mock_openai_server(self):
        if not autogen_agents.status().get("ready"):
            self.skipTest("autogen 可选依赖未安装")
        _FakeOpenAIHandler.requests = []
        server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeOpenAIHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        old_env = {k: os.environ.get(k) for k in ("NO_PROXY", "no_proxy")}
        try:
            os.environ["NO_PROXY"] = "127.0.0.1,localhost"
            os.environ["no_proxy"] = "127.0.0.1,localhost"
            cfg = {
                "base_url": "http://127.0.0.1:%d/v1" % port,
                "api_key": "test-key",
                "model": "mock-model",
                "max_tokens": 512,
                "timeout": 20,
            }
            out = autogen_agents.review_answer(
                "公平赔率怎么算？", "草稿回答",
                trace=[{"name": "search_knowledge_base", "ok": True,
                        "arguments": '{"query": "公平赔率"}',
                        "preview": '{"count": 1}'}],
                kb_context="[知识库资料 1] 《模型与概率口径》", config=cfg)
            self.assertTrue(out["ok"], out.get("error"))
            self.assertEqual(out["answer"], "这是审校后的回答")
            self.assertTrue(out["changed"])
            self.assertEqual(out["model"], "mock-model")
            self.assertEqual(out["error"], "")
            self.assertTrue(_FakeOpenAIHandler.requests)
            req = _FakeOpenAIHandler.requests[-1]
            self.assertTrue(req["path"].endswith("/chat/completions"))
            payload = req["payload"]
            self.assertEqual(payload.get("model"), "mock-model")
            msgs = payload.get("messages") or []
            roles = [m.get("role") for m in msgs]
            self.assertIn("system", roles)
            self.assertIn("user", roles)
            joined = "\n".join(str(m.get("content") or "") for m in msgs)
            self.assertIn("公平赔率怎么算？", joined)
            self.assertIn("草稿回答", joined)
            self.assertIn("模型与概率口径", joined)
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
