# -*- coding: utf-8 -*-
"""
=====================================================================
Agent 工具层：把本地球探系统能力包装成大模型可调用的 function tools
---------------------------------------------------------------------
零第三方依赖；不顶层 import web_server（避免循环导入），
在工具函数内部延迟导入并复用已有的分析 / 球队 / 对比 / 情报 / 积分榜 /
球员榜 / 联赛配置 / 对阵表等函数，并对结果做裁剪，避免一次回填过大。

build_tools() → (tools_specs, registry)
  tools_specs：OpenAI function calling 格式的 tools 数组
  registry：{工具名: callable(args_dict) -> JSON 可序列化结果}
=====================================================================
"""

import difflib
import json
from collections import Counter

# 与 intel 的耗时提示：get_match_intel 冷启动需 2~30 秒
_TOOL_DEFS = [
    ("analyze_match",
     "用本地 Dixon-Coles 双泊松模型分析一场对阵：返回双方预期进球 λ、胜平负/让球/总进球/"
     "半全场/比分的概率与公平赔率（公平赔率 = 1/概率，不含抽水）、综合判定、因素拆解、"
     "近期状态、历史交锋、当前赛季积分榜排名、赛程负担、推理可信度与市场专家启用状态。"
     "支持通过 home_att_adj / home_def_adj / away_att_adj / away_def_adj 模拟赛前修正"
     "（例如核心前锋缺阵可用 0.86，数值越小该队进攻越弱；防守系数越大越容易丢球），"
     "neutral=true 表示中立场。谈某场对阵的预测必须优先调用本工具。",
     {
         "type": "object",
         "properties": {
             "home": {"type": "string", "description": "主队中文名（必须是数据库里的队名）"},
             "away": {"type": "string", "description": "客队中文名"},
             "neutral": {"type": "boolean", "description": "是否中立场（默认 false，主队有主场优势）"},
             "home_att_adj": {"type": "number", "description": "主队进攻系数（默认 1，范围 0.5~1.8）"},
             "home_def_adj": {"type": "number", "description": "主队失球系数（默认 1，范围 0.5~1.8）"},
             "away_att_adj": {"type": "number", "description": "客队进攻系数（默认 1）"},
             "away_def_adj": {"type": "number", "description": "客队失球系数（默认 1）"},
             "match_league": {"type": "string", "description": "赛事名（可选，如 英联杯，用于识别杯赛场景）"},
             "half_life": {"type": "number", "description": "半衰期天数（可选，默认 120）"},
             "ridge": {"type": "number", "description": "岭正则强度（可选，默认 0.16）"},
         },
         "required": ["home", "away"],
     }),
    ("get_team",
     "查询单支球队的完整档案：进攻/防守/综合指数、赛程含金量与样本可信度、"
     "参考综合、实力榜排名、总/主/客战绩、近 8 场比分、主客场拆分、对联赛平均对手的预期得失球、"
     "所在联赛与相似队名提示。",
     {
         "type": "object",
         "properties": {
             "team": {"type": "string", "description": "球队中文名（必须是数据库里的队名）"},
         },
         "required": ["team"],
     }),
    ("compare_teams",
     "横向对比两支球队：实力指数与排名、战绩、近期状态、历史交锋、对联赛平均对手的预期得失球，"
     "以及中立场对决的胜平负概率（不含赛前修正）。",
     {
         "type": "object",
         "properties": {
             "team_a": {"type": "string", "description": "球队 A 的中文名"},
             "team_b": {"type": "string", "description": "球队 B 的中文名"},
         },
         "required": ["team_a", "team_b"],
     }),
    ("get_match_intel",
     "从 ESPN 抓取赛前情报：预计/官方首发与伤停名单、对位评分、建议赛前修正系数、"
     "球场与裁判、比赛状态（未开赛/进行中/已结束）与红牌/点球事件。"
     "耗时 2~30 秒（有缓存时很快）；只在用户需要伤停、首发、球场、裁判或临场事件时调用，"
     "普通实力/概率问题用 analyze_match 即可。",
     {
         "type": "object",
         "properties": {
             "home": {"type": "string", "description": "主队中文名"},
             "away": {"type": "string", "description": "客队中文名"},
             "refresh": {"type": "boolean", "description": "是否强制绕过缓存重新抓取（默认 false）"},
         },
         "required": ["home", "away"],
     }),
    ("search_teams",
     "在比分数据库里按关键词搜索球队，返回匹配的队名、场次数与联赛归属。"
     "用户给的队名不确定或不在库里时，先用本工具查准确队名。",
     {
         "type": "object",
         "properties": {
             "query": {"type": "string", "description": "球队名关键词；留空则按场次返回最活跃的球队"},
             "limit": {"type": "integer", "description": "最多返回多少支球队（默认 15，1~50）"},
         },
     }),
    ("list_fixtures",
     "读取用户手动录入的对阵表（数据/对阵表.json）：日期、时间、联赛、主客队、备注、"
     "是否已录比分。",
     {
         "type": "object",
         "properties": {
             "limit": {"type": "integer", "description": "最多返回多少场（默认 60，1~200）"},
         },
     }),
    ("get_standings",
     "查询按真实比分统计的联赛积分榜（胜 3 平 1 负 0）：排名、场次、胜平负、进失球、"
     "净胜球、积分、场均积分、近期状态。只统计同联赛内部比赛，杯赛与跨联赛不计入积分。"
     "不传 league 时返回含金量最高（默认英超）的联赛。",
     {
         "type": "object",
         "properties": {
             "league": {"type": "string", "description": "联赛名（如 英超 / 西甲 / 葡超）；可省略"},
             "limit": {"type": "integer", "description": "返回前多少名（默认 30，1~60）"},
         },
     }),
    ("get_player_stats",
     "查询球员榜（进球 / 助攻 / 场均评分），数据来自 FotMob 各联赛榜单，每日更新。"
     "不传 league 默认英超，不传 stat 默认进球。",
     {
         "type": "object",
         "properties": {
             "league": {"type": "string", "description": "联赛名：英超 / 西甲 / 意甲 / 德甲 / 法甲 / 荷甲 / 葡超 / 欧冠"},
             "stat": {"type": "string", "description": "榜单：goals（进球）/ goal_assist（助攻）/ rating（场均评分），也可写中文"},
             "limit": {"type": "integer", "description": "返回前多少名（默认 12，1~15）"},
         },
     }),
    ("get_leagues",
     "查询联赛配置：各联赛含金量强度（英超 = 1.00 基准）、已分配球队数、未分配球队数与默认强度表。",
     {"type": "object", "properties": {}}),
    ("get_data_overview",
     "查看系统数据概览：比分数据库规模与时间范围、数据集列表、对阵表场次、球员榜更新时间、"
     "市场专家/AI 融合层训练状态，以及系统提供哪些能力。",
     {"type": "object", "properties": {}}),
    ("get_model_performance",
     "查询本系统 Dixon-Coles 模型的历史滚动回测表现：样本场次与时间范围、胜平负 / 大小球 / 双方进球 / "
     "让球 / 比分命中率、对数损失及相对基准的改进幅度、概率校准分桶，以及市场专家 / AI 融合层是否生效。"
     "用户问模型准不准、回测成绩、预测效果、命中率或概率校准时调用（结果有缓存，首次可能需几秒）。",
     {
         "type": "object",
         "properties": {
             "max_tests": {"type": "integer",
                           "description": "回测抽样场次数（默认 60，范围 20~150，越大越慢）"},
         },
     }),
    ("get_model_benchmark",
     "对模型做统计显著性评测：在时间前向回测样本上给出 1X2 / 大小球 / 比分命中率的 "
     "95% Bootstrap 置信区间、Diebold-Mariano 检验（相对固定基准 [0.45,0.25,0.30] 的 p 值与显著性）、"
     "ECE 校准误差、各玩法预测均值与实际频率的可靠度，以及按月拆分的稳定性。"
     "用户问模型是否统计显著、置信区间、可信区间、误差范围、不确定性、可靠度、ECE、模型卡，"
     "或需要「模型有多好」的定量证据时调用（结果有缓存，首次可能需数秒）。",
     {
         "type": "object",
         "properties": {
             "max_tests": {"type": "integer",
                           "description": "回测抽样场次数（默认 150，范围 20~150，越大越慢）"},
         },
     }),
    ("get_model_drift",
     "检查模型漂移与健康状态：数据时效（最近一场距今天数）、数据规模与内容指纹、"
     "最近 30% 比赛与全量的场均进球/主胜率偏移、评测样本最新月份对数损失相对历史均值的漂移、"
     "概率校准偏差，并给出告警列表（warn / critical）与总体状态。"
     "用户问模型是否退化、漂移、数据分布变化、模型健康检查或需要复核模型时调用。",
     {
         "type": "object",
         "properties": {
             "max_tests": {"type": "integer",
                           "description": "评测抽样场次数（默认 150，范围 20~150，越大越慢）"},
         },
     }),
    ("search_knowledge_base",
     "检索本地足球知识库（RAG）：模型原理、概率/公平赔率/抽水口径、联赛强度与跨联赛修正、"
     "市场专家与 AI 融合层、赛前情报与数据操作说明、系统使用说明与常见问题。"
     "返回带来源标题与小节的片段；回答方法论、概念或使用问题时可先用本工具检索，"
     "并在结论后用 [来源: 文档标题] 标注引用。实时比赛数据仍需调用 analyze_match 等工具。",
     {"type": "object",
      "properties": {
          "query": {"type": "string", "description": "要检索的问题或关键词"},
          "top_k": {"type": "integer", "description": "返回片段数（默认 4，1~8）"},
      },
      "required": ["query"]}),
    ("explain_ai_term",
     "解释 AI / 大模型 / RAG / Agent / LangChain / 多模态 / 微调 / 评测等术语：返回中文名、英文名、"
     "分类、简明定义、详细说明、在本系统中的应用与相关术语。用户问「什么是 RAG / 提示词 / LangChain / "
     "函数调用 / Embedding / LCEL / 多模态」等 AI 概念或名词解释时优先调用；"
     "不传 term 时可按 query / category 搜索术语库。",
     {
         "type": "object",
         "properties": {
             "term": {"type": "string",
                      "description": "要解释的 AI 术语（如 RAG / 提示词 / LangChain / 多模态）；也支持「什么是多模态」这类问法"},
             "query": {"type": "string", "description": "关键词搜索术语库（term 留空时使用）"},
             "category": {"type": "string",
                          "description": "分类过滤：prompt / llm / rag / agent / langchain / multimodal / tuning / ops"},
             "limit": {"type": "integer", "description": "搜索返回条数（默认 8，1~30）"},
         },
         "required": [],
     }),
]


