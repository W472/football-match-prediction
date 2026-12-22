# -*- coding: utf-8 -*-
"""
=====================================================================
大模型接入 + Agent 工具调用循环（OpenAI 兼容接口）
---------------------------------------------------------------------
零第三方依赖：只用 urllib 调 /chat/completions。

Agent 循环（function calling）：
  LLM 思考 → 返回 tool_calls → 本地执行工具 → 结果回填 → 再思考 … → 最终回答
同一步返回的多个 tool_calls 会去重后并行执行（最多 4 并发），独立查询无需串行等待。
兼容 DeepSeek / 通义千问（DashScope 兼容模式）/ OpenAI / Kimi / 本地 Ollama 等。

配置：
  数据/大模型配置.json（API Key 只存本机，接口只返回掩码）；
  也可用环境变量覆盖：FOOTDAD_LLM_BASE_URL / FOOTDAD_LLM_API_KEY / FOOTDAD_LLM_MODEL
  （没有 FOOTDAD_ 时兜底 OPENAI_BASE_URL / OPENAI_API_KEY）。
=====================================================================
"""

import json
import math
import os
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
import urllib.error
import urllib.request
from datetime import datetime
from urllib.parse import urlparse

import prompt_templates

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "数据")
CONFIG_FILE = os.path.join(DATA_DIR, "大模型配置.json")
_LOCK = threading.RLock()

PRESETS = [
    {"id": "deepseek", "label": "DeepSeek",
     "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat"},
    {"id": "qwen", "label": "通义千问（DashScope 兼容模式）",
     "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
     "model": "qwen-plus"},
    {"id": "openai", "label": "OpenAI",
     "base_url": "https://api.openai.com/v1", "model": "gpt-4o-mini"},
    {"id": "moonshot", "label": "Kimi（Moonshot）",
     "base_url": "https://api.moonshot.cn/v1", "model": "moonshot-v1-8k"},
    {"id": "ollama", "label": "本地 Ollama",
     "base_url": "http://127.0.0.1:11434/v1", "model": "qwen2.5:7b"},
    {"id": "custom", "label": "自定义（OpenAI 兼容接口）",
     "base_url": "", "model": ""},
]
_PRESET_MAP = {p["id"]: p for p in PRESETS}

PROMPT_VERSION = "agent-v4"

# 系统提示词由 prompt_templates.py 集中管理（模板 agent_system，版本 v4）
DEFAULT_SYSTEM_PROMPT = prompt_templates.render("agent_system")

ENGINE_OPTIONS = [
    {"id": "auto", "label": "自动（优先 LangGraph，缺依赖回退内置）"},
    {"id": "langgraph", "label": "LangGraph 工作流（RAG → Agent）"},
    {"id": "autogen", "label": "LangGraph + AutoGen 审校智能体"},
    {"id": "builtin", "label": "经典工具循环（不依赖 LangGraph）"},
]
_ENGINE_IDS = {x["id"] for x in ENGINE_OPTIONS}

DEFAULT_CONFIG = {
    "preset": "deepseek",
    "base_url": "https://api.deepseek.com/v1",
    "api_key": "",
    "model": "deepseek-chat",
    "temperature": 0.4,
    "max_tokens": 1800,
    "max_steps": 6,
    "timeout": 90,
    "system_prompt": "",
    "engine": "auto",
    "rag_enabled": True,
    "vision_model": "",
    "vision_enabled": True,
}

MAX_TOOL_RESULT_CHARS = 14000


class LLMError(ValueError):
    """大模型调用相关错误（继承 ValueError，HTTP 层按 400 返回提示）。"""


# ---------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------
def _clamp_num(v, default, lo, hi):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(x):
        return default
    return max(lo, min(hi, x))


def _parse_bool(v, default=True):
    if isinstance(v, bool):
        return v
    if v is None:
        return default
    s = str(v).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off"):
        return False
    return default


def _norm_engine(v):
    e = str(v or "").strip().lower()
    return e if e in _ENGINE_IDS else "auto"


def _is_local_url(url):
    try:
        host = (urlparse(str(url or "")).hostname or "").lower()
    except Exception:
        return False
    return (host in ("localhost", "127.0.0.1", "::1", "0.0.0.0")
            or host.startswith("192.168.") or host.startswith("10.")
            or host.endswith(".local"))


