# -*- coding: utf-8 -*-
"""
=====================================================================
AI 编排层：意图规划 + LangGraph 工作流 + RAG 检索 + AutoGen 审校 + 质量自检
---------------------------------------------------------------------
流程节点：
  plan      —— 轻量意图识别与分析计划（关键词 / 页面上下文，毫秒级）
  retrieve  —— RAG 知识库检索（knowledge_base.build_context），拼装引用上下文
  agent     —— 复用 llm_agent.run_agent 的多步 function calling 工具循环（并行工具）
  review    —— 可选：AutoGen 审校智能体核对证据并输出最终回答
  quality   —— 回答质量自检（工具依据 / 引用 / 风险提示，只提示不改写）

引擎：
  auto      —— 有 langgraph 则走 LangGraph，否则回退标准库顺序流程
  langgraph —— 强制 LangGraph StateGraph（缺依赖时报错）
  autogen   —— LangGraph + AutoGen 审校（缺依赖时报错）
  builtin   —— 标准库顺序流程（RAG 仍可用）

事件（NDJSON）：
  workflow_start / plan / rag_start / rag_end / review_start / review_end / quality；
  llm_start / tool_start / tool_end / final / error 与旧接口保持兼容。
=====================================================================
"""

import importlib.metadata
import re
import time
from typing import TypedDict

import agent_tools
import ai_glossary
import autogen_agents
import knowledge_base
import langchain_bridge
import llm_agent
import multimodal
import prompt_templates

try:
    from langgraph.graph import StateGraph, START, END  # type: ignore
    _LANGGRAPH_IMPORT_ERROR = ""
    _HAS_LANGGRAPH = True
except Exception as _e:  # pragma: no cover - 依赖缺失时的兜底
    StateGraph = START = END = None  # type: ignore
    _LANGGRAPH_IMPORT_ERROR = "%s: %s" % (_e.__class__.__name__, str(_e)[:180])
    _HAS_LANGGRAPH = False


class ChatState(TypedDict, total=False):
    messages: list
    query: str
    context: dict
    config: dict
    engine: str
    requested_engine: str
    rag_enabled: bool
    rag: dict
    kb_context: str
    extra_system: str
    agent_result: dict
    answer: str
    trace: list
    review: dict
    plan: dict


# ---------------------------------------------------------------------
# 能力状态 / 引擎解析
# ---------------------------------------------------------------------
def _version(*names):
    for name in names:
        try:
            return importlib.metadata.version(name)
        except Exception:
            continue
    return ""


def langgraph_status():
    err = _LANGGRAPH_IMPORT_ERROR
    if _HAS_LANGGRAPH:
        try:
            from langgraph.graph import StateGraph as _SG  # noqa: F401
        except Exception as e:  # pragma: no cover
            err = "%s: %s" % (e.__class__.__name__, str(e)[:180])
            return {"installed": bool(_version("langgraph")), "ready": False,
                    "version": _version("langgraph"), "error": err}
        return {"installed": True, "ready": True, "version": _version("langgraph"),
                "error": ""}
    return {"installed": bool(_version("langgraph")), "ready": False,
            "version": _version("langgraph"), "error": err}