def _ws():
    import web_server as ws
    return ws


def _clamp(v, default, lo, hi):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    if x != x or x in (float("inf"), float("-inf")):
        return default
    return max(lo, min(hi, x))


def _r(x, d=4):
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return x
    if v != v or v in (float("inf"), float("-inf")):
        return None
    return round(v, d)


def _datafile(ws):
    return ws.rel_name(ws.DB_FILE)


def _dataset(ws):
    try:
        return ws.load_dataset(ws.DB_FILE)
    except FileNotFoundError:
        raise ValueError("比分数据库不存在：%s" % ws.rel_name(ws.DB_FILE))
    except Exception as e:
        raise ValueError("读取比分数据库失败：%s" % str(e)[:200])


def _resolve_team(ws, name, label="球队"):
    """把用户给的队名解析成数据库里的准确队名；找不到时给出候选与搜索提示。"""
    raw = str(name or "").strip()
    if not raw:
        raise ValueError("缺少%s名" % label)
    teams = _dataset(ws)["info"]["teamList"]
    if raw in teams:
        return raw
    key = raw.lower().replace(" ", "")
    for t in teams:
        if t.lower().replace(" ", "") == key:
            return t
    sugg = [t for t in teams if raw in t or t in raw]
    if len(sugg) < 5:
        for t in difflib.get_close_matches(raw, teams, n=6, cutoff=0.35):
            if t not in sugg:
                sugg.append(t)
    sugg = sugg[:6]
    if sugg:
        raise ValueError("球队库里没有「%s」；你是不是在找：%s。可以先调用 search_teams 工具查准确队名。"
                         % (raw, "、".join(sugg)))
    raise ValueError("球队库里没有「%s」，可先调用 search_teams 工具搜索队名。" % raw)