def _mask_key(key):
    key = str(key or "").strip()
    if not key:
        return ""
    if len(key) <= 8:
        return key[:2] + "***"
    return key[:4] + "…" + key[-4:]


def _env_overrides():
    out = {}
    for env_key, cfg_key in (("FOOTDAD_LLM_BASE_URL", "base_url"),
                             ("FOOTDAD_LLM_MODEL", "model"),
                             ("FOOTDAD_LLM_API_KEY", "api_key")):
        val = os.environ.get(env_key)
        if val is not None and str(val).strip():
            out[cfg_key] = str(val).strip()
    if "base_url" not in out and os.environ.get("OPENAI_BASE_URL", "").strip():
        out["base_url"] = os.environ["OPENAI_BASE_URL"].strip()
    if "api_key" not in out and os.environ.get("OPENAI_API_KEY", "").strip():
        out["api_key"] = os.environ["OPENAI_API_KEY"].strip()
    return out


def load_config():
    """读配置（文件 + 默认值 + 环境变量覆盖），返回内部完整配置（含明文 key）。"""
    cfg = dict(DEFAULT_CONFIG)
    with _LOCK:
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8-sig") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                preset = str(raw.get("preset") or "").strip()
                if preset in _PRESET_MAP:
                    cfg["preset"] = preset
                if str(raw.get("base_url") or "").strip():
                    cfg["base_url"] = str(raw["base_url"]).strip()
                if raw.get("api_key") is not None:
                    cfg["api_key"] = str(raw["api_key"]).strip()
                if str(raw.get("model") or "").strip():
                    cfg["model"] = str(raw["model"]).strip()
                cfg["temperature"] = _clamp_num(raw.get("temperature"),
                                                DEFAULT_CONFIG["temperature"], 0.0, 2.0)
                cfg["max_tokens"] = int(_clamp_num(raw.get("max_tokens"),
                                                   DEFAULT_CONFIG["max_tokens"], 64, 8192))
                cfg["max_steps"] = int(_clamp_num(raw.get("max_steps"),
                                                  DEFAULT_CONFIG["max_steps"], 1, 12))
                cfg["timeout"] = int(_clamp_num(raw.get("timeout"),
                                                DEFAULT_CONFIG["timeout"], 10, 300))
                cfg["system_prompt"] = str(raw.get("system_prompt") or "")[:4000]
                eng = str(raw.get("engine") or "").strip().lower()
                if eng in _ENGINE_IDS:
                    cfg["engine"] = eng
                if raw.get("rag_enabled") is not None:
                    cfg["rag_enabled"] = _parse_bool(raw.get("rag_enabled"), True)
                if raw.get("vision_model") is not None:
                    cfg["vision_model"] = str(raw.get("vision_model") or "").strip()[:120]
                if raw.get("vision_enabled") is not None:
                    cfg["vision_enabled"] = _parse_bool(raw.get("vision_enabled"), True)
        except (OSError, ValueError):
            pass
    env = _env_overrides()
    for k, v in env.items():
        cfg[k] = v
    cfg["_env"] = sorted(env.keys())
    return cfg


def public_config():
    """给前端的配置视图：不返回完整 API Key，只给掩码与状态。"""
    cfg = load_config()
    env = set(cfg.get("_env") or [])
    key = cfg.get("api_key") or ""
    local = _is_local_url(cfg.get("base_url") or "")
    configured = bool(cfg.get("base_url") and cfg.get("model") and (key or local))
    return {
        "preset": cfg["preset"],
        "base_url": cfg["base_url"],
        "model": cfg["model"],
        "temperature": cfg["temperature"],
        "max_tokens": cfg["max_tokens"],
        "max_steps": cfg["max_steps"],
        "timeout": cfg["timeout"],
        "system_prompt": cfg["system_prompt"],
        "engine": cfg.get("engine", "auto"),
        "rag_enabled": bool(cfg.get("rag_enabled", True)),
        "vision_model": cfg.get("vision_model", ""),
        "vision_enabled": bool(cfg.get("vision_enabled", True)),
        "effective_vision_model": cfg.get("vision_model") or cfg.get("model", ""),
        "engine_options": [dict(x) for x in ENGINE_OPTIONS],
        "has_key": bool(key),
        "key_hint": _mask_key(key),
        "key_from_env": "api_key" in env,
        "base_url_from_env": "base_url" in env,
        "model_from_env": "model" in env,
        "configured": configured,
        "local_ok": local,
        "presets": [dict(p) for p in PRESETS],
        "default_system_prompt": DEFAULT_SYSTEM_PROMPT,
        "prompt_version": PROMPT_VERSION,
        "prompt_templates": prompt_templates.stats(),
        "config_file": "数据/大模型配置.json",
        "env_keys": ["FOOTDAD_LLM_BASE_URL", "FOOTDAD_LLM_API_KEY", "FOOTDAD_LLM_MODEL"],
    }


