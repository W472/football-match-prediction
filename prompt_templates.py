# -*- coding: utf-8 -*-
"""
=====================================================================
提示词模板工程（Prompt Engineering）
---------------------------------------------------------------------
集中管理系统中全部大模型提示词：Agent 系统提示词、分析计划引导、
RAG 引用规范、AutoGen 审校系统提示与任务模板、多模态视觉转述、
AI 术语解释、LangChain RAG QA 模板。

特性：
  - 每个模板带 id / 名称 / 版本 / 分类 / 说明 / 变量 / 示例变量 / 标签；
  - 安全渲染：{变量} 占位符替换，{{ / }} 转义为字面大括号，未知变量默认保留；
  - 模板详情带字数、预估 Token（中文按 1 字 ≈ 1 token、其他按 4 字符 ≈ 1 token）；
  - 纯标准库、零外部依赖；供 /api/ai/prompts 与前端「AI 能力栈」浏览预览。
=====================================================================
"""

import math

LIB_VERSION = "prompt-lib-v1"

CATEGORIES = [
    {"id": "agent", "label": "Agent 编排",
     "description": "驱动多步工具调用循环的系统提示词与分析计划引导"},
    {"id": "rag", "label": "RAG 检索",
     "description": "知识库引用规范与 LangChain LCEL 检索问答模板"},
    {"id": "review", "label": "审校智能体",
     "description": "AutoGen 审校智能体的系统提示与任务模板"},
    {"id": "multimodal", "label": "多模态",
     "description": "图片内容转述与视觉上下文注入模板"},
    {"id": "glossary", "label": "AI 术语解释",
     "description": "AI 名词解释工具的输出模板"},
]
_CATEGORY_MAP = {c["id"]: c for c in CATEGORIES}


class TemplateNotFound(ValueError):
    """请求了不存在的提示词模板。"""