# ---------------------------------------------------------------------
# 工具实现
# ---------------------------------------------------------------------
def t_analyze_match(args):
    ws = _ws()
    home = _resolve_team(ws, args.get("home"), "主队")
    away = _resolve_team(ws, args.get("away"), "客队")
    if home == away:
        raise ValueError("主队和客队不能是同一支球队")

    def adj(key):
        return round(_clamp(args.get(key), 1.0, 0.5, 1.8), 3)

    req = {
        "dataFile": _datafile(ws),
        "home": home, "away": away,
        "neutral": bool(args.get("neutral")),
        "homeAttAdj": adj("home_att_adj"), "homeDefAdj": adj("home_def_adj"),
        "awayAttAdj": adj("away_att_adj"), "awayDefAdj": adj("away_def_adj"),
        "maxGoals": 10, "leagueAuto": True,
        "matchLeague": str(args.get("match_league") or "").strip()[:20],
    }
    if args.get("half_life") is not None:
        req["halfLife"] = _clamp(args.get("half_life"), 120, 30, 3000)
    if args.get("ridge") is not None:
        req["ridge"] = _clamp(args.get("ridge"), 0.16, 0.0, 1.0)
    d = ws.analyze(req)
    f = d.get("fixture") or {}
    if f.get("home") != home or f.get("away") != away:
        raise ValueError("分析结果与请求的对阵不一致，请检查球队名")

    out = d.get("outcomes") or {}

    def oc(k):
        x = out.get(k) or {}
        return {"p": _r(x.get("p"), 4), "fair": _r(x.get("fair"), 2)}

    hf = d.get("halfFull") or {}
    hf_rows = sorted((hf.get("rows") or []), key=lambda r: -(r.get("p") or 0))[:5]
    half = d.get("half") or {}
    hout = half.get("outcomes") or {}
    h2h = d.get("h2h") or {}
    factors = {}
    for side in ("home", "away"):
        fb = (d.get("factors") or {}).get(side) or {}
        factors[side] = {k: _r(v, 3) for k, v in fb.items()
                         if isinstance(v, (int, float))}
    rf = {}
    for side in ("home", "away"):
        r = (d.get("recentForm") or {}).get(side) or {}
        rf[side] = {
            "n": r.get("n"), "w": r.get("w"), "d": r.get("d"), "l": r.get("l"),
            "points": r.get("points"),
            "gfAvg": _r(r.get("gfAvg"), 2), "gaAvg": _r(r.get("gaAvg"), 2),
            "games": [{"date": g.get("date"), "opp": g.get("opp"),
                       "venue": g.get("venue"), "score": g.get("score"),
                       "res": g.get("res")}
                      for g in (r.get("games") or [])],
        }
    st = {}
    for side in ("home", "away"):
        s = (d.get("standings") or {}).get(side)
        if isinstance(s, dict):
            st[side] = {k: s.get(k) for k in
                        ("team", "league", "rank", "total", "played", "w", "d",
                         "l", "gf", "ga", "gd", "pts", "ppg") if k in s}
    sched = {side: (d.get("schedule") or {}).get(side) for side in ("home", "away")}
    reliability = d.get("reliability") or {}
    meta = d.get("meta") or {}

    return {
        "match": {
            "home": home, "away": away, "neutral": bool(f.get("neutral")),
            "home_att_adj": f.get("homeAttAdj"), "home_def_adj": f.get("homeDefAdj"),
            "away_att_adj": f.get("awayAttAdj"), "away_def_adj": f.get("awayDefAdj"),
        },
        "league": {k: f.get(k) for k in
                   ("homeLeague", "awayLeague", "leagueRatio", "leagueDynamic",
                    "leagueGames", "unknownSide", "unknownStrength")},
        "model": {
            "dataName": meta.get("dataName"), "dataMatches": meta.get("dataMatches"),
            "dataTeams": meta.get("dataTeams"), "halfLifeDays": meta.get("halfLife"),
            "ridge": meta.get("ridge"), "rho": _r(meta.get("rho"), 4),
            "homeAdvMult": _r(meta.get("homeAdvMult"), 3),
            "leagueAvgGoals": _r(meta.get("leagueAvg"), 3),
            "refDate": meta.get("refDate"),
        },
        "lambdas": {k: _r(v, 3) for k, v in (d.get("lambdas") or {}).items()},
        "outcomes_1x2": {"home": oc("home"), "draw": oc("draw"), "away": oc("away")},
        "btts": {"p": _r((d.get("btts") or {}).get("p"), 4),
                 "fair": _r((d.get("btts") or {}).get("fair"), 2)},
        "top_scores": [{"score": s.get("score"), "p": _r(s.get("p"), 4),
                        "fair": _r(s.get("fair"), 2)}
                       for s in (d.get("scores") or [])[:8]],
        "handicap": [{"line": r.get("line"),
                      "pWin": _r(r.get("pWin"), 4), "pDraw": _r(r.get("pDraw"), 4),
                      "pLose": _r(r.get("pLose"), 4),
                      "fairWin": _r(r.get("fairWin"), 2),
                      "fairDraw": _r(r.get("fairDraw"), 2),
                      "fairLose": _r(r.get("fairLose"), 2)}
                     for r in (d.get("hcapInt") or [])],
        "goals": [{"k": r.get("k"), "p": _r(r.get("p"), 4),
                   "fair": _r(r.get("fair"), 2)}
                  for r in (d.get("goals") or [])],
        "half": {
            "share": _r(half.get("share"), 3), "basisGames": half.get("basis"),
            "lambdas": {k: _r(v, 3) for k, v in (half.get("lambdas") or {}).items()},
            "outcomes": {k: {"p": _r((hout.get(k) or {}).get("p"), 4),
                             "fair": _r((hout.get(k) or {}).get("fair"), 2)}
                         for k in ("home", "draw", "away")},
            "topScore": half.get("topScore"),
            "score00": _r(half.get("score00"), 4),
            "over05": _r(half.get("over05"), 4),
            "over15": _r(half.get("over15"), 4),
            "btts": _r(half.get("btts"), 4),
        },
        "half_full": {
            "top": hf.get("top"), "topP": _r(hf.get("topP"), 4),
            "topFair": _r(hf.get("topFair"), 2),
            "top5": [{"key": r.get("key"), "p": _r(r.get("p"), 4),
                      "fair": _r(r.get("fair"), 2)} for r in hf_rows],
        },
        "verdict": d.get("verdict"),
        "factors": factors,
        "recent_form": rf,
        "h2h": {
            "games": h2h.get("games"), "homeWins": h2h.get("homeWins"),
            "draws": h2h.get("draws"), "awayWins": h2h.get("awayWins"),
            "avgHome": _r(h2h.get("avgHome"), 2),
            "avgAway": _r(h2h.get("avgAway"), 2),
            "recent": [{"date": x.get("date"), "home": x.get("home"),
                        "away": x.get("away"), "hg": x.get("hg"), "ag": x.get("ag")}
                       for x in (h2h.get("recent") or [])[:6]],
        },
        "standings": st,
        "schedule": sched,
        "form_shift": d.get("formShift"),
        "scenario": d.get("scenario"),
        "reliability": {k: reliability.get(k) for k in
                        ("score", "label", "teamGames", "lastDays", "notes")},
        "experts": d.get("experts"),
        "notes": [
            "概率为模型输出；公平赔率 = 1 / 概率（不含抽水），竞彩实际赔率含抽水，"
            "EV>0 需要官方赔率高于公平赔率。",
            "模型口径：Dixon-Coles 双泊松 + 平局校准 + 联赛强度修正 + 可选市场专家/AI融合层；"
            "不含伤停、红牌、点球等比赛内事件。",
            "可用 get_match_intel 获取 ESPN 伤停/首发/球场/裁判，再用 home_att_adj 等参数模拟赛前修正重算。",
        ],
    }