def save_config(req):
    """保存模型配置（api_key 留空保留旧值；clear_key=True 可清空）。"""
    if not isinstance(req, dict):
        raise ValueError("配置格式不对")
    cur = load_config()
    preset = str(req.get("preset") or cur.get("preset") or "custom").strip()
    if preset not in _PRESET_MAP:
        preset = "custom"
    base_url = str(req.get("base_url") if req.get("base_url") is not None
                   else (cur.get("base_url") or "")).strip()
    model = str(req.get("model") if req.get("model") is not None
                else (cur.get("model") or "")).strip()
    if preset != "custom":
        p = _PRESET_MAP[preset]
        if not base_url:
            base_url = p["base_url"]
        if not model:
            model = p["model"]
    if not base_url:
        raise ValueError("请填写 API 地址（base_url）")
    if not (base_url.startswith("http://") or base_url.startswith("https://")):
        raise ValueError("API 地址要以 http:// 或 https:// 开头")
    base_url = base_url.rstrip("/")
    if not model:
        raise ValueError("请填写模型名称")

    if req.get("clear_key"):
        api_key = ""
    else:
        new_key = req.get("api_key")
        api_key = str(new_key).strip() if new_key is not None else ""
        if not api_key:
            api_key = cur.get("api_key") or ""
    if len(api_key) > 400:
        raise ValueError("API Key 太长了")

    out = {
        "preset": preset,
        "base_url": base_url,
        "api_key": api_key,
        "model": model[:120],
        "temperature": round(_clamp_num(req.get("temperature"),
                                        cur.get("temperature", 0.4), 0.0, 2.0), 2),
        "max_tokens": int(_clamp_num(req.get("max_tokens"),
                                     cur.get("max_tokens", 1800), 64, 8192)),
        "max_steps": int(_clamp_num(req.get("max_steps"),
                                    cur.get("max_steps", 6), 1, 12)),
        "timeout": int(_clamp_num(req.get("timeout"),
                                  cur.get("timeout", 90), 10, 300)),
        "system_prompt": str(req.get("system_prompt")
                             if req.get("system_prompt") is not None
                             else (cur.get("system_prompt") or "")).strip()[:4000],
        "engine": _norm_engine(req.get("engine") if req.get("engine") is not None
                               else (cur.get("engine") or "auto")),
        "rag_enabled": _parse_bool(req.get("rag_enabled"),
                                   bool(cur.get("rag_enabled", True))),
        "vision_model": str(req.get("vision_model")
                             if req.get("vision_model") is not None
                             else (cur.get("vision_model") or "")).strip()[:120],
        "vision_enabled": _parse_bool(req.get("vision_enabled"),
                                      bool(cur.get("vision_enabled", True))),
    }
    with _LOCK:
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp = CONFIG_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
        os.replace(tmp, CONFIG_FILE)
        try:
            os.chmod(CONFIG_FILE, 0o600)
        except OSError:
            pass
    return public_config()


def ensure_ready(cfg=None):
    """检查配置是否可用，不可用时抛 LLMError（带中文操作提示）。"""
    cfg = cfg or load_config()
    if not cfg.get("base_url") or not cfg.get("model"):
        raise LLMError("还没配置大模型：请在「AI 助手」页展开「模型配置」填写 API 地址和模型名，"
                       "或设置环境变量 FOOTDAD_LLM_BASE_URL / FOOTDAD_LLM_MODEL")
    if not cfg.get("api_key") and not _is_local_url(cfg.get("base_url")):
        raise LLMError("还没填写大模型 API Key：请在「AI 助手」→「模型配置」里填写并保存"
                       "（本地 Ollama 等本机地址可以不填）")
    return cfg


# ---------------------------------------------------------------------
# OpenAI 兼容客户端
# ---------------------------------------------------------------------
def _endpoint(base_url):
    base = str(base_url or "").strip().rstrip("/")
    if not base:
        raise LLMError("API 地址为空")
    if base.lower().endswith("/chat/completions"):
        return base
    p = urlparse(base)
    if not p.path or p.path == "/":
        return base + "/v1/chat/completions"
    return base + "/chat/completions"