def stack_status():
    lg = langgraph_status()
    # light=True：不触发 AutoGen 重型 import（启动时由 prewarm 后台预热）
    ag = autogen_agents.status(light=True)
    try:
        kb = knowledge_base.status(light=True)
        rag = {
            "ready": True,
            "docs": kb.get("docs", 0),
            "chunks": kb.get("chunks", 0),
            "builtAt": kb.get("builtAt", ""),
            "stale": bool(kb.get("stale")),
            "rerank": kb.get("rerank", ""),
        }
    except Exception as e:
        rag = {"ready": False, "error": "%s: %s" % (e.__class__.__name__, str(e)[:180])}
    default_engine = "langgraph" if lg.get("ready") else "builtin"
    lc = langchain_bridge.status(light=True)
    try:
        mm = multimodal.status()
    except Exception as e:
        mm = {"ready": False, "error": "%s: %s" % (e.__class__.__name__, str(e)[:180])}
    try:
        pt = prompt_templates.stats()
    except Exception as e:
        pt = {"version": "", "total": 0, "categories": [],
              "error": "%s: %s" % (e.__class__.__name__, str(e)[:180])}
    try:
        gl = ai_glossary.stats()
    except Exception as e:
        gl = {"total": 0, "categories": [],
              "error": "%s: %s" % (e.__class__.__name__, str(e)[:180])}
    return {
        "langgraph": lg,
        "autogen": ag,
        "rag": rag,
        "langchain": lc,
        "multimodal": mm,
        "prompts": {
            "libraryVersion": pt.get("version", ""),
            "promptVersion": llm_agent.PROMPT_VERSION,
            "templates": pt.get("total", 0),
            "chars": pt.get("chars", 0),
            "estimatedTokens": pt.get("estimatedTokens", 0),
            "categories": pt.get("categories", []),
        },
        "glossary": {
            "total": gl.get("total", 0),
            "categories": gl.get("categories", []),
            "tool": "explain_ai_term",
        },
        "tools": len(agent_tools.tool_names()),
        "intents": len(_INTENT_RULES) + 1,
        "default_engine": default_engine,
        "engines": [dict(x) for x in llm_agent.ENGINE_OPTIONS],
        "architecture": ("LangGraph(StateGraph) plan→retrieve(LangChain Runnable + BM25F RAG)"
                         "→agent(15 tools, parallel)→[review(AutoGen)] + quality check"
                         " + prompt templates + multimodal"),
    }


def resolve_engine(requested, config=None):
    raw = str(requested if requested is not None
              else ((config or {}).get("engine") or "auto")).strip().lower()
    if raw not in {x["id"] for x in llm_agent.ENGINE_OPTIONS}:
        raw = "auto"
    if raw == "auto":
        return "langgraph" if langgraph_status().get("ready") else "builtin"
    if raw == "langgraph":
        st = langgraph_status()
        if not st.get("ready"):
            raise llm_agent.LLMError(
                "当前选择了 LangGraph 引擎，但未安装或无法加载 langgraph：%s。"
                "请运行 pip install -r requirements.txt，或把编排引擎切换为「自动 / 经典循环」。"
                % (st.get("error") or "未安装"))
        return "langgraph"
    if raw == "autogen":
        st = autogen_agents.status()
        if not st.get("ready"):
            raise llm_agent.LLMError(
                "当前选择了 AutoGen 审校模式，但 AutoGen 可选依赖不可用：%s。"
                "请运行 pip install -r requirements.txt，或切换回 LangGraph / 经典循环。"
                % (st.get("error") or "未安装"))
        return "autogen"
    return "builtin"