def t_get_team(args):
    ws = _ws()
    team = _resolve_team(ws, args.get("team"))
    d = ws.team_detail({"dataFile": _datafile(ws), "team": team})

    def rec(b):
        b = b or {}
        g = b.get("games") or 0
        pts = b.get("pts", 0) or 0
        return {"games": g, "w": b.get("w"), "d": b.get("d"), "l": b.get("l"),
                "gf": b.get("gf"), "ga": b.get("ga"),
                "gfAvg": _r(b.get("gfAvg"), 2), "gaAvg": _r(b.get("gaAvg"), 2),
                "pts": pts, "ppg": _r(pts / g, 2) if g else None}

    return {
        "team": d.get("team"),
        "rating": {k: d.get(k) for k in
                   ("attack", "defense", "overall", "sos", "trust", "refOverall")},
        "rank": {"overall": d.get("rankOverall"), "attack": d.get("rankAttack"),
                 "defense": d.get("rankDefense"), "totalTeams": d.get("nTeams")},
        "games": d.get("games"),
        "record": {"total": rec(d.get("total")), "home": rec(d.get("home")),
                   "away": rec(d.get("away"))},
        "recent": [{"date": x.get("date"), "opp": x.get("opp"),
                    "venue": x.get("venue"), "gf": x.get("gf"), "ga": x.get("ga"),
                    "res": x.get("res")}
                   for x in (d.get("recent") or [])[:8]],
        "split": d.get("split"),
        "vsAvg": d.get("vsAvg"),
        "league": d.get("league") or d.get("leagueGuess"),
        "leagueSaved": d.get("league"), "leagueGuess": d.get("leagueGuess"),
        "similar": d.get("similar"),
        "meta": {"dataName": d.get("dataName"), "refDate": d.get("refDate"),
                 "leagueAvgGoals": _r(d.get("leagueAvg"), 3),
                 "homeAdvMult": _r(d.get("homeAdvMult"), 3)},
        "notes": ["防守指数越小防守越好；综合 = 进攻 ÷ 防守；参考综合 = 综合 × 赛程含金量 × 样本可信度。"],
    }