def _http_post_json(url, payload, headers, timeout):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    last_transient = None
    for attempt in range(2):
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
            try:
                return json.loads(raw)
            except ValueError:
                raise LLMError("模型接口返回的不是 JSON：%s"
                               % raw[:200].replace("\n", " "))
        except urllib.error.HTTPError as e:
            try:
                raw = e.read().decode("utf-8", "replace")
            except Exception:
                raw = ""
            detail = raw[:400]
            msg = ""
            try:
                j = json.loads(raw)
                if isinstance(j, dict):
                    err = j.get("error")
                    if isinstance(err, dict):
                        msg = str(err.get("message") or err.get("code") or "")
                    elif err:
                        msg = str(err)
                    if not msg:
                        msg = str(j.get("message") or "")
            except ValueError:
                pass
            info = (msg or detail).strip()
            code = e.code
            if attempt == 0 and code in (429, 500, 502, 503, 504):
                last_transient = (code, info)
                time.sleep(1.2)
                continue
            tail = ("接口提示：" + info) if info else ""
            if code == 401:
                raise LLMError("模型接口鉴权失败（401）：API Key 不对、过期或没有该模型权限。%s" % tail)
            if code == 403:
                raise LLMError("模型接口拒绝访问（403）：请检查 API Key 权限或账号状态。%s" % tail)
            if code == 404:
                raise LLMError("模型接口返回 404：API 地址不对（%s）或模型名不存在"
                               "（请确认 base_url 是否要带 /v1，或模型名是否写对）。" % url)
            if code == 429:
                raise LLMError("模型接口限流或额度不足（429）：请稍后再试。%s" % tail)
            extra = ""
            if code == 400 and any(k in (info + " " + raw).lower()
                                   for k in ("tool", "function")):
                extra = ("（当前模型或接口可能不支持工具调用 function calling，"
                         "请换支持 tools 的模型，例如 deepseek-chat / qwen-plus / gpt-4o-mini）")
            raise LLMError("模型接口报错（%d）%s：%s" % (code, extra, info or "请求被拒绝"))
        except (socket.timeout, TimeoutError):
            raise LLMError("调用大模型超时（超过 %s 秒）：模型可能排队或网络较慢，"
                           "请稍后重试，或调小最大步数 / 换更快的模型" % timeout)
        except urllib.error.URLError as e:
            reason = getattr(e, "reason", e)
            if isinstance(reason, (socket.timeout, TimeoutError)) or "timed out" in str(reason).lower():
                raise LLMError("调用大模型超时（超过 %s 秒）：请检查网络或换更快的模型" % timeout)
            raise LLMError("连接大模型接口失败：%s（请检查 API 地址 %s 和网络/代理）"
                           % (str(reason)[:160], url))
        except OSError as e:
            raise LLMError("连接大模型接口失败：%s" % str(e)[:160])
    if last_transient:
        raise LLMError("模型接口暂时不可用（%d）：%s"
                       % (last_transient[0], last_transient[1] or "服务繁忙"))
    raise LLMError("调用大模型失败")


