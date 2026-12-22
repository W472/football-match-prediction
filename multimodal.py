# -*- coding: utf-8 -*-
"""
=====================================================================
多模态图片理解模块
---------------------------------------------------------------------
处理用户上传的足球相关图片（赛程截图 / 比分 / 赔率单 / 积分榜 /
阵容图等），把视觉内容转述为文本注入 Agent 对话：

  1. 校验：只接受 data URL（PNG / JPEG / WEBP / GIF），限制单张大小与数量，
     解码后校验 Base64 与文件魔数，拒绝伪造格式；
  2. 压缩：可选依赖 Pillow（缺失自动跳过）——最长边超过 1280 或体积过大时
     缩放并转 JPEG 重新编码，降低视觉模型调用成本；
  3. 视觉转述：用 OpenAI 兼容多模态消息（image_url content part）调用
     配置的视觉模型（cfg.vision_model，留空则复用主模型），提示词来自
     prompt_templates 的 vision_system / vision_caption / vision_injection；
  4. 批量处理：process_images() 逐张转述、汇总事件（vision_start / vision_end）、
     单张失败不阻塞其余图片，最终把转述文本注入用户消息。

所有能力均通过 llm_agent.chat_completion 调用，不引入额外网络依赖；
模型配置中 vision_enabled=false 时可关闭图片理解。
=====================================================================
"""

import base64
import binascii
import importlib.metadata
import io
import re
import time

import llm_agent
import prompt_templates

MAX_IMAGES = 4
MAX_IMAGE_BYTES = 4 * 1024 * 1024          # 解码后单张上限 4MB
MAX_DATA_URL_CHARS = 6 * 1024 * 1024       # data URL 字符串长度保护
MAX_SIDE = 1280                            # 压缩后最长边
JPEG_QUALITY = 82
COMPRESS_OVER_BYTES = 1500 * 1024          # 超过约 1.5MB 也触发压缩
ALLOWED_MIMES = ("image/png", "image/jpeg", "image/webp", "image/gif")
_MIME_ALIAS = {"image/jpg": "image/jpeg", "image/pjpeg": "image/jpeg"}
_DATA_URL_RE = re.compile(r"^data:([A-Za-z0-9.+-]+/[A-Za-z0-9.+-]+);base64,(.*)$", re.S)


class ImageError(ValueError):
    """图片校验或视觉理解失败（ValueError 子类，HTTP 层按 400 处理）。"""


def _pil_image():
    try:
        from PIL import Image  # type: ignore
        return Image
    except Exception:
        return None


def _pillow_version():
    for name in ("pillow", "Pillow"):
        try:
            return importlib.metadata.version(name)
        except Exception:
            continue
    return ""


def status():
    """多模态能力状态（供 /api/ai/status 能力栈展示，不联网）。"""
    Image = _pil_image()
    ver = _pillow_version()
    return {
        "ready": True,
        "engine": "OpenAI 兼容视觉模型（image_url 多模态消息）",
        "mime": list(ALLOWED_MIMES),
        "maxImages": MAX_IMAGES,
        "maxImageBytes": MAX_IMAGE_BYTES,
        "maxSide": MAX_SIDE,
        "pillow": {"installed": bool(ver), "version": ver, "ready": Image is not None},
        "compression": Image is not None,
    }


# ---------------------------------------------------------------------
# 校验 / 压缩
# ---------------------------------------------------------------------
def _magic_ok(mime, raw):
    if mime == "image/png":
        return raw.startswith(b"\x89PNG\r\n\x1a\n")
    if mime == "image/jpeg":
        return raw.startswith(b"\xff\xd8\xff")
    if mime == "image/gif":
        return raw.startswith(b"GIF87a") or raw.startswith(b"GIF89a")
    if mime == "image/webp":
        return raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"
    return False