def t_compare_teams(args):
    ws = _ws()
    a = _resolve_team(ws, args.get("team_a"), "球队 A")
    b = _resolve_team(ws, args.get("team_b"), "球队 B")
    if a == b:
        raise ValueError("请选两支不同的球队")
    d = ws.compare_teams({"dataFile": _datafile(ws), "teamA": a, "teamB": b})

    def prof(p):
        p = p or {}
        rf = p.get("recentForm") or {}
        return {
            "team": p.get("team"), "league": p.get("league"),
            "strength": p.get("strength"),
            "rating": {k: p.get(k) for k in
                       ("attack", "defense", "overall", "sos", "trust",
                        "refOverall", "crossOverall")},
            "rank": {"overall": p.get("rankOverall"), "attack": p.get("rankAttack"),
                     "defense": p.get("rankDefense"), "totalTeams": p.get("nTeams")},
            "games": p.get("games"),
            "record": {k: p.get(k) for k in ("total", "home", "away")},
            "recentForm": {k: rf.get(k) for k in
                           ("n", "w", "d", "l", "points", "gfAvg", "gaAvg")},
            "vsAvg": p.get("vsAvg"),
        }

    h2h = d.get("h2h") or {}
    return {
        "a": prof(d.get("a")), "b": prof(d.get("b")),
        "h2h": {"games": h2h.get("games"), "aWins": h2h.get("aWins"),
                "draws": h2h.get("draws"), "bWins": h2h.get("bWins"),
                "avgA": _r(h2h.get("avgA"), 2), "avgB": _r(h2h.get("avgB"), 2),
                "recent": (h2h.get("recent") or [])[:6]},
        "neutral_matchup": d.get("matchup"),
        "meta": {"dataName": d.get("dataName"), "nMatches": d.get("nMatches"),
                 "nTeams": d.get("nTeams"), "refDate": d.get("refDate"),
                 "leagueAvg": _r(d.get("leagueAvg"), 3)},
        "notes": ["neutral_matchup 为中立场对决概率（不含赛前修正）；主客场对阵请用 analyze_match。"],
    }


def t_get_match_intel(args):
    ws = _ws()
    home = _resolve_team(ws, args.get("home"), "主队")
    away = _resolve_team(ws, args.get("away"), "客队")
    if home == away:
        raise ValueError("主队和客队不能是同一支球队")
    refresh = bool(args.get("refresh"))
    d = ws.intel_mod.intel(home, away, refresh=refresh)

    def side(p, cn):
        p = p or {}
        return {
            "team": cn,
            "formation": p.get("formation"), "basis": p.get("basis"),
            "avg": p.get("avg"), "attack": p.get("attack"),
            "defense": p.get("defense"), "weak": p.get("weak"),
            "loss": p.get("loss"), "age": p.get("age"),
            "groups": p.get("groups"), "top": p.get("top"),
            "starters": [{"name": s.get("name"), "group": s.get("group"),
                          "pos": s.get("pos"), "rating": s.get("rating"),
                          "goals": s.get("goals"), "assists": s.get("assists"),
                          "age": s.get("age")}
                         for s in (p.get("starters") or [])],
            "absent": [{"name": a.get("name"), "type": a.get("type"),
                        "return": a.get("return"), "rating": a.get("rating"),
                        "key": a.get("key")}
                       for a in (p.get("absent") or [])],
        }

    ev = d.get("events") or {}
    return {
        "match": d.get("match"),
        "mapped": d.get("mapped"),
        "venue": d.get("venue"),
        "suggest": d.get("suggest"),
        "home": side(d.get("home"), home),
        "away": side(d.get("away"), away),
        "events": {"started": ev.get("started"), "finished": ev.get("finished"),
                   "live": ev.get("live"), "counts": ev.get("counts"),
                   "list": (ev.get("events") or [])[:15]},
        "cache": d.get("cache"),
        "notes": [
            "match.lineupType=standard 表示 ESPN 已发布本场首发/预计首发；squad 表示按最近比赛或名单估算的常规首发。",
            "球员评分是按本赛季数据估算的（并非官方评分），建议赛前修正系数已自动打折，仅供参考。",
            "若 events.started=true 或 live=true，说明本场已开赛/结束，赛前概率不包含红牌、点球等比赛内事件。",
        ],
    }