# ---------------------------------------------------------------------
# 意图识别 / 分析计划（轻量规则，不调用外部模型）
# ---------------------------------------------------------------------
# 规则按优先级从上到下匹配：先匹配到的规则生效。
# 关键词全部小写；regex 用于处理 “vs” 这类需要边界判断的信号。
_INTENT_RULES = [
    {
        "id": "ai_glossary",
        "label": "AI 名词解释",
        "keywords": ("提示词", "系统提示词", "提示词工程", "少样本", "思维链",
                     "大语言模型", "名词解释", "ai术语", "ai 术语", "ai名词", "ai 名词",
                     "ai概念", "ai 概念", "术语库", "多模态", "视觉语言模型", "图像转述",
                     "向量数据库", "向量表示", "语义检索", "文档切分", "重排序", "引用溯源",
                     "函数调用", "工具调用", "工具使用", "智能体", "多智能体", "工作流图",
                     "聊天提示词模板", "输出解析器", "光学字符识别", "模型微调", "模型量化",
                     "过拟合", "时间前向回测", "期望校准误差", "数据漂移", "不确定性量化",
                     "护栏", "可观测性", "检索增强", "什么是rag", "rag是什么", "rag 是什么"),
        "regex": (r"(?i)(?<![a-z])(rag|prompt|agent|langchain|langchain-core|lcel|runnable|"
                  r"langgraph|autogen|embedding|token|transformer|llm|lora|rlhf|vlm|ocr|"
                  r"few-shot|react)(?![a-z])"),
        "tools": ["explain_ai_term", "search_knowledge_base"],
        "rag": True,
        "steps": [
            "调用 explain_ai_term 查询本地 AI 术语库，获取定义、详细说明与本系统应用",
            "需要更多背景或口径时用 search_knowledge_base 检索知识库「AI 名词解释与术语表」",
            "用通俗中文解释概念，结合本系统的真实实现举例，并给出相关术语延伸",
        ],
    },
    {
        "id": "model_drift",
        "label": "模型漂移监控",
        "keywords": ("漂移", "模型健康", "模型监控", "性能下降", "模型退化",
                     "概念漂移", "数据分布", "健康检查", "模型失效"),
        "tools": ["get_model_drift", "get_model_benchmark"],
        "rag": True,
        "steps": [
            "调用 get_model_drift 检查数据时效、分布偏移、性能与校准漂移",
            "如发现告警，解读严重级别与可能原因",
            "给出是否需要补数据或复核模型参数的建议",
        ],
    },
    {
        "id": "model_benchmark",
        "label": "模型统计评测",
        "keywords": ("显著性", "置信区间", "可信区间", "bootstrap", "diebold",
                     "dm 检验", "dm检验", "统计检验", "统计显著", "模型卡",
                     "model card", "误差范围", "不确定性", "可靠度", "ece",
                     "p 值", "p值", "统计上"),
        "tools": ["get_model_benchmark", "get_data_overview"],
        "rag": True,
        "steps": [
            "确认当前数据源与模型口径",
            "调用 get_model_benchmark 获取 95% 置信区间、Diebold-Mariano 检验与校准指标",
            "用通俗语言解读显著性、误差范围与可靠度，说明模型边界",
        ],
    },
    {
        "id": "model_performance",
        "label": "模型回测评估",
        "keywords": ("回测", "准确率", "命中率", "对数损失", "logloss", "brier",
                     "校准", "模型表现", "准不准", "预测效果", "模型评估",
                     "历史表现", "模型性能"),
        "tools": ["get_model_performance", "get_data_overview"],
        "rag": True,
        "steps": [
            "确认当前数据源与模型口径",
            "调用 get_model_performance 获取时间前向回测指标",
            "解读胜平负 / 大小球 / 双方进球命中率、对数损失与概率校准，说明模型边界",
        ],
    },
    {
        "id": "match_intel",
        "label": "赛前情报与伤停",
        "keywords": ("伤停", "伤病", "伤员", "停赛", "首发", "首发名单", "阵容",
                     "裁判", "球场", "红牌", "点球", "赛前情报", "情报"),
        "tools": ["get_match_intel", "analyze_match"],
        "rag": False,
        "steps": [
            "确认对阵双方与赛事",
            "调用 get_match_intel 获取伤停 / 首发 / 球场 / 裁判与比赛事件",
            "如有需要，把伤停影响折算为修正系数交给 analyze_match 重新计算",
            "汇总关键情报与对概率的影响",
        ],
    },
    {
        "id": "players",
        "label": "球员榜单",
        "keywords": ("射手榜", "进球榜", "助攻榜", "评分榜", "球员榜", "球员",
                     "金靴", "场均评分", "射手", "助攻"),
        "tools": ["get_player_stats"],
        "rag": False,
        "steps": [
            "确认联赛与榜单类型（进球 / 助攻 / 场均评分）",
            "调用 get_player_stats 获取榜单与数据更新时间",
            "结合榜单数据给出简要解读",
        ],
    },
    {
        "id": "standings",
        "label": "联赛积分榜",
        "keywords": ("积分榜", "积分排名", "联赛排名", "联赛榜", "排第几", "多少分"),
        "tools": ["get_standings"],
        "rag": False,
        "steps": [
            "确认联赛名称",
            "调用 get_standings 获取按真实比分统计的积分榜",
            "指出前列格局、近期状态与关键分差",
        ],
    },
    {
        "id": "fixtures",
        "label": "对阵表与赛程",
        "keywords": ("对阵表", "赛程", "赛程表", "接下来", "未来比赛", "近期比赛"),
        "tools": ["list_fixtures"],
        "rag": False,
        "steps": [
            "调用 list_fixtures 读取用户录入的对阵表",
            "按日期整理接下来值得关注的比赛",
            "需要时可挑一场调用 analyze_match 深入分析",
        ],
    },
    {
        "id": "team_compare",
        "label": "两队横向对比",
        "keywords": ("对比", "比较", "谁更强", "谁更厉害", "谁厉害", "横比", "较量"),
        "tools": ["compare_teams"],
        "rag": True,
        "steps": [
            "确认两队准确队名",
            "调用 compare_teams 比较实力指数、近期状态与历史交锋",
            "需要主客场或中立场胜负概率时再用 analyze_match",
            "给出对比结论与依据",
        ],
    },
    {
        "id": "data_overview",
        "label": "数据与系统概览",
        "keywords": ("概览", "数据库", "多少场", "多少支", "多少球队", "系统状态",
                     "数据情况", "覆盖哪些", "数据源", "系统有哪些功能"),
        "tools": ["get_data_overview"],
        "rag": False,
        "steps": [
            "调用 get_data_overview 读取数据库规模、数据集与系统状态",
            "整理数据范围、可用工具与当前训练状态",
        ],
    },
    {
        "id": "match_analysis",
        "label": "比赛建模分析",
        "keywords": ("对阵", "这场", "此役", "预测", "胜平负", "大小球", "让球",
                     "半全场", "比分", "怎么看", "怎么分析", "分析一下", "解读"),
        "regex": r"(?i)(?<![a-z])vs(?![a-z])",
        "tools": ["analyze_match", "get_match_intel", "get_team"],
        "rag": True,
        "steps": [
            "确认对阵双方与是否中立场",
            "调用 analyze_match 获取胜平负 / 比分 / 总进球 / 让球 / 半全场概率与公平赔率",
            "需要伤停 / 首发时调用 get_match_intel，并用修正系数重算",
            "综合关键依据、风险点给出参考倾向",
        ],
    },
    {
        "id": "knowledge",
        "label": "模型口径 / 使用说明",
        "keywords": ("怎么算", "怎么计算", "如何计算", "计算口径", "口径", "换算",
                     "原理", "为什么", "是什么", "什么意思", "含义", "规则",
                     "怎么理解", "怎么用", "使用说明", "返还率", "抽水",
                     "双泊松", "公式", "区别", "差异", "公平赔率", "模型",
                     "市场专家", "融合层", "联赛强度", "可信度", "知识库", "rag"),
        "tools": ["search_knowledge_base"],
        "rag": True,
        "steps": [
            "检索本地知识库中与问题相关的口径 / 方法论资料",
            "必要时调用工具核验实时数据",
            "按 [来源: 文档标题] 标注引用并给出简洁解释",
        ],
    },
    {
        "id": "team_profile",
        "label": "球队档案与状态",
        "keywords": ("球队", "实力", "战绩", "档案", "状态", "近况", "最近",
                     "主客场", "进球数", "失球数"),
        "tools": ["get_team"],
        "rag": False,
        "steps": [
            "确认球队准确队名",
            "调用 get_team 获取攻防指数、战绩、近期状态与主客场拆分",
            "总结优势、隐患与数据可信度",
        ],
    },
]
_GENERAL_PLAN = {
    "id": "general",
    "label": "通用问答",
    "keywords": (),
    "tools": ["get_data_overview", "search_knowledge_base"],
    "rag": True,
    "steps": [
        "判断问题是否需要本地工具或知识库支持",
        "需要实时数据时调用对应本地工具，概念问题检索知识库",
        "用中文给出简洁回答并说明不确定之处",
    ],
}
_RULE_BY_ID = {r["id"]: r for r in _INTENT_RULES}
_RULE_BY_ID["general"] = _GENERAL_PLAN
_MATCH_CTX_HINTS = ("当前", "本场", "这场", "分析", "解读", "预测", "怎么", "状态")