def parse_data_url(data_url):
    """解析并校验 data URL，返回 {mime, raw}；不合法抛 ImageError。"""
    if not isinstance(data_url, str):
        raise ImageError("图片格式不对：需要 data:image/...;base64,... 形式的字符串")
    s = data_url.strip()
    if not s:
        raise ImageError("图片数据为空")
    if len(s) > MAX_DATA_URL_CHARS:
        raise ImageError("图片数据过大（上限约 4MB），请压缩后再上传")
    m = _DATA_URL_RE.match(s)
    if not m:
        raise ImageError("图片格式不对：需要 data:image/...;base64,... 形式的数据")
    mime = m.group(1).strip().lower()
    mime = _MIME_ALIAS.get(mime, mime)
    if mime not in ALLOWED_MIMES:
        raise ImageError("不支持的图片格式：%s（仅支持 PNG / JPEG / WEBP / GIF）" % mime)
    payload = re.sub(r"\s+", "", m.group(2))
    if not payload:
        raise ImageError("图片 Base64 数据为空")
    try:
        raw = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError):
        raise ImageError("图片 Base64 数据无效")
    if not raw:
        raise ImageError("图片数据为空")
    if len(raw) > MAX_IMAGE_BYTES:
        raise ImageError("单张图片超过 %dMB 上限，请压缩后再上传"
                         % (MAX_IMAGE_BYTES // (1024 * 1024)))
    if not _magic_ok(mime, raw):
        raise ImageError("图片内容与声明的格式（%s）不一致，可能不是有效图片" % mime)
    return {"mime": mime, "raw": raw}


def _data_url(mime, raw):
    return "data:%s;base64,%s" % (mime, base64.b64encode(raw).decode("ascii"))


def prepare_image(data_url, max_side=MAX_SIDE):
    """校验图片并在 Pillow 可用时按需压缩，返回可发送给视觉模型的结果。

    返回 {dataUrl, mime, bytes, width, height, format, compressed}。
    """
    parsed = parse_data_url(data_url)
    mime, raw = parsed["mime"], parsed["raw"]
    out = {
        "dataUrl": data_url.strip(),
        "mime": mime,
        "format": mime.split("/", 1)[-1],
        "bytes": len(raw),
        "width": 0,
        "height": 0,
        "compressed": False,
    }
    Image = _pil_image()
    if Image is None or mime == "image/gif":
        return out
    try:
        with Image.open(io.BytesIO(raw)) as im:
            w, h = im.size
            out["width"], out["height"] = int(w), int(h)
            if max(w, h) <= max_side and len(raw) <= COMPRESS_OVER_BYTES:
                return out
            im.load()
            if im.mode in ("RGBA", "LA", "P"):
                rgba = im.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.split()[-1])
                work = bg
            elif im.mode != "RGB":
                work = im.convert("RGB")
            else:
                work = im.copy()
            if max(work.size) > max_side:
                work.thumbnail((max_side, max_side), Image.LANCZOS)
            buf = io.BytesIO()
            work.save(buf, format="JPEG", quality=JPEG_QUALITY, optimize=True)
            new_raw = buf.getvalue()
            if len(new_raw) >= len(raw) and max(w, h) <= max_side:
                return out
            out.update({
                "dataUrl": _data_url("image/jpeg", new_raw),
                "mime": "image/jpeg",
                "format": "jpeg",
                "bytes": len(new_raw),
                "width": int(work.size[0]),
                "height": int(work.size[1]),
                "compressed": True,
            })
    except Exception:
        # Pillow 解析失败不阻塞：保留原始 data URL，由视觉模型侧判断
        return out
    return out


def validate_images(images):
    """快速校验图片列表（数量 + 格式），返回原始 data URL 列表；不调用模型。"""
    if images is None:
        return []
    if not isinstance(images, (list, tuple)):
        raise ImageError("images 必须是图片 data URL 数组")
    rows = [x for x in images if x is not None and str(x).strip()]
    if len(rows) > MAX_IMAGES:
        raise ImageError("一次最多上传 %d 张图片" % MAX_IMAGES)
    for raw in rows:
        parse_data_url(raw)
    return list(rows)


# ---------------------------------------------------------------------
# 视觉模型转述
# ---------------------------------------------------------------------
def describe_image(data_url, question="", config=None):
    """调用视觉模型转述单张图片，返回 {ok, description, model, ms, usage, image}。"""
    cfg = dict(config or llm_agent.load_config())
    if cfg.get("vision_enabled") is False:
        raise ImageError("多模态图片理解已在模型配置中关闭（vision_enabled=false）")
    model = str(cfg.get("vision_model") or cfg.get("model") or "").strip()
    if not model:
        raise ImageError("未配置视觉模型名称（请在模型配置里填写视觉模型或主模型）")
    prepared = prepare_image(data_url)
    t0 = time.time()
    vcfg = dict(cfg)
    vcfg["model"] = model
    vcfg["temperature"] = 0.2
    try:
        vcfg["max_tokens"] = min(int(cfg.get("max_tokens") or 900), 900)
    except (TypeError, ValueError):
        vcfg["max_tokens"] = 900
    messages = [
        {"role": "system", "content": prompt_templates.render("vision_system")},
        {"role": "user", "content": [
            {"type": "text",
             "text": prompt_templates.render("vision_caption", {
                 "question": str(question or "").strip() or "（无）"})},
            {"type": "image_url", "image_url": {"url": prepared["dataUrl"]}},
        ]},
    ]
    try:
        res = llm_agent.chat_completion(messages, tools=None, config=vcfg,
                                        allow_tools=False)
    except llm_agent.LLMError as e:
        raise ImageError("图片视觉转述失败：%s" % str(e)[:300])
    desc = str((res or {}).get("content") or "").strip()
    if not desc:
        raise ImageError("视觉模型返回空内容，无法转述图片")
    return {
        "ok": True,
        "description": desc,
        "model": str((res or {}).get("model") or model),
        "ms": int(round((time.time() - t0) * 1000)),
        "usage": (res or {}).get("usage") if isinstance((res or {}).get("usage"), dict) else {},
        "image": {k: prepared.get(k) for k in
                  ("width", "height", "bytes", "format", "compressed")},
    }


def process_images(images, question="", config=None, on_event=None):
    """批量校验 + 视觉转述 + 拼装注入上下文；无图片返回 count=0。

    on_event 会收到 vision_start 与 vision_end 事件（NDJSON 流式展示用）。
    """
    rows = validate_images(images)
    if not rows:
        return {"enabled": False, "count": 0, "items": [], "context": "",
                "model": "", "ms": 0, "error": ""}
    cfg = dict(config or llm_agent.load_config())
    if cfg.get("vision_enabled") is False:
        raise ImageError("多模态图片理解已在模型配置中关闭（vision_enabled=false）")
    model = str(cfg.get("vision_model") or cfg.get("model") or "").strip()

    def emit(ev):
        if on_event:
            try:
                on_event(ev)
            except Exception:
                pass

    t0 = time.time()
    emit({"type": "vision_start", "count": len(rows), "model": model})
    items = []
    descs = []
    for i, raw in enumerate(rows, 1):
        ti = time.time()
        try:
            out = describe_image(raw, question=question, config=cfg)
            desc = out["description"]
            items.append({
                "index": i, "ok": True, "description": desc,
                "chars": len(desc), "model": out["model"],
                "ms": out["ms"], "error": "", "image": out.get("image") or {},
            })
            descs.append("【图片 %d】%s" % (i, desc))
        except Exception as e:
            msg = str(e).strip().replace("\n", " ")[:300] or e.__class__.__name__
            items.append({
                "index": i, "ok": False, "description": "", "chars": 0,
                "model": model, "ms": int(round((time.time() - ti) * 1000)),
                "error": msg,
            })
            descs.append("【图片 %d】转述失败：%s" % (i, msg))
    ms = int(round((time.time() - t0) * 1000))
    ok_count = sum(1 for x in items if x["ok"])
    err = "" if ok_count else (items[0]["error"] if items else "")
    context = prompt_templates.render("vision_injection", {
        "count": len(rows),
        "descriptions": "\n".join(descs),
    })
    emit({
        "type": "vision_end",
        "count": len(rows),
        "ok": ok_count,
        "failed": len(rows) - ok_count,
        "model": model,
        "ms": ms,
        "error": err,
        "items": [{k: it.get(k) for k in ("index", "ok", "chars", "ms", "error")}
                  for it in items],
    })
    return {
        "enabled": True,
        "count": len(rows),
        "items": items,
        "context": context,
        "model": model,
        "ms": ms,
        "error": err,
    }


def inject_into_messages(messages, context):
    """把视觉转述上下文注入最后一条 user 消息（不修改原列表对象）。"""
    ctx = str(context or "").strip()
    msgs = []
    for m in (messages or []):
        if isinstance(m, dict):
            msgs.append(dict(m))
    if not ctx:
        return msgs
    for i in range(len(msgs) - 1, -1, -1):
        if msgs[i].get("role") != "user":
            continue
        content = msgs[i].get("content")
        if isinstance(content, list):
            text = "".join(str(x.get("text") or "") if isinstance(x, dict)
                           else str(x) for x in content)
        else:
            text = str(content or "")
        text = text.strip()
        msgs[i]["content"] = (ctx + ("\n\n用户问题：" + text if text else "")).strip()
        return msgs
    msgs.append({"role": "user", "content": ctx})
    return msgs


if __name__ == "__main__":
    import json
    print(json.dumps(status(), ensure_ascii=False, indent=2))