def chat_completion(messages, tools=None, config=None, allow_tools=True, timeout=None):
    """调一次 /chat/completions（非流式），返回规范化的 message + toolCalls。"""
    cfg = ensure_ready(config or load_config())
    url = _endpoint(cfg["base_url"])
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "FootballConsole/1.0 (llm_agent)",
    }
    if cfg.get("api_key"):
        headers["Authorization"] = "Bearer " + cfg["api_key"]
    payload = {
        "model": cfg["model"],
        "messages": messages,
        "temperature": float(cfg.get("temperature", 0.4)),
        "max_tokens": int(cfg.get("max_tokens", 1800)),
        "stream": False,
    }
    if allow_tools and tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    use_timeout = int(timeout or cfg.get("timeout") or 90)
    data = _http_post_json(url, payload, headers, use_timeout)
    if not isinstance(data, dict):
        raise LLMError("模型接口返回格式异常（不是 JSON 对象）")
    if data.get("error"):
        err = data["error"]
        emsg = err.get("message") if isinstance(err, dict) else str(err)
        raise LLMError("模型接口报错：%s" % (emsg or "未知错误"))
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise LLMError("模型接口返回格式异常（缺少 choices）")
    msg = (choices[0] or {}).get("message") or {}
    if not isinstance(msg, dict):
        msg = {}
    content = msg.get("content")
    if isinstance(content, list):
        parts = []
        for it in content:
            if isinstance(it, dict):
                parts.append(str(it.get("text") or it.get("content") or ""))
            else:
                parts.append(str(it))
        content = "".join(parts)
    content = "" if content is None else str(content)
    calls = []
    raw_calls = msg.get("tool_calls") or []
    if isinstance(raw_calls, list):
        for i, tc in enumerate(raw_calls):
            if not isinstance(tc, dict):
                continue
            fn = tc.get("function") or {}
            if not isinstance(fn, dict):
                fn = {}
            name = str(fn.get("name") or tc.get("name") or "").strip()
            if not name:
                continue
            raw_args = fn.get("arguments")
            if raw_args is None:
                raw_args = tc.get("arguments")
            if isinstance(raw_args, (dict, list)):
                args_str = json.dumps(raw_args, ensure_ascii=False)
            elif raw_args is None or str(raw_args).strip() == "":
                args_str = "{}"
            else:
                args_str = str(raw_args)
            cid = str(tc.get("id") or "").strip() or (
                "call_%d_%d" % (i, int(time.time() * 1000) % 100000))
            calls.append({"id": cid, "name": name, "arguments": args_str})
    reasoning = msg.get("reasoning_content") or msg.get("reasoning") or ""
    return {
        "content": content,
        "toolCalls": calls,
        "reasoning": reasoning if isinstance(reasoning, str) else "",
        "usage": data.get("usage") if isinstance(data.get("usage"), dict) else {},
        "model": str(data.get("model") or cfg["model"]),
        "finishReason": (choices[0] or {}).get("finish_reason"),
    }


# ---------------------------------------------------------------------
# Agent 循环
# ---------------------------------------------------------------------
def _add_usage(total, usage):
    if not isinstance(usage, dict):
        return
    for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
        v = usage.get(k)
        if isinstance(v, (int, float)):
            total[k] = int(total.get(k, 0) + v)


def _clean_messages(user_messages):
    out = []
    if not isinstance(user_messages, list):
        return out
    for m in user_messages:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        if role not in ("user", "assistant"):
            continue
        content = m.get("content")
        if isinstance(content, list):
            content = "".join(str(x.get("text") or "") if isinstance(x, dict)
                              else str(x) for x in content)
        content = str(content or "").strip()
        if not content:
            continue
        if len(content) > 8000:
            content = content[:8000] + "…"
        out.append({"role": role, "content": content})
    out = out[-20:]
    while out and out[0]["role"] != "user":
        out.pop(0)
    return out


def _plan_prompt(plan):
    """把编排层的意图 / 分析计划格式化为系统提示词里的一段引导文本。"""
    if not isinstance(plan, dict):
        return ""
    label = str(plan.get("label") or plan.get("intent") or "").strip()
    steps = [str(x).strip() for x in (plan.get("steps") or []) if str(x).strip()][:6]
    tools = [str(x).strip() for x in (plan.get("tools") or []) if str(x).strip()]
    if not label and not steps and not tools:
        return ""
    lines = []
    if label:
        lines.append("意图：" + label)
    if tools:
        lines.append("建议工具：" + "、".join(tools))
    for i, s in enumerate(steps, 1):
        lines.append("%d. %s" % (i, s))
    return prompt_templates.render("plan_hint", {"lines": "\n".join(lines)})


def _sys_prompt(cfg, context, extra_system=None):
    base = (cfg.get("system_prompt") or "").strip() or DEFAULT_SYSTEM_PROMPT
    now = datetime.now()
    weekday = "周" + "一二三四五六日"[now.weekday()]
    extras = ["", "——",
              "当前时间：%s（%s）" % (now.strftime("%Y-%m-%d %H:%M"), weekday)]
    bits = []
    if isinstance(context, dict):
        for key, label in (("dataFile", "当前数据源"),
                           ("home", "页面当前主队"),
                           ("away", "页面当前客队"),
                           ("tab", "页面标签")):
            v = context.get(key)
            if v:
                bits.append("%s：%s" % (label, str(v)[:80]))
    if bits:
        extras.append("用户界面上下文（仅供参考，实际数据以工具返回为准）：" + "；".join(bits))
    plan_txt = _plan_prompt(cfg.get("_plan"))
    if plan_txt:
        extras.append(plan_txt)
    if str(extra_system or "").strip():
        extras.append("【补充资料 / 工作流要求】\n" + str(extra_system).strip())
    return base + "\n" + "\n".join(extras)