def t_search_teams(args):
    ws = _ws()
    q = str(args.get("query") or "").strip()
    limit = int(_clamp(args.get("limit"), 15, 1, 50))
    ds = _dataset(ws)
    teams = ds["info"]["teamList"]
    cnt = Counter()
    for m in ds["matches"]:
        cnt[m["home"]] += 1
        cnt[m["away"]] += 1
    cfg = ws.load_league_cfg()
    lg_of = dict(cfg.get("teams") or {})
    for t in teams:
        if t not in lg_of and t in ws.LEAGUE_GUESS:
            lg_of[t] = ws.LEAGUE_GUESS[t]

    def item(t):
        return {"team": t, "games": cnt.get(t, 0), "league": lg_of.get(t)}

    if not q:
        rows = sorted(teams, key=lambda t: (-cnt.get(t, 0), t))[:limit]
        return {"query": "", "totalTeams": len(teams), "matches": len(ds["matches"]),
                "teams": [item(t) for t in rows],
                "note": "未提供关键词，按场次从多到少返回前 %d 支球队。" % limit}
    ql = q.lower()
    exact = [t for t in teams if t.lower() == ql]
    pref = [t for t in teams if t not in exact and t.lower().startswith(ql)]
    contain = [t for t in teams if t not in exact and t not in pref
               and ql in t.lower()]
    fuzzy = []
    if len(exact) + len(pref) + len(contain) < limit:
        for t in difflib.get_close_matches(q, teams, n=limit, cutoff=0.3):
            if t not in exact and t not in pref and t not in contain:
                fuzzy.append(t)
    rows = (exact + pref + contain + fuzzy)[:limit]
    return {"query": q, "totalTeams": len(teams), "count": len(rows),
            "teams": [item(t) for t in rows],
            "note": ("按精确 > 开头 > 包含 > 模糊排序。" if rows
                     else "未找到匹配球队，可换个关键词再搜索。")}


def t_list_fixtures(args):
    ws = _ws()
    limit = int(_clamp(args.get("limit"), 60, 1, 200))
    data = ws.fixtures_mod.payload()
    rows = []
    for day in data.get("days") or []:
        for m in day.get("matches") or []:
            rows.append({
                "date": m.get("date") or day.get("date"),
                "dayLabel": day.get("label"),
                "time": m.get("time") or "",
                "league": m.get("league") or "",
                "home": m.get("home"), "away": m.get("away"),
                "note": m.get("note") or "",
                "state": m.get("state") or "",
                "score": m.get("score") or "",
            })
    return {
        "count": len(rows), "manualCount": data.get("manualCount"),
        "updatedAt": data.get("updatedAt"),
        "matches": rows[:limit],
        "note": "对阵表是用户手动录入的（数据/对阵表.json）；没有比赛时 matches 为空。",
    }


def t_get_standings(args):
    ws = _ws()
    league = str(args.get("league") or "").strip()
    limit = int(_clamp(args.get("limit"), 30, 1, 60))
    data = ws.standings_request({"dataFile": _datafile(ws)})
    tables = data.get("tables") or []
    names = [t.get("league") for t in tables if t.get("league")]
    if not tables:
        raise ValueError("当前数据里还没有可统计的联赛积分榜（球队可能都未分配联赛）")
    chosen = None
    if league:
        chosen = next((t for t in tables if t.get("league") == league), None)
        if chosen is None:
            lql = league.lower()
            cand = [t for t in tables
                    if lql in str(t.get("league") or "").lower()
                    or str(t.get("league") or "").lower() in lql]
            if cand:
                chosen = cand[0]
        if chosen is None:
            raise ValueError("没有找到联赛「%s」。已统计的联赛有：%s"
                             % (league, "、".join(names[:50])))
    else:
        chosen = tables[0]
    rows = []
    for r in sorted(chosen.get("teams") or [],
                    key=lambda x: (x.get("rank") or 999, -(x.get("pts") or 0)))[:limit]:
        form = r.get("form") or []
        rows.append({
            "rank": r.get("rank"), "team": r.get("team"),
            "played": r.get("played"), "w": r.get("w"), "d": r.get("d"),
            "l": r.get("l"), "gf": r.get("gf"), "ga": r.get("ga"),
            "gd": r.get("gd"), "pts": r.get("pts"), "ppg": _r(r.get("ppg"), 2),
            "form": "".join(str(f.get("res") or "?") for f in form[:5]),
            "last30": r.get("last30"), "cross": r.get("cross"),
        })
    return {
        "league": chosen.get("league"), "strength": _r(chosen.get("strength"), 3),
        "games": chosen.get("games"), "goals": chosen.get("goals"),
        "refDate": chosen.get("refDate"),
        "table": rows, "available_leagues": names,
        "excluded": data.get("excluded"),
        "unassignedTeams": data.get("unassignedTeams"),
        "note": "积分榜按真实比分统计：只算同联赛内部比赛，杯赛/跨联赛/欧战不计入积分；"
                "last30=近30天全部比赛数，cross=跨赛事/杯赛场次。",
    }


