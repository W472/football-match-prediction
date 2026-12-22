# -*- coding: utf-8 -*-
"""
=====================================================================
足球比赛分析模型（Dixon-Coles 双泊松 + 时间衰减 + 岭正则）
---------------------------------------------------------------------
输入：你自己给的历史比分数据（CSV / JSON），或直接给球队评分delan
输出：
    1) 竞彩胜平负（1X2）概率与公平赔率
    2) 竞彩让球胜平负（整数让球）
    3) 竞彩比分（含胜其他/平其他/负其他）与竞彩总进球数（0~7+）
    4) 净胜球分布、双方进球
    5) 若输入博彩赔率，自动算价值（EV）与近似凯利下注比例
    6) 回测：对数损失 / 准确率 / 校准表，用来看模型到底准不准

依赖：纯 Python 标准库，无需 pip 安装任何东西。

三种用法
--------
A. 改下面 CONFIG 区，然后直接运行：
       python football_model.py
B. 手动逐场录入比分（数据你自己敲）：
       python football_model.py --entry
C. 回测模型是否有预测能力：
       python football_model.py --backtest
其他：--gen-demo 生成模拟数据集；--save 保存模型；--model 载入模型直接预测。
=====================================================================
"""

import argparse
import csv
import json
import math
import os
import random
import re
import sys
import unicodedata
from datetime import date, datetime, timedelta

# =====================================================================
#  CONFIG —— 你平时只需要改这一段
# =====================================================================
DATA_FILE = "示例数据.csv"          # 历史比分数据（CSV 或 JSON）
HOME_TEAM = "曼城"                  # 主队
AWAY_TEAM = "阿森纳"                # 客队
NEUTRAL = False                     # 中立场？True 则不计主场优势
HOME_ADJUST = 1.00                  # 主队赛前主观修正（伤停/轮换，0.9=打九折）
AWAY_ADJUST = 1.00                  # 客队赛前主观修正
HALF_LIFE_DAYS = 120                # 时间衰减半衰期（天），越小越看近期状态
RIDGE = 0.16                        # 岭正则强度，样本少就调大（0.02~0.5）
MAX_GOALS = 10                      # 比分矩阵上限（10 球以上可忽略）
MARKET_ODDS = None                  # 1X2 赔率，格式 (1.85, 3.60, 4.20)，没有就 None
# =====================================================================


# ---------------------------------------------------------------------
# 0. 通用小工具：中英文混排对齐
# ---------------------------------------------------------------------
def _cw(ch):
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def dwidth(s):
    return sum(_cw(c) for c in str(s))


def pad(s, width, align="<"):
    s = str(s)
    gap = width - dwidth(s)
    if gap <= 0:
        return s
    if align == ">":
        return " " * gap + s
    if align == "^":
        left = gap // 2
        return " " * left + s + " " * (gap - left)
    return s + " " * gap


def print_table(headers, rows, aligns=None, indent=2):
    aligns = aligns or ["<"] * len(headers)
    body = [[str(c) for c in r] for r in rows]
    widths = [max(dwidth(headers[i]), max((dwidth(r[i]) for r in body), default=0))
              for i in range(len(headers))]
    pre = " " * indent
    print(pre + "  ".join(pad(h, widths[i], "^") for i, h in enumerate(headers)))
    print(pre + "  ".join("-" * widths[i] for i in range(len(headers))))
    for r in body:
        print(pre + "  ".join(pad(c, widths[i], aligns[i]) for i, c in enumerate(r)))


def hr(title="", width=66, ch="="):
    if not title:
        print(ch * width)
        return
    side = (width - dwidth(title) - 2) // 2
    side = max(side, 1)
    print(ch * side + " " + title + " " + ch * max(width - dwidth(title) - 2 - side, 1))


def pct(x, digits=1):
    return f"{x * 100:.{digits}f}%"


def odds(x):
    if x is None or x <= 0 or x == float("inf"):
        return "—"
    return f"{x:.2f}"


# ---------------------------------------------------------------------
# 1. 数据读取
# ---------------------------------------------------------------------
COL_ALIAS = {
    "date": ["日期", "比赛日期", "date", "time", "时间"],
    "home": ["主队", "主场", "home", "hometeam", "主"],
    "away": ["客队", "客场", "away", "awayteam", "客"],
    "hg": ["主队进球", "主队得分", "hg", "homegoal", "homegoals", "比分主", "主队比分"],
    "ag": ["客队进球", "客队得分", "ag", "awaygoal", "awaygoals", "比分客", "客队比分"],
    "ht": ["半场比分", "半场", "上半场比分", "上半场", "ht", "htscore", "halftime"],
    # 有些数据只有一列合成比分（如 2-1），没有主/客进球两列，作为兜底
    "score": ["比分", "全场比分", "完场比分", "最终比分", "比数", "score", "result",
              "ftscore", "fulltimescore", "scoreft", "matchscore"],
}


def _norm(s):
    return str(s).strip().lower().replace(" ", "").replace("_", "")


def _parse_date(v):
    s = str(v).strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%Y%m%d", "%d/%m/%Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"无法解析日期：{v!r}（建议写成 2026-03-15）")


def _parse_ht(v):
    """解析半场比分：'1-0' / '1:0' / [1, 0] → [1, 0]；空/无效返回 None。"""
    if v is None:
        return None
    if isinstance(v, (list, tuple)) and len(v) == 2:
        try:
            h, a = int(v[0]), int(v[1])
        except (TypeError, ValueError):
            return None
        return [h, a] if 0 <= h <= 30 and 0 <= a <= 30 else None
    s = str(v).strip()
    if not s:
        return None
    for sep in ("-", ":", "："):
        if sep in s:
            parts = s.split(sep)
            if len(parts) == 2 and parts[0].strip().isdigit() and parts[1].strip().isdigit():
                h, a = int(parts[0]), int(parts[1])
                return [h, a] if h <= 30 and a <= 30 else None
            return None
    return None


def _split_score(v):
    """解析合成比分列：'2-1' / '2:1' / '2：1' → (2, 1)；无效返回 None。"""
    m = re.search(r"(\d+)\s*[-:：]\s*(\d+)", str(v))
    return (int(m.group(1)), int(m.group(2))) if m else None


def load_matches(path):
    """读取历史比分。返回 [{'date':date,'home':str,'away':str,'hg':int,'ag':int}, ...]"""
    if not os.path.exists(path):
        raise FileNotFoundError(f"找不到数据文件：{path}")

    if path.lower().endswith(".json"):
        with open(path, "r", encoding="utf-8-sig") as f:
            raw = json.load(f)
        items = raw.get("matches", raw) if isinstance(raw, dict) else raw
        out = []
        for r in items:
            ht_raw = r.get("ht")
            if ht_raw is None:
                ht_raw = r.get("半场比分") or r.get("半场")
            out.append({
                "date": _parse_date(r.get("date") or r.get("日期")),
                "home": str(r.get("home") or r.get("主队")).strip(),
                "away": str(r.get("away") or r.get("客队")).strip(),
                "hg": int(r.get("hg") if r.get("hg") is not None else r.get("主队进球")),
                "ag": int(r.get("ag") if r.get("ag") is not None else r.get("客队进球")),
                "ht": _parse_ht(ht_raw),
            })
        return sorted(out, key=lambda m: m["date"])

    # CSV / TSV
    text = None
    for enc in ("utf-8-sig", "gbk", "utf-8"):
        try:
            with open(path, "r", encoding=enc) as f:
                text = f.read()
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("CSV 编码无法识别，请另存为 UTF-8 或 GBK")

    sample = text[:2000]
    delim = "\t" if sample.count("\t") > sample.count(",") else ","
    rows = list(csv.reader(text.splitlines(), delimiter=delim))
    rows = [r for r in rows if any(str(c).strip() for c in r)]
    if not rows:
        raise ValueError("数据文件是空的")

    header = [_norm(c) for c in rows[0]]
    idx = {}
    for key, names in COL_ALIAS.items():
        idx[key] = next((i for i, h in enumerate(header)
                         if h in [_norm(n) for n in names]), None)
    required = ("date", "home", "away")
    missing = [k for k in required if idx.get(k) is None]
    if missing:
        raise ValueError(
            "表头缺少列：%s\n需要：日期,主队,客队,主队进球,客队进球（可选：半场比分）"
            % ",".join(missing))
    hg_i, ag_i = idx.get("hg"), idx.get("ag")
    sc_i = idx.get("score")        # 合成比分层，缺主/客两列时兜底
    if (hg_i is None or ag_i is None) and sc_i is None:
        raise ValueError(
            "表头缺少列：主队进球/客队进球（也没有可拆分的「比分」列）\n"
            "需要：日期,主队,客队,主队进球,客队进球（可选：半场比分）")
    need_max = max(idx["date"], idx["home"], idx["away"],
                   hg_i if hg_i is not None else -1,
                   ag_i if ag_i is not None else -1,
                   sc_i if sc_i is not None else -1)
    ht_i = idx.get("ht")            # 半场比分是可选列

    out = []
    for r in rows[1:]:
        if len(r) <= need_max:
            continue
        if hg_i is not None and ag_i is not None:
            try:
                hg = int(float(str(r[hg_i]).strip()))
                ag = int(float(str(r[ag_i]).strip()))
            except (ValueError, IndexError):
                continue
        else:
            sc = _split_score(r[sc_i])
            if sc is None:
                continue
            hg, ag = sc
        ht = None
        if ht_i is not None and len(r) > ht_i:
            ht = _parse_ht(r[ht_i])
        out.append({
            "date": _parse_date(r[idx["date"]]),
            "home": str(r[idx["home"]]).strip(),
            "away": str(r[idx["away"]]).strip(),
            "hg": hg, "ag": ag,
            "ht": ht,
        })
    if not out:
        raise ValueError("没有解析到任何有效比赛记录")
    return sorted(out, key=lambda m: m["date"])


def save_matches(matches, path):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["日期", "主队", "客队", "主队进球", "客队进球", "半场比分"])
        for m in matches:
            ht = m.get("ht")
            w.writerow([m["date"].isoformat(), m["home"], m["away"], m["hg"], m["ag"],
                        ("%d-%d" % (ht[0], ht[1])) if ht else ""])


def load_league_config(path):
    """读联赛配置（数据/联赛配置.json）：返回 (球队→联赛, 联赛→强度)。"""
    with open(path, "r", encoding="utf-8-sig") as f:
        cfg = json.load(f)
    raw_teams = cfg.get("teams") or {}
    raw_leagues = cfg.get("leagues") or {}
    teams = {str(k): str(v) for k, v in raw_teams.items() if v}
    leagues = {str(k): float(v) for k, v in raw_leagues.items()
               if isinstance(v, (int, float)) and v > 0}
    return teams, leagues