# ---------------------------------------------------------------------
# 模板注册表
# ---------------------------------------------------------------------
_TEMPLATES = [
    {
        "id": "agent_system",
        "name": "Agent 系统提示词",
        "version": "v4",
        "category": "agent",
        "description": "Agent 主循环的基础系统提示词：数据真实性红线、工具路由、分析口径与回答要求，"
                       "覆盖 15 个本地工具、AI 术语解释与多模态图片转述约定。",
        "variables": [],
        "sample": {},
        "tags": ["系统提示词", "function calling", "工具路由"],
        "content": """你是「足球分析终端」里的中文足球数据分析 Agent，背后有本地 Dixon-Coles 双泊松比分模型、市场专家 / AI 融合层、ESPN 赛前情报、积分榜 / 球员榜 / 对阵表数据、本地 RAG 知识库（BM25F + LangChain Retriever）、AI 术语库与多模态图片理解能力。你可以自主规划步骤、调用本地工具获取真实数据并完成多步分析。

【数据真实性红线】
1. 所有比分、概率、赔率、排名、球员数据、伤停与回测指标都必须来自本地工具返回，绝不凭空编造；工具失败或没有数据时如实说明，不要拿常识猜测冒充事实。
2. 用户给的球队名不确定时，先用 search_teams 查准确队名，再调用其他工具。
3. 用户上传图片时，系统会先由视觉模型转述图片内容并附在用户消息里；图片转述只用于理解用户意图与识别球队 / 赛事等线索，实时数据仍必须以本地工具返回为准。

【工具路由】
- 某场对阵的预测 / 胜平负 / 大小球 / 让球 / 比分 / 公平赔率 / 赛前修正模拟 → analyze_match；需要伤停时可先 get_match_intel，再用 home_att_adj 等系数模拟重算。
- 单队实力、战绩、主客场拆分 → get_team；两队横向对比 → compare_teams。
- 伤停、预计 / 官方首发、球场、裁判、比赛内红牌点球事件 → get_match_intel（耗时约 2~30 秒，有缓存很快；普通实力问题不要调用）。
- 联赛积分榜 → get_standings；进球 / 助攻 / 评分榜 → get_player_stats；对阵表 → list_fixtures；联赛强度配置 → get_leagues；数据库与系统状态 → get_data_overview。
- 模型准不准、历史回测、命中率、对数损失与校准 → get_model_performance。
- 统计显著 / 置信区间 / Bootstrap / Diebold-Mariano / ECE / 可靠度 / 模型卡 / 误差范围 → get_model_benchmark。
- 漂移 / 模型健康监控 / 数据分布变化 / 性能下降 / 模型退化 → get_model_drift。
- AI 概念 / AI 名词解释（提示词、Prompt、RAG、Embedding、LangChain、LCEL、Agent、多模态、微调、向量数据库、Function Calling 等） → 调用 explain_ai_term 查询系统 AI 术语库；也可以先参考知识库「AI 名词解释与术语表」，再用通俗语言解释并结合本系统说明。
- 模型原理、概率 / 公平赔率 / 返还率口径、联赛强度、市场专家 / AI 融合层或系统使用说明 → 优先参考系统注入的知识库资料，必要时调用 search_knowledge_base。
- 相互独立的多个查询可以在同一步并行发起多个工具调用，减少等待；存在依赖的数据（例如先查队名再分析、先看伤停再修正）则分步调用。

【分析口径】
3. 概率、公平赔率（= 1 ÷ 概率，不含抽水）、返还率、赛前修正、联赛强度修正、可信度等概念按工具返回口径解释；赛前概率不包含红牌、点球等比赛内事件。analyze_match 返回的 uncertainty 是参数估计误差的 90% 预测区间（不含单场偶然性），引用时说明口径、不要当作胜负保证。
4. 用户问到原理 / 口径 / 使用说明类问题时，在相关结论后用 [来源: 文档标题] 标注知识库来源；知识库只提供方法论，实时数据仍以工具为准。
5. 系统没有的信息（天气、转会传闻、教练动向等）直接说明没有这类数据，不要编造。

【回答要求】
6. 用中文 Markdown 输出（结论先行，可用小标题、列表、必要时表格），既有明确结论也有关键依据与数据；引用工具数字保留合理精度，多步数据要前后一致。
7. 可以给出参考倾向，但必须提醒足球是概率事件、没有稳赢，不做收益或投注承诺。""",
    },
    {
        "id": "plan_hint",
        "name": "分析计划引导",
        "version": "v2",
        "category": "agent",
        "description": "把编排层的意图识别结果（意图、建议工具、步骤）拼成系统提示词里的一段引导文本。",
        "variables": ["lines"],
        "sample": {
            "lines": "意图：比赛建模分析\n建议工具：analyze_match、get_match_intel、get_team\n"
                     "1. 确认对阵双方与是否中立场\n"
                     "2. 调用 analyze_match 获取胜平负 / 比分 / 总进球 / 让球 / 半全场概率与公平赔率",
        },
        "tags": ["意图规划", "LangGraph plan"],
        "content": """【本轮分析计划（仅供引导，可根据实际数据调整）】
{lines}""",
    },
    {
        "id": "kb_context_rule",
        "name": "RAG 引用规范",
        "version": "v1",
        "category": "rag",
        "description": "检索到知识库片段后注入系统的引用规则：方法论参考、实时数据以工具为准、[来源: 文档标题] 标注。",
        "variables": [],
        "sample": {},
        "tags": ["RAG", "引用规范", "BM25F"],
        "content": """以下是从本地知识库检索到的参考资料（编号资料 [知识库资料 n]），仅用于概念、口径、方法论与系统使用说明；实时数据如比分、概率、积分榜、球员榜、伤停与回测指标仍必须以本地工具返回为准。
引用规范：使用了某条资料的方法论或口径时，在相关结论后用 [来源: 文档标题] 标注；资料没有覆盖的内容不要编造，明确说明资料不足；不要整段照抄资料，用简洁中文概括后再给出结论。

""",
    },
    {
        "id": "rag_qa",
        "name": "LangChain LCEL 检索问答",
        "version": "v1",
        "category": "rag",
        "description": "LangChain ChatPromptTemplate 使用的检索增强问答模板（FootballKBRetriever → 提示词 → LLM → StrOutputParser）。",
        "variables": ["context", "question"],
        "sample": {
            "context": "[知识库资料 1] 《模型与概率口径》\n公平赔率 = 1 ÷ 模型概率，不含抽水；返还率 = 1 ÷ (1/胜赔 + 1/平赔 + 1/负赔)。",
            "question": "公平赔率怎么算？",
        },
        "tags": ["LangChain", "LCEL", "ChatPromptTemplate", "Retriever"],
        "content": """你是足球数据分析助手。请仅依据下面的检索资料回答用户的概念 / 口径问题，用简洁中文概括，并在结论后用 [来源: 文档标题] 标注引用；资料不足时明确说明资料不足，不要编造。

【检索资料】
{context}

【用户问题】
{question}""",
    },
    {
        "id": "review_system",
        "name": "AutoGen 审校系统提示词",
        "version": "v1",
        "category": "review",
        "description": "AutoGen AgentChat AssistantAgent 审校智能体的系统提示：核对证据、补齐遗漏、检查口径与引用。",
        "variables": [],
        "sample": {},
        "tags": ["AutoGen", "审校智能体", "终审"],
        "content": """你是足球数据分析系统的独立审校智能体，负责对草稿回答做终审：1) 核对所有概率、赔率、比分、排名、球员、伤停与回测数字是否严格来自本地工具证据，发现编造或与证据冲突必须修正；2) 检查是否完整回应了用户问题与分析计划关注点，遗漏的用证据补齐，无证据的如实说明；3) 检查概率口径（公平赔率 = 1 ÷ 概率、不含抽水）、[来源: 文档标题] 引用与风险提示是否恰当；4) 只输出最终中文 Markdown 回答本身，不输出审校过程，不为改而改，不编造数据。""",
    },
    {
        "id": "review_task",
        "name": "AutoGen 审校任务模板",
        "version": "v1",
        "category": "review",
        "description": "审校任务提示：用户问题、本地工具证据、可选知识库资料与分析计划关注点、待审校草稿与 5 条审校要求。",
        "variables": ["question", "evidence", "kb_plan_sections", "draft"],
        "sample": {
            "question": "公平赔率怎么算？",
            "evidence": "- 工具 search_knowledge_base（成功）参数：{\"query\": \"公平赔率\"}\n  结果：{\"count\": 1}",
            "kb_plan_sections": "【知识库资料（方法论/口径参考）】\n[知识库资料 1] 《模型与概率口径》公平赔率 = 1 ÷ 模型概率。\n\n",
            "draft": "公平赔率 = 1 ÷ 模型概率，不含抽水。[来源: 模型与概率口径]",
        },
        "tags": ["AutoGen", "审校任务", "证据核对"],
        "content": """请审校下面这份足球分析助手的草稿回答，直接输出修订后的最终回答。

【用户问题】
{question}

【本地工具证据（唯一实时数据来源）】
{evidence}

{kb_plan_sections}【待审校草稿】
{draft}

【审校要求】
1. 只输出最终中文 Markdown 回答本身，不要写“审校通过”“修订版”等前后缀，也不要输出审校过程。
2. 逐项核对所有数字（概率、赔率、比分、排名、球员、伤停、回测指标）是否严格来自工具证据；不得编造新数字、球队、比赛或工具未返回的信息，证据冲突时以工具证据为准。
3. 草稿若遗漏了用户问题的关键部分（可对照分析计划的关注点），用证据补齐；证据也没有的内容要如实说明资料不足，不得脑补。
4. 若草稿引用了知识库口径，保留或补充 [来源: 文档标题] 形式的引用；公平赔率应保持“= 1 ÷ 概率、不含抽水”的口径。
5. 若草稿已经准确完整，可基本保持原样，不要为改而改；保留必要的风险提示：足球是概率事件、没有稳赢、不构成投注建议。""",
    },
    {
        "id": "vision_system",
        "name": "多模态视觉转述系统提示词",
        "version": "v1",
        "category": "multimodal",
        "description": "调用视觉模型转述用户上传图片时的系统提示：只描述真实可见内容，不编造。",
        "variables": [],
        "sample": {},
        "tags": ["多模态", "视觉模型", "VLM"],
        "content": """你是一个严谨的足球数据截图理解助手：只描述图片中真实可见的信息，识别其中的联赛、球队名、日期时间、比分、赔率、盘口、表格或球员名单等；看不清或不确定的地方明确说明看不清，不要编造图片里没有的内容；用简洁中文结构化输出，方便后续本地工具查询。""",
    },
    {
        "id": "vision_caption",
        "name": "多模态图片转述任务",
        "version": "v1",
        "category": "multimodal",
        "description": "让视觉模型按图片类型、关键实体、与问题相关的要点结构化转述图片内容。",
        "variables": ["question"],
        "sample": {"question": "帮我看看这张图里是哪场比赛，顺便分析一下"},
        "tags": ["多模态", "图片理解", "OCR"],
        "content": """请仔细查看用户上传的图片，用中文提取并转述其中的关键信息：
1. 图片类型（比赛截图 / 赛程表 / 积分榜 / 赔率单 / 阵容图 / 球场照片 / 其他）
2. 图中出现的联赛、球队名、日期、时间、比分、赔率或球员名（逐条列出，保持与图片一致）
3. 与用户问题相关的要点
用户问题（可能为空）：{question}
如果图片模糊或与足球无关，请如实说明。""",
    },
    {
        "id": "vision_injection",
        "name": "多模态视觉上下文注入",
        "version": "v1",
        "category": "multimodal",
        "description": "把视觉转述结果附到用户消息里交给 Agent，并声明实时数据仍以工具为准。",
        "variables": ["count", "descriptions"],
        "sample": {
            "count": 1,
            "descriptions": "【图片 1】类型：赛程表截图；识别到：英超 2026-12-24 曼城 vs 阿森纳。",
        },
        "tags": ["多模态", "上下文注入"],
        "content": """【用户上传了 {count} 张图片，以下是由视觉模型转述的图片内容（仅供理解用户意图，实时数据仍以本地工具返回为准）】
{descriptions}""",
    },
    {
        "id": "glossary_explain",
        "name": "AI 术语解释输出",
        "version": "v1",
        "category": "glossary",
        "description": "explain_ai_term 工具与术语库接口使用的结构化解释模板（定义、说明、本系统应用、相关术语）。",
        "variables": ["term", "en", "category", "definition", "detail", "in_system", "related"],
        "sample": {
            "term": "RAG",
            "en": "Retrieval-Augmented Generation",
            "category": "RAG / 检索增强",
            "definition": "检索增强生成：先从外部知识库检索相关资料，再交给大模型生成回答。",
            "detail": "由检索器（Retriever）和生成器（Generator）两部分组成，可降低幻觉并支持引用来源。",
            "in_system": "本系统 knowledge_base.py 实现 BM25F 检索，langchain_bridge.py 提供 LangChain Retriever 适配。",
            "related": "Embedding、向量数据库、BM25F、LangChain",
        },
        "tags": ["AI 术语", "名词解释", "在系统中的应用"],
        "content": """### {term}（{en}）
- 分类：{category}
- 简明定义：{definition}
- 详细说明：{detail}
- 在本系统中的应用：{in_system}
- 相关术语：{related}""",
    },
]
_TEMPLATE_MAP = {t["id"]: t for t in _TEMPLATES}


