# -*- coding: utf-8 -*-
"""multimodal.py 单元测试：data URL 校验、图片压缩、视觉模型转述、批量处理与消息注入。

不联网、不调用真实视觉模型：mock llm_agent.chat_completion 与 describe_image；
图片压缩相关断言仅在 Pillow 可用时执行。
"""

import base64
import io
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import llm_agent  # noqa: E402
import multimodal  # noqa: E402
import prompt_templates  # noqa: E402


PNG_DATA_URL = (
    "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ"
    "AAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def make_cfg(**kw):
    cfg = {"base_url": "http://127.0.0.1:9/v1", "model": "main-model",
           "vision_model": "vision-model", "api_key": "k",
           "temperature": 0.4, "max_tokens": 2000, "vision_enabled": True}
    cfg.update(kw)
    return cfg


def _url(mime, raw):
    return "data:%s;base64,%s" % (mime, base64.b64encode(raw).decode("ascii"))


class MultimodalTest(unittest.TestCase):
    def setUp(self):
        self.small_png_url = PNG_DATA_URL
        if multimodal.status()["pillow"]["ready"]:
            from PIL import Image
            buf = io.BytesIO()
            Image.new("RGBA", (2, 2), (200, 40, 40, 180)).save(buf, format="PNG")
            self.small_png_url = _url("image/png", buf.getvalue())

    # ---------------- 状态 ----------------
    def test_status(self):
        st = multimodal.status()
        self.assertTrue(st["ready"])
        self.assertEqual(st["maxImages"], 4)
        self.assertEqual(st["maxImageBytes"], 4 * 1024 * 1024)
        self.assertEqual(st["maxSide"], 1280)
        self.assertEqual(st["mime"],
                         ["image/png", "image/jpeg", "image/webp", "image/gif"])
        self.assertIn("视觉模型", st["engine"])
        self.assertIsInstance(st["pillow"], dict)
        for key in ("installed", "version", "ready"):
            self.assertIn(key, st["pillow"])
        self.assertIsInstance(st["compression"], bool)
        self.assertEqual(st["compression"], st["pillow"]["ready"])
        self.assertTrue(issubclass(multimodal.ImageError, ValueError))

    # ---------------- 校验 ----------------
    def test_parse_data_url_ok(self):
        out = multimodal.parse_data_url(self.small_png_url)
        self.assertEqual(out["mime"], "image/png")
        self.assertTrue(out["raw"].startswith(b"\x89PNG\r\n\x1a\n"))

        alias = multimodal.parse_data_url(
            _url("image/jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 8))
        self.assertEqual(alias["mime"], "image/jpeg")

        cases = [
            ("image/jpeg", b"\xff\xd8\xff\xe0" + b"\x00" * 4),
            ("image/gif", b"GIF89a" + b"\x00" * 4),
            ("image/gif", b"GIF87a" + b"\x00" * 4),
            ("image/webp", b"RIFF" + b"\x00" * 4 + b"WEBP" + b"\x00" * 4),
        ]
        for mime, raw in cases:
            r = multimodal.parse_data_url(_url(mime, raw))
            self.assertEqual(r["mime"], mime)
            self.assertEqual(r["raw"], raw)

        # 允许首尾空白与 base64 内换行
        b64 = self.small_png_url.split(",", 1)[1]
        wrapped = "\n data:image/png;base64," + b64[:20] + "\n" + b64[20:] + " \n"
        self.assertEqual(multimodal.parse_data_url(wrapped)["mime"], "image/png")

    def test_parse_data_url_invalid(self):
        cases = [
            (None, "字符串"),
            (123, "字符串"),
            ("", "图片数据为空"),
            ("   ", "图片数据为空"),
            ("hello", "图片格式不对"),
            ("data:image/png;base64,", "Base64 数据为空"),
            ("data:text/plain;base64,aGVsbG8=", "不支持的图片格式"),
            ("data:image/bmp;base64,Qk0=", "不支持的图片格式"),
            ("data:image/png;base64,@@@notbase64@@@", "Base64 数据无效"),
            ("data:image/png;base64,aGVsbG8=", "不一致"),
            (_url("image/jpeg", b"not-a-jpeg"), "不一致"),
            (_url("image/webp", b"RIFF" + b"\x00" * 4 + b"NOPE"), "不一致"),
        ]
        for bad, expect in cases:
            with self.assertRaises(multimodal.ImageError, msg=repr(bad)) as cm:
                multimodal.parse_data_url(bad)
            self.assertIn(expect, str(cm.exception))

    def test_parse_data_url_size_limits(self):
        with mock.patch.object(multimodal, "MAX_DATA_URL_CHARS", 10):
            with self.assertRaises(multimodal.ImageError) as cm:
                multimodal.parse_data_url(self.small_png_url)
        self.assertIn("图片数据过大", str(cm.exception))

        with mock.patch.object(multimodal, "MAX_IMAGE_BYTES", 4):
            with self.assertRaises(multimodal.ImageError) as cm:
                multimodal.parse_data_url(self.small_png_url)
        self.assertIn("单张图片超过", str(cm.exception))

    def test_validate_images(self):
        self.assertEqual(multimodal.validate_images(None), [])
        self.assertEqual(multimodal.validate_images([]), [])
        self.assertEqual(multimodal.validate_images([None, "", "   "]), [])
        self.assertEqual(multimodal.validate_images((self.small_png_url,)),
                         [self.small_png_url])

        with self.assertRaises(multimodal.ImageError) as cm:
            multimodal.validate_images("not-a-list")
        self.assertIn("数组", str(cm.exception))
        with self.assertRaises(multimodal.ImageError):
            multimodal.validate_images(5)

        with self.assertRaises(multimodal.ImageError) as cm:
            multimodal.validate_images([self.small_png_url] * 5)
        self.assertIn("一次最多上传 4 张图片", str(cm.exception))

        rows = multimodal.validate_images([None, self.small_png_url,
                                           self.small_png_url])
        self.assertEqual(rows, [self.small_png_url, self.small_png_url])

        with self.assertRaises(multimodal.ImageError) as cm:
            multimodal.validate_images([self.small_png_url, "not-a-data-url"])
        self.assertIn("图片格式不对", str(cm.exception))

    # ---------------- 压缩 ----------------
    def test_prepare_image_no_pillow_or_gif(self):
        with mock.patch.object(multimodal, "_pil_image", return_value=None):
            out = multimodal.prepare_image(self.small_png_url)
        self.assertFalse(out["compressed"])
        self.assertEqual(out["dataUrl"], self.small_png_url.strip())
        self.assertEqual(out["mime"], "image/png")
        self.assertEqual(out["width"], 0)
        self.assertEqual(out["height"], 0)
        self.assertGreater(out["bytes"], 0)

        gif_url = _url("image/gif", b"GIF89a" + b"\x00" * 16)
        gif = multimodal.prepare_image(gif_url)
        self.assertFalse(gif["compressed"])
        self.assertEqual(gif["mime"], "image/gif")
        self.assertEqual(gif["dataUrl"], gif_url)

    def test_prepare_image_small_and_large(self):
        out = multimodal.prepare_image(self.small_png_url)
        self.assertEqual(out["mime"], "image/png")
        self.assertFalse(out["compressed"])
        self.assertEqual(out["dataUrl"], self.small_png_url.strip())
        raw = base64.b64decode(self.small_png_url.split(",", 1)[1])
        self.assertEqual(out["bytes"], len(raw))
        if not multimodal.status()["pillow"]["ready"]:
            self.skipTest("未安装 Pillow，跳过缩放压缩断言")
        self.assertEqual((out["width"], out["height"]), (2, 2))
        self.assertEqual(out["format"], "png")

        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (1600, 8), (220, 30, 30)).save(buf, format="PNG")
        big_url = _url("image/png", buf.getvalue())
        big = multimodal.prepare_image(big_url)
        self.assertTrue(big["compressed"])
        self.assertEqual(big["mime"], "image/jpeg")
        self.assertEqual(big["format"], "jpeg")
        self.assertEqual(big["width"], 1280)
        self.assertLessEqual(big["height"], 8)
        self.assertTrue(big["dataUrl"].startswith("data:image/jpeg;base64,"))
        self.assertGreater(big["bytes"], 0)
        # 压缩后的 data URL 本身也能通过校验
        self.assertEqual(multimodal.parse_data_url(big["dataUrl"])["mime"],
                         "image/jpeg")

    # ---------------- 视觉转述 ----------------
    def test_describe_image_builds_multimodal_messages(self):
        cfg = make_cfg()
        captured = {}

        def fake_chat(messages, tools=None, config=None, allow_tools=True):
            captured["messages"] = messages
            captured["tools"] = tools
            captured["config"] = dict(config or {})
            captured["allow_tools"] = allow_tools
            return {"content": " 图片里是曼城 vs 阿森纳的赛程截图 ",
                    "model": "vision-model",
                    "usage": {"total_tokens": 12}}

        with mock.patch.object(llm_agent, "chat_completion", side_effect=fake_chat):
            out = multimodal.describe_image(self.small_png_url,
                                            question="帮我看看这图", config=cfg)
        self.assertTrue(out["ok"])
        self.assertEqual(out["description"], "图片里是曼城 vs 阿森纳的赛程截图")
        self.assertEqual(out["model"], "vision-model")
        self.assertEqual(out["usage"], {"total_tokens": 12})
        self.assertIsInstance(out["ms"], int)
        self.assertEqual(set(out["image"]),
                         {"width", "height", "bytes", "format", "compressed"})

        self.assertIsNone(captured["tools"])
        self.assertIs(captured["allow_tools"], False)
        vcfg = captured["config"]
        self.assertEqual(vcfg["model"], "vision-model")
        self.assertEqual(vcfg["temperature"], 0.2)
        self.assertEqual(vcfg["max_tokens"], 900)
        self.assertEqual(vcfg["base_url"], cfg["base_url"])
        # 不修改调用方传入的配置
        self.assertEqual(cfg["model"], "main-model")
        self.assertEqual(cfg["temperature"], 0.4)
        self.assertEqual(cfg["max_tokens"], 2000)

        msgs = captured["messages"]
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[0], {"role": "system",
                                   "content": prompt_templates.render("vision_system")})
        self.assertEqual(msgs[1]["role"], "user")
        parts = msgs[1]["content"]
        self.assertIsInstance(parts, list)
        self.assertEqual(parts[0]["type"], "text")
        self.assertIn("帮我看看这图", parts[0]["text"])
        self.assertEqual(parts[1]["type"], "image_url")
        self.assertTrue(parts[1]["image_url"]["url"].startswith(
            "data:image/png;base64,"))

    def test_describe_image_model_fallback_and_max_tokens(self):
        cfg = make_cfg(vision_model="", max_tokens=300)
        captured = {}

        def fake_chat(messages, tools=None, config=None, allow_tools=True):
            captured["config"] = dict(config or {})
            return {"content": "ok"}

        with mock.patch.object(llm_agent, "chat_completion", side_effect=fake_chat):
            out = multimodal.describe_image(self.small_png_url, config=cfg)
        self.assertEqual(out["model"], "main-model")
        self.assertEqual(captured["config"]["model"], "main-model")
        self.assertEqual(captured["config"]["max_tokens"], 300)
        self.assertFalse(out["image"]["compressed"])

        cfg_int = make_cfg(max_tokens=None)
        with mock.patch.object(llm_agent, "chat_completion", side_effect=fake_chat):
            multimodal.describe_image(self.small_png_url, config=cfg_int)
        self.assertEqual(captured["config"]["max_tokens"], 900)

    def test_describe_image_errors(self):
        with self.assertRaises(multimodal.ImageError) as cm:
            multimodal.describe_image(self.small_png_url,
                                      config=make_cfg(vision_model="", model=""))
        self.assertIn("未配置视觉模型名称", str(cm.exception))

        with self.assertRaises(multimodal.ImageError) as cm:
            multimodal.describe_image(self.small_png_url,
                                      config=make_cfg(vision_enabled=False))
        self.assertIn("多模态图片理解已在模型配置中关闭", str(cm.exception))

        def boom(*args, **kwargs):
            raise llm_agent.LLMError("接口超时（timeout）")

        with mock.patch.object(llm_agent, "chat_completion", side_effect=boom):
            with self.assertRaises(multimodal.ImageError) as cm:
                multimodal.describe_image(self.small_png_url, config=make_cfg())
        self.assertIn("图片视觉转述失败", str(cm.exception))
        self.assertIn("接口超时", str(cm.exception))

        with mock.patch.object(llm_agent, "chat_completion",
                               return_value={"content": "   "}):
            with self.assertRaises(multimodal.ImageError) as cm:
                multimodal.describe_image(self.small_png_url, config=make_cfg())
        self.assertIn("视觉模型返回空内容", str(cm.exception))

        with self.assertRaises(multimodal.ImageError):
            multimodal.describe_image("not-a-data-url", config=make_cfg())

    # ---------------- 批量处理 ----------------
    def test_process_images_empty(self):
        events = []
        out = multimodal.process_images([], question="看图", config=make_cfg(),
                                        on_event=events.append)
        self.assertEqual(out, {"enabled": False, "count": 0, "items": [],
                               "context": "", "model": "", "ms": 0, "error": ""})
        self.assertEqual(events, [])
        self.assertFalse(multimodal.process_images(None)["enabled"])
        with mock.patch.object(multimodal, "describe_image") as m_desc:
            out2 = multimodal.process_images([None, "   "], on_event=events.append)
        m_desc.assert_not_called()
        self.assertEqual(out2["count"], 0)
        self.assertEqual(events, [])

    def test_process_images_partial_failure(self):
        cfg = make_cfg()
        events = []
        calls = []

        def fake_describe(data_url, question="", config=None):
            calls.append({"url": data_url, "question": question, "config": config})
            if len(calls) == 1:
                return {"ok": True, "description": "图里是曼城 vs 阿森纳",
                        "model": "vision-model", "ms": 30, "usage": {},
                        "image": {"width": 2, "height": 2, "bytes": 10,
                                  "format": "png", "compressed": False}}
            raise multimodal.ImageError("视觉模型限流")

        with mock.patch.object(multimodal, "describe_image", side_effect=fake_describe):
            out = multimodal.process_images(
                [self.small_png_url, self.small_png_url],
                question="分析一下", config=cfg, on_event=events.append)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["question"], "分析一下")
        self.assertEqual(calls[0]["config"], cfg)
        self.assertEqual(calls[1]["question"], "分析一下")

        self.assertEqual(events[0], {"type": "vision_start", "count": 2,
                                     "model": "vision-model"})
        end = events[1]
        self.assertEqual(end["type"], "vision_end")
        self.assertEqual(end["count"], 2)
        self.assertEqual(end["ok"], 1)
        self.assertEqual(end["failed"], 1)
        self.assertEqual(end["model"], "vision-model")
        self.assertEqual(end["error"], "")
        self.assertIsInstance(end["ms"], int)
        self.assertEqual(len(end["items"]), 2)
        self.assertEqual(set(end["items"][0]),
                         {"index", "ok", "chars", "ms", "error"})
        self.assertTrue(end["items"][0]["ok"])
        self.assertEqual(end["items"][0]["index"], 1)
        self.assertEqual(end["items"][0]["chars"], len("图里是曼城 vs 阿森纳"))
        self.assertFalse(end["items"][1]["ok"])
        self.assertEqual(end["items"][1]["error"], "视觉模型限流")

        self.assertTrue(out["enabled"])
        self.assertEqual(out["count"], 2)
        self.assertEqual(out["model"], "vision-model")
        self.assertEqual(out["error"], "")
        self.assertEqual(len(out["items"]), 2)
        self.assertTrue(out["items"][0]["ok"])
        self.assertEqual(out["items"][0]["description"], "图里是曼城 vs 阿森纳")
        self.assertEqual(out["items"][0]["image"]["format"], "png")
        self.assertFalse(out["items"][1]["ok"])
        self.assertNotIn("image", out["items"][1])
        self.assertEqual(out["items"][1]["chars"], 0)

        ctx = out["context"]
        self.assertIn("【用户上传了 2 张图片", ctx)
        self.assertIn("【图片 1】图里是曼城 vs 阿森纳", ctx)
        self.assertIn("【图片 2】转述失败：视觉模型限流", ctx)
        self.assertIn("实时数据仍以本地工具返回为准", ctx)

    def test_process_images_all_failed_and_disabled(self):
        cfg = make_cfg()

        def fail_all(data_url, question="", config=None):
            raise multimodal.ImageError("第一张就失败")

        with mock.patch.object(multimodal, "describe_image", side_effect=fail_all):
            out = multimodal.process_images([self.small_png_url], config=cfg)
        self.assertEqual(out["error"], "第一张就失败")
        self.assertFalse(out["items"][0]["ok"])
        self.assertIn("转述失败：第一张就失败", out["context"])

        events = []
        with self.assertRaises(multimodal.ImageError) as cm:
            multimodal.process_images([self.small_png_url],
                                      config=make_cfg(vision_enabled=False),
                                      on_event=events.append)
        self.assertIn("已在模型配置中关闭", str(cm.exception))
        self.assertEqual(events, [])

    # ---------------- 消息注入 ----------------
    def test_inject_into_messages(self):
        ctx = "【用户上传了 1 张图片】\n【图片 1】曼城 vs 阿森纳"
        msgs = [{"role": "system", "content": "sys"},
                {"role": "assistant", "content": "上一轮回答"},
                {"role": "user", "content": "帮我看看这图"}]
        out = multimodal.inject_into_messages(msgs, ctx)
        self.assertEqual(len(out), 3)
        self.assertEqual(msgs[2]["content"], "帮我看看这图")      # 不修改原列表
        self.assertEqual(out[0], msgs[0])
        self.assertEqual(out[1], msgs[1])
        self.assertIsNot(out[2], msgs[2])
        self.assertEqual(out[2]["content"], ctx + "\n\n用户问题：帮我看看这图")

        # 多模态 content 数组：提取 text 片段
        out2 = multimodal.inject_into_messages([
            {"role": "user", "content": [
                {"type": "text", "text": "这张图"},
                {"type": "image_url", "image_url": {"url": "x"}},
            ]}], ctx)
        self.assertEqual(out2[0]["content"], ctx + "\n\n用户问题：这张图")

        # 空用户文本：只保留转述上下文
        out3 = multimodal.inject_into_messages([{"role": "user", "content": "   "}],
                                               ctx)
        self.assertEqual(out3[0]["content"], ctx)

        # 没有 user 消息：追加一条 user
        out4 = multimodal.inject_into_messages([{"role": "system", "content": "sys"}],
                                               ctx)
        self.assertEqual(len(out4), 2)
        self.assertEqual(out4[-1], {"role": "user", "content": ctx})

        # 空上下文：原样返回拷贝
        out5 = multimodal.inject_into_messages(msgs, "")
        self.assertEqual(out5, msgs)
        self.assertIsNot(out5, msgs)
        self.assertEqual(multimodal.inject_into_messages(None, ctx),
                         [{"role": "user", "content": ctx}])
        self.assertEqual(multimodal.inject_into_messages(msgs, None), msgs)


if __name__ == "__main__":
    unittest.main()