def load_ratings(path):
    """主观评分模式：CSV 列 = 球队,进攻,防守
    进攻 = 该队场均进球 / 联赛场均单队进球（1.2 表示比平均强 20%）
    防守 = 该队场均失球 / 联赛场均单队进球（0.8 表示比平均少丢 20%）
    """
    matches = []
    with open(path, "r", encoding="utf-8-sig") as f:
        rows = [r for r in csv.reader(f) if any(str(c).strip() for c in r)]
    head = [_norm(c) for c in rows[0]]
    ti = next((i for i, h in enumerate(head) if h in ("球队", "team", "队伍")), 0)
    ai = next((i for i, h in enumerate(head) if h in ("进攻", "attack", "攻")), 1)
    di = next((i for i, h in enumerate(head) if h in ("防守", "defense", "defence", "守")), 2)
    for r in rows[1:]:
        if len(r) <= max(ti, ai, di):
            continue
        name = str(r[ti]).strip()
        if not name:
            continue
        matches.append({"team": name,
                        "attack": float(r[ai]),
                        "defense": float(r[di])})
    if not matches:
        raise ValueError("评分文件没有有效数据")
    return matches


# ---------------------------------------------------------------------
# 2. 模型拟合（Dixon-Coles）
#     log λ主 = mu + home_adv + attack[主] + defense[客]
#     log λ客 = mu        + attack[客] + defense[主]
#     attack/defense 已中心化（均值 0），defense 越大 = 防守越差
# ---------------------------------------------------------------------
# 岭惩罚标度：lam_reg = ridge × RIDGE_SCALE，即固定的先验精度，与球队数量、
# 数据量无关。ridge=0.08 → lam_reg=4，相当于每队 2 场左右的“虚拟样本”：
# 只踢了一两场的球队会被拉回联赛平均，数据充足的球队几乎不受影响。
# 标定依据（留出集 1X2 对数损失，越小越好）：
#   稀疏 91 场/80 队：无收缩 1.916，lam=4 → 1.053，lam=16 → 1.036（联赛平均基线 1.061）
#   常规 605 场/18 队：无收缩 0.968，lam=4 → 0.963，lam=16 → 0.959
#   小样本 165 场/18 队：无收缩 1.021，lam=4 → 1.011，lam=8 → 1.008
#   2026-12 · 189 场/115 队 两窗口滚动回测：lam=4 → 1.040/1.072，lam=8 → 1.038/1.067，
#     lam=16 → 1.043/1.073（两个窗口方向一致：lam≈8 最优，再大就压掉大数据球队的真实信号）
# 默认 ridge=0.16（lam=8）：四种场景都在最优或接近最优；
# 想更敢信数据可降到 0.08，球队极多、每队一两场时可加到 0.2~0.3。
RIDGE_SCALE = 50.0

# 平局校准上限：独立泊松（含 DC 低分修正）对平局仍系统性低估——进球被当成
# 独立事件，真实比赛里双方节奏是相关的。fit_model 用 in-sample「实际平局率
# ÷ 平均预测平局率」估计补偿系数（样本越少越向 1 收缩），最高只到 1.25，
# 防止几十场样本把平局抬飞。补偿在 draw_calibrate 里按矩阵级做，各玩法自洽。
DRAW_BOOST_MAX = 1.25


def _tau(x, y, lh, la, rho):
    if x == 0 and y == 0:
        v = 1.0 - lh * la * rho
    elif x == 0 and y == 1:
        v = 1.0 + lh * rho
    elif x == 1 and y == 0:
        v = 1.0 + la * rho
    elif x == 1 and y == 1:
        v = 1.0 - rho
    else:
        return 1.0
    return max(v, 1e-9)


def _center_split(aat, adf, mu, hadv):
    """主客场拆分项中心化，同时做等价重参数化保证所有主/客 λ 不变。

    记 x = mean(aat) - mean(adf)。中心化 aat-=x1、adf-=x2 后：
      主队 log λ 偏移 -(x1-x2) = -x，客队 log λ 偏移 +(x1-x2) = +x。
    hadv 只作用于主队，因此必须同时把 mu 减 x、hadv 加 2x 才能两边抵消；
    若只把 x 加到 hadv，客队 λ 会白白乘 exp(x) 产生系统性偏移。
    """
    T = len(aat)
    maa = sum(aat) / T
    mda = sum(adf) / T
    for t in range(T):
        aat[t] -= maa
        adf[t] -= mda
    x = maa - mda
    mu -= x
    hadv += 2.0 * x
    return mu, hadv