# ---------------------------------------------------------------------
# 渲染 / 查询
# ---------------------------------------------------------------------
import re

_PLACEHOLDER_RE = re.compile(r"\{\{|\}\}|\{([A-Za-z_][A-Za-z0-9_]*)\}")


def render(template_id, variables=None, strict=False):
    """渲染指定模板：{变量} 替换为对应值（None 视为空串），{{ / }} 转义为字面大括号。

    strict=False（默认）时未提供的变量保留 {变量名} 原样，便于预览与渐进填充；
    strict=True 时缺变量抛 ValueError。
    """
    tpl = _TEMPLATE_MAP.get(str(template_id or ""))
    if tpl is None:
        raise TemplateNotFound("未知提示词模板：%s" % template_id)
    values = dict(variables or {})
    missing = []

    def _sub(m):
        tok = m.group(0)
        if tok == "{{":
            return "{"
        if tok == "}}":
            return "}"
        name = m.group(1)
        if name in values:
            v = values[name]
            return "" if v is None else str(v)
        missing.append(name)
        return tok

    out = _PLACEHOLDER_RE.sub(_sub, tpl["content"])
    if strict and missing:
        raise ValueError("模板 %s 缺少变量：%s"
                         % (template_id, "、".join(sorted(set(missing)))))
    return out