_PLAYER_STAT_ALIASES = {
    "goals": "goals", "goal": "goals", "进球": "goals", "射手": "goals", "射手榜": "goals",
    "goal_assist": "goal_assist", "assists": "goal_assist", "assist": "goal_assist",
    "助攻": "goal_assist", "助攻榜": "goal_assist",
    "rating": "rating", "ratings": "rating", "评分": "rating", "场均评分": "rating",
}


def t_get_player_stats(args):
    ws = _ws()
    data = ws.player_stats.load()
    if not data or not isinstance(data.get("leagues"), dict) or not data["leagues"]:
        raise ValueError("球员榜数据还没有生成（数据/球员数据.json 不存在或为空），"
                         "请稍后再试或在页面「球员榜」点「立即更新」")
    leagues = data["leagues"]
    avail = list(leagues.keys())
    lg_q = str(args.get("league") or "").strip() or "英超"
    chosen = lg_q if lg_q in leagues else None
    if chosen is None:
        cand = [k for k in avail if lg_q.lower() in k.lower() or k.lower() in lg_q.lower()]
        if cand:
            chosen = cand[0]
    if chosen is None:
        if not args.get("league") and avail:
            chosen = avail[0]
        else:
            raise ValueError("球员榜里没有联赛「%s」。可用联赛：%s" % (lg_q, "、".join(avail)))
    raw_stat = str(args.get("stat") or "goals").strip()
    stat = _PLAYER_STAT_ALIASES.get(raw_stat.lower(),
                                    _PLAYER_STAT_ALIASES.get(raw_stat, "goals"))
    limit = int(_clamp(args.get("limit"), 12, 1, 15))
    lb = leagues[chosen] or {}
    stats = lb.get("stats") or {}
    rows = (stats.get(stat) or [])[:limit]
    labels = {"goals": "进球", "goal_assist": "助攻", "rating": "场均评分"}
    return {
        "league": chosen, "season": lb.get("season") or "",
        "stat": stat, "statLabel": labels.get(stat, stat),
        "updatedAt": data.get("updatedAt") or "",
        "availableLeagues": avail,
        "rows": [{"rank": r.get("rank"), "name": r.get("name"),
                  "team": r.get("team"), "value": r.get("value"),
                  "matches": r.get("matches"), "minutes": r.get("minutes")}
                 for r in rows],
        "errors": (data.get("errors") or [])[:3],
    }


def t_get_leagues(args):
    ws = _ws()
    cfg = ws.load_league_cfg()
    teams = _dataset(ws)["info"]["teamList"]
    assigned = cfg.get("teams") or {}
    cnt = Counter()
    for t in assigned:
        cnt[assigned[t]] += 1
    rows = [{"league": k, "strength": _r(v, 3), "assignedTeams": cnt.get(k, 0)}
            for k, v in sorted((cfg.get("leagues") or {}).items(),
                               key=lambda kv: -float(kv[1] or 0))]
    return {
        "leagues": rows,
        "default_strength": ws.DEFAULT_LEAGUE_STRENGTH,
        "totalTeams": len(teams),
        "assignedTeams": len(assigned),
        "unassignedTeams": max(0, len(teams) - len(assigned)),
        "note": "联赛强度以英超=1.00为基准；跨联赛对阵按强度比折算 λ，同联赛自动抵消；"
                "未分配球队按虚拟强度 0.65 计。",
    }


def t_get_model_performance(args):
    ws = _ws()
    max_tests = int(_clamp(args.get("max_tests"), 60, 20, 150))
    d = ws.model_performance({"dataFile": _datafile(ws), "maxTests": max_tests})
    out = dict(d or {})
    out.setdefault("note", "回测为时间前向滚动评估：每场只用该场之前的数据训练，对数损失越低越好。")
    return out


def t_get_model_benchmark(args):
    ws = _ws()
    max_tests = int(_clamp(args.get("max_tests"), 150, 20, 150))
    d = ws.model_benchmark({"dataFile": _datafile(ws), "maxTests": max_tests})
    out = dict(d or {})
    out.setdefault("note", "统计评测基于时间前向滚动回测；ci95 为 Bootstrap 95% 置信区间，"
                           "significance 为 Diebold-Mariano 检验（对比固定基准 [0.45,0.25,0.30]）。")
    return out


def t_get_model_drift(args):
    ws = _ws()
    max_tests = int(_clamp(args.get("max_tests"), 150, 20, 150))
    d = ws.model_drift({"dataFile": _datafile(ws), "maxTests": max_tests})
    out = dict(d or {})
    out.setdefault("note", "漂移监控只提示复核，不会自动改动模型或数据；告警分 warn / critical 两级。")
    return out


def t_search_knowledge_base(args):
    import knowledge_base
    q = str(args.get("query") or "").strip()
    if not q:
        raise ValueError("缺少检索关键词（query）")
    k = int(_clamp(args.get("top_k"), 4, 1, 8))
    hits = knowledge_base.search(q, top_k=k)
    out = []
    for h in hits:
        out.append({
            "title": h.get("title"),
            "heading": h.get("heading"),
            "score": h.get("score"),
            "snippet": h.get("snippet"),
            "ref": "[来源: %s]" % (h.get("title") or "知识库"),
        })
    return {
        "query": q,
        "count": len(out),
        "hits": out,
        "note": ("以上为本地知识库检索结果（用于概念/口径/用法说明）；实时比分、概率、"
                 "积分榜与伤停仍以 analyze_match / get_standings / get_match_intel 等工具为准。"
                 if out else "知识库里没有找到相关内容；可以换个关键词，或如实说明资料不足。"),
    }