def run_agent(user_messages, tool_specs, registry, on_event=None,
              config=None, context=None, extra_system=None):
    """Agent 主循环：多步工具调用，直到模型给出最终回答或达到步数上限。

    on_event 收到的事件（NDJSON 一行一个）：
      {"type":"llm_start","step":1,"maxSteps":6}
      {"type":"tool_start","step":1,"id":"...","name":"analyze_match","arguments":"{...}"}
      {"type":"tool_end","step":1,"id":"...","name":"...","ok":true,"ms":123,"error":"","preview":"..."}
      {"type":"final","content":"...","steps":1,"trace":[...],"usage":{...},"model":"..."}
      出错由调用方捕获 LLMError 后自行发 {"type":"error","error":"..."}

    同一步内的多个 tool_calls 去重后并行执行（线程池最多 4 并发），
    tool_start 先全部广播，tool_end / trace 按模型返回顺序回填。
    """
    cfg = ensure_ready(config or load_config())
    history = _clean_messages(user_messages)
    if not history:
        raise LLMError("对话内容不能为空")
    specs = list(tool_specs or [])
    reg = dict(registry or {})
    max_steps = int(_clamp_num(cfg.get("max_steps"), 6, 1, 12))
    working = [{"role": "system", "content": _sys_prompt(cfg, context, extra_system)}] + history
    trace = []
    usage_total = {}
    model_name = cfg.get("model") or ""

    def emit(ev):
        if on_event:
            try:
                on_event(ev)
            except Exception:
                pass

    for step in range(1, max_steps + 1):
        emit({"type": "llm_start", "step": step, "maxSteps": max_steps})
        res = chat_completion(working, tools=specs if reg else None,
                              config=cfg, allow_tools=bool(specs and reg))
        model_name = res.get("model") or model_name
        _add_usage(usage_total, res.get("usage"))
        calls = res.get("toolCalls") or []
        if not calls:
            content = (res.get("content") or "").strip() or "（模型没有返回文本内容）"
            result = {"content": content, "steps": step, "trace": trace,
                      "usage": usage_total, "model": model_name,
                      "maxSteps": max_steps}
            emit({"type": "final", "content": content, "steps": step,
                  "trace": trace, "usage": usage_total, "model": model_name})
            return result

        assistant = {"role": "assistant", "content": res.get("content") or ""}
        assistant["tool_calls"] = [
            {"id": c["id"], "type": "function",
             "function": {"name": c["name"], "arguments": c["arguments"]}}
            for c in calls
        ]
        working.append(assistant)

        def exec_call(call):
            """执行单个工具调用（工作线程内运行，不触碰共享状态），返回 (ok, err, obj, ms)。"""
            name = call["name"]
            raw_args = call["arguments"] or "{}"
            t0 = time.time()
            ok = True
            err_msg = ""
            result_obj = None
            args_obj = {}
            try:
                parsed = json.loads(raw_args) if raw_args.strip() else {}
                if not isinstance(parsed, dict):
                    raise ValueError("工具参数必须是 JSON 对象")
                args_obj = parsed
            except Exception as e:
                ok = False
                err_msg = "参数解析失败：%s" % str(e)[:200]
                result_obj = {"error": err_msg}
            if ok:
                fn = reg.get(name)
                if fn is None:
                    ok = False
                    err_msg = "未知工具：%s" % name
                    result_obj = {"error": err_msg}
                else:
                    try:
                        result_obj = fn(args_obj)
                    except Exception as e:
                        ok = False
                        err_msg = str(e).strip()[:400] or e.__class__.__name__
                        result_obj = {"error": err_msg}
            ms = int(round((time.time() - t0) * 1000))
            return ok, err_msg, result_obj, ms

        # 同一步的多个 tool_calls 通常相互独立（例如同时查积分榜、球员榜、情报）：
        # 先广播全部 tool_start，再去重并用线程池并行执行（最多 4 并发），
        # trace / tool 消息仍按模型返回顺序回填，事件协议保持不变。
        for c in calls:
            emit({"type": "tool_start", "step": step, "id": c["id"],
                  "name": c["name"], "arguments": (c["arguments"] or "{}")[:500]})
        pending = []
        seen_sig = set()
        for c in calls:
            sig = (c["name"], (c["arguments"] or "{}").strip())
            if sig not in seen_sig:
                seen_sig.add(sig)
                pending.append((sig, c))
        results = {}
        if len(pending) == 1:
            sig0, c0 = pending[0]
            results[sig0] = exec_call(c0)
        elif pending:
            with ThreadPoolExecutor(max_workers=min(4, len(pending))) as pool:
                futs = {sig: pool.submit(exec_call, c0) for sig, c0 in pending}
                for sig, fut in futs.items():
                    try:
                        results[sig] = fut.result()
                    except Exception as e:
                        msg = str(e).strip()[:200] or e.__class__.__name__
                        results[sig] = (False, msg, {"error": msg}, 0)

        for c in calls:
            name = c["name"]
            raw_args = c["arguments"] or "{}"
            sig = (name, raw_args.strip())
            ok, err_msg, result_obj, ms = results.get(
                sig, (False, "工具执行异常", {"error": "工具执行异常"}, 0))
            try:
                serialized = json.dumps(result_obj, ensure_ascii=False, default=str)
            except Exception:
                serialized = json.dumps({"result": str(result_obj)}, ensure_ascii=False)
            if len(serialized) > MAX_TOOL_RESULT_CHARS:
                serialized = serialized[:MAX_TOOL_RESULT_CHARS] + "…（结果过长已截断）"
            preview = (serialized if len(serialized) <= 700
                       else serialized[:700] + "…")
            trace.append({"step": step, "name": name, "arguments": raw_args[:500],
                          "ok": ok, "ms": ms, "error": err_msg if not ok else "",
                          "preview": preview})
            emit({"type": "tool_end", "step": step, "id": c["id"], "name": name,
                  "ok": ok, "ms": ms, "error": err_msg if not ok else "",
                  "preview": preview})
            working.append({"role": "tool", "tool_call_id": c["id"],
                            "name": name, "content": serialized})

    # 工具步数用尽：追加一次无工具的强制收尾
    emit({"type": "llm_start", "step": max_steps + 1, "maxSteps": max_steps,
          "finalizing": True})
    working.append({
        "role": "user",
        "content": ("（系统提示）工具调用次数已达上限 %d 步。请不要再调用工具，"
                    "直接根据上面已有的工具结果用中文给出最终回答；信息不全的地方如实说明。"
                    % max_steps),
    })
    try:
        res = chat_completion(working, tools=None, config=cfg, allow_tools=False)
    except LLMError as e:
        raise LLMError("工具已调用 %d 步仍未收尾，最后总结失败：%s" % (max_steps, e))
    model_name = res.get("model") or model_name
    _add_usage(usage_total, res.get("usage"))
    content = (res.get("content") or "").strip() or (
        "已达到最大工具步数（%d 步），模型没有给出最终结论；可以调大「模型配置」里的最大步数再试。"
        % max_steps)
    result = {"content": content, "steps": max_steps, "trace": trace,
              "usage": usage_total, "model": model_name, "maxSteps": max_steps,
              "truncated": True}
    emit({"type": "final", "content": content, "steps": max_steps,
          "trace": trace, "usage": usage_total, "model": model_name,
          "truncated": True})
    return result


def test_connection(req=None):
    """用一次最小请求测试连接（表单当前值可临时覆盖，不落盘）。"""
    req = req if isinstance(req, dict) else {}
    cfg = load_config()
    if req.get("base_url"):
        cfg["base_url"] = str(req.get("base_url")).strip().rstrip("/")
    if req.get("model"):
        cfg["model"] = str(req.get("model")).strip()
    if req.get("api_key"):
        cfg["api_key"] = str(req.get("api_key")).strip()
    if req.get("clear_key"):
        cfg["api_key"] = ""
    ensure_ready(cfg)
    t0 = time.time()
    res = chat_completion(
        [{"role": "user", "content": "请只回复两个字母：OK"}],
        tools=None, config=cfg, allow_tools=False,
        timeout=min(int(cfg.get("timeout") or 90), 30))
    latency = int(round((time.time() - t0) * 1000))
    reply = (res.get("content") or "").strip().replace("\n", " ")[:160]
    return {"ok": True, "model": res.get("model") or cfg["model"],
            "reply": reply or "（模型返回了空内容，接口可用）",
            "latencyMs": latency}