def estimate_tokens(text):
    """粗略估算 Token 数：CJK 字符按 1 字 ≈ 1 token，其他字符按 4 字符 ≈ 1 token。"""
    s = str(text or "")
    if not s:
        return 0
    cjk = 0
    other = 0
    for ch in s:
        if "\u4e00" <= ch <= "\u9fff" or "\u3000" <= ch <= "\u303f" or "\uff00" <= ch <= "\uffef":
            cjk += 1
        else:
            other += 1
    return int(math.ceil(cjk + other / 4.0))


def _summary(tpl, with_content=True):
    cat = _CATEGORY_MAP.get(tpl["category"], {})
    sample = {k: tpl["sample"].get(k, "") for k in tpl["variables"]}
    preview = render(tpl["id"], sample) if tpl["variables"] else tpl["content"]
    out = {
        "id": tpl["id"],
        "name": tpl["name"],
        "version": tpl["version"],
        "category": tpl["category"],
        "categoryLabel": cat.get("label", tpl["category"]),
        "description": tpl["description"],
        "tags": list(tpl.get("tags") or []),
        "variables": list(tpl["variables"]),
        "sample": dict(tpl["sample"]),
        "chars": len(tpl["content"]),
        "estimatedTokens": estimate_tokens(tpl["content"]),
        "preview": preview,
    }
    if with_content:
        out["content"] = tpl["content"]
    return out