def fit_model(matches, half_life_days=120.0, ridge=0.16,
              max_iter=400, tol=1e-8, ref_date=None, verbose=False, split_min=12.0,
              form_half_life=0.0, form_ridge=0.5, weight_of=None):
    """用历史比分拟合球队攻防参数（加权 MAP，坐标牛顿 + 信赖域）。

    - ridge 是真正的岭惩罚：参数偏离 0（= 联赛平均）时会被拉回，
      样本越少的球队被收缩得越厉害，避免小样本球队参数跑飞。
    - 每队加权出场 ≥ split_min（默认 12）场时启用主客场拆分：额外估计
      「主场溢价」，数据不够就不拆，免得把噪声当战术风格。
    - form_half_life > 0 时启用「近期状态」：在长期实力（half_life_days）
      之上再估一组短半衰期（如 21 天）的攻防偏移，用 form_ridge 强收缩
      压住噪声。状态项只捕捉「球队自己最近 vs 平时」的偏差，联赛整体的
      近期趋势由中心化归入 mu。
    - weight_of 可选：callable(match) → 额外权重乘数（默认 1），叠在时间衰减
      之上，用于「大换血 / 断点前降权」等实验。
    """
    if len(matches) < 10:
        raise ValueError(f"只有 {len(matches)} 场，样本太少（至少 10 场，建议 50 场以上）。"
                         f"可以先 `python football_model.py --gen-demo` 跑通，再换成自己的数据")

    ms = sorted(matches, key=lambda m: m["date"])
    ref = ref_date or ms[-1]["date"]
    teams = sorted({m["home"] for m in ms} | {m["away"] for m in ms})
    T = len(teams)
    tid = {t: k for k, t in enumerate(teams)}

    n = len(ms)
    hg = [m["hg"] for m in ms]
    ag = [m["ag"] for m in ms]
    hi = [tid[m["home"]] for m in ms]
    ai = [tid[m["away"]] for m in ms]

    hl = max(float(half_life_days), 1e-6)
    w = [0.5 ** (max((ref - m["date"]).days, 0) / hl) for m in ms]
    if weight_of is not None:
        w = [x * max(float(weight_of(m)), 0.0) for x, m in zip(w, ms)]
    W = sum(w)

    # 整型下标 + list 代替字典：坐标牛顿的内层循环是拟合热点
    home_idx = [[] for _ in range(T)]
    away_idx = [[] for _ in range(T)]
    wt = [0.0] * T
    # 预累加与参数无关的加权进球常量项：每轮只需累加 w·λ，梯度由「常量 - 累加项」得到
    whg = [w[i] * hg[i] for i in range(n)]
    wag = [w[i] * ag[i] for i in range(n)]
    c_hg = [0.0] * T                  # 各队主场 w·hg
    c_ag = [0.0] * T                  # 各队客场 w·ag
    c_home_ag = [0.0] * T             # 各队主场 w·ag
    c_away_hg = [0.0] * T             # 各队客场 w·hg
    for i in range(n):
        h = hi[i]
        a = ai[i]
        wi = w[i]
        home_idx[h].append(i)
        away_idx[a].append(i)
        wt[h] += wi
        wt[a] += wi
        c_hg[h] += whg[i]
        c_ag[a] += wag[i]
        c_home_ag[h] += wag[i]
        c_away_hg[a] += whg[i]
    c_att = [c_hg[t] + c_ag[t] for t in range(T)]
    c_def = [c_home_ag[t] + c_away_hg[t] for t in range(T)]
    total_whg = sum(whg)

    att = [0.0] * T
    dfn = [0.0] * T
    aat = [0.0] * T                     # 主场进攻溢价（客场取反）
    adf = [0.0] * T                     # 客场防守溢价（主场取反）
    total_goals = sum((hg[i] + ag[i]) * w[i] for i in range(n))
    mu = math.log(max(total_goals, 1e-6) / W / 2.0)
    hadv = math.log(1.10)

    # 近期状态块：短半衰期权重 + 更强的岭收缩，只让「最近的偏差」推动它
    use_form = bool(form_half_life and form_half_life > 0)
    fhl = max(float(form_half_life or 1.0), 1e-6)
    wf = [0.5 ** (max((ref - m["date"]).days, 0) / fhl) for m in ms] if use_form else w
    fatt = [0.0] * T
    fdfn = [0.0] * T
    lam_form = max(form_ridge, 0.0) * RIDGE_SCALE

    # 岭惩罚强度 = ridge × RIDGE_SCALE（先验精度，与球队数量无关）。
    # 固定精度才能让“只踢了 1-2 场”的球队被强烈拉向联赛平均，
    # 而数据充足的球队几乎不受影响。
    lam_reg = max(ridge, 0.0) * RIDGE_SCALE
    LIM = 3.0                       # 参数硬上限，防止 exp 溢出
    limit = 0.5                     # 单步最大步长（信赖域半径）

    # 主客场拆分：加权出场太少就不拆，否则只会拟合噪声
    games_per_team = sum(wt) / 2.0 / T
    use_split = games_per_team >= split_min and T >= 4

    rng_T = range(T)
    _exp = math.exp
    _log = math.log

    # 预计算每场的线性预测 z = log λ 与 λ = exp(z)。
    # log(exp(z)) 直接用 z 计算对数似然，省去每次 objective 的 2n 次 math.log。
    def lam_all():
        zh = [0.0] * n
        za = [0.0] * n
        if use_split:
            if use_form:
                for i in range(n):
                    h = hi[i]; a = ai[i]
                    zh[i] = mu + hadv + att[h] + aat[h] + dfn[a] - adf[a] + fatt[h] + fdfn[a]
                    za[i] = mu + att[a] - aat[a] + dfn[h] + adf[h] + fatt[a] + fdfn[h]
            else:
                for i in range(n):
                    h = hi[i]; a = ai[i]
                    zh[i] = mu + hadv + att[h] + aat[h] + dfn[a] - adf[a]
                    za[i] = mu + att[a] - aat[a] + dfn[h] + adf[h]
        else:
            if use_form:
                for i in range(n):
                    h = hi[i]; a = ai[i]
                    zh[i] = mu + hadv + att[h] + dfn[a] + fatt[h] + fdfn[a]
                    za[i] = mu + att[a] + dfn[h] + fatt[a] + fdfn[h]
            else:
                base_h = mu + hadv
                for i in range(n):
                    h = hi[i]; a = ai[i]
                    zh[i] = base_h + att[h] + dfn[a]
                    za[i] = mu + att[a] + dfn[h]
        lh = [_exp(z) for z in zh]
        la = [_exp(z) for z in za]
        return lh, la, zh, za

    def objective(lh, la, zh, za):
        pen = pen_form = 0.0
        for t in rng_T:
            pen += att[t] * att[t] + dfn[t] * dfn[t]
            if use_split:
                pen += aat[t] * aat[t] + adf[t] * adf[t]
            if use_form:
                pen_form += fatt[t] * fatt[t] + fdfn[t] * fdfn[t]
        s = 0.0
        for i in range(n):
            s += w[i] * (hg[i] * zh[i] - lh[i])
            s += w[i] * (ag[i] * za[i] - la[i])
        return s - 0.5 * (lam_reg * pen + lam_form * pen_form)

    best = None                     # (目标值, att, dfn, aat, adf, mu, hadv, fatt, fdfn)
    prev_obj = None
    lh, la, zh, za = lam_all()
    best = (objective(lh, la, zh, za), list(att), list(dfn), list(aat), list(adf), mu, hadv,
            list(fatt), list(fdfn))

    for _ in range(max_iter):
        # --- 进攻 ---
        lh, la, zh, za = lam_all()
        max_step = 0.0
        acc = [0.0] * T
        for i in range(n):
            wi = w[i]
            acc[hi[i]] += wi * lh[i]
            acc[ai[i]] += wi * la[i]
        for t in rng_T:
            h = acc[t]
            g = c_att[t] - h
            denom = h + lam_reg
            step = (g - lam_reg * att[t]) / denom if denom > 0 else 0.0
            if step > limit:
                step = limit
            elif step < -limit:
                step = -limit
            v = att[t] + step
            att[t] = LIM if v > LIM else (-LIM if v < -LIM else v)
            if step < 0:
                step = -step
            if step > max_step:
                max_step = step

        # --- 防守 ---
        lh, la, zh, za = lam_all()
        acc = [0.0] * T
        for i in range(n):
            wi = w[i]
            acc[hi[i]] += wi * la[i]          # t 主场 → 影响客队 λ
            acc[ai[i]] += wi * lh[i]          # t 客场 → 影响主队 λ
        for t in rng_T:
            h = acc[t]
            g = c_def[t] - h
            denom = h + lam_reg
            step = (g - lam_reg * dfn[t]) / denom if denom > 0 else 0.0
            if step > limit:
                step = limit
            elif step < -limit:
                step = -limit
            v = dfn[t] + step
            dfn[t] = LIM if v > LIM else (-LIM if v < -LIM else v)
            if step < 0:
                step = -step
            if step > max_step:
                max_step = step

        # --- 主客场拆分（样本够才启用）---
        if use_split:
            lh, la, zh, za = lam_all()
            p1 = [0.0] * T                # 主场 w·lh
            p2 = [0.0] * T                # 客场 w·la
            q1 = [0.0] * T                # 主场 w·la
            q2 = [0.0] * T                # 客场 w·lh
            for i in range(n):
                h = hi[i]; a = ai[i]; wi = w[i]
                wlh = wi * lh[i]
                wla = wi * la[i]
                p1[h] += wlh
                p2[a] += wla
                q1[h] += wla
                q2[a] += wlh
            for t in rng_T:
                h = p1[t] + p2[t]              # t 主场：进攻溢价
                g = c_hg[t] - c_ag[t] - (p1[t] - p2[t])
                denom = h + lam_reg
                step = (g - lam_reg * aat[t]) / denom if denom > 0 else 0.0
                if step > limit:
                    step = limit
                elif step < -limit:
                    step = -limit
                v = aat[t] + step
                aat[t] = LIM if v > LIM else (-LIM if v < -LIM else v)
                if step < 0:
                    step = -step
                if step > max_step:
                    max_step = step

                h = q1[t] + q2[t]              # t 主场：防守更稳（丢球更少）
                g = c_home_ag[t] - c_away_hg[t] - (q1[t] - q2[t])
                denom = h + lam_reg
                step = (g - lam_reg * adf[t]) / denom if denom > 0 else 0.0
                if step > limit:
                    step = limit
                elif step < -limit:
                    step = -limit
                v = adf[t] + step
                adf[t] = LIM if v > LIM else (-LIM if v < -LIM else v)
                if step < 0:
                    step = -step
                if step > max_step:
                    max_step = step

        # --- 中心化（把公共部分收进 mu，保证可识别）---
        ma = sum(att) / T
        md = sum(dfn) / T
        for t in rng_T:
            att[t] -= ma
            dfn[t] -= md
        mu += ma + md
        if use_split:
            mu, hadv = _center_split(aat, adf, mu, hadv)
        if use_form:
            mfa = sum(fatt) / T
            mfd = sum(fdfn) / T
            for t in rng_T:
                fatt[t] -= mfa
                fdfn[t] -= mfd
            mu += mfa + mfd                  # 联赛整体的近期趋势归入基准

        # --- 主场优势 ---
        lh, la, zh, za = lam_all()
        h = 0.0
        for i in range(n):
            h += w[i] * lh[i]
        g = total_whg - h
        if h > 0:
            raw_step = g / h
            cstep = limit if raw_step > limit else (-limit if raw_step < -limit else raw_step)
            hv = hadv + cstep
            hadv = 1.2 if hv > 1.2 else (-0.6 if hv < -0.6 else hv)
            if raw_step < 0:
                raw_step = -raw_step
            if raw_step > max_step:
                max_step = raw_step

        # --- 目标下降就回退并缩小步长（保证单调改进）---
        lh, la, zh, za = lam_all()
        cur = objective(lh, la, zh, za)
        if cur < best[0] - 1e-9:
            att = list(best[1])
            dfn = list(best[2])
            aat = list(best[3])
            adf = list(best[4])
            mu, hadv = best[5], best[6]
            fatt = list(best[7])
            fdfn = list(best[8])
            limit = max(limit * 0.5, 0.02)
            continue
        if cur > best[0]:
            best = (cur, list(att), list(dfn), list(aat), list(adf), mu, hadv,
                    list(fatt), list(fdfn))

        if max_step < 1e-7:
            break
        if prev_obj is not None and abs(cur - prev_obj) < tol * max(1.0, abs(prev_obj)):
            break
        prev_obj = cur

    # --- 第二阶段：近期状态（长期参数收敛后单独估计，避免与主块反复拉锯）---
    # 固定 att/dfn/mu，只用短半衰期权重 wf 拟合每队的短期攻防偏移：
    # λ 已包含长期预测，form 只负责解释「最近 vs 平时」的残差。
    if use_form:
        for _ in range(10):
            lh, la, zh, za = lam_all()
            max_step = 0.0
            for t in rng_T:
                g = h = 0.0
                for i in home_idx[t]:
                    g += wf[i] * (hg[i] - lh[i]); h += wf[i] * lh[i]
                for i in away_idx[t]:
                    g += wf[i] * (ag[i] - la[i]); h += wf[i] * la[i]
                denom = h + lam_form
                step = (g - lam_form * fatt[t]) / denom if denom > 0 else 0.0
                if step > 0.5:
                    step = 0.5
                elif step < -0.5:
                    step = -0.5
                v = fatt[t] + step
                fatt[t] = LIM if v > LIM else (-LIM if v < -LIM else v)
                if step < 0:
                    step = -step
                if step > max_step:
                    max_step = step

                g = h = 0.0
                for i in home_idx[t]:
                    g += wf[i] * (ag[i] - la[i]); h += wf[i] * la[i]
                for i in away_idx[t]:
                    g += wf[i] * (hg[i] - lh[i]); h += wf[i] * lh[i]
                denom = h + lam_form
                step = (g - lam_form * fdfn[t]) / denom if denom > 0 else 0.0
                if step > 0.5:
                    step = 0.5
                elif step < -0.5:
                    step = -0.5
                v = fdfn[t] + step
                fdfn[t] = LIM if v > LIM else (-LIM if v < -LIM else v)
                if step < 0:
                    step = -step
                if step > max_step:
                    max_step = step
            # 中心化：联赛整体的近期趋势归入 mu，form 只留个体偏差
            mfa = sum(fatt) / T
            mfd = sum(fdfn) / T
            for t in rng_T:
                fatt[t] -= mfa
                fdfn[t] -= mfd
            mu += mfa + mfd
            if max_step < 1e-6:
                break

    # --- 低分修正 rho：在 [-0.25, 0.25] 上搜加权似然峰 ---
    lh, la, zh, za = lam_all()
    # 按四种低分格子预分组，rho 网格搜索时不必逐场判断
    low00, low01, low10, low11 = [], [], [], []
    for i in range(n):
        x = hg[i]
        y = ag[i]
        if x <= 1 and y <= 1:
            item = (lh[i], la[i], w[i])
            if x == 0:
                (low00 if y == 0 else low01).append(item)
            else:
                (low10 if y == 0 else low11).append(item)

    def rho_score(r):
        s = 0.0
        for lh_i, la_i, wi in low00:
            v = 1.0 - lh_i * la_i * r
            s += wi * _log(v if v > 1e-9 else 1e-9)
        for lh_i, la_i, wi in low01:
            v = 1.0 + lh_i * r
            s += wi * _log(v if v > 1e-9 else 1e-9)
        for lh_i, la_i, wi in low10:
            v = 1.0 + la_i * r
            s += wi * _log(v if v > 1e-9 else 1e-9)
        for lh_i, la_i, wi in low11:
            v = 1.0 - r
            s += wi * _log(v if v > 1e-9 else 1e-9)
        return s - 0.5 * (r / 0.10) ** 2      # 很弱的先验，防小样本把 rho 拉飞

    # rho 的合法上界：保证 tau(0,0) 不被压成 0（大比分球队尤其要防）
    prod = 1.0
    if low00:
        prod = max(lh_i * la_i for lh_i, la_i, _ in low00)
    r_cap = min(0.10, 0.9 / max(prod, 1e-6))

    best_rho, best_s = 0.0, -1e18
    r = -0.25
    while r <= r_cap + 1e-12:
        s = rho_score(r)
        if s > best_s:
            best_s, best_rho = s, r
        r += 0.005
    r = max(best_rho - 0.005, -0.25)
    r_end = min(best_rho + 0.005, r_cap)
    while r <= r_end + 1e-12:      # 峰附近再细化一轮
        s = rho_score(r)
        if s > best_s:
            best_s, best_rho = s, r
        r += 0.0005

    # 平局校准：按泊松递推直接算「归一化后对角线和」，与 score_matrix 数值一致
    lh, la, zh, za = lam_all()

    def pred_draw_prob(lh_i, la_i, rho):
        if lh_i < 1e-6:
            lh_i = 1e-6
        elif lh_i > 30.0:
            lh_i = 30.0
        if la_i < 1e-6:
            la_i = 1e-6
        elif la_i > 30.0:
            la_i = 30.0
        ph = [_exp(-lh_i)]
        pa = [_exp(-la_i)]
        for k in range(1, 11):
            ph.append(ph[k - 1] * lh_i / k)
            pa.append(pa[k - 1] * la_i / k)
        t00 = max(1.0 - lh_i * la_i * rho, 1e-9)
        t01 = max(1.0 + lh_i * rho, 1e-9)
        t10 = max(1.0 + la_i * rho, 1e-9)
        t11 = max(1.0 - rho, 1e-9)
        b00 = ph[0] * pa[0]
        b11 = ph[1] * pa[1]
        diag = sum(ph[k] * pa[k] for k in range(11))
        diag += b00 * (t00 - 1.0) + b11 * (t11 - 1.0)
        total = sum(ph) * sum(pa)
        total += (b00 * (t00 - 1.0) + ph[0] * pa[1] * (t01 - 1.0)
                  + ph[1] * pa[0] * (t10 - 1.0) + b11 * (t11 - 1.0))
        return diag / total if total > 0 else 0.0

    pred_pd = act_pd = 0.0
    for i in range(n):
        pred_pd += pred_draw_prob(lh[i], la[i], best_rho)
        if hg[i] == ag[i]:
            act_pd += 1.0
    draw_boost = 1.0
    if n >= 30 and pred_pd > 1e-12:
        shr = n / (n + 60.0)          # 小样本向 1 收缩
        draw_boost = round(max(1.0, min(DRAW_BOOST_MAX,
                                        1.0 + (act_pd / pred_pd - 1.0) * shr)), 4)

    final_ll = 0.0
    for i in range(n):
        final_ll += w[i] * (hg[i] * zh[i] - lh[i])
        final_ll += w[i] * (ag[i] * za[i] - la[i])

    # --- 参数不确定性：Laplace 对角 Fisher 信息近似 ---
    # 泊松对数似然对 log λ 线性参数 (mu, hadv, att, dfn) 的二阶导对角线
    # 在 MAP 解处近似为 Σ w·λ（再加岭惩罚对应的先验精度 lam_reg），
    # 参数协方差取对角逆 → se = 1/sqrt(info)。只用于把参数估计误差传播
    # 成预测区间（见 prediction_interval），不改变点预测与各玩法概率。
    info_att = [0.0] * T
    info_def = [0.0] * T
    info_mu = 0.0
    info_h = 0.0
    for i in range(n):
        h = hi[i]
        a = ai[i]
        wi = w[i]
        lhi = lh[i]
        lai = la[i]
        info_att[h] += wi * lhi        # t 主场进攻影响主队 λ
        info_att[a] += wi * lai        # t 客场进攻影响客队 λ
        info_def[h] += wi * lai        # t 主场防守影响客队 λ
        info_def[a] += wi * lhi        # t 客场防守影响主队 λ
        info_mu += wi * (lhi + lai)
        info_h += wi * lhi

    def _param_se(info):
        v = info + lam_reg
        return 1.0 / math.sqrt(v) if v > 1e-12 else 9.99

    param_se = {
        "mu": round(1.0 / math.sqrt(info_mu) if info_mu > 1e-12 else 0.25, 5),
        "home_adv": round(1.0 / math.sqrt(info_h) if info_h > 1e-12 else 0.25, 5),
        "attack": {teams[t]: round(_param_se(info_att[t]), 5) for t in rng_T},
        "defense": {teams[t]: round(_param_se(info_def[t]), 5) for t in rng_T},
    }
    model = {
        "model": "Dixon-Coles Poisson",
        "mu": mu,
        "home_adv": hadv,
        "rho": round(max(-0.25, min(r_cap, best_rho)), 4),
        "draw_boost": draw_boost,
        "half_life_days": half_life_days,
        "ridge": ridge,
        "n_matches": n,
        "n_teams": T,
        "league_avg_goals": round(math.exp(mu) * 2.0, 4),
        "ref_date": ref.isoformat(),
        "attack": {teams[t]: round(att[t], 5) for t in rng_T},
        "defense": {teams[t]: round(dfn[t], 5) for t in rng_T},
        # Laplace 对角 Fisher 信息近似的参数标准误（预测区间用）
        "param_se": param_se,
        # 正 = 该队主场相对更强 / 主场防守更好（样本够才有）
        "attack_split": {teams[t]: round(aat[t], 5) for t in rng_T} if use_split else {},
        "defense_split": {teams[t]: round(-adf[t], 5) for t in rng_T} if use_split else {},
        "home_away_split": use_split,
        # 近期状态（正 = 最近状态好于平时；中立场也生效）
        "form_half_life": float(form_half_life) if use_form else 0,
        "form_ridge": float(form_ridge) if use_form else 0,
        "form_attack": {teams[t]: round(fatt[t], 5) for t in rng_T} if use_form else {},
        "form_defense": {teams[t]: round(fdfn[t], 5) for t in rng_T} if use_form else {},
        "games_per_team": round(games_per_team, 1),
        "games": {teams[t]: len(home_idx[t]) + len(away_idx[t]) for t in rng_T},
        "loglik": round(final_ll, 3),
        "fitted_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    if verbose:
        print(f"[拟合完成] 对数似然 {model['loglik']}，rho={model['rho']}，"
              f"主场优势 {math.exp(model['home_adv']):.3f}")
    return model


def tune_hyperparams(matches, half_lives=(60, 120, 240, 480), ridges=(0.08, 0.16, 0.24, 0.40, 0.80),
                     test_matches=None, refit_every=None):
    """时间序列前向验证调参：只用历史拟合、预测接下来一段，挑 1X2 对数损失最小的组合。

    不做随机切分，严格按时间顺序走，避免“用未来预测过去”。验证窗口默认取
    数据的 1/5（90~240 场），并取最近两段相邻窗口的分数平均：单窗口在
    800 场级数据上实测会选到「碰巧好看」的参数——同一组参数在相邻窗口
    反而变差（如 480/0.40 在最后一个窗口 1.038、上一窗口 0.937，而
    120/0.16 是 1.043/0.918），两窗口平均后才能选出真正稳定的组合。
    refit_every 默认取窗口的 1/8。
    """
    ms = sorted(matches, key=lambda m: m["date"])
    if len(ms) < 60:
        raise ValueError("只有 %d 场，至少 60 场才能自动调参（建议 100 场以上）" % len(ms))
    if test_matches is None:
        test_matches = max(90, min(len(ms) // 5, 240))
    test_matches = max(20, min(int(test_matches), len(ms) // 2))
    if refit_every is None:
        refit_every = max(15, test_matches // 8)

    grid = [(hl, rg) for hl in half_lives for rg in ridges]
    scores = {k: [] for k in grid}

    # 验证窗口：默认最后两段相邻窗口（第一段训练集至少 60 场），不够就只留最后一段
    starts = [len(ms) - test_matches]
    if len(ms) - 2 * test_matches >= 60:
        starts.insert(0, len(ms) - 2 * test_matches)

    for start in starts:
        pos = start
        end = min(start + test_matches, len(ms))
        while pos < end:
            block = ms[pos:min(pos + refit_every, end)]
            train = ms[:pos]
            if len(train) >= 20:
                for key in grid:
                    try:
                        m = fit_model(train, key[0], key[1], max_iter=200)
                    except ValueError:
                        continue
                    for mt in block:
                        try:
                            lh, la = expected_goals(m, mt["home"], mt["away"])
                        except KeyError:
                            # 新队按联赛平均兜底，与实盘口径一致
                            lh = math.exp(m["mu"] + m["home_adv"])
                            la = math.exp(m["mu"])
                        P = score_matrix(lh, la, m["rho"], 10)
                        P = draw_calibrate(P, m.get("draw_boost", 1.0))
                        p_h = sum(P[i][j] for i in range(11) for j in range(11) if i > j)
                        p_d = sum(P[i][i] for i in range(11))
                        p_a = max(1.0 - p_h - p_d, 1e-9)
                        hit = (p_h if mt["hg"] > mt["ag"] else
                               p_d if mt["hg"] == mt["ag"] else p_a)
                        scores[key].append(-math.log(max(hit, 1e-9)))
            pos += refit_every

    ranked = []
    for key, vals in scores.items():
        if vals:
            ranked.append({"half_life": key[0], "ridge": key[1],
                           "logloss": sum(vals) / len(vals), "matches": len(vals)})
    if not ranked:
        raise ValueError("历史比赛不够，无法做交叉验证（需要 60 场以上且球队有重复出场）")
    ranked.sort(key=lambda r: r["logloss"])
    best = ranked[0]
    base = next((r for r in ranked
                 if r["half_life"] == 240 and r["ridge"] == 0.08), None)
    return {"half_life": best["half_life"], "ridge": best["ridge"],
            "logloss": round(best["logloss"], 4),
            "base_logloss": round(base["logloss"], 4) if base else None,
            "matches": best["matches"],
            "grid": sorted(ranked, key=lambda r: (r["half_life"], r["ridge"]))}


def model_from_ratings(rating_rows, league_avg_goals=2.70, home_adv_factor=1.14):
    """不训练，直接用主观评分（场均进球倍数）构造模型。
    语义：λ主 = (联赛场均/2) × 主队进攻倍数 × 客队防守倍数 × 主场系数
    所以「进攻 1.20」= 该队场均进球比联赛平均多 20%，「防守 0.80」= 场均失球少 20%。
    """
    att, dfn = {}, {}
    for r in rating_rows:
        att[r["team"]] = math.log(max(r["attack"], 1e-6))
        dfn[r["team"]] = math.log(max(r["defense"], 1e-6))
    return {
        "model": "手动评分（无训练）",
        "mu": math.log(max(league_avg_goals, 0.4) / 2.0),
        "home_adv": math.log(home_adv_factor),
        "rho": -0.03,
        "half_life_days": 0,
        "ridge": 0,
        "n_matches": 0,
        "n_teams": len(att),
        "draw_boost": 1.0,
        "league_avg_goals": league_avg_goals,
        "ref_date": date.today().isoformat(),
        "attack": att,
        "defense": dfn,
        "games": {t: 0 for t in att},
        "loglik": 0,
        "fitted_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


# ---------------------------------------------------------------------
# 3. 概率计算：比分矩阵 → 各市场
# ---------------------------------------------------------------------
def expected_goals(model, home, away, neutral=False, home_adj=1.0, away_adj=1.0):
    mu = model["mu"] + (0.0 if neutral else model["home_adv"])
    a = model["attack"]
    d = model["defense"]
    if home not in a or away not in a:
        miss = [t for t in (home, away) if t not in a]
        raise KeyError(f"模型里没有这些球队：{miss}（请检查队名，或在数据里补上它们的比赛）")
    # 主客场拆分：有就用，没有（自定义评分队/小样本）当 0
    # attack_split 正 = 主场进攻更强；defense_split 正 = 主场防守更稳
    ah = (model.get("attack_split") or {}) if not neutral else {}
    dh = (model.get("defense_split") or {}) if not neutral else {}
    # 近期状态：与主客场无关，中立场也生效
    fa = model.get("form_attack") or {}
    fd = model.get("form_defense") or {}
    # 指数限幅：赛前修正与联赛强度叠加后极端参数也不让 exp 溢出
    lam_h = math.exp(min(mu + a[home] + ah.get(home, 0.0) + d[away] + dh.get(away, 0.0)
                         + fa.get(home, 0.0) + fd.get(away, 0.0), 6.0)) * home_adj
    lam_a = math.exp(min(model["mu"] + a[away] - ah.get(away, 0.0) + d[home] - dh.get(home, 0.0)
                         + fa.get(away, 0.0) + fd.get(home, 0.0), 6.0)) * away_adj
    return max(lam_h, 1e-4), max(lam_a, 1e-4)


def factor_breakdown(model, home, away, neutral=False, home_adj=1.0, away_adj=1.0,
                     league_ratio=1.0, targets=None):
    """把预期进球拆成乘数链，展示每个影响因素的作用（用于解释与调参）。

    λ主 = 联赛基准 × 进攻实力 × 对手防守 × 主场优势 × 联赛强度 × 赛前修正
    λ客 = 联赛基准 × 进攻实力 × 对手防守 × 1 × (1/联赛强度) × 赛前修正

    各项乘数相乘就是未做安全限幅的 λ。传入 targets=(lh, la) 时，
    会把最终 λ 与链式乘积的差额并入“赛前修正”项（限幅/兜底生效时
    才有差额），保证展示的乘数链与输出 λ 精确闭合。
    """
    a = model["attack"]
    d = model["defense"]
    ah = (model.get("attack_split") or {}) if not neutral else {}
    dh = (model.get("defense_split") or {}) if not neutral else {}
    base = math.exp(min(model["mu"], 6.0))
    ha = math.exp(min(model["home_adv"], 2.0)) if not neutral else 1.0
    out = {
        "home": {
            "base": base,
            "attack": math.exp(a[home] + ah.get(home, 0.0)),
            "oppDefense": math.exp(d[away] + dh.get(away, 0.0)),
            "homeAdv": ha,
            "league": league_ratio,
            "adj": home_adj,
        },
        "away": {
            "base": base,
            "attack": math.exp(a[away] - ah.get(away, 0.0)),
            "oppDefense": math.exp(d[home] - dh.get(home, 0.0)),
            "homeAdv": 1.0,
            "league": 1.0 / league_ratio if league_ratio > 0 else 1.0,
            "adj": away_adj,
        },
    }
    for side in ("home", "away"):
        s = out[side]
        lam = 1.0
        for k in ("base", "attack", "oppDefense", "homeAdv", "league", "adj"):
            lam *= s[k]
        s["lambda"] = lam
    if targets is not None:
        for side, lam in zip(("home", "away"), targets):
            s = out[side]
            if s["lambda"] > 0:
                s["adj"] *= lam / s["lambda"]
            s["lambda"] = lam
    return out


def score_matrix(lh, la, rho, max_goals=10):
    # λ 物理限制：过大的 λ 会让 exp(-λ) 下溢、矩阵归一化失效
    lh = max(1e-6, min(float(lh), 30.0))
    la = max(1e-6, min(float(la), 30.0))
    # 泊松概率递推 p(k) = p(k-1)·λ/k，比逐项 pow/factorial 更快且数值等价
    ph = [math.exp(-lh)]
    pa = [math.exp(-la)]
    for k in range(1, max_goals + 1):
        ph.append(ph[k - 1] * lh / k)
        pa.append(pa[k - 1] * la / k)
    M = [[ph[i] * pa[j] for j in range(max_goals + 1)] for i in range(max_goals + 1)]
    M[0][0] *= max(1.0 - lh * la * rho, 1e-9)
    M[0][1] *= max(1.0 + lh * rho, 1e-9)
    M[1][0] *= max(1.0 + la * rho, 1e-9)
    M[1][1] *= max(1.0 - rho, 1e-9)
    s = sum(sum(row) for row in M)
    return [[v / s for v in row] for row in M]


def draw_calibrate(P, k=1.0):
    """平局校准：把矩阵里平局格子的概率放大 k 倍再归一化。

    所有市场都从同一个比分矩阵派生，矩阵级补偿能保持各玩法完全自洽
    （不会出现「1X2 的平局升了、比分表的 1-1 没动」）。k 用 fit_model
    估计的 draw_boost，1.0 表示不校准。
    """
    if not k or k <= 1.0 + 1e-12:
        return P
    n = len(P)
    Q = [[P[i][j] * (k if i == j else 1.0) for j in range(n)] for i in range(n)]
    s = sum(sum(row) for row in Q)
    return [[v / s for v in row] for row in Q]


def _quantile(sorted_vals, q):
    """线性插值分位数（输入必须已升序）。"""
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    pos = max(0.0, min(1.0, float(q))) * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def _dist_summary(vals, lo_q=0.05, hi_q=0.95):
    """把一组蒙特卡洛样本汇总成均值/标准差/分位区间。"""
    s = sorted(float(v) for v in vals)
    n = len(s)
    if not n:
        return {"mean": 0.0, "sd": 0.0, "low": 0.0, "p10": 0.0, "p50": 0.0,
                "p90": 0.0, "high": 0.0}
    mean = sum(s) / n
    var = sum((v - mean) ** 2 for v in s) / n
    return {
        "mean": round(mean, 5),
        "sd": round(math.sqrt(max(var, 0.0)), 5),
        "low": round(_quantile(s, lo_q), 5),
        "p10": round(_quantile(s, 0.10), 5),
        "p50": round(_quantile(s, 0.50), 5),
        "p90": round(_quantile(s, 0.90), 5),
        "high": round(_quantile(s, hi_q), 5),
    }


def prediction_interval(model, home, away, neutral=False, home_adj=1.0, away_adj=1.0,
                        league_ratio=1.0, samples=160, confidence=0.90,
                        seed=20261223, max_goals=10):
    """预测不确定性区间：Laplace 对角 Fisher 信息 + 蒙特卡洛传播。

    口径与 analyze 保持一致：先用 expected_goals 算出基础 λ，再乘赛前修正系数
    （home_adj = 主队进球系数 × 客队失球系数 × 单场修正，away_adj 同理）与
    联赛强度比（主队 ×ratio，客队 ÷ratio），并做 [0.05, 8.0] 限幅。

    每次抽样从参数后验近似 N(θ, se²) 抽：全局 mu（双方共享）、主场优势 hadv
    （仅非中立场主队）、两队各自的进攻/防守参数；把扰动以 exp(Δlog λ) 传播到
    双方 λ 后重新生成比分矩阵（含 rho 与平局校准），统计胜平负 / 大 2.5 球 /
    双方进球 / λ 的分布。返回每个指标 low/p10/p50/p90/high（low/high 按
    confidence 对应分位，默认 90% 区间 = p05~p95）及 method / samples / note。

    区间只反映模型参数估计的不确定性（数据样本与时间权重决定），不包含
    单场偶然性与伤停、红牌等模型外信息。缺少 param_se 的旧模型自动用兜底 SE。
    """
    teams_att = model.get("attack") or {}
    if home not in teams_att or away not in teams_att:
        miss = [t for t in (home, away) if t not in teams_att]
        raise KeyError(f"模型里没有这些球队：{miss}")
    n_samples = max(20, min(int(samples), 2000))
    conf = max(0.5, min(0.99, float(confidence)))
    ratio = float(league_ratio) if league_ratio and league_ratio > 0 else 1.0

    lh0, la0 = expected_goals(model, home, away, neutral, home_adj, away_adj)
    if ratio != 1.0:
        lh0, la0 = lh0 * ratio, la0 / ratio
    lh0 = max(0.05, min(float(lh0), 8.0))
    la0 = max(0.05, min(float(la0), 8.0))

    ps = model.get("param_se") or {}
    se_mu = max(float(ps.get("mu") or 0.05), 1e-4)
    se_home = max(float(ps.get("home_adv") or 0.05), 1e-4)
    se_att = ps.get("attack") or {}
    se_def = ps.get("defense") or {}

    def _team_se(d, team):
        try:
            return max(float(d.get(team, 0.15)), 1e-4)
        except (TypeError, ValueError):
            return 0.15

    rho = float(model.get("rho", 0.0))
    boost = float(model.get("draw_boost", 1.0))
    rng = random.Random(int(seed))
    lh_vals, la_vals, tot_vals = [], [], []
    h_vals, d_vals, a_vals = [], [], []
    over_vals, btts_vals = [], []
    n = max_goals + 1
    for _ in range(n_samples):
        z_mu = rng.gauss(0.0, se_mu)
        z_home = 0.0 if neutral else rng.gauss(0.0, se_home)
        z_lh = (z_mu + z_home
                + rng.gauss(0.0, _team_se(se_att, home))
                + rng.gauss(0.0, _team_se(se_def, away)))
        z_la = (z_mu
                + rng.gauss(0.0, _team_se(se_att, away))
                + rng.gauss(0.0, _team_se(se_def, home)))
        lh = max(0.05, min(lh0 * math.exp(z_lh), 8.0))
        la = max(0.05, min(la0 * math.exp(z_la), 8.0))
        P = draw_calibrate(score_matrix(lh, la, rho, max_goals), boost)
        ph = pd = over = btts = 0.0
        for i in range(n):
            row = P[i]
            for j in range(n):
                p = row[j]
                if i > j:
                    ph += p
                elif i == j:
                    pd += p
                if i + j >= 3:
                    over += p
                if i > 0 and j > 0:
                    btts += p
        pa = max(0.0, 1.0 - ph - pd)
        lh_vals.append(lh)
        la_vals.append(la)
        tot_vals.append(lh + la)
        h_vals.append(ph)
        d_vals.append(pd)
        a_vals.append(pa)
        over_vals.append(over)
        btts_vals.append(btts)

    lo_q = (1.0 - conf) / 2.0
    hi_q = 1.0 - lo_q
    summary = lambda vals: _dist_summary(vals, lo_q, hi_q)
    return {
        "method": "laplace-monte-carlo",
        "confidence": round(conf, 3),
        "quantiles": {"low": round(lo_q, 3), "high": round(hi_q, 3)},
        "samples": n_samples,
        "seed": int(seed),
        "basis": {"lambdaHome": round(lh0, 4), "lambdaAway": round(la0, 4),
                  "leagueRatio": round(ratio, 4), "neutral": bool(neutral)},
        "lambdas": {"home": summary(lh_vals), "away": summary(la_vals),
                    "total": summary(tot_vals)},
        "outcomes": {"home": summary(h_vals), "draw": summary(d_vals),
                     "away": summary(a_vals)},
        "over25": summary(over_vals),
        "btts": summary(btts_vals),
        "note": ("90% 预测区间 = 参数不确定性（加权 MAP 的 Laplace 对角 Fisher 信息近似）"
                 "经蒙特卡洛传播到概率与 λ；只反映数据估计误差，不含单场偶然性、"
                 "伤停或红牌等模型外信息。"),
    }


def fair_line(P):
    """竞彩口径的公平让球数：把让球加到主队比分上，主队胜率恰为 50% 的临界值。

    返回连续值（可为小数），调用方取最近的整数让球作为竞彩推荐线。
    负数 = 主队让球，正数 = 主队受让；越负说明模型认为主队越强。
    """
    n = len(P)
    diff = {}
    for i in range(n):
        for j in range(n):
            diff[i - j] = diff.get(i - j, 0.0) + P[i][j]
    acc = 0.0                              # 累计 P(净胜球 >= d)
    for d in sorted(diff, reverse=True):
        p = diff[d]
        if p <= 0:
            continue
        prev = acc
        acc += p
        if acc >= 0.5:
            # 让球 L 落在 [-d, -d+1) 时赢面从 prev 跳到 acc，线性插值到 50%
            frac = (0.5 - prev) / p if p > 1e-12 else 0.0
            return -d + max(0.0, min(frac, 1.0))
    return 0.0


def estimate_h1_share(matches):
    """从带半场比分的比赛估计「上半场进球占比」；样本少时用常识值 0.45。

    只统计同时有半场比分和全场比分的比赛（0-0 不提供信息，跳过），
    按总进球加权，再按场次向 0.45 收缩，夹在 0.35~0.55 之间。
    返回 (占比, 用到的场次)。
    """
    ht_goals = ft_goals = 0
    n = 0
    for m in matches:
        ht = m.get("ht")
        if not ht:
            continue
        ft = m["hg"] + m["ag"]
        if ft <= 0:
            continue
        ht_goals += min(ht[0] + ht[1], ft)
        ft_goals += ft
        n += 1
    if n < 8 or ft_goals <= 0:
        return 0.45, n
    raw = ht_goals / ft_goals
    w = n / (n + 30.0)
    share = 0.45 + (raw - 0.45) * w
    return max(0.35, min(0.55, share)), n


# ---------------------------------------------------------------------
# 4. 报告输出
# ---------------------------------------------------------------------
def report_prediction(model, home, away, neutral=False, home_adj=1.0, away_adj=1.0,
                      odds_1x2=None, max_goals=10, h1_share=None):
    lh, la = expected_goals(model, home, away, neutral, home_adj, away_adj)
    P = score_matrix(lh, la, model["rho"], max_goals)
    draw_k = model.get("draw_boost", 1.0)
    P = draw_calibrate(P, draw_k)

    hr("① 模型与预期进球")
    print(f"  模型        {model['model']}")
    print(f"  样本        {model['n_matches']} 场 / {model['n_teams']} 队"
          f"    参考日期 {model['ref_date']}")
    games = model.get("games") or {}
    if games:
        g_h = games.get(home, 0)
        g_a = games.get(away, 0)
        print(f"  两队样本    {home} {g_h} 场 / {away} {g_a} 场"
              + ("（偏少，预测波动会大）" if min(g_h, g_a) < 6 else ""))
    print(f"  联赛场均    {model['league_avg_goals']:.2f} 球"
          f"    主场优势 ×{math.exp(model['home_adv']):.3f}"
          f"（对数尺度 {model['home_adv']:+.3f}）")
    print(f"  低分修正    rho = {model['rho']:+.3f}"
          f"（绝对值越大，0-0/1-1 这类低平比分偏离独立泊松越多）")
    if draw_k > 1.0 + 1e-9:
        print(f"  平局校准    ×{draw_k:.3f}（独立泊松会系统性低估平局，按拟合数据自适应上调）")
    if model.get("home_away_split"):
        print(f"  主客拆分    已启用（每队平均 {model.get('games_per_team', 0):.1f} 场"
              f"，主场优势之外再估每队的主客场差异）")
    if neutral:
        print("  场地        中立场，未计主场优势")
    if home_adj != 1.0 or away_adj != 1.0:
        print(f"  主观修正    {home}×{home_adj:.2f}   {away}×{away_adj:.2f}")
    print()
    print(f"  预期进球    {home} {lh:.2f}  :  {la:.2f} {away}"
          f"     总进球期望 {lh + la:.2f}")
    print(f"  净胜球期望  {lh - la:+.2f}")
    # 因素拆解：把 λ 拆成乘数链，一眼看出这场是哪个因素在起作用
    fb = factor_breakdown(model, home, away, neutral, home_adj, away_adj,
                          targets=(lh, la))
    for side, name in (("home", home), ("away", away)):
        s = fb[side]
        print(f"  因素拆解    {pad(name, 10)} {s['lambda']:.2f} = "
              f"基准×{s['base']:.2f}  进攻×{s['attack']:.2f}  "
              f"对手防守×{s['oppDefense']:.2f}  主场×{s['homeAdv']:.2f}  "
              f"修正×{s['adj']:.2f}")
    print()

    # ---- 胜平负 ----
    p_h = sum(P[i][j] for i in range(max_goals + 1) for j in range(max_goals + 1) if i > j)
    p_d = sum(P[i][i] for i in range(max_goals + 1))
    p_a = 1.0 - p_h - p_d
    hr("② 胜平负（1X2）")
    rows = [
        ["主胜", pct(p_h), odds(1 / p_h if p_h else None)],
        ["平局", pct(p_d), odds(1 / p_d if p_d else None)],
        ["客胜", pct(p_a), odds(1 / p_a if p_a else None)],
    ]
    print_table(["结果", "概率", "公平赔率"], rows, ["<", ">", ">"])
    if odds_1x2:
        o = list(odds_1x2)
        inv = [1.0 / oo for oo in o] if all(oo > 0 for oo in o) else None
        inv_sum = sum(inv) if inv else 0.0
        payout = (1.0 / inv_sum) if inv_sum > 0 else None
        print()
        rows = []
        triples = (("主胜", p_h, o[0]), ("平局", p_d, o[1]), ("客胜", p_a, o[2]))
        for i, (name, p, oo) in enumerate(triples):
            ev = p * oo - 1.0
            f = max(0.0, ev / (oo - 1.0)) if oo > 1 else 0.0
            mkt_p = (inv[i] / inv_sum) if inv is not None else None
            rows.append([name, odds(oo),
                         f"{mkt_p * 100:.1f}%" if mkt_p is not None else "—",
                         f"{ev * 100:+.2f}%", f"{f * 100:.1f}%"])
        print_table(["结果", "市场赔率", "市场去水概率", "期望收益(每1元)", "近似凯利"], rows,
                    ["<", ">", ">", ">", ">"])
        if payout is not None:
            print(f"  市场返还率 {payout * 100:.1f}%（抽水 {(1 - payout) * 100:.1f}%）；"
                  f"去水概率 = (1/赔率) ÷ Σ(1/赔率)，即按比例扣掉抽水后的市场真实概率。")
        print("  注：期望收益直接用官方赔率算（p × 赔率 − 1），已包含抽水，> 0 才有价值"
              "（官方赔率高于公平赔率）；凯利建议单注不超过 1/4 凯利。")
    print()

    # ---- 竞彩让球胜平负（整数让球）----
    fl = fair_line(P)
    int_lines = [l for l in (-3, -2, -1, 0, 1, 2, 3) if abs(l - fl) <= 1.5] or [-1, 1]
    hr("③ 竞彩让球胜平负（整数让球，加在比分上再比）")
    rows = []
    for line in int_lines:
        pz = sum(P[i][j] for i in range(max_goals + 1) for j in range(max_goals + 1)
                 if (i - j) + line > 0)
        pp = sum(P[i][j] for i in range(max_goals + 1) for j in range(max_goals + 1)
                 if (i - j) + line == 0)
        pn = max(1.0 - pz - pp, 0.0)
        rows.append([f"{home} {line:+d}".replace("+0", "0"),
                     pct(pz), pct(pp), pct(pn),
                     f"{1 / pz:.2f} / {1 / pp:.2f} / {1 / pn:.2f}"])
    print_table(["让球", "让胜", "让平", "让负", "公平赔率 胜/平/负"], rows,
                ["<", ">", ">", ">", ">"])
    print("  口径：把让球数直接加到主队比分上，再判胜平负（中国体彩竞彩玩法）。")
    print()

    # ---- 竞彩比分 ----
    hr("④ 竞彩比分（Top 10 + 其他）")
    cells = []
    for i in range(max_goals + 1):
        for j in range(max_goals + 1):
            cells.append((P[i][j], i, j))
    cells.sort(reverse=True)
    rows = [[f"{i}-{j}", pct(p, 2), odds(1 / p if p else None)] for p, i, j in cells[:10]]
    win_cells = [(1, 0), (2, 0), (2, 1), (3, 0), (3, 1), (3, 2),
                 (4, 0), (4, 1), (4, 2), (5, 0), (5, 1), (5, 2)]
    draw_cells = [(0, 0), (1, 1), (2, 2), (3, 3)]
    p_lw = sum(P[i][j] for i, j in win_cells if i <= max_goals and j <= max_goals)
    p_ld = sum(P[i][j] for i, j in draw_cells if i <= max_goals and j <= max_goals)
    p_la = sum(P[j][i] for i, j in win_cells if i <= max_goals and j <= max_goals)
    for label, rp in (("胜其他", max(p_h - p_lw, 0.0)),
                      ("平其他", max(p_d - p_ld, 0.0)),
                      ("负其他", max(p_a - p_la, 0.0))):
        rows.append([label, pct(rp, 2), odds(1 / rp if rp > 0 else None)])
    print_table(["比分", "概率", "公平赔率"], rows, ["<", ">", ">"])
    print("  口径：竞彩比分共 31 个选项，表中未列出的比分归入胜其他 / 平其他 / 负其他。")
    print()

    # ---- 竞彩总进球数 / 净胜球 / 双方进球 ----
    hr("⑤ 竞彩总进球数与净胜球")
    tot = {}
    for i in range(max_goals + 1):
        for j in range(max_goals + 1):
            k = i + j
            tot[k] = tot.get(k, 0.0) + P[i][j]
    keys = sorted(tot)
    rows = []
    cum = 0.0
    for k in keys:
        if k <= 6:
            cum += tot[k]
            rows.append([f"{k} 球", pct(tot[k]), odds(1 / tot[k] if tot[k] else None), pct(cum)])
    if max(keys) > 6:
        tail = sum(tot[k] for k in keys if k > 6)
        rows.append(["7+ 球", pct(tail), odds(1 / tail if tail else None), "100.0%"])
    print_table(["总进球", "概率", "公平赔率", "累计"], rows, ["<", ">", ">", ">"])
    print()

    diff = {}
    for i in range(max_goals + 1):
        for j in range(max_goals + 1):
            diff[i - j] = diff.get(i - j, 0.0) + P[i][j]
    order = [3, 2, 1, 0, -1, -2, -3]
    rows = [[("平" if d == 0 else (f"主胜 {d}" if d > 0 else f"客胜 {-d}")),
             pct(diff.get(d, 0.0))] for d in order]
    print_table(["净胜球", "概率"], rows, ["<", ">"])
    print()

    p_btts = sum(P[i][j] for i in range(1, max_goals + 1) for j in range(1, max_goals + 1))
    print(f"  双方均进球（BTTS）  {pct(p_btts)}    公平赔率 {odds(1 / p_btts if p_btts else None)}")
    print()

    # ---- 竞彩半全场：上半场、下半场分段推算再合成 9 种组合 ----
    hr("⑥ 竞彩半全场（半场/全场 9 种组合）")
    share = 0.45 if h1_share is None else h1_share
    P1 = score_matrix(lh * share, la * share, model["rho"], max_goals)
    P2 = score_matrix(lh * (1 - share), la * (1 - share), model["rho"], max_goals)
    grid = [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]
    for i in range(max_goals + 1):
        for j in range(max_goals + 1):
            ph = P1[i][j]
            if ph <= 0:
                continue
            a = 0 if i > j else (1 if i == j else 2)
            for k in range(max_goals + 1):
                for l in range(max_goals + 1):
                    pk = P2[k][l]
                    if pk <= 0:
                        continue
                    s = (i + k) - (j + l)
                    grid[a][0 if s > 0 else (1 if s == 0 else 2)] += ph * pk
    names = ["胜", "平", "负"]
    rows = [[names[a]] + [pct(grid[a][b]) for b in range(3)] for a in range(3)]
    print_table(["半场\\全场", "胜", "平", "负"], rows, ["<", ">", ">", ">"])
    best_p, best_a, best_b = max((grid[a][b], a, b) for a in range(3) for b in range(3))
    print(f"  最可能组合    {names[best_a]}{names[best_b]}"
          f"（{pct(best_p)}，公平赔率 {odds(1 / best_p if best_p else None)}）")
    print(f"  上半场占比    {share:.1%}"
          f"{'（按带半场比分的数据估计）' if h1_share is not None else '（默认常识值）'}"
          f"，9 项合计 100%")
    print()

    # ---- 综合判定 ----
    hr("⑦ 综合判定")
    verdict = []
    mx = max(p_h, p_d, p_a)
    if mx == p_h:
        verdict.append(f"胜负倾向：主胜（{pct(p_h)}）")
    elif mx == p_a:
        verdict.append(f"胜负倾向：客胜（{pct(p_a)}）")
    else:
        verdict.append(f"胜负倾向：平局（{pct(p_d)}）")
    verdict.append(f"预期比分：{home} {round(lh)}-{round(la)} {away} 附近，"
                   f"最可能比分 {cells[0][1]}-{cells[0][2]}")
    pick = min(int_lines, key=lambda l: (abs(l - fl), l))
    pz = sum(P[i][j] for i in range(max_goals + 1) for j in range(max_goals + 1)
             if (i - j) + pick > 0)
    pp = sum(P[i][j] for i in range(max_goals + 1) for j in range(max_goals + 1)
             if (i - j) + pick == 0)
    pn = max(1.0 - pz - pp, 0.0)
    verdict.append(f"竞彩让球：{home} {('%+d' % pick).replace('+0', '0')}"
                   f"（让胜 {pct(pz)} / 让平 {pct(pp)} / 让负 {pct(pn)}）"
                   f"——实际让球比它浅 → 偏主队，比它深 → 偏客队")

    goal_tail = sum(v for k, v in tot.items() if k >= 7)
    bucket = [(k, tot.get(k, 0.0)) for k in range(7)] + [(7, goal_tail)]
    bk, bp = max(bucket, key=lambda x: x[1])
    verdict.append(f"竞彩总进球：最可能 {'7+' if bk == 7 else bk} 球"
                   f"（{pct(bp)}，总进球期望 {lh + la:.2f}）")
    for v in verdict:
        print("  · " + v)
    print()
    return {"lam_h": lh, "lam_a": la, "matrix": P,
            "p_home": p_h, "p_draw": p_d, "p_away": p_a}


# ---------------------------------------------------------------------
# 5. 回测
# ---------------------------------------------------------------------
def _bucket_table(pairs):
    """pairs = [(预测概率, 实际是否发生)] → 校准表"""
    buckets = [(0.0, 0.3), (0.3, 0.4), (0.4, 0.5), (0.5, 0.6), (0.6, 0.7), (0.7, 1.01)]
    rows = []
    for lo, hi in buckets:
        sub = [(p, h) for p, h in pairs if lo <= p < hi]
        if not sub:
            rows.append([f"{lo:.0%}~{hi:.0%}", "0", "—", "—"])
            continue
        rows.append([f"{lo:.0%}~{hi:.0%}", str(len(sub)),
                     pct(sum(1 for _, h in sub if h) / len(sub)),
                     pct(sum(p for p, _ in sub) / len(sub))])
    print_table(["预测主胜概率", "场次", "实际主胜率", "平均预测"], rows,
                ["<", ">", ">", ">"])


# 未分配联赛球队的虚拟强度（以英超 = 1.00 为基准）。
# 未分配球队多来自杯赛/欧战资格赛里的低级别、地区或业余队，此前对它们
# 不做联赛折算（等价于按已知联赛的平均强度对待），系统性高估了它们。
# 时间前向验证：已分配 vs 未分配球队的泊松极大似然强度比约 1.40~1.60；
# 静态扫描虚拟强度 0.6~0.65 让 1290 场留出样本的 1X2 对数损失从 1.0037
# 降到 0.9878（约 -1.6%），「一队已知一队未知」子集改善最大（见 README）。
# 两队都未分配时强度相同、自动抵消；同联赛对阵不受影响。
UNKNOWN_LEAGUE_STRENGTH = 0.65


def league_ratio_static(league_map, league_strength, home, away):
    """跨联赛对阵的强度比（与网页实盘同口径）；不需要折算时返回 1.0。

    同联赛（含两队都未分配）抵消返回 1.0；一队未分配时按虚拟强度
    UNKNOWN_LEAGUE_STRENGTH 参与 sh/sa 折算，已知一方的联赛在强度表里
    缺失时仍按旧行为返回 1.0。结果限幅在 [0.35, 2.8]，与
    web_server.dynamic_league 保持一致。
    """
    if not league_map or not league_strength:
        return 1.0
    hl, al = league_map.get(home), league_map.get(away)
    if hl == al:
        return 1.0
    if hl:
        sh = league_strength.get(hl)
    else:
        sh = UNKNOWN_LEAGUE_STRENGTH
    if al:
        sa = league_strength.get(al)
    else:
        sa = UNKNOWN_LEAGUE_STRENGTH
    if not (sh and sa and sh > 0 and sa > 0):
        return 1.0
    return max(0.35, min(2.8, sh / sa))


def backtest(matches, start_date=None, half_life_days=120.0, ridge=0.16,
             min_train=None, max_tests=150, verbose=True,
             league_map=None, league_strength=None):
    ms = sorted(matches, key=lambda m: m["date"])
    if start_date is None:
        # 默认留出最后 1/4 做测试；数据少时对半开，否则训练集太薄
        start_date = ms[int(len(ms) * 0.75)]["date"] if len(ms) > 100 else ms[len(ms) // 2]["date"]
    if min_train is None:
        # 每队至少积累约 8 场再开考，否则早期滚动的预测基本是噪声；
        # 球队很多时自动降级（不超过一半数据），免得没得回测。
        n_teams = len({m["home"] for m in ms} | {m["away"] for m in ms})
        min_train = min(len(ms) // 2, max(60, n_teams * 8))

    rec1, rec2 = [], []
    hits1 = hits2 = n_test = 0
    hits_s1 = hits_s3 = hits_btts = hits_hcap = base_s11 = 0
    # 候选场次按时间均匀抽样：只顺序取最早的 max_tests 场会让测试集挤在
    # 起始日期后两三天，覆盖不到整个留出期（网页回测同口径）。
    cand = [k for k, m in enumerate(ms)
            if m["date"] >= start_date and k >= min_train]
    if len(cand) > max_tests:
        if max_tests <= 1:
            cand = [cand[-1]]
        else:
            step = (len(cand) - 1) / float(max_tests - 1)
            cand = sorted({cand[int(round(i * step))] for i in range(max_tests)})
    for k in cand:
        m = ms[k]
        train = ms[:k]
        try:
            model = fit_model(train, half_life_days, ridge, max_iter=150, tol=1e-6,
                              ref_date=m["date"] - timedelta(days=1))
        except Exception:
            continue
        try:
            lh, la = expected_goals(model, m["home"], m["away"])
        except KeyError:
            # 新队（训练集里没出场过）：实盘会按联赛平均出预测，回测同样处理；
            # 偷偷跳过它们会让回测数字比实盘乐观
            lh = math.exp(model["mu"] + model["home_adv"])
            la = math.exp(model["mu"])
        ratio = league_ratio_static(league_map, league_strength, m["home"], m["away"])
        if ratio != 1.0:
            lh, la = lh * ratio, la / ratio
        P = score_matrix(lh, la, model["rho"], 10)
        P = draw_calibrate(P, model.get("draw_boost", 1.0))
        p_h = sum(P[i][j] for i in range(11) for j in range(11) if i > j)
        p_d = sum(P[i][i] for i in range(11))
        p_a = 1 - p_h - p_d
        probs = [p_h, p_d, p_a]
        actual = 0 if m["hg"] > m["ag"] else (1 if m["hg"] == m["ag"] else 2)
        rec1.append((probs, actual))
        hits1 += 1 if max(range(3), key=lambda i: probs[i]) == actual else 0

        p_over = sum(P[i][j] for i in range(11) for j in range(11) if i + j > 2.5)
        act_over = 1 if m["hg"] + m["ag"] > 2.5 else 0
        rec2.append(([1 - p_over, p_over], act_over))
        hits2 += 1 if (p_over > 0.5) == bool(act_over) else 0

        # 比分层：Top1 / Top3 命中、BTTS、让球方向（按模型推荐整数线）
        cells = sorted(((P[i][j], i, j) for i in range(11) for j in range(11)),
                       reverse=True)
        pick_score = "%d-%d" % (cells[0][1], cells[0][2])
        top3 = {"%d-%d" % (i, j) for _, i, j in cells[:3]}
        actual_score = "%d-%d" % (m["hg"], m["ag"])
        hits_s1 += 1 if pick_score == actual_score else 0
        hits_s3 += 1 if actual_score in top3 else 0
        base_s11 += 1 if actual_score == "1-1" else 0
        p_btts = sum(P[i][j] for i in range(1, 11) for j in range(1, 11))
        hits_btts += 1 if (p_btts > 0.5) == (m["hg"] > 0 and m["ag"] > 0) else 0
        hc_line = min(range(-3, 4), key=lambda l: (abs(l - fair_line(P)), l))
        hc_win = sum(P[i][j] for i in range(11) for j in range(11)
                     if (i - j) + hc_line > 0)
        hc_draw = sum(P[i][j] for i in range(11) for j in range(11)
                      if (i - j) + hc_line == 0)
        hc_lose = max(0.0, 1.0 - hc_win - hc_draw)
        hc_pick = max(range(3), key=lambda i: (hc_win, hc_draw, hc_lose)[i])
        margin = m["hg"] - m["ag"] + hc_line
        hc_actual = 0 if margin > 0 else (1 if margin == 0 else 2)
        hits_hcap += 1 if hc_pick == hc_actual else 0

        n_test += 1
        if verbose and n_test % 25 == 0:
            print(f"  ...已回测 {n_test} 场")

    if n_test == 0:
        print("回测样本不足，请把 --start 提前或提供更多数据")
        return None

    def metrics(rec):
        ll = -sum(math.log(max(p[a], 1e-12)) for p, a in rec) / len(rec)
        brier = sum(sum((p[i] - (1.0 if i == a else 0.0)) ** 2 for i in range(len(p)))
                    for p, a in rec) / len(rec)
        acc = sum(1 for p, a in rec if max(range(len(p)), key=lambda i: p[i]) == a) / len(rec)
        return ll, brier, acc

    ll1, br1, ac1 = metrics(rec1)
    ll2, br2, ac2 = metrics(rec2)
    base = [0.45, 0.25, 0.30]  # 常见联赛基准
    ll_base = -sum(math.log(max(base[a], 1e-12)) for _, a in rec1) / len(rec1)

    hr("回测结果")
    print(f"  测试区间    {start_date} 之后，共 {n_test} 场")
    print(f"  每场都用「该场之前」的数据重新训练，无未来信息泄漏")
    if league_map and league_strength:
        print("  跨联赛对阵已按联赛强度折算（同联赛自动抵消，与实盘口径一致）")
    print()
    print_table(["指标", "1X2（胜平负）", "进球方向（≥3/≤2）"],
                [["命中率", pct(ac1), pct(ac2)],
                 ["对数损失（越小越好）", f"{ll1:.4f}", f"{ll2:.4f}"],
                 ["Brier（越小越好）", f"{br1:.4f}", f"{br2:.4f}"]],
                ["<", ">", ">"])
    print(f"  参考：固定 45/25/30 的朴素基准对数损失为 {ll_base:.4f}")
    print(f"  模型相对基准改善 {(1 - ll1 / ll_base) * 100:+.1f}%")
    print()
    hr("比分与衍生玩法（更严格的检验）")
    print_table(["玩法", "命中率"], [
        ["精确比分 Top1", pct(hits_s1 / n_test)],
        ["精确比分 Top3", pct(hits_s3 / n_test)],
        ["双方均进球（BTTS）", pct(hits_btts / n_test)],
        ["让球方向（模型推荐线）", pct(hits_hcap / n_test)],
    ], ["<", ">"])
    print(f"  参照：永远猜 1-1 的 Top1 命中率为 {pct(base_s11 / n_test)}"
          f"（比分层要先超过这条线才算有信息量）")
    print()
    print("  1X2 校准表：预测主胜概率 vs 实际主胜率，两列越接近说明模型越可信")
    pairs = [(p[0], a == 0) for p, a in rec1]
    _bucket_table(pairs)
    print("  注：回测场上百场后这张表才有参考价值；只有几十场时波动很大。")
    return {"n": n_test, "acc_1x2": ac1, "ll_1x2": ll1,
            "acc_ou": ac2, "ll_ou": ll2,
            "acc_score1": hits_s1 / n_test, "acc_score3": hits_s3 / n_test,
            "acc_btts": hits_btts / n_test, "acc_hcap": hits_hcap / n_test,
            "base_score11": base_s11 / n_test}


# ---------------------------------------------------------------------
# 6. 模拟数据（仅用于跑通流程，正式使用请换成真实比分）
# ---------------------------------------------------------------------
def gen_demo(path="示例数据.csv", seed=20261208):
    rng = random.Random(seed)
    # 球队: (进攻强度倍数, 防守强度倍数)  防守越小越好
    teams = {
        "曼城": (1.45, 0.78), "阿森纳": (1.32, 0.72), "利物浦": (1.38, 0.85),
        "切尔西": (1.15, 0.92), "曼联": (1.05, 1.02), "热刺": (1.18, 1.08),
        "纽卡斯尔": (1.10, 0.95), "阿斯顿维拉": (1.08, 0.98),
        "布莱顿": (1.02, 1.05), "西汉姆": (0.92, 1.12),
        "富勒姆": (0.95, 1.06), "布伦特福德": (0.98, 1.10),
        "水晶宫": (0.88, 1.04), "埃弗顿": (0.82, 0.99),
        "狼队": (0.80, 1.15), "伯恩茅斯": (0.90, 1.20),
    }
    names = list(teams)
    league_avg = 1.38      # 单队场均进球基准
    home_boost = 1.13
    out = []
    d0 = date(2025, 8, 16)
    cnt = 0
    for a_i in range(len(names)):
        for b_i in range(len(names)):
            if a_i == b_i:
                continue
            home, away = names[a_i], names[b_i]
            base_h = league_avg * teams[home][0] * teams[away][1] * home_boost
            base_a = league_avg * teams[away][0] * teams[home][1]
            # 加一点随机状态波动
            lh = max(0.15, rng.gauss(base_h, 0.22))
            la = max(0.15, rng.gauss(base_a, 0.22))
            hg = _poisson_sample(rng, lh)
            ag = _poisson_sample(rng, la)
            # 16 队 = 每轮 8 场，一周一轮
            d = d0 + timedelta(days=(cnt // (len(names) // 2)) * 7 + rng.randint(0, 1))
            out.append({"date": d, "home": home, "away": away, "hg": hg, "ag": ag})
            cnt += 1
    out.sort(key=lambda m: m["date"])
    save_matches(out, path)
    print(f"已生成模拟数据 {len(out)} 场 → {path}（仅用于跑通，不代表真实战绩）")
    return out


def _poisson_sample(rng, lam):
    L = math.exp(-lam)
    k, p = 0, 1.0
    while True:
        k += 1
        p *= rng.random()
        if p <= L:
            return k - 1


# ---------------------------------------------------------------------
# 7. 交互录入
# ---------------------------------------------------------------------
def interactive_entry(save_to="我的比赛数据.csv"):
    print("逐场录入比赛比分（格式：日期 主队 客队 主队进球 客队进球）")
    print("也可以只写：主队 主队进球-客队进球 客队   例：曼城 3-1 阿森纳")
    print("直接回车结束录入。\n")
    rows = []
    while True:
        try:
            line = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not line:
            break
        rows.append(line)
    matches = []
    for raw in rows:
        parts = raw.replace(",", " ").replace("\t", " ").split()
        d, h, a, hg, ag = date.today(), None, None, None, None
        try:
            if len(parts) == 5:                       # 日期 主队 客队 主球 客球
                d = _parse_date(parts[0]); h, a = parts[1], parts[2]
                hg, ag = int(parts[3]), int(parts[4])
            elif len(parts) == 4 and "-" in parts[2]:  # 日期 主队 3-1 客队
                d = _parse_date(parts[0]); h, a = parts[1], parts[3]
                hg, ag = [int(x) for x in parts[2].split("-")]
            elif len(parts) == 3 and "-" in parts[1]:  # 主队 3-1 客队（日期默认今天）
                h, a = parts[0], parts[2]
                hg, ag = [int(x) for x in parts[1].split("-")]
            elif len(parts) == 4:                      # 主队 客队 主球 客球
                h, a = parts[0], parts[1]
                hg, ag = int(parts[2]), int(parts[3])
            else:
                print(f"  跳过无法识别的行：{raw}")
                continue
        except Exception:
            print(f"  跳过无法识别的行：{raw}")
            continue
        matches.append({"date": d, "home": h, "away": a, "hg": hg, "ag": ag})
    if not matches:
        print("没有录入任何数据")
        return None
    save_matches(matches, save_to)
    print(f"\n已保存 {len(matches)} 场 → {save_to}")
    return matches


# ---------------------------------------------------------------------
# 8. 主流程
# ---------------------------------------------------------------------
def run_config():
    matches = load_matches(DATA_FILE)
    print(f"读取数据：{DATA_FILE}，{len(matches)} 场 "
          f"（{matches[0]['date']} ~ {matches[-1]['date']}）\n")
    model = fit_model(matches, HALF_LIFE_DAYS, RIDGE, verbose=True)
    print()
    report_prediction(model, HOME_TEAM, AWAY_TEAM,
                      neutral=NEUTRAL, home_adj=HOME_ADJUST, away_adj=AWAY_ADJUST,
                      odds_1x2=MARKET_ODDS, max_goals=MAX_GOALS,
                      h1_share=estimate_h1_share(matches)[0])
    team_rank(model)


def team_rank(model, top=16):
    hr("⑧ 模型实力榜（λ贡献 = exp(attack - defense)，越快越好）")
    rows = []
    for t in model["attack"]:
        att = math.exp(model["attack"][t])
        dfn = math.exp(model["defense"][t])
        rows.append([t, model["games"].get(t, 0), f"{att:.3f}", f"{dfn:.3f}",
                     f"{att / dfn:.3f}"])
    rows.sort(key=lambda r: -float(r[4]))
    print_table(["球队", "场次", "进攻指数", "防守指数(小=强)", "综合"],
                rows[:top], ["<", ">", ">", ">", ">"])


def main():
    if len(sys.argv) == 1:
        run_config()
        return

    matches = None
    ap = argparse.ArgumentParser(description="足球比赛概率模型")
    ap.add_argument("--data", default=DATA_FILE, help="历史比分文件 CSV/JSON")
    ap.add_argument("--home", default=HOME_TEAM)
    ap.add_argument("--away", default=AWAY_TEAM)
    ap.add_argument("--odds", nargs=3, type=float, default=None,
                    metavar=("主胜", "平", "客胜"), help="1X2 市场赔率")
    ap.add_argument("--half-life", type=float, default=HALF_LIFE_DAYS)
    ap.add_argument("--ridge", type=float, default=RIDGE)
    ap.add_argument("--neutral", action="store_true", help="中立场")
    ap.add_argument("--adj", nargs=2, type=float, default=[1.0, 1.0],
                    metavar=("主队修正", "客队修正"))
    ap.add_argument("--max-goals", type=int, default=MAX_GOALS)
    ap.add_argument("--save", help="把训练好的模型保存成 JSON")
    ap.add_argument("--model", help="直接载入已保存的模型（跳过训练）")
    ap.add_argument("--rank", action="store_true", help="打印实力榜")
    ap.add_argument("--entry", action="store_true", help="手动逐场录入比分")
    ap.add_argument("--backtest", action="store_true", help="回测")
    ap.add_argument("--start", help="回测起点日期 YYYY-MM-DD")
    ap.add_argument("--league-config", default=None,
                    help="回测用的联赛强度配置 JSON（默认自动找 数据/联赛配置.json）")
    ap.add_argument("--ratings", help="用主观评分文件代替历史数据")
    ap.add_argument("--tune", action="store_true",
                    help="自动挑半衰期和岭正则（时间序列交叉验证）")
    ap.add_argument("--gen-demo", nargs="?", const="示例数据.csv",
                    help="生成模拟数据（跑通用）")
    args = ap.parse_args()

    if args.gen_demo:
        gen_demo(args.gen_demo)
        return

    if args.entry:
        ms = interactive_entry()
        if not ms:
            return
        args.data = "我的比赛数据.csv"

    if args.model:
        with open(args.model, "r", encoding="utf-8") as f:
            model = json.load(f)
        print(f"载入模型 {args.model}（训练于 {model.get('fitted_at')}）\n")
    elif args.ratings:
        rr = load_ratings(args.ratings)
        model = model_from_ratings(rr)
        print(f"使用主观评分：{len(rr)} 支球队（未训练）\n")
    else:
        matches = load_matches(args.data)
        print(f"读取数据：{args.data}，{len(matches)} 场 "
              f"（{matches[0]['date']} ~ {matches[-1]['date']}）\n")
        if args.tune:
            t = tune_hyperparams(matches)
            args.half_life, args.ridge = t["half_life"], t["ridge"]
            base = ("%.4f" % t["base_logloss"]) if t["base_logloss"] is not None else "—"
            print(f"自动调参：半衰期 {t['half_life']} 天 / 岭正则 {t['ridge']:.2f}"
                  f"（验证 {t['matches']} 场，对数损失 {t['logloss']:.4f}，默认参数 {base}）\n")
        if args.backtest:
            start = _parse_date(args.start) if args.start else None
            league_map = league_strength = None
            lg_path = args.league_config
            if lg_path is None:
                guess = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                     "数据", "联赛配置.json")
                if os.path.exists(guess):
                    lg_path = guess
            if lg_path:
                try:
                    league_map, league_strength = load_league_config(lg_path)
                    print(f"联赛强度配置：{lg_path}（跨联赛对阵按强度折算）")
                except (OSError, ValueError):
                    league_map = league_strength = None
            backtest(matches, start, args.half_life, args.ridge,
                     league_map=league_map, league_strength=league_strength)
            return
        model = fit_model(matches, args.half_life, args.ridge, verbose=True)
        print()

    if args.save:
        with open(args.save, "w", encoding="utf-8") as f:
            json.dump(model, f, ensure_ascii=False, indent=2)
        print(f"模型已保存 → {args.save}\n")

    share = estimate_h1_share(matches)[0] if matches else None
    report_prediction(model, args.home, args.away,
                      neutral=args.neutral, home_adj=args.adj[0], away_adj=args.adj[1],
                      odds_1x2=args.odds, max_goals=args.max_goals, h1_share=share)
    if args.rank:
        team_rank(model)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    try:
        main()
    except (ValueError, KeyError, FileNotFoundError) as e:
        msg = e.args[0] if getattr(e, "args", None) else str(e)
        print("\n[提示] " + str(msg).strip("'"))
        sys.exit(1)
    except (BrokenPipeError, OSError) as e:
        # 输出管道被提前关闭（例如接 | head / Select-Object -First），静默退出
        if isinstance(e, BrokenPipeError) or getattr(e, "errno", None) in (22, 32):
            try:
                sys.stdout.close()
            except Exception:
                pass
        else:
            raise