def _plan_from_rule(rule, source, confidence):
    return {
        "intent": rule["id"],
        "label": rule["label"],
        "steps": list(rule["steps"]),
        "tools": list(rule["tools"]),
        "useRag": bool(rule.get("rag", False)),
        "source": source,
        "confidence": confidence,
    }


def build_plan(query, context=None):
    """根据用户问题与页面上下文生成轻量分析计划（规则匹配，不调用外部模型）。

    返回 {"intent", "label", "steps", "tools", "useRag", "source", "confidence"}；
    计划只作为提示词 / 审校关注点 / 质量校验与前端展示的引导，模型仍可自主选择工具。
    """
    q = str(query or "").strip()
    ql = q.lower()
    ctx = context if isinstance(context, dict) else {}
    if q:
        for rule in _INTENT_RULES:
            hit = next((kw for kw in rule["keywords"] if kw in ql), None)
            if not hit and rule.get("regex"):
                try:
                    if re.search(rule["regex"], q):
                        hit = "regex"
                except re.error:
                    hit = None
            if hit:
                return _plan_from_rule(rule, "rule", 0.9)
        if ctx.get("home") and ctx.get("away") and any(k in ql for k in _MATCH_CTX_HINTS):
            return _plan_from_rule(_RULE_BY_ID["match_analysis"], "context", 0.6)
    return _plan_from_rule(_GENERAL_PLAN, "fallback", 0.3)