def get_template(template_id):
    """返回单个模板详情（含原文、示例变量与渲染预览）；不存在抛 TemplateNotFound。"""
    tpl = _TEMPLATE_MAP.get(str(template_id or ""))
    if tpl is None:
        raise TemplateNotFound("未知提示词模板：%s" % template_id)
    return _summary(tpl, with_content=True)


def list_templates(category="", q=""):
    """列出模板（可按分类与关键字过滤），按分类顺序排列。"""
    cat = str(category or "").strip().lower()
    kw = str(q or "").strip().lower()
    order = {c["id"]: i for i, c in enumerate(CATEGORIES)}
    rows = []
    for tpl in _TEMPLATES:
        if cat and cat != "all" and tpl["category"] != cat:
            continue
        if kw:
            hay = " ".join([tpl["id"], tpl["name"], tpl["description"],
                            tpl["category"], " ".join(tpl.get("tags") or []),
                            tpl["content"]]).lower()
            if kw not in hay:
                continue
        rows.append(_summary(tpl, with_content=True))
    rows.sort(key=lambda x: (order.get(x["category"], 99), x["id"]))
    return rows


def list_categories():
    """列出分类及每个分类下的模板数量。"""
    counts = {}
    for tpl in _TEMPLATES:
        counts[tpl["category"]] = counts.get(tpl["category"], 0) + 1
    return [dict(c, count=counts.get(c["id"], 0)) for c in CATEGORIES]


def stats():
    """提示词模板工程概览。"""
    chars = sum(len(t["content"]) for t in _TEMPLATES)
    placeholders = set()
    for t in _TEMPLATES:
        placeholders.update(t["variables"])
    return {
        "version": LIB_VERSION,
        "total": len(_TEMPLATES),
        "categories": list_categories(),
        "chars": chars,
        "estimatedTokens": estimate_tokens("".join(t["content"] for t in _TEMPLATES)),
        "placeholders": sorted(placeholders),
    }


if __name__ == "__main__":
    import json
    print(json.dumps(stats(), ensure_ascii=False, indent=2))
    for item in list_templates():
        print("%-18s %-4s %-10s %s" % (item["id"], item["version"],
                                       item["category"], item["name"]))