def t_explain_ai_term(args):
    import ai_glossary
    term_q = str(args.get("term") or "").strip()
    query = str(args.get("query") or "").strip()
    if term_q:
        out = ai_glossary.explain_term(term_q)
        out["note"] = ("解释来自本地 AI 术语库（ai_glossary.py），格式由 prompt_templates 的 "
                       "glossary_explain 模板渲染；如需延伸可继续用 explain_ai_term 查相关术语。")
        return out
    if not query and not str(args.get("category") or "").strip():
        raise ValueError("缺少要解释的术语（term）或搜索关键词（query）")
    category = str(args.get("category") or "").strip()
    limit = int(_clamp(args.get("limit"), 8, 1, 30))
    items = ai_glossary.search_terms(query, category=category, limit=limit)
    if not items:
        return {
            "found": False, "query": query, "category": category,
            "count": 0, "items": [],
            "categories": ai_glossary.list_categories(),
            "note": "术语库里没有匹配的术语；可以换个关键词，或直接传 term 指定术语名。",
        }
    return {
        "found": True, "query": query, "category": category,
        "count": len(items),
        "items": [{
            "id": it["id"], "term": it["term"], "en": it["en"],
            "category": it["category"], "categoryLabel": it["categoryLabel"],
            "aliases": it["aliases"], "definition": it["definition"],
            "inSystem": it["inSystem"],
        } for it in items],
        "note": "以上为本地 AI 术语库搜索结果；需要完整说明时把 term 传给 explain_ai_term。",
    }


def t_get_data_overview(args):
    ws = _ws()
    ds = _dataset(ws)
    info = ds["info"]
    try:
        catalog = [{"file": c.get("file"), "name": c.get("name"),
                    "matches": c.get("matches"), "teams": c.get("teams"),
                    "from": c.get("from"), "to": c.get("to")}
                   for c in ws.dataset_catalog()]
    except Exception:
        catalog = []
    try:
        fx_count = ws.fixtures_mod.payload().get("manualCount")
    except Exception:
        fx_count = None
    try:
        pst = ws.player_stats.status()
    except Exception:
        pst = None
    try:
        est = ws.experts_status()
    except Exception:
        est = None
    try:
        import knowledge_base
        kb_st = knowledge_base.status(light=True)
    except Exception:
        kb_st = None
    return {
        "database": {"name": info.get("name"), "file": info.get("file"),
                     "matches": info.get("matches"), "teams": info.get("teams"),
                     "from": info.get("from"), "to": info.get("to")},
        "datasets": catalog[:12],
        "fixtures": {"manualCount": fx_count},
        "playerStats": ({"updatedAt": pst.get("updatedAt"), "stale": pst.get("stale"),
                         "nLeagues": pst.get("nLeagues"), "busy": pst.get("busy")}
                        if pst else None),
        "experts": ({"trained": est.get("trained"), "trainedAt": est.get("trainedAt"),
                     "markets": est.get("markets")}
                    if isinstance(est, dict) else None),
        "tools": ["analyze_match", "get_team", "compare_teams", "get_match_intel",
                  "search_teams", "list_fixtures", "get_standings",
                  "get_player_stats", "get_leagues", "get_data_overview",
                  "get_model_performance", "get_model_benchmark", "get_model_drift",
                  "search_knowledge_base", "explain_ai_term"],
        "knowledgeBase": kb_st,
        "note": "数据库是唯一比分仓库 数据/球队数据库.csv；对阵表是用户手动录入；"
                "球员榜每日自动更新；AI 助手通过 function calling 调用上述工具取真实数据，"
                "知识库用于模型口径与系统说明检索。",
    }


_REGISTRY = {
    "analyze_match": t_analyze_match,
    "get_team": t_get_team,
    "compare_teams": t_compare_teams,
    "get_match_intel": t_get_match_intel,
    "search_teams": t_search_teams,
    "list_fixtures": t_list_fixtures,
    "get_standings": t_get_standings,
    "get_player_stats": t_get_player_stats,
    "get_leagues": t_get_leagues,
    "get_data_overview": t_get_data_overview,
    "get_model_performance": t_get_model_performance,
    "get_model_benchmark": t_get_model_benchmark,
    "get_model_drift": t_get_model_drift,
    "search_knowledge_base": t_search_knowledge_base,
    "explain_ai_term": t_explain_ai_term,
}


def tool_names():
    """按定义顺序返回全部工具名（供能力栈状态与测试使用）。"""
    return [name for name, _, _ in _TOOL_DEFS]


def build_tools():
    """返回 (OpenAI tools 数组, 工具注册表)。"""
    specs = [{
        "type": "function",
        "function": {"name": name, "description": desc, "parameters": params},
    } for name, desc, params in _TOOL_DEFS]
    return specs, dict(_REGISTRY)


if __name__ == "__main__":
    # 自检：打印工具清单与参数概要（不访问网络）
    s, r = build_tools()
    print(json.dumps({
        "count": len(s),
        "tools": [{"name": x["function"]["name"],
                   "required": x["function"]["parameters"].get("required", [])}
                  for x in s],
        "registry": sorted(r.keys()),
    }, ensure_ascii=False, indent=2))