def classify_intent(query, context=None):
    """返回意图 ID（见 build_plan 的 intent 字段）。"""
    return build_plan(query, context).get("intent") or "general"


# ---------------------------------------------------------------------
# RAG / 工作流节点
# ---------------------------------------------------------------------
def _latest_query(history):
    user_msgs = [m.get("content") or "" for m in history if m.get("role") == "user"]
    if not user_msgs:
        return ""
    q = str(user_msgs[-1]).strip()
    if len(q) < 12 and len(user_msgs) > 1:
        q = (str(user_msgs[-2]).strip() + " " + q).strip()
    return q[:1200]


def _public_rag(rag):
    """去掉长正文，仅保留给前端/结果展示的摘要。"""
    if not isinstance(rag, dict):
        return {}
    hits = []
    for h in rag.get("hits") or []:
        hits.append({
            "doc": h.get("doc") or "",
            "title": h.get("title") or "",
            "heading": h.get("heading") or "",
            "score": h.get("score"),
            "snippet": h.get("snippet") or "",
        })
    return {
        "enabled": bool(rag.get("enabled")),
        "query": rag.get("query") or "",
        "hits": hits,
        "citations": rag.get("citations") or [],
        "ms": rag.get("ms", 0),
        "error": rag.get("error") or "",
    }


KB_EXTRA_RULE = prompt_templates.render("kb_context_rule")

# 需要真实工具数据的意图：未调用工具 / 工具失败时质量自检给出提示
_DATA_INTENTS = {"match_analysis", "match_intel", "team_profile", "team_compare",
                 "standings", "players", "fixtures", "model_performance",
                 "model_benchmark", "model_drift", "data_overview"}
_CITATION_RE = re.compile(r"\[来源\s*[:：]")
_RISK_WORDS = ("概率事件", "没有稳赢", "不构成投注建议", "不构成建议", "风险",
               "仅供参考", "不能保证", "无稳赢", "不保证", "理性看待")


def _quality_check(answer, trace, rag=None, review=None, plan=None, truncated=False):
    """回答质量自检（只返回检查结果供前端提示，不改写回答）。"""
    text = str(answer or "").strip()
    plan = plan if isinstance(plan, dict) else {}
    intent = str(plan.get("intent") or "general")
    rag = rag if isinstance(rag, dict) else {}
    trace = [t for t in (trace or []) if isinstance(t, dict)]
    ok_calls = [t for t in trace if t.get("ok")]
    failed = [t for t in trace if t.get("ok") is False]
    checks = {
        "hasAnswer": bool(text),
        "hasToolCall": bool(trace),
        "hasToolSuccess": bool(ok_calls),
        "toolFailures": len(failed),
        "hasCitation": bool(_CITATION_RE.search(text)),
        "hasRiskNote": any(w in text for w in _RISK_WORDS),
        "ragHit": bool(rag.get("enabled") and (rag.get("hits") or [])),
        "truncated": bool(truncated),
    }
    issues = []
    score = 100
    if not checks["hasAnswer"]:
        issues.append({"level": "error", "code": "empty_answer",
                       "message": "回答内容为空"})
        score -= 60
    if intent in _DATA_INTENTS and not checks["hasToolCall"]:
        issues.append({"level": "warn", "code": "no_tool",
                       "message": "数据类问题未调用本地工具，结论可能缺少真实数据支撑"})
        score -= 20
    elif failed:
        issues.append({"level": "warn", "code": "tool_failed",
                       "message": "%d 个本地工具调用失败，注意是否已如实说明" % len(failed)})
        score -= min(15, 5 * len(failed))
    if intent == "knowledge" and text and not checks["hasCitation"]:
        issues.append({"level": "info", "code": "no_citation",
                       "message": "知识 / 口径类回答未标注 [来源: 文档标题]"})
        score -= 8
    if intent == "match_analysis" and text and not checks["hasRiskNote"]:
        issues.append({"level": "info", "code": "no_risk_note",
                       "message": "比赛解读未包含风险提示（概率事件 / 不构成投注建议）"})
        score -= 8
    if checks["truncated"]:
        issues.append({"level": "info", "code": "truncated",
                       "message": "达到最大工具步数，回答为强制收尾总结"})
        score -= 5
    if isinstance(review, dict) and review.get("engine") and not review.get("ok"):
        issues.append({"level": "info", "code": "review_failed",
                       "message": "AutoGen 审校未完成，已回退草稿"})
        score -= 5
    score = max(0, min(100, int(score)))
    return {
        "ok": (not any(x["level"] == "error" for x in issues)) and score >= 60,
        "score": score,
        "intent": intent,
        "issues": issues,
        "checks": checks,
    }


def _make_nodes(emit, tool_specs, registry):
    def node_retrieve(state):
        query = str(state.get("query") or "").strip()
        enabled = bool(state.get("rag_enabled", True))
        t0 = time.time()
        emit({"type": "rag_start", "query": query[:200], "enabled": enabled})
        rag = {"enabled": enabled, "query": query, "hits": [], "citations": [],
               "ms": 0, "error": ""}
        kb_context = ""
        if enabled and query:
            try:
                out = langchain_bridge.retrieve_context(query, top_k=4)
                rag["hits"] = out.get("hits") or []
                rag["citations"] = out.get("citations") or []
                kb_context = out.get("context") or ""
            except Exception as e:
                rag["error"] = "%s: %s" % (e.__class__.__name__, str(e)[:200])
        rag["ms"] = int(round((time.time() - t0) * 1000))
        pub = _public_rag(rag)
        emit({
            "type": "rag_end",
            "enabled": enabled,
            "query": query[:200],
            "ms": pub["ms"],
            "hits": pub["hits"],
            "citations": pub["citations"],
            "error": pub["error"],
        })
        extra = (KB_EXTRA_RULE + kb_context) if kb_context.strip() else ""
        return {"rag": rag, "kb_context": kb_context, "extra_system": extra}

    def node_agent(state):
        captured = {}

        def forward(ev):
            if isinstance(ev, dict) and ev.get("type") == "final":
                captured["final"] = ev
                return
            emit(ev)

        res = llm_agent.run_agent(
            state.get("messages") or [],
            tool_specs,
            registry,
            on_event=forward,
            config=state.get("config"),
            context=state.get("context") or {},
            extra_system=state.get("extra_system") or "",
        )
        return {
            "agent_result": res,
            "answer": str(res.get("content") or ""),
            "trace": res.get("trace") or [],
        }

    def node_review(state):
        cfg = state.get("config") or {}
        emit({"type": "review_start", "engine": "autogen",
              "model": cfg.get("model") or ""})
        r = autogen_agents.review_answer(
            state.get("query") or "",
            state.get("answer") or "",
            trace=state.get("trace") or [],
            kb_context=state.get("kb_context") or "",
            config=cfg,
            plan=state.get("plan") or None,
        )
        pub = {
            "engine": "autogen",
            "ok": bool(r.get("ok")),
            "changed": bool(r.get("changed")),
            "ms": int(r.get("ms") or 0),
            "model": r.get("model") or "",
            "error": r.get("error") or "",
        }
        emit({"type": "review_end", "ok": pub["ok"], "changed": pub["changed"],
              "ms": pub["ms"], "model": pub["model"], "error": pub["error"]})
        answer = state.get("answer") or ""
        if r.get("ok") and str(r.get("answer") or "").strip():
            answer = str(r.get("answer")).strip()
        return {"review": pub, "answer": answer}

    return {"retrieve": node_retrieve, "agent": node_agent, "review": node_review}


def _run_langgraph(nodes, initial, engine):
    graph = StateGraph(ChatState)
    graph.add_node("retrieve", nodes["retrieve"])
    graph.add_node("agent", nodes["agent"])
    graph.add_edge(START, "retrieve")
    graph.add_edge("retrieve", "agent")
    if engine == "autogen":
        graph.add_node("review", nodes["review"])
        graph.add_edge("agent", "review")
        graph.add_edge("review", END)
    else:
        graph.add_edge("agent", END)
    app = graph.compile()
    return app.invoke(initial)


def _run_sequential(nodes, state, engine):
    cur = dict(state)
    names = ["retrieve", "agent"] + (["review"] if engine == "autogen" else [])
    for name in names:
        upd = nodes[name](cur)
        if isinstance(upd, dict):
            cur.update(upd)
    return cur


def run_chat(messages, tool_specs, registry, on_event=None, config=None,
             context=None, engine=None):
    """统一对话入口：RAG 检索 → Agent 工具循环 →（可选）AutoGen 审校。

    返回值与旧 llm_agent.run_agent 兼容，并附加 engine / rag / review / workflow 字段。
    """
    cfg = dict(llm_agent.ensure_ready(config or llm_agent.load_config()))
    history = llm_agent._clean_messages(messages)
    if not history:
        raise llm_agent.LLMError("对话内容不能为空")
    requested = engine if engine is not None else (cfg.get("engine") or "auto")
    resolved = resolve_engine(requested, cfg)
    rag_enabled = bool(cfg.get("rag_enabled", True))
    query = _latest_query(history)
    ctx = context if isinstance(context, dict) else {}
    plan = build_plan(query, ctx)
    cfg["_plan"] = plan          # 传给 agent 系统提示词（_plan_prompt），不改写调用方配置

    def emit(ev):
        if on_event:
            try:
                on_event(ev)
            except Exception:
                pass

    nodes = _make_nodes(emit, list(tool_specs or []), dict(registry or {}))
    nodes_order = ["retrieve", "agent"] + (["review"] if resolved == "autogen" else [])
    use_lg = _HAS_LANGGRAPH and resolved in ("langgraph", "autogen")
    emit({
        "type": "workflow_start",
        "engine": resolved,
        "requested": str(requested or "auto"),
        "nodes": nodes_order,
        "rag": rag_enabled,
        "plan": plan,
        "intent": plan.get("intent"),
        "framework": ("LangGraph StateGraph + AutoGen AgentChat"
                      if resolved == "autogen" and use_lg else
                      "LangGraph StateGraph" if use_lg else "standard sequential flow"),
    })
    emit({"type": "plan", "plan": plan})
    initial = {
        "messages": messages,
        "query": query,
        "context": ctx,
        "config": cfg,
        "engine": resolved,
        "requested_engine": str(requested or "auto"),
        "rag_enabled": rag_enabled,
        "plan": plan,
    }
    if use_lg:
        final_state = _run_langgraph(nodes, initial, resolved)
    else:
        final_state = _run_sequential(nodes, initial, resolved)

    agent_res = dict(final_state.get("agent_result") or {})
    answer = str(final_state.get("answer")
                 or agent_res.get("content") or "").strip()
    trace = final_state.get("trace") or agent_res.get("trace") or []
    rag_pub = _public_rag(final_state.get("rag") or {})
    review_pub = final_state.get("review") or {}
    truncated = bool(agent_res.get("truncated"))
    quality = _quality_check(answer, trace, rag=rag_pub, review=review_pub,
                             plan=plan, truncated=truncated)
    emit({"type": "quality", "quality": quality})
    result = {
        "content": answer,
        "steps": agent_res.get("steps"),
        "trace": trace,
        "usage": agent_res.get("usage") or {},
        "model": agent_res.get("model") or cfg.get("model") or "",
        "maxSteps": agent_res.get("maxSteps"),
        "truncated": truncated,
        "engine": resolved,
        "requestedEngine": str(requested or "auto"),
        "workflow": {
            "nodes": nodes_order,
            "langgraph": bool(use_lg),
            "framework": ("LangGraph StateGraph + AutoGen AgentChat"
                          if resolved == "autogen" and use_lg else
                          "LangGraph StateGraph" if use_lg else "standard sequential flow"),
        },
        "rag": rag_pub,
        "review": review_pub,
        "plan": plan,
        "intent": plan.get("intent"),
        "quality": quality,
    }
    emit({
        "type": "final",
        "content": answer,
        "steps": result["steps"],
        "trace": trace,
        "usage": result["usage"],
        "model": result["model"],
        "maxSteps": result["maxSteps"],
        "truncated": result["truncated"],
        "engine": resolved,
        "workflow": result["workflow"],
        "rag": rag_pub,
        "review": review_pub,
        "plan": plan,
        "quality": quality,
    })
    return result


if __name__ == "__main__":
    import json
    print(json.dumps(stack_status(), ensure_ascii=False, indent=2))
