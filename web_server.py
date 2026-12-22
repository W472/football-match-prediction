# -*- coding: utf-8 -*-
"""
=====================================================================
足球比赛分析模型 · Web 控制台后端
---------------------------------------------------------------------
零第三方依赖：http.server 提供静态页面 + JSON API，
所有计算直接复用 football_model.py，不重复实现模型逻辑。

启动：
    python web_server.py              # 默认 127.0.0.1:8765，自动打开浏览器
    python web_server.py 9000         # 指定端口
    python web_server.py --no-open    # 不自动打开浏览器

页面： web/index.html + web/style.css + web/app.js
=====================================================================
"""

import base64
import csv
import hashlib
import io
import json
import math
import os
import re
import shutil
import sys
import threading
import time
import traceback
import webbrowser
from datetime import date as _date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import football_model as fm
import intel as intel_mod
import market_experts as mexp
import ai_layer
import fixtures as fixtures_mod
import player_stats
import team_logos
import llm_agent
import agent_tools
import knowledge_base
import agent_graph
import autogen_agents
import ai_glossary
import langchain_bridge
import multimodal
import model_ops
import prompt_templates

WEB_DIR = os.path.join(BASE_DIR, "web")
UPLOAD_DIR = os.path.join(BASE_DIR, "数据")
# 唯一的比分数据库：所有录入（添加球队 / 球队卡补录 / 记下赛果 / 导入 CSV）都写它
DB_FILE = os.path.join(UPLOAD_DIR, "球队数据库.csv")
DEFAULT_PORT = 8765

MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
}

RATINGS_KEY = "_ratings_"          # 纯主观评分模式（已移除入口，保留常量兼容旧请求）
MANUAL_KEY = "_manual_"            # 手动录入对阵（前端传来的比赛列表，不落盘）

_DATA_CACHE = {}
_MODEL_CACHE = {}
_LOCK = threading.Lock()


# ---------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------
def num(v, default, lo=None, hi=None):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(x):
        return default
    if lo is not None and x < lo:
        x = lo
    if hi is not None and x > hi:
        x = hi
    return x


def finite(x):
    """JSON 不支持 Infinity，统一转 None。"""
    if x is None:
        return None
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def safe_name(name):
    base = os.path.basename(str(name or "上传数据.csv")).strip() or "上传数据.csv"
    base = re.sub(r'[\\/:*?"<>|]', "_", base)
    if not base.lower().endswith((".csv", ".json")):
        base += ".csv"
    return base


def rel_name(full):
    return os.path.relpath(full, BASE_DIR).replace("\\", "/")


def resolve_data(name):
    name = str(name or "").replace("\\", "/").strip()
    if not name:
        raise ValueError("未指定数据文件")
    full = os.path.normpath(os.path.join(BASE_DIR, name))
    if not full.startswith(BASE_DIR):
        raise ValueError("非法路径")
    if not os.path.isfile(full):
        raise ValueError("找不到数据文件：%s" % name)
    return full


# ---------------------------------------------------------------------
# 相似队名检查（只提醒，不自动合并）
# ---------------------------------------------------------------------
# 明确属于不同梯队的后缀，不提示（女足/U21 等确实不是同一支队）
_SQUAD_SUFFIX = ("女足", "u21", "u23", "u20", "u19", "u18", "u17",
                 "b队", "青年队", "预备队", "二队", "后备队")
_NORM_TEAM_RE = re.compile(r"[\s\.·\-_'\"’（）()\[\]]")


def _norm_team_key(name):
    s = str(name or "").strip().lower()
    return _NORM_TEAM_RE.sub("", s)


def _near_name(a, b):
    """两支球队名是否只差一个字符（编辑距离 <= 1）。"""
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(1 for x, y in zip(a, b) if x != y) == 1
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    i = 0
    while i < len(short) and short[i] == long_[i]:
        i += 1
    return short[i:] == long_[i + 1:]


def _pair_reason(na, nb, ga=0, gb=0):
    """队名已归一化后的相似原因（纯字符串比较，供批量扫描热循环用）。"""
    if not na or not nb:
        return None
    if na == nb:
        return "写法差异"
    if len(na) <= len(nb):
        short, long_ = na, nb
    else:
        short, long_ = nb, na
    # 只认前缀包含：「拜仁」vs「拜仁慕尼黑」、「曼城」vs「曼城FC」；
    # 「里昂」vs「洛里昂」这种只是碰巧包含，不当成同一支队。
    if len(short) >= 2 and long_.startswith(short) and len(long_) - len(short) <= 6:
        extra = long_[len(short):]
        if any(s in extra for s in _SQUAD_SUFFIX):
            return None              # 女足/U21 等，确实是不同的队
        return "名字包含"
    if _near_name(na, nb):
        if len(short) >= 3:
            return "疑似笔误"     # 三个字以上只差一个字，大概率是笔误
        lo, hi = (ga, gb) if ga <= gb else (gb, ga)
        if na[0] == nb[0] and hi >= 4 and lo <= 2 and hi >= 3 * max(lo, 1):
            return "疑似笔误"     # 两字名要求首字相同且场次悬殊
    return None


def team_name_reason(a, b, ga=0, gb=0):
    """看着像同一支队的两种写法就返回原因，否则 None。

    ga/gb 是两队在数据集里的场次数：两字中文队名只差一个字太常见了
    （里尔/里昂、曼城/曼联、科莫/科隆都是真·不同的队），
    只有场次悬殊（疑似笔误的那个名字只出现一两场）时才提示。
    """
    return _pair_reason(_norm_team_key(a), _norm_team_key(b), ga, gb)


def similar_team_pairs(teams, games, limit=12):
    ts = sorted(teams)
    if len(ts) > 1000:               # 极端大数据集不做 O(n²) 检查
        return []
    # 归一化只做一次（每队一次），双循环内纯字符串比较：
    # 780 队的 30 万对比较从 ~1 秒降到几十毫秒
    norms = [_norm_team_key(t) for t in ts]
    gs = [games.get(t, 0) for t in ts]
    out = []
    n = len(ts)
    for i in range(n):
        na = norms[i]
        if not na:
            continue
        ta = ts[i]
        ga = gs[i]
        for j in range(i + 1, n):
            reason = _pair_reason(na, norms[j], ga, gs[j])
            if reason:
                out.append({"a": ta, "b": ts[j], "reason": reason,
                            "aGames": ga, "bGames": gs[j]})
    order = {"写法差异": 0, "名字包含": 1, "疑似笔误": 2}
    out.sort(key=lambda p: (order.get(p["reason"], 9),
                            min(p["aGames"], p["bGames"]), p["a"]))
    return out[:limit]


def name_hints_for(model):
    """队名相似提醒（实力榜/球队卡共用）：结果挂在模型缓存对象上，只算一次。

    模型缓存按（数据集路径+mtime+超参）命中，数据变了会重新拟合新模型，
    提醒自然跟着重算，不会有陈旧缓存。
    """
    hit = model.get("_name_hints")
    if hit is None:
        hit = similar_team_pairs(list(model["attack"]), model["games"])
        model["_name_hints"] = hit
    return hit


# 实力榜含金量折算：未分配联赛的对手（草根/地区联赛）按这个强度计，
# 与跨联赛虚拟强度保持一致（见 football_model.UNKNOWN_LEAGUE_STRENGTH）
OPP_BASE = fm.UNKNOWN_LEAGUE_STRENGTH
REF_TRUST_K = 6.0                  # 样本可信度收缩：games / (games + K)


def rank_credibility(matches, lteams, lstr):
    """每队的赛程含金量 sos 与样本可信度 trust（供实力榜「参考综合」）。

    sos   = 对手联赛强度均值；未分配联赛的对手按 OPP_BASE 计
    trust = games / (games + REF_TRUST_K)，场次越少越小
    参考综合 = 综合 × sos × trust：低含金量对局与小样本都会被压低。
    """
    acc = {}
    for m in matches:
        hs = lstr.get(lteams.get(m["away"])) or OPP_BASE
        as_ = lstr.get(lteams.get(m["home"])) or OPP_BASE
        for t, s in ((m["home"], hs), (m["away"], as_)):
            e = acc.get(t)
            if e is None:
                acc[t] = [s, 1]
            else:
                e[0] += s
                e[1] += 1
    return {t: {"sos": s / n, "trust": n / (n + REF_TRUST_K)}
            for t, (s, n) in acc.items()}


def backup_file(full):
    """改写数据文件前先备份，返回备份路径。"""
    base = "%s.bak-%s" % (full, time.strftime("%Y%m%d-%H%M%S"))
    dst = base
    n = 1
    while os.path.exists(dst):
        dst = base + "-%d" % n
        n += 1
    shutil.copyfile(full, dst)
    return dst


def drop_cache(full):
    """数据文件被改写后，清掉它对应的数据/模型缓存。"""
    with _LOCK:
        _DATA_CACHE.pop(full, None)
        for key in [k for k in _MODEL_CACHE if k[1] == full]:
            _MODEL_CACHE.pop(key, None)


def delete_dataset(req):
    """删除数据源：文件移到「数据/回收站」，下拉框里消失但还能手动找回。"""
    name = req.get("dataFile")
    if name == MANUAL_KEY:
        raise ValueError("手动录入不是文件，没有可删除的数据源")
    full = resolve_data(name)
    if not full.lower().endswith((".csv", ".json")):
        raise ValueError("只能删除 .csv / .json 数据文件")
    trash = os.path.join(UPLOAD_DIR, "回收站")
    os.makedirs(trash, exist_ok=True)
    base = os.path.basename(full)
    dst = os.path.join(trash, time.strftime("%Y%m%d-%H%M%S") + "-" + base)
    n = 1
    while os.path.exists(dst):
        dst = os.path.join(trash, time.strftime("%Y%m%d-%H%M%S") + "-%d-%s" % (n, base))
        n += 1
    shutil.move(full, dst)
    drop_cache(full)
    return {"deleted": rel_name(full), "trash": rel_name(dst)}


# ---------------------------------------------------------------------
# 数据体检与备份维护
# ---------------------------------------------------------------------
HEALTH_SPARSE = 6                  # 单队场次低于这个数算「样本薄」
_HEALTH_CACHE = {}


def _backup_files():
    """「数据」目录下的自动备份（*.bak-时间戳），最新在前。"""
    out = []
    if not os.path.isdir(UPLOAD_DIR):
        return out
    for name in os.listdir(UPLOAD_DIR):
        if ".bak-" not in name:
            continue
        full = os.path.join(UPLOAD_DIR, name)
        if os.path.isfile(full):
            out.append(full)
    out.sort(key=os.path.getmtime, reverse=True)
    return out


def data_health(req_file):
    """数据体检：重复、冲突、未来日期、异常比分、疑似同队名、稀疏球队、备份。

    结果按（数据文件 mtime、当天日期、数据目录状态）缓存，重复刷新不再重扫全部比赛。
    """
    if not req_file and not os.path.isfile(DB_FILE):
        raise ValueError("数据库还是空的，先录入比赛或导入比分 CSV")
    full = resolve_data(req_file) if req_file else DB_FILE
    mtime = os.path.getmtime(full)
    today = _date.today()
    try:
        dir_sig = os.stat(UPLOAD_DIR).st_mtime_ns
    except OSError:
        dir_sig = 0
    key = (full, mtime, today.isoformat(), dir_sig)
    with _LOCK:
        hit = _HEALTH_CACHE.get(key)
    if hit is not None:
        return hit
    ds = load_dataset(full)
    ms = ds["matches"]
    info = ds["info"]

    # 同一天同一对阵出现多次：比分一致算重复，不一致算冲突（疑似误录）；
    # 其余体检项在同一次遍历里完成，不再对全部比赛扫六七遍
    seen, dup_n, conflicts = {}, 0, []
    future, abnormal = [], []
    ht_n = 0
    games = {}
    for m in ms:
        k = (m["date"], m["home"], m["away"])
        prev = seen.get(k)
        if prev is None:
            seen[k] = (m["hg"], m["ag"])
        elif prev == (m["hg"], m["ag"]):
            dup_n += 1
        elif len(conflicts) < 8:
            conflicts.append({"date": m["date"].isoformat(), "home": m["home"],
                              "away": m["away"],
                              "a": "%d-%d" % prev, "b": "%d-%d" % (m["hg"], m["ag"])})
        if m["date"] > today and len(future) < 8:
            future.append({"date": m["date"].isoformat(), "home": m["home"],
                           "away": m["away"],
                           "score": "%d-%d" % (m["hg"], m["ag"])})
        if (m["hg"] >= 10 or m["ag"] >= 10) and len(abnormal) < 8:
            abnormal.append({"date": m["date"].isoformat(), "home": m["home"],
                             "away": m["away"],
                             "score": "%d-%d" % (m["hg"], m["ag"])})
        if m.get("ht"):
            ht_n += 1
        h, a = m["home"], m["away"]
        games[h] = games.get(h, 0) + 1
        games[a] = games.get(a, 0) + 1
    sparse = sum(1 for g in games.values() if g < HEALTH_SPARSE)
    near = similar_team_pairs(games.keys(), games, limit=8)

    baks = _backup_files()
    backups = {
        "count": len(baks),
        "mb": round(sum(os.path.getsize(p) for p in baks) / 1048576.0, 2),
        "latest": (time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(baks[0])))
                   if baks else None),
        "oldest": (time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(baks[-1])))
                   if baks else None),
    }

    out = {
        "file": info["file"], "total": info["matches"], "teams": info["teams"],
        "from": info["from"], "to": info["to"],
        "ht": {"n": ht_n, "pct": (ht_n / len(ms)) if ms else 0.0},
        "dups": dup_n, "conflicts": conflicts,
        "future": future, "abnormal": abnormal,
        "sparse": {"n": sparse, "total": len(games), "threshold": HEALTH_SPARSE},
        "nearNames": near,
        "backups": backups,
    }
    with _LOCK:
        if len(_HEALTH_CACHE) > 16:
            _HEALTH_CACHE.clear()
        _HEALTH_CACHE[key] = out
    return out


def archive_backups(keep=12):
    """旧备份归档：只留最近 keep 份在「数据」目录，其余移到回收站（可恢复）。"""
    keep = int(num(keep, 12, 3, 200))
    baks = _backup_files()
    old = baks[keep:]
    if not old:
        return {"moved": 0, "kept": len(baks)}
    trash = os.path.join(UPLOAD_DIR, "回收站")
    dst_dir = os.path.join(trash, "备份归档-" + time.strftime("%Y%m%d-%H%M%S"))
    os.makedirs(dst_dir, exist_ok=True)
    for full in old:
        shutil.move(full, os.path.join(dst_dir, os.path.basename(full)))
    return {"moved": len(old), "kept": min(len(baks), keep), "dir": rel_name(dst_dir)}


# ---------------------------------------------------------------------
# 联赛划分与含金量
#   配置存在 数据/联赛配置.json（不是比分数据，数据源列表会自动忽略）
#   强度只影响跨联赛对阵：同联赛对阵时强度自动抵消，预测与之前完全一致
# ---------------------------------------------------------------------
LEAGUE_FILE = os.path.join(UPLOAD_DIR, "联赛配置.json")
# 未分配联赛的虚拟联赛名：只用于动态校准与展示，不写入联赛配置、不进积分榜
UNKNOWN_LEAGUE = "未分配"

# 默认含金量：以英超 = 1.00 为基准（参考 UEFA 欧战系数与近两年欧战战绩）
DEFAULT_LEAGUE_STRENGTH = {
    "英超": 1.00, "西甲": 0.97, "意甲": 0.96, "德甲": 0.95, "法甲": 0.92,
    "葡超": 0.88, "荷甲": 0.87, "土超": 0.84, "比甲": 0.82, "奥甲": 0.79,
    "希超": 0.77, "苏超": 0.75, "瑞士超": 0.75, "捷甲": 0.74, "丹超": 0.73,
    "挪超": 0.71, "乌超": 0.70, "塞超": 0.67, "斯洛伐克超": 0.64, "阿塞拜疆超": 0.60,
    "南非超": 0.65,
}

# 常见球队 → 联赛（自动识别建议，用户可在页面里随时调整）
LEAGUE_GUESS = {}
for _lg, _names in {
    "英超": "曼城 曼联 利物浦 切尔西 阿森纳 热刺 纽卡 维拉 埃弗顿 富勒姆 布莱顿 布伦特 布鲁特福德 "
             "水晶宫 诺丁汉森林 利兹联 桑德兰 伯恩茅斯 伊普斯 考文垂 莱斯特 狼队 西汉姆 南安普顿 "
             "伯恩利 沃特福德 米德尔斯堡 谢菲联 "
             "托特纳姆热刺 纽卡斯尔联 伊普斯维奇 布伦特福德 阿斯顿维拉",
    "西甲": "皇马 巴萨 马竞 塞维利亚 比利亚雷亚尔 皇家社会 皇家贝蒂斯 巴伦西亚 塞尔塔 赫塔菲 "
             "阿拉维斯 巴列卡诺 莱万特 埃尔切 拉科 马拉加 西班牙人 奥萨苏纳 赫罗纳 马略卡 加的斯 "
             "拉科鲁尼亚 马德里竞技 瓦伦西亚 桑坦德竞技 毕尔巴鄂竞技",
    "意甲": "AC米兰 国际米兰 尤文图斯 尤文 罗马 拉齐奥 那不勒斯 佛罗伦萨 亚特兰大 乌迪内斯 "
             "卡利亚里 热那亚 都灵 莱切 萨索洛 蒙扎 帕尔马 科莫 克勒莫纳 克雷莫纳 威尼斯 博洛尼亚 "
             "恩波利 维罗纳 桑普 桑普多利亚 斯佩齐亚 佛罗西诺 弗洛西诺内",
    "德甲": "拜仁 多特蒙德 多特 勒沃库森 莱比锡红牛 莱比锡 法兰克福 斯图加特 弗莱堡 弗赖堡 门兴 "
             "美因茨 科隆 不来梅 柏林联合 奥格斯堡 霍芬海姆 沙尔克04 沙尔克 汉堡 柏林赫塔 帕德博恩 "
             "马格德堡 德累斯顿 埃森 埃沃斯堡 沃尔夫斯堡 波鸿 海登海姆 圣保利 基尔 "
             "拜仁慕尼黑 门兴格拉德巴赫 云达不莱梅 埃尔弗斯贝格",
    "法甲": "巴黎圣日耳曼 巴黎FC 马赛 里昂 摩纳哥 尼斯 雷恩 朗斯 里尔 图卢兹 布雷斯特 斯特拉斯 "
             "斯特拉斯堡 昂热 洛里昂 阿勒弗尔 勒阿弗尔 欧赛尔 特鲁瓦 勒芒 南特 蒙彼利埃 兰斯 "
             "圣埃蒂安 阿雅克肖 梅斯 克莱蒙 欧塞尔",
    "荷甲": "埃因霍温 费耶诺德 阿贾克斯 阿尔克马尔 特温特 乌得勒支 鹿特丹斯巴达 海伦芬 奈梅亨 前进之鹰 威廉二世",
    "葡超": "波尔图 本菲卡 里斯本竞技 葡萄牙体育 布拉加 吉马良斯 博阿维斯塔 莫雷拉人",
    "土超": "加拉塔塞雷 加拉塔萨雷 费内巴切 贝西克塔斯 特拉布宗 巴萨克赛尔 安塔利亚 萨姆松体育 里泽体育",
    "比甲": "布鲁日 安德莱赫特 根特 亨克 标准列日 圣吉尔联",
    "奥甲": "LASK 萨尔茨堡 格拉茨 维也纳快速 奥地利维也纳 林茨",
    "苏超": "凯尔特人 流浪者 格拉斯哥流浪者 阿伯丁 哈茨 希伯尼安",
    "瑞士超": "巴塞尔 年轻人 苏黎世 草蜢",
    "希超": "雅典AEK 奥林匹亚科斯 帕纳辛奈科斯 塞萨洛尼基",
    "捷甲": "斯拉维亚 布拉格斯巴达 比尔森胜利 布拉格斯拉维亚",
    "丹超": "哥本哈根 中日德兰 布隆德比 北西兰 桑德捷斯基",
    "挪超": "博德闪耀 维京 罗森博格 莫尔德 布兰 博多格林特",
    "乌超": "顿列茨克矿工 顿涅茨克矿工 基辅迪纳摩 第聂伯罗",
    "塞超": "贝尔格莱德红星 游击者 游击队",
    "斯洛伐克超": "布拉迪斯 布拉迪斯拉发 日利纳 布拉迪斯拉发斯洛万",
    "阿塞拜疆超": "萨拉巴赫 卡拉巴赫 萨巴巴库",
    "南非超": "马姆洛迪日落 马姆洛迪 TS银河 凯撒酋长 马鲁莫加兰茨 阿马祖鲁 米尔福德 金箭 "
             "西韦莱莱 奇帕联 理查兹湾 德班城 克鲁格联 波罗克瓦尼城 马盖西 斯泰伦博斯 "
             "奥兰多海盗 轨道学院 塞库库内联 超级体育联 开普敦城",
}.items():
    for _n in _names.split():
        LEAGUE_GUESS[_n] = _lg


_LEAGUE_CFG_CACHE = {}


def _invalidate_league_cfg():
    with _LOCK:
        _LEAGUE_CFG_CACHE.pop("item", None)


def load_league_cfg():
    """读联赛配置；文件不存在或损坏时返回空配置（不影响建模）。

    按文件 mtime 缓存解析结果（分析/球队卡/积分榜每次都会读），返回副本，
    避免调用方修改污染缓存。
    """
    try:
        mtime = os.path.getmtime(LEAGUE_FILE)
    except OSError:
        mtime = None
    if mtime is not None:
        with _LOCK:
            hit = _LEAGUE_CFG_CACHE.get("item")
        if hit is not None and hit[0] == mtime:
            return {"leagues": dict(hit[1]["leagues"]),
                    "teams": dict(hit[1]["teams"])}
    cfg = {"leagues": {}, "teams": {}}
    if mtime is not None:
        try:
            with open(LEAGUE_FILE, "r", encoding="utf-8-sig") as f:
                raw = json.load(f)
            lg = raw.get("leagues") or {}
            tm = raw.get("teams") or {}
            cfg["leagues"] = {str(k).strip(): round(num(v, 0.8, 0.2, 2.0), 3)
                              for k, v in lg.items() if str(k).strip()}
            cfg["teams"] = {str(k).strip(): str(v).strip() for k, v in tm.items()
                            if str(k).strip() and str(v).strip()}
        except Exception:
            pass
        with _LOCK:
            _LEAGUE_CFG_CACHE["item"] = (
                mtime, {"leagues": dict(cfg["leagues"]), "teams": dict(cfg["teams"])})
    return cfg


def league_save(req):
    """保存联赛配置（联赛强度 + 球队归属）。"""
    leagues = req.get("leagues")
    teams = req.get("teams")
    if leagues is None:
        leagues = {}
    if teams is None:
        teams = {}
    if not isinstance(leagues, dict) or not isinstance(teams, dict):
        raise ValueError("配置格式不对")
    if len(teams) > 5000:
        raise ValueError("球队太多了（最多 5000 支）")
    if len(leagues) > 200:
        raise ValueError("联赛太多了（最多 200 个）")

    clean_lg = {}
    for k, v in leagues.items():
        name = str(k).strip()[:20]
        if name:
            clean_lg[name] = round(num(v, 0.8, 0.2, 2.0), 3)
    clean_tm = {}
    for k, v in teams.items():
        team = str(k).strip()[:24]
        lgname = str(v).strip()[:20]
        if not team or not lgname:
            continue
        if lgname not in clean_lg:       # 球队指向了表里没有的联赛，自动补一个
            clean_lg[lgname] = DEFAULT_LEAGUE_STRENGTH.get(lgname, 0.8)
        clean_tm[team] = lgname

    os.makedirs(UPLOAD_DIR, exist_ok=True)
    with open(LEAGUE_FILE, "w", encoding="utf-8") as f:
        json.dump({"leagues": clean_lg, "teams": clean_tm}, f,
                  ensure_ascii=False, indent=1)
    _invalidate_league_cfg()
    return {"leagues": clean_lg, "teams": clean_tm}


def league_guess(req):
    """按内置字典给未分配的球队推荐联赛。"""
    teams = req.get("teams")
    if teams is None:
        teams = []
    if not isinstance(teams, list):
        raise ValueError("球队列表不对")
    out = {}
    for t in teams:
        name = str(t).strip()
        if name in LEAGUE_GUESS:
            out[name] = LEAGUE_GUESS[name]
    return {"teams": out}


def league_calibrate(ds, model, leagues, teams):
    """联赛强度校准核心：以现实强度为先验，用跨联赛对阵做后验更新。

    leagues/teams 分别是「联赛名→强度」「球队→联赛名」。用当前模型（不含
    联赛修正）的期望进球做基线，对每场跨联赛比赛做泊松对数似然拟合，
    估计结果向现实默认值收缩（贝叶斯后验）并最多偏离 ±10%，避免几场
    冷门就把联赛定性。同联赛比赛强度完全抵消，不提供信息。
    虚拟联赛 UNKNOWN_LEAGUE（未分配球队）以实证虚拟强度 0.65 为参照，同样
    参与校准，让「已知联赛 vs 未分配」的比赛也能提供信息。
    返回 (strength, report, games, steps)；没有可用样本时抛 ValueError。
    """
    known = set(model["attack"])

    # 收集跨联赛比赛（基线 λ 不含联赛修正）
    games = []
    count = {}
    for m in ds["matches"]:
        if m["home"] not in known or m["away"] not in known:
            continue
        hl, al = teams.get(m["home"]), teams.get(m["away"])
        if not hl or not al or hl == al or hl not in leagues or al not in leagues:
            continue
        lh0, la0 = fm.expected_goals(model, m["home"], m["away"], False)
        if not (lh0 > 1e-6 and la0 > 1e-6):
            continue
        games.append((hl, al, math.log(lh0), math.log(la0), m["hg"], m["ag"]))
        count[hl] = count.get(hl, 0) + 1
        count[al] = count.get(al, 0) + 1

    if not games:
        raise ValueError("没有可用的跨联赛对阵：先把球队分到不同联赛，"
                         "且数据里要有联赛之间的比赛（如欧冠、欧联、杯赛、友谊赛）")
    names = sorted(count)
    if len(names) < 2:
        raise ValueError("至少要两个联赛的球队互有对阵才能校准强度")

    # 现实先验：内置默认强度（表里没有的联赛名退回 0.80）；未分配虚拟联赛
    # 用实证的虚拟强度 0.65 作先验
    prior = {}
    for n in names:
        base = (fm.UNKNOWN_LEAGUE_STRENGTH if n == UNKNOWN_LEAGUE
                else DEFAULT_LEAGUE_STRENGTH.get(n, 0.8))
        prior[n] = math.log(num(base, 0.8, 0.2, 2.0))

    # 梯度上升 + 回溯线搜索：保证似然单调不降
    def loglik(lg):
        s = 0.0
        for hl, al, bh, ba, hg, ag in games:
            r = lg[hl] - lg[al]
            lh = math.exp(min(bh + r, 9.0))
            la = math.exp(min(ba - r, 9.0))
            s += hg * math.log(max(lh, 1e-9)) - lh + ag * math.log(max(la, 1e-9)) - la
        return s

    logs = dict(prior)          # 从现实值出发（似然对整体平移不变，梯度平移分量为 0）
    cur = loglik(logs)
    lr = 0.8
    steps = 0
    for steps in range(1, 401):
        grad = {n: 0.0 for n in names}
        for hl, al, bh, ba, hg, ag in games:
            r = logs[hl] - logs[al]
            lh = math.exp(min(bh + r, 9.0))
            la = math.exp(min(ba - r, 9.0))
            g = (hg - lh) - (ag - la)
            grad[hl] += g
            grad[al] -= g
        grad = {n: grad[n] / (count[n] + 4.0) for n in names}
        big = max(abs(v) for v in grad.values())
        if big < 1e-4:
            break
        # 回溯：取第一个让似然变好的步长
        step_lr = lr
        ok = False
        while step_lr > 1e-4:
            trial = {n: logs[n] + step_lr * grad[n] for n in names}
            val = loglik(trial)
            if val > cur - 1e-12:
                logs, cur = trial, val
                ok = True
                break
            step_lr *= 0.5
        if not ok:
            break
        lr = min(lr * 1.4, 3.0) if step_lr >= lr * 0.9 else step_lr

    # 后验加权：先验相当于 PRIOR_GAMES 场虚拟跨联赛，数据信息量越少越贴近现实值
    PRIOR_GAMES = 24.0
    MAX_DEV = 0.10              # 数据最多只能让强度偏离现实值 ±10.5%
    post = {}
    for n in names:
        info = 0.0
        for hl, al, bh, ba, hg, ag in games:
            if hl != n and al != n:
                continue
            r = logs[hl] - logs[al]
            info += math.exp(min(bh + r, 9.0)) + math.exp(min(ba - r, 9.0))
        w = info / (info + PRIOR_GAMES * 2.8)
        dev = (logs[n] - prior[n]) * w
        post[n] = prior[n] + max(-MAX_DEV, min(MAX_DEV, dev))

    out = {}
    for n in names:
        out[n] = round(max(0.2, min(2.0, math.exp(post[n]))), 3)

    report = sorted(({"name": n, "strength": out[n],
                      "prior": round(math.exp(prior[n]), 3),
                      "raw": round(max(0.2, min(2.0, math.exp(logs[n]))), 3),
                      "games": count[n]} for n in names),
                    key=lambda r: -r["strength"])
    return out, report, len(games), steps


def league_fit(req):
    """网页端「按数据校准」：先用当前数据算出一套强度，交给用户确认后保存。"""
    half_life = num(req.get("halfLife"), 120.0, 30, 3000)
    ridge = num(req.get("ridge"), 0.16, 0.0, 1.0)

    ds = (manual_dataset(req) if req.get("dataFile") == MANUAL_KEY
          else load_dataset(resolve_data(req.get("dataFile"))))
    model, _cached = get_model(ds, half_life, ridge)

    # 优先用前端编辑中的分配（未保存也行），否则用已保存配置
    saved = load_league_cfg()
    leagues = req.get("leagues")
    teams = req.get("teams")
    if not isinstance(leagues, dict) or not isinstance(teams, dict):
        leagues, teams = saved["leagues"], saved["teams"]
    leagues = {str(k).strip(): v for k, v in leagues.items() if str(k).strip()}
    teams = {str(k).strip(): str(v).strip() for k, v in teams.items()
             if str(k).strip() and str(v).strip()}

    out, report, games, steps = league_calibrate(ds, model, leagues, teams)
    return {"strength": out, "report": report, "games": games,
            "leagues": len(out), "matches": len(ds["matches"]), "steps": steps}


_LEAGUE_CACHE = {}

# 杯赛场次清单：与数据库分开维护（数据库无赛事列），积分榜用它排除杯赛
CUP_FILE = os.path.join(UPLOAD_DIR, "杯赛清单.json")
_CUP_KEYS_CACHE = {}


def load_cup_keys():
    """杯赛场次键集合 {(date, home, away, hg, ag)}；文件缺失或损坏时返回空集。

    按文件 mtime 缓存解析结果（积分榜/分析场景反复用到），返回不可变集合。
    """
    try:
        mtime = os.path.getmtime(CUP_FILE)
    except OSError:
        return frozenset()
    with _LOCK:
        hit = _CUP_KEYS_CACHE.get("item")
    if hit is not None and hit[0] == mtime:
        return hit[1]
    out = set()
    try:
        with open(CUP_FILE, "r", encoding="utf-8-sig") as f:
            raw = json.load(f)
        for row in raw.get("matches") or []:
            try:
                out.add((str(row[0]), str(row[1]), str(row[2]), int(row[3]), int(row[4])))
            except (IndexError, TypeError, ValueError):
                continue
    except (OSError, ValueError):
        pass
    frozen = frozenset(out)
    with _LOCK:
        _CUP_KEYS_CACHE["item"] = (mtime, frozen)
    return frozen


def build_standings(matches, teams_map, cup_keys=None):
    """按真实比分统计各联赛积分榜（胜 3 平 1 负 0）。

    只统计「两队同属一个联赛」的比赛；跨联赛对阵（欧战、杯赛、友谊等）
    和未分配联赛的球队不计入积分，数量单独回报；杯赛场次（cup_keys 里
    的键）即使同联赛内战也不计积分、计入跨赛负担；每队额外统计
    「跨赛场次」（多线作战负担）与「近 30 天总场次」（赛程密度）。
    近期战绩取该联赛内最近 5 场。排序按标准规则：积分 → 净胜球 → 进球数。
    """
    tables = {}
    excluded = 0
    ref = matches[-1]["date"] if matches else None
    ext = {}                     # 队 → {cross: 跨赛场次, last30: 近30天场次}
    for m in matches:
        hl = teams_map.get(m["home"])
        al = teams_map.get(m["away"])
        same = bool(hl and al and hl == al)
        cup = bool(cup_keys) and (m["date"].isoformat(), m["home"], m["away"],
                                  m["hg"], m["ag"]) in cup_keys
        if cup or not same:
            excluded += 1
        in30 = bool(ref and (ref - m["date"]).days <= 30)
        for team in (m["home"], m["away"]):
            e = ext.get(team)
            if e is None:
                e = ext[team] = {"cross": 0, "last30": 0}
            if cup or not same:
                e["cross"] += 1
            if in30:
                e["last30"] += 1
        if cup or not same:
            continue
        tb = tables.setdefault(hl, {})
        for team, opp, gf, ga, venue in (
                (m["home"], m["away"], m["hg"], m["ag"], "主"),
                (m["away"], m["home"], m["ag"], m["hg"], "客")):
            s = tb.get(team)
            if s is None:
                s = tb[team] = {"team": team, "played": 0, "w": 0, "d": 0,
                                "l": 0, "gf": 0, "ga": 0, "pts": 0, "form": []}
            s["played"] += 1
            s["gf"] += gf
            s["ga"] += ga
            if gf > ga:
                s["w"] += 1
                s["pts"] += 3
                res = "W"
            elif gf == ga:
                s["d"] += 1
                s["pts"] += 1
                res = "D"
            else:
                s["l"] += 1
                res = "L"
            s["form"].append({"res": res, "date": m["date"].isoformat(),
                               "opp": opp, "score": "%d-%d" % (gf, ga),
                               "venue": venue})

    out = []
    for lg, tb in tables.items():
        rows = list(tb.values())
        for r in rows:
            r["gd"] = r["gf"] - r["ga"]
            r["ppg"] = round(r["pts"] / r["played"], 2) if r["played"] else 0.0
            r["form"] = list(reversed(r["form"][-5:]))
            r.update(ext.get(r["team"]) or {"cross": 0, "last30": 0})
        rows.sort(key=lambda r: (-r["pts"], -r["gd"], -r["gf"], r["team"]))
        for i, r in enumerate(rows):
            r["rank"] = i + 1
        out.append({"league": lg, "teams": rows,
                    "games": sum(r["played"] for r in rows) // 2,
                    "goals": sum(r["gf"] for r in rows),
                    "refDate": ref.isoformat() if ref else None})
    out.sort(key=lambda t: (-len(t["teams"]), t["league"]))
    return {"tables": out, "excluded": excluded}


# 特殊场景（动机差异）：杯赛名关键词 + 当前赛季降级区
CUP_NAME_RE = re.compile(r"(杯|欧联|欧冠|欧协|欧洲|资格赛|附加赛|super\s*cup)", re.I)


def current_season_rows(matches, teams_map, cup_keys, league):
    """某联赛最近一个赛季的积分表（行结构与 build_standings 相同，带 rank）。

    只统计同联赛非杯赛场次，按日期从后往前找空档（>45 天）切出最近赛季。
    只用于分析页的「联赛排名 / 保级区」——build_standings 是全量累计口径，
    葡超两个赛季混在一个库里会把上季降级的队混进积分榜。
    """
    rows = []
    for m in matches:
        if teams_map.get(m["home"]) != league or teams_map.get(m["away"]) != league:
            continue
        if (m["date"].isoformat(), m["home"], m["away"],
                m["hg"], m["ag"]) in cup_keys:
            continue
        rows.append(m)
    if not rows:
        return []
    rows.sort(key=lambda m: m["date"])
    cut = 0
    for i in range(len(rows) - 1, 0, -1):
        if (rows[i]["date"] - rows[i - 1]["date"]).days > 45:
            cut = i
            break
    tb = {}
    for m in rows[cut:]:
        for team, opp, gf, ga in ((m["home"], m["away"], m["hg"], m["ag"]),
                                  (m["away"], m["home"], m["ag"], m["hg"])):
            s = tb.get(team)
            if s is None:
                s = tb[team] = {"team": team, "played": 0, "w": 0, "d": 0,
                                "l": 0, "gf": 0, "ga": 0, "pts": 0}
            s["played"] += 1
            s["gf"] += gf
            s["ga"] += ga
            if gf > ga:
                s["w"] += 1
                s["pts"] += 3
            elif gf == ga:
                s["d"] += 1
                s["pts"] += 1
            else:
                s["l"] += 1
    out = []
    for s in tb.values():
        s["gd"] = s["gf"] - s["ga"]
        s["ppg"] = round(s["pts"] / s["played"], 2) if s["played"] else 0.0
        out.append(s)
    out.sort(key=lambda r: (-r["pts"], -r["gd"], -r["gf"], r["team"]))
    for i, r in enumerate(out, 1):
        r["rank"] = i
    return out


def relegation_info(rows, team):
    """球队是否处于联赛降级区；是则返回排名 / 距安全区分差 / 赛季进度，否则 None。

    降级区 = 最后 3 名（总队数 < 12 的小联赛取最后 2 名）；progress 按双循环
    总轮次 2×(总队数−1) 折算，≥0.6 标 late（赛季后段才是保级生死战）。
    """
    total = len(rows) if rows else 0
    if total < 8:
        return None
    row = next((r for r in rows if r["team"] == team), None)
    if not row:
        return None
    zone = 3 if total >= 12 else 2
    if row["rank"] <= total - zone:
        return None
    safe = rows[total - zone - 1] if total > zone else None
    progress = row["played"] / float(2 * (total - 1)) if total > 1 else 0.0
    return {"team": team, "rank": row["rank"], "total": total,
            "played": row["played"], "pts": row["pts"],
            "gapToSafe": (safe["pts"] - row["pts"]) if safe else None,
            "progress": round(min(progress, 1.0), 3),
            "late": progress >= 0.6}


def schedule_load(matches, team, ref_date, teams_map):
    """球队截至 ref_date 的赛程负担：近 30/14 天场次、距上一场天数、跨赛(欧战)场次。

    跨赛 = 两队不属同一联赛的对阵（欧冠/欧联/杯赛/友谊等），是「多线作战」
    在现有数据里唯一可识别的信号；仅展示，不进模型。
    matches 可为数据集 dict（走球队索引）或比赛列表。
    """
    n30 = n14 = cross = 0
    last = None
    for m in reversed(sorted(_team_rows(matches, team), key=lambda m: m["date"])):
        gap = (ref_date - m["date"]).days
        if gap < 0:
            continue
        hl = teams_map.get(m["home"])
        al = teams_map.get(m["away"])
        if not hl or not al or hl != al:
            cross += 1
        if last is None:
            last = gap
        if gap <= 30:
            n30 += 1
        if gap <= 14:
            n14 += 1
        if gap > 180:
            break
    return {"last30": n30, "last14": n14, "daysSince": last,
            "cross": cross, "refDate": ref_date.isoformat()}


def standings_request(req):
    """联赛积分榜：按当前数据里的真实比分统计（只算同联赛内部比赛）。"""
    ds = (manual_dataset(req) if req.get("dataFile") == MANUAL_KEY
          else load_dataset(resolve_data(req.get("dataFile"))))
    cfg = load_league_cfg()
    teams_map = dict(cfg["teams"])
    leagues = dict(cfg["leagues"])
    for t in ds["info"]["teamList"]:
        if t not in teams_map and LEAGUE_GUESS.get(t):
            teams_map[t] = LEAGUE_GUESS[t]
    for lg in set(teams_map.values()):
        leagues.setdefault(lg, DEFAULT_LEAGUE_STRENGTH.get(lg, 0.8))
    res = build_standings(ds["matches"], teams_map, load_cup_keys())
    for tb in res["tables"]:
        tb["strength"] = leagues.get(tb["league"])
    # 默认展示含金量最高的联赛（英超通常在首），同档按队数排
    res["tables"].sort(key=lambda t: (-(t["strength"] or 0), -len(t["teams"]),
                                      t["league"]))
    teams = ds["info"]["teamList"]
    return {"file": ds["info"]["file"], "total": len(ds["matches"]),
            "tables": res["tables"], "excluded": res["excluded"],
            "unassignedTeams": sum(1 for t in teams if t not in teams_map),
            "autoFilled": sum(1 for t in teams
                              if t not in cfg["teams"] and t in teams_map)}


def dynamic_league(ds, model, home, away, auto=True):
    """分析时的联赛强度：auto 时动态校准，否则用配置里的固定强度。

    auto=True：保存配置里没分配的球队按内置词典自动归位（只在内存生效，
    不改写 联赛配置.json），再用当前数据校准强度；校准结果按数据集、模型
    与配置缓存，数据一变自动重算。校准失败（没有跨联赛样本）退回固定值。
    auto=False：不自动归位也不校准，完全用保存配置的强度。

    未分配联赛的球队按虚拟联赛处理：强度取 fm.UNKNOWN_LEAGUE_STRENGTH
    （时间前向验证已知联赛球队对这类球队平均占优），与已分配球队交手时
    同样按强度比折算 λ；homeLeague/awayLeague 保持原始归属（未分配为 None），
    避免把虚拟联赛带进积分榜、球队卡等展示。
    """
    cfg = load_league_cfg()
    teams_map = dict(cfg["teams"])
    leagues = dict(cfg["leagues"])
    auto_filled = 0
    if auto:
        for t in model["attack"]:
            if t in teams_map:
                continue
            lg = LEAGUE_GUESS.get(t)
            if not lg:
                continue
            teams_map[t] = lg
            auto_filled += 1
    for lg in set(teams_map.values()):
        if lg not in leagues:
            leagues[lg] = DEFAULT_LEAGUE_STRENGTH.get(lg, 0.8)

    hl, al = teams_map.get(home), teams_map.get(away)
    home_unk, away_unk = hl is None, al is None
    base_h = leagues.get(hl) if hl else fm.UNKNOWN_LEAGUE_STRENGTH
    base_a = leagues.get(al) if al else fm.UNKNOWN_LEAGUE_STRENGTH
    strength_now = dict(leagues)      # 配置/默认强度打底，供实力榜折算
    unknown_side = ("home" if (home_unk and not away_unk) else
                    "away" if (away_unk and not home_unk) else None)
    info = {"homeLeague": hl, "awayLeague": al, "ratio": 1.0,
            "homeStrength": base_h, "awayStrength": base_a,
            "homeBase": base_h, "awayBase": base_a,
            "dynamic": False, "games": 0, "autoFilled": auto_filled,
            "unknownSide": unknown_side, "unknownStrength": None,
            "teams": teams_map, "strength": strength_now}
    # 两队同属一个联赛自动抵消；两队都未分配时同用虚拟强度，同样抵消
    if hl == al:
        if home_unk:
            info["unknownStrength"] = base_h
        return info
    if not auto:
        # 关闭动态：不校准，直接用配置/默认强度（未分配侧用虚拟强度）
        if unknown_side == "home":
            info["unknownStrength"] = base_h
        elif unknown_side == "away":
            info["unknownStrength"] = base_a
        if base_h > 0 and base_a > 0:
            info["ratio"] = max(0.35, min(2.8, base_h / base_a))
        return info

    # 动态校准把未分配球队也纳入虚拟联赛，让「已知 vs 未分配」参与信息更新
    cal_teams = dict(teams_map)
    for t in model["attack"]:
        if t not in cal_teams:
            cal_teams[t] = UNKNOWN_LEAGUE
    cal_leagues = dict(leagues)
    cal_leagues[UNKNOWN_LEAGUE] = fm.UNKNOWN_LEAGUE_STRENGTH
    cfg_sig = hashlib.md5(json.dumps(
        [sorted(teams_map.items()), sorted(leagues.items()),
         fm.UNKNOWN_LEAGUE_STRENGTH],
        ensure_ascii=False).encode("utf-8")).hexdigest()
    key = (ds["path"], ds["mtime"], round(model["loglik"], 4), cfg_sig)
    with _LOCK:
        hit = _LEAGUE_CACHE.get(key)
    if hit is None:
        try:
            strength, _report, games, _steps = league_calibrate(
                ds, model, cal_leagues, cal_teams)
        except ValueError:
            strength, games = {}, 0
        hit = {"strength": strength, "games": games}
        with _LOCK:
            if len(_LEAGUE_CACHE) > 32:
                _LEAGUE_CACHE.clear()
            _LEAGUE_CACHE[key] = hit

    if hit["strength"]:
        sh = (hit["strength"].get(hl, base_h) if hl
              else hit["strength"].get(UNKNOWN_LEAGUE, base_h))
        sa = (hit["strength"].get(al, base_a) if al
              else hit["strength"].get(UNKNOWN_LEAGUE, base_a))
        info["dynamic"] = True
        info["games"] = hit["games"]
        info["homeStrength"] = sh
        info["awayStrength"] = sa
        # 实力榜折算只保留真实联赛；虚拟联赛单列给 unknownStrength
        real = {k: v for k, v in hit["strength"].items() if k != UNKNOWN_LEAGUE}
        info["strength"] = dict(strength_now, **real)
    else:
        sh, sa = base_h, base_a
    if unknown_side == "home":
        info["unknownStrength"] = sh
    elif unknown_side == "away":
        info["unknownStrength"] = sa
    if sh > 0 and sa > 0:
        info["ratio"] = max(0.35, min(2.8, sh / sa))
    return info


# ---------------------------------------------------------------------
# 数据集与模型缓存
# ---------------------------------------------------------------------
def scan_files():
    """只扫「数据」目录：所有比分都汇进唯一数据库，项目根的示例文件不进网页下拉。"""
    files = []
    if not os.path.isdir(UPLOAD_DIR):
        return files
    for name in os.listdir(UPLOAD_DIR):
        if not name.lower().endswith((".csv", ".json")):
            continue
        full = os.path.join(UPLOAD_DIR, name)
        if os.path.isfile(full):
            files.append(full)
    files.sort(key=lambda p: -os.path.getmtime(p))
    return files


def load_dataset(full):
    mtime = os.path.getmtime(full)
    with _LOCK:
        hit = _DATA_CACHE.get(full)
        if hit and hit["mtime"] == mtime:
            return hit

    matches = fm.load_matches(full)
    teams = sorted({m["home"] for m in matches} | {m["away"] for m in matches})
    info = {
        "file": rel_name(full),
        "name": os.path.splitext(os.path.basename(full))[0],
        "matches": len(matches),
        "teams": len(teams),
        "teamList": teams,
        "from": matches[0]["date"].isoformat(),
        "to": matches[-1]["date"].isoformat(),
    }
    item = {"path": full, "mtime": mtime, "matches": matches, "info": info,
            # 上半场进球占比只与数据有关，随数据集缓存，分析时不再每次重扫
            "h1": fm.estimate_h1_share(matches)}
    with _LOCK:
        _DATA_CACHE[full] = item
    return item


_CATALOG_BAD = {}               # 解析失败的非比分文件：(path, mtime) → True


def dataset_catalog():
    out = []
    for full in scan_files():
        try:
            mtime = os.path.getmtime(full)
        except OSError:
            continue
        key = (full, mtime)
        if key in _CATALOG_BAD:
            continue
        try:
            out.append(load_dataset(full)["info"])
        except Exception:
            # 评分文件、模型存档等非比分数据直接跳过；失败结果按 mtime 缓存，
            # 不然每次 bootstrap 都要重新读+解析（市场专家-样本.json 有 800KB）
            if len(_CATALOG_BAD) > 256:
                _CATALOG_BAD.clear()
            _CATALOG_BAD[key] = True
            continue
    return out


def ensure_db():
    """确保唯一数据库存在：首次启动时把「数据」目录里的旧比分文件合并进来。

    合并按（日期 + 主客队 + 比分）去重，重复场优先补上半场比分；
    旧文件随后移进「数据/回收站」，之后数据源只剩一个「球队数据库」，
    所有录入都写它，不会再多出新的数据源文件。
    """
    if os.path.isfile(DB_FILE):
        return
    merged, idx, olds = [], {}, []
    for full in scan_files():
        if os.path.normpath(os.path.dirname(full)) != os.path.normpath(UPLOAD_DIR):
            continue                  # 只并「数据」目录，项目根的示例文件不碰
        try:
            ds = load_dataset(full)
        except Exception:
            continue
        olds.append(full)
        for m in ds["matches"]:
            key = (m["date"], m["home"], m["away"], m["hg"], m["ag"])
            old = idx.get(key)
            if old is not None:
                if not old.get("ht") and m.get("ht"):
                    old["ht"] = m["ht"]
                continue
            row = dict(m)
            idx[key] = row
            merged.append(row)
    if not merged:
        return
    merged.sort(key=lambda m: m["date"])
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    fm.save_matches(merged, DB_FILE)
    trash = os.path.join(UPLOAD_DIR, "回收站")
    os.makedirs(trash, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for full in olds:
        base = os.path.basename(full)
        dst = os.path.join(trash, stamp + "-已并入数据库-" + base)
        n = 1
        while os.path.exists(dst):
            dst = os.path.join(trash, "%s-%d-已并入数据库-%s" % (stamp, n, base))
            n += 1
        shutil.move(full, dst)


def append_matches(entries):
    """把一批比赛追加进唯一数据库（按日期+主客+比分去重），写前先备份。"""
    if not os.path.isfile(DB_FILE):
        ensure_db()
    ms = [dict(m) for m in load_dataset(DB_FILE)["matches"]] if os.path.isfile(DB_FILE) else []
    seen = set((m["date"], m["home"], m["away"], m["hg"], m["ag"]) for m in ms)
    added = dup = 0
    for m in entries:
        key = (m["date"], m["home"], m["away"], m["hg"], m["ag"])
        if key in seen:
            dup += 1
            continue
        seen.add(key)
        ms.append(m)
        added += 1
    if added:
        ms.sort(key=lambda m: m["date"])
        if os.path.isfile(DB_FILE):
            backup_file(DB_FILE)
        _write_matches(ms, DB_FILE)
        drop_cache(DB_FILE)
    info = load_dataset(DB_FILE)["info"] if os.path.isfile(DB_FILE) else None
    return {"added": added, "dup": dup, "dataset": info}


MODEL_VERSION = 6          # 拟合逻辑改动时 +1，旧缓存自然失效重训
_MODEL_INFLIGHT = {}       # 同一参数的并发拟合只跑一次，其余请求等待复用结果


def get_model(ds, half_life, ridge):
    key = (MODEL_VERSION, ds["path"], ds["mtime"], round(half_life, 3), round(ridge, 5))
    while True:
        with _LOCK:
            hit = _MODEL_CACHE.get(key)
            if hit is not None:
                return hit, True
            slot = _MODEL_INFLIGHT.get(key)
            if slot is None:
                slot = {"ev": threading.Event(), "model": None}
                _MODEL_INFLIGHT[key] = slot
                owner = True
            else:
                owner = False
        if not owner:
            slot["ev"].wait()
            if slot["model"] is not None:
                return slot["model"], True
            continue             # 拥有者拟合失败，重新竞争
        model = None
        try:
            model = fm.fit_model(ds["matches"], half_life, ridge)
        finally:
            with _LOCK:
                slot["model"] = model
                _MODEL_INFLIGHT.pop(key, None)
                if model is not None:
                    if len(_MODEL_CACHE) > 32:
                        _MODEL_CACHE.clear()
                    _MODEL_CACHE[key] = model
            slot["ev"].set()
        return model, False


# ---------------------------------------------------------------------
# 手动录入对阵
# ---------------------------------------------------------------------
def manual_matches(raw):
    """把前端录入的比赛列表规整成模型要的 [{'date','home','away','hg','ag'}]。"""
    if not isinstance(raw, list):
        raise ValueError("没收到录入的比赛，请先在左侧「录入对阵」里填几场")
    if len(raw) > 5000:
        raise ValueError("一次最多 5000 场，更多请存成 CSV 导入")

    out = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        home = str(item.get("home") or "").strip()[:24]
        away = str(item.get("away") or "").strip()[:24]
        try:
            hg, ag = int(item.get("hg")), int(item.get("ag"))
        except (TypeError, ValueError):
            continue
        if not home or not away or home == away:
            continue
        if not (0 <= hg <= 30 and 0 <= ag <= 30):
            continue
        ht = fm._parse_ht(item.get("ht"))
        if ht and (ht[0] > hg or ht[1] > ag):
            ht = None          # 半场比分不可能大于全场，非法就忽略
        try:
            day = fm._parse_date(item.get("date")) if item.get("date") else None
        except ValueError:
            day = None  # 日期写错就当没写，沿用上下文日期
        out.append({"date": day, "home": home, "away": away, "hg": hg, "ag": ag, "ht": ht})

    if not out:
        raise ValueError("没有可用的比赛记录：每场至少要有主队、客队和两队进球")

    # 缺日期的沿用上一场（开头缺则用后面第一个已知日期）
    known = next((m["date"] for m in out if m["date"]), None) or _date.today()
    last = known
    for m in out:
        if m["date"] is None:
            m["date"] = last
        else:
            last = m["date"]
    out.sort(key=lambda m: m["date"])
    return out


def manual_dataset(req):
    """构造和 load_dataset 同结构的数据集：只活在内存里，不写文件。"""
    matches = manual_matches(req.get("matches"))
    if len(matches) < 10:
        raise ValueError("录入的比赛只有 %d 场，至少需要 10 场才能拟合模型（建议 30 场以上）"
                         % len(matches))
    teams = sorted({m["home"] for m in matches} | {m["away"] for m in matches})
    sig = "|".join("%s,%s,%s,%d,%d,%s" % (m["date"].isoformat(), m["home"], m["away"],
                                            m["hg"], m["ag"],
                                            "%d-%d" % tuple(m["ht"]) if m.get("ht") else "")
                    for m in matches)
    info = {
        "file": MANUAL_KEY,
        "name": "手动录入",
        "matches": len(matches),
        "teams": len(teams),
        "teamList": teams,
        "from": matches[0]["date"].isoformat(),
        "to": matches[-1]["date"].isoformat(),
    }
    # 用内容哈希做缓存键：改了记录就自然重训，改回去还能命中旧模型
    path = MANUAL_KEY + hashlib.md5(sig.encode("utf-8")).hexdigest()[:16]
    return {"path": path, "mtime": 0, "matches": matches, "info": info}


# ---------------------------------------------------------------------
# 分析
# ---------------------------------------------------------------------
_RANK_BASE_CACHE = {}
_H1_CACHE = {}


def dataset_h1(ds):
    """上半场进球占比（只与比赛数据有关，按数据集缓存；手动录入模式也复用）。"""
    h1 = ds.get("h1")
    if h1 is not None:
        return h1
    key = ds["path"]
    with _LOCK:
        hit = _H1_CACHE.get(key)
    if hit is None:
        hit = fm.estimate_h1_share(ds["matches"])
        with _LOCK:
            if len(_H1_CACHE) > 64:
                _H1_CACHE.clear()
            _H1_CACHE[key] = hit
    return hit


def team_match_index(ds):
    """按球队索引比赛（保持原数据集的时间顺序），供近期战绩/状态/赛程/交锋复用。"""
    idx = ds.get("_team_idx")
    if idx is not None:
        return idx
    idx = {}
    for m in ds["matches"]:
        idx.setdefault(m["home"], []).append(m)
        idx.setdefault(m["away"], []).append(m)
    ds["_team_idx"] = idx
    return idx


def _team_rows(source, team):
    """取某队参与的比赛；source 为数据集 dict 时走索引，为列表时过滤。"""
    if isinstance(source, dict):
        return team_match_index(source).get(team) or []
    return [m for m in source if m["home"] == team or m["away"] == team]


def _rank_base(ds, model):
    """实力榜基础口径（静态联赛强度 + 赛程含金量），按数据集/模型/配置缓存。

    分析页实力榜、球队卡、球队对比三处共用同一份结果；返回的 dict 只读。
    """
    try:
        cfg_sig = os.path.getmtime(LEAGUE_FILE)
    except OSError:
        cfg_sig = 0
    key = (ds["path"], ds["mtime"], round(model.get("loglik", 0.0), 6),
           model.get("half_life_days"), model.get("ridge"), model.get("ref_date"),
           len(model["attack"]), cfg_sig)
    with _LOCK:
        hit = _RANK_BASE_CACHE.get(key)
    if hit is not None:
        return hit
    cfg = load_league_cfg()
    lg_map = dict(cfg["teams"])
    lg_str = dict(cfg["leagues"])
    for t in model["attack"]:
        if t not in lg_map and LEAGUE_GUESS.get(t):
            lg_map[t] = LEAGUE_GUESS[t]
    for lg in set(lg_map.values()):
        lg_str.setdefault(lg, DEFAULT_LEAGUE_STRENGTH.get(lg, 0.8))
    cred = rank_credibility(ds["matches"], lg_map, lg_str)
    rows = []
    by_team = {}
    for t in model["attack"]:
        att = math.exp(model["attack"][t])
        dfn = math.exp(model["defense"][t])
        overall = att / dfn if dfn > 0 else 0.0
        c = cred.get(t) or {"sos": OPP_BASE, "trust": 0.0}
        row = {"team": t, "games": model["games"].get(t, 0),
               "attack": att, "defense": dfn, "overall": overall,
               "sos": c["sos"], "trust": c["trust"],
               "refOverall": overall * c["sos"] * c["trust"]}
        rows.append(row)
        by_team[t] = row
    order = sorted(rows, key=lambda r: -r["refOverall"])
    rank_overall = {r["team"]: i for i, r in enumerate(order, 1)}
    rank_attack = {}
    rank_defense = {}
    for r in rows:
        a0 = r["attack"]
        d0 = r["defense"]
        rank_attack[r["team"]] = 1 + sum(1 for x in rows if x["attack"] > a0 + 1e-12)
        rank_defense[r["team"]] = 1 + sum(1 for x in rows if x["defense"] < d0 - 1e-12)
    out = {"rows": rows, "by_team": by_team, "order": order,
           "rank_overall": rank_overall, "rank_attack": rank_attack,
           "rank_defense": rank_defense, "league_of": lg_map,
           "league_str": lg_str}
    with _LOCK:
        if len(_RANK_BASE_CACHE) > 32:
            _RANK_BASE_CACHE.clear()
        _RANK_BASE_CACHE[key] = out
    return out


def recent_form(matches, team, n=5):
    """球队最近 n 场战绩（最近的在前），供分析页「近期状态」卡展示。

    只做展示与一键修正用：模型本身靠 120 天时间衰减吸收状态信息，
    样本外评估显示显式状态项没有增益（见 README）。
    matches 可为数据集 dict（走球队索引，避免每次全量扫描）或比赛列表。
    """
    rows = sorted(_team_rows(matches, team), key=lambda m: m["date"])
    rows = rows[-n:]
    games = []
    w = d = 0
    gf_sum = ga_sum = 0
    for m in rows:
        is_home = m["home"] == team
        gf, ga = (m["hg"], m["ag"]) if is_home else (m["ag"], m["hg"])
        gf_sum += gf
        ga_sum += ga
        if gf > ga:
            w += 1
        elif gf == ga:
            d += 1
        games.append({
            "date": m["date"].isoformat(),
            "opp": m["away"] if is_home else m["home"],
            "venue": "主" if is_home else "客",
            "score": "%d-%d" % (gf, ga),
            "res": "W" if gf > ga else ("D" if gf == ga else "L"),
        })
    games.reverse()
    cnt = len(games)
    return {
        "n": cnt, "w": w, "d": d, "l": cnt - w - d,
        "points": w * 3 + d,
        "gfAvg": round(gf_sum / cnt, 2) if cnt else 0.0,
        "gaAvg": round(ga_sum / cnt, 2) if cnt else 0.0,
        "games": games,
    }


def form_shift(matches, team, n=5, min_prev=5, z_thr=2.0, d_thr=0.5):
    """最近 n 场对比此前战绩的攻防变化（换帅 / 大换血 / 伤病回归的展示层信号）。

    只做提示与「一键调短半衰期」的触发依据，不自动进模型：时间前向评估里对
    触发球队的旧数据额外降权没有稳定增益（见 README「模型原理」第三层补充 4）。
    样本不足（< n + min_prev 场）返回 None。
    """
    rows = []
    for m in sorted(_team_rows(matches, team), key=lambda m: m["date"]):
        if m["home"] == team:
            rows.append((m["date"], m["hg"], m["ag"]))
        elif m["away"] == team:
            rows.append((m["date"], m["ag"], m["hg"]))
    rows.sort(key=lambda x: x[0])
    if len(rows) < n + min_prev:
        return None
    rec, prev = rows[-n:], rows[:-n]

    def metric(idx):
        r = [x[idx] for x in rec]
        p = [x[idx] for x in prev]
        mr = sum(r) / len(r)
        mp = sum(p) / len(p)
        vr = sum((x - mr) ** 2 for x in r) / max(len(r) - 1, 1)
        vp = sum((x - mp) ** 2 for x in p) / max(len(p) - 1, 1)
        se = math.sqrt(vr / len(r) + vp / len(p) + 1e-9)
        return mr - mp, abs(mr - mp) / max(se, 0.3)

    d_gf, z_gf = metric(1)
    d_ga, z_ga = metric(2)
    sig = ((abs(d_gf) >= d_thr and z_gf >= z_thr) or
           (abs(d_ga) >= d_thr and z_ga >= z_thr))
    gf = sum(x[1] for x in rec) / len(rec)
    ga = sum(x[2] for x in rec) / len(rec)
    return {
        "team": team, "n": n, "prevN": len(prev),
        "gfDelta": round(d_gf, 2), "gaDelta": round(d_ga, 2),
        "gfZ": round(z_gf, 2), "gaZ": round(z_ga, 2),
        "recentGf": round(gf, 2), "prevGf": round(gf - d_gf, 2),
        "recentGa": round(ga, 2), "prevGa": round(ga - d_ga, 2),
        "sig": bool(sig),
    }


_TUNE_CACHE = {}


def tune_request(req):
    """网页端自动调参：时间序列交叉验证挑半衰期和岭正则（同一数据集结果缓存复用）。"""
    ds = (manual_dataset(req) if req.get("dataFile") == MANUAL_KEY
          else load_dataset(resolve_data(req.get("dataFile"))))
    if len(ds["matches"]) < 60:
        raise ValueError("只有 %d 场，至少 60 场才能自动调参（建议 100 场以上）" % len(ds["matches"]))
    key = (ds["path"], ds["mtime"], MODEL_VERSION)
    with _LOCK:
        hit = _TUNE_CACHE.get(key)
    if hit is not None:
        return dict(hit)
    t = fm.tune_hyperparams(ds["matches"])
    out = {"halfLife": t["half_life"], "ridge": t["ridge"],
           "logloss": t["logloss"], "baseLogloss": t["base_logloss"],
           "matches": t["matches"]}
    with _LOCK:
        if len(_TUNE_CACHE) > 16:
            _TUNE_CACHE.clear()
        _TUNE_CACHE[key] = dict(out)
    return out


def analyze(req):
    t0 = time.time()
    half_life = num(req.get("halfLife"), 120.0, 30, 3000)
    ridge = num(req.get("ridge"), 0.16, 0.0, 1.0)

    ds = (manual_dataset(req) if req.get("dataFile") == MANUAL_KEY
          else load_dataset(resolve_data(req.get("dataFile"))))
    info = ds["info"]
    model, cached = get_model(ds, half_life, ridge)

    teams = sorted(model["attack"])
    if not teams:
        raise ValueError("模型里没有任何球队")
    home = str(req.get("home") or "").strip()
    away = str(req.get("away") or "").strip()
    if home not in teams:
        home = teams[0]
    if away not in teams or away == home:
        away = next((t for t in teams if t != home), teams[-1])
    if away == home:
        raise ValueError("至少需要两支球队才能对阵")

    neutral = bool(req.get("neutral"))
    # 赛前修正：自己的进攻系数 + 对手的防守系数；两者都与 λ 相乘
    home_att = num(req.get("homeAttAdj"), 1.0, 0.3, 2.5)
    home_def = num(req.get("homeDefAdj"), 1.0, 0.3, 2.5)
    away_att = num(req.get("awayAttAdj"), 1.0, 0.3, 2.5)
    away_def = num(req.get("awayDefAdj"), 1.0, 0.3, 2.5)
    # 旧版单一乘数，仍然兼容
    home_adj = num(req.get("homeAdj"), 1.0, 0.2, 3.0)
    away_adj = num(req.get("awayAdj"), 1.0, 0.2, 3.0)
    mg = int(num(req.get("maxGoals"), 10, 6, 14))

    lh, la = fm.expected_goals(model, home, away, neutral)
    lh *= home_att * away_def * home_adj
    la *= away_att * home_def * away_adj
    # 联赛含金量：跨联赛对阵按当前数据动态校准（同联赛自动抵消）
    linfo = dynamic_league(ds, model, home, away, bool(req.get("leagueAuto", True)))
    league_ratio = linfo["ratio"]
    home_league, away_league = linfo["homeLeague"], linfo["awayLeague"]
    if league_ratio != 1.0:
        lh *= league_ratio
        la /= league_ratio
    # 极端修正组合的兜底限幅，防止 exp/矩阵数值问题
    lh = max(0.05, min(lh, 8.0))
    la = max(0.05, min(la, 8.0))

    # ---- 联赛积分榜：两队在各自联赛里的位置（按真实比分统计，仅同联赛内部比赛）----
    # 口径用「最近一个赛季」：葡超两个赛季混在一个库里，全量累计会把上季已降级的队
    # 混进当前积分榜（降级区判断依赖它）；积分榜页 /api/standings 仍用全量累计口径
    standings = {"home": None, "away": None}
    ck = load_cup_keys()
    season_cache = {}
    tmap = linfo.get("teams") or {}
    try:
        for side, lg, team in (("home", home_league, home),
                               ("away", away_league, away)):
            if not lg or not team:
                continue
            if lg not in season_cache:
                season_cache[lg] = current_season_rows(
                    ds["matches"], tmap, ck, lg)
            rows = season_cache[lg]
            row = next((r for r in rows if r["team"] == team), None)
            if row:
                cur = {k: row[k] for k in ("played", "w", "d", "l", "gf", "ga",
                                           "gd", "pts", "ppg")}
                cur.update({"team": team, "league": lg, "rank": row["rank"],
                            "total": len(rows)})
                standings[side] = cur
    except Exception:
        pass

    # ---- 赛程负担：多线作战（欧冠/杯赛）球队的体能差别，展示用 ----
    schedule = {}
    try:
        ref = fm._parse_date(model["ref_date"])
        schedule = {"home": schedule_load(ds, home, ref, tmap),
                    "away": schedule_load(ds, away, ref, tmap)}
    except Exception:
        pass
    # 比分矩阵自适应加宽：进球期望大时固定 10 球截断会丢失尾部概率
    mg = max(mg, min(14, int(math.ceil(lh + la + 5.0))))
    P = fm.score_matrix(lh, la, model["rho"], mg)
    # 平局校准：矩阵级补偿（1X2 / 比分 / 让球 / 总进球全部自洽）
    draw_boost = model.get("draw_boost", 1.0)
    P = fm.draw_calibrate(P, draw_boost)
    n = mg + 1

    # ---- 推理因素拆解：λ 拆成乘数链（与最终 λ 精确闭合）----
    factors = fm.factor_breakdown(model, home, away, neutral,
                                  home_att * away_def * home_adj,
                                  away_att * home_def * away_adj,
                                  league_ratio, targets=(lh, la))

    # ---- 胜平负 ----
    p_h = p_d = 0.0
    for i in range(n):
        for j in range(n):
            if i > j:
                p_h += P[i][j]
            elif i == j:
                p_d += P[i][j]
    p_a = max(0.0, 1.0 - p_h - p_d)

    # ---- 比分排序 ----
    cells = sorted(((P[i][j], i, j) for i in range(n) for j in range(n)), reverse=True)
    scores = []
    for p, i, j in cells[:12]:
        scores.append({"score": "%d-%d" % (i, j), "i": i, "j": j,
                       "p": p, "fair": finite(1 / p) if p > 0 else None})

    # ---- 竞彩让球胜平负：只保留整数让球（让球数加到主队比分上）----
    fair_hcap_line = fm.fair_line(P)
    int_lines = [l for l in (-3, -2, -1, 0, 1, 2, 3)
                 if abs(l - fair_hcap_line) <= 1.5] or [-1, 1]
    hcap_int = []
    for line in int_lines:
        pz = sum(P[i][j] for i in range(n) for j in range(n) if (i - j) + line > 0)
        pp = sum(P[i][j] for i in range(n) for j in range(n) if (i - j) + line == 0)
        pn = max(1.0 - pz - pp, 0.0)
        hcap_int.append({
            "line": line, "pWin": pz, "pDraw": pp, "pLose": pn,
            "fairWin": finite(1 / pz) if pz > 0 else None,
            "fairDraw": finite(1 / pp) if pp > 0 else None,
            "fairLose": finite(1 / pn) if pn > 0 else None,
        })
    # 推荐线：离模型公平让球线最近的整数让球
    hcap_pick = min(hcap_int, key=lambda r: (abs(r["line"] - fair_hcap_line), r["line"]))

    # ---- 总进球 / 净胜球 ----
    goals = [0.0] * (2 * mg + 1)
    for i in range(n):
        for j in range(n):
            goals[i + j] += P[i][j]
    goal_rows = []
    cum = 0.0
    for k in range(7):
        p = goals[k] if k < len(goals) else 0.0
        cum += p
        goal_rows.append({"k": k, "p": p, "cum": cum,
                          "fair": finite(1 / p) if p > 0 else None})
    tail = sum(goals[k] for k in range(7, len(goals)))
    goal_rows.append({"k": "7+", "p": tail, "cum": 1.0,
                      "fair": finite(1 / tail) if tail > 0 else None})
    best_goal = max(goal_rows, key=lambda r: r["p"])

    diff = {}
    for i in range(n):
        for j in range(n):
            diff[i - j] = diff.get(i - j, 0.0) + P[i][j]
    diff_rows = [{"d": d, "p": diff.get(d, 0.0)} for d in range(5, -6, -1)]

    p_btts = sum(P[i][j] for i in range(1, n) for j in range(1, n))

    # ---- 半场胜平负：上半场占比优先用数据里带半场比分的比赛估计 ----
    h1_share, h1_n = dataset_h1(ds)
    lh1, la1 = lh * h1_share, la * h1_share
    P1 = fm.score_matrix(lh1, la1, model["rho"], mg)
    p1_h = p1_d = 0.0
    for i in range(n):
        for j in range(n):
            if i > j:
                p1_h += P1[i][j]
            elif i == j:
                p1_d += P1[i][j]
    p1_a = max(0.0, 1.0 - p1_h - p1_d)
    cells1 = sorted(((P1[i][j], i, j) for i in range(n) for j in range(n)), reverse=True)
    half_scores = [{"score": "%d-%d" % (i, j), "p": p,
                    "fair": finite(1 / p) if p > 0 else None}
                   for p, i, j in cells1[:8]]
    half = {
        "share": h1_share,
        "basis": h1_n,
        "lambdas": {"home": lh1, "away": la1, "total": lh1 + la1},
        "outcomes": {
            "home": {"p": p1_h, "fair": finite(1 / p1_h) if p1_h > 0 else None},
            "draw": {"p": p1_d, "fair": finite(1 / p1_d) if p1_d > 0 else None},
            "away": {"p": p1_a, "fair": finite(1 / p1_a) if p1_a > 0 else None},
        },
        "scores": half_scores,
        "topScore": half_scores[0]["score"] if half_scores else "-",
        "score00": P1[0][0],
        "over05": sum(P1[i][j] for i in range(n) for j in range(n) if i + j >= 1),
        "over15": sum(P1[i][j] for i in range(n) for j in range(n) if i + j >= 2),
        "btts": sum(P1[i][j] for i in range(1, n) for j in range(1, n)),
    }

    # ---- 竞彩半全场：上半场、下半场两段分别推算，再合成 9 种组合 ----
    P2 = fm.score_matrix(lh * (1.0 - h1_share), la * (1.0 - h1_share), model["rho"], mg)
    hf_grid = [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]
    for i in range(n):
        for j in range(n):
            ph = P1[i][j]
            if ph <= 0:
                continue
            a = 0 if i > j else (1 if i == j else 2)
            for k in range(n):
                for l in range(n):
                    pk = P2[k][l]
                    if pk <= 0:
                        continue
                    s = (i + k) - (j + l)
                    b = 0 if s > 0 else (1 if s == 0 else 2)
                    hf_grid[a][b] += ph * pk
    hf_res = [("W", "胜"), ("D", "平"), ("A", "负")]
    hf_rows = []
    for a in range(3):
        for b in range(3):
            p = hf_grid[a][b]
            hf_rows.append({
                "key": hf_res[a][1] + hf_res[b][1],
                "code": hf_res[a][0] + hf_res[b][0],
                "p": p,
                "fair": finite(1 / p) if p > 0 else None,
            })
    hf_top = max(hf_rows, key=lambda r: r["p"])
    half_full = {"share": h1_share, "rows": hf_rows,
                 "top": hf_top["key"], "topP": hf_top["p"], "topFair": hf_top["fair"]}

    # ---- 市场专家：每个玩法一套独立校准参数（验证无增益的市场保持矩阵）----
    exp_meta = {"trained": False, "markets": {}}
    try:
        exp_data = mexp.load_experts()
    except Exception:
        exp_data = None
    # AI 融合层特征：专家校准前的矩阵基础概率（与训练样本同口径）
    base_1x2 = [p_h, p_d, p_a]
    base_goals = [r["p"] for r in goal_rows]
    base_btts = [1.0 - p_btts, p_btts]
    try:
        rf_home = recent_form(ds, home)
        rf_away = recent_form(ds, away)
        f_h = (rf_home["points"] / (rf_home["n"] * 3)) if rf_home.get("n") else 0.5
        f_a = (rf_away["points"] / (rf_away["n"] * 3)) if rf_away.get("n") else 0.5
        formd = f_h - f_a
    except Exception:
        rf_home = rf_away = None
        formd = 0.0
    try:
        ai_data = ai_layer.load_ai()
    except Exception:
        ai_data = None
    if exp_data:
        mk = exp_data.get("markets") or {}
        exp_meta["trained"] = True
        exp_meta["trainedAt"] = exp_data.get("trainedAt")

        # 1X2：整场胜平负独立校准
        m_exp = mk.get("1x2") or {}
        if m_exp.get("enabled"):
            p_h, p_d, p_a = mexp.apply_probs(m_exp, [p_h, p_d, p_a])
        exp_meta["markets"]["1x2"] = "expert" if m_exp.get("enabled") else "matrix"

        # 总进球：0~6 / 7+ 八档独立校准
        m_exp = mk.get("goals") or {}
        if m_exp.get("enabled"):
            q = mexp.apply_probs(m_exp, [r["p"] for r in goal_rows])
            cum = 0.0
            for r, qp in zip(goal_rows, q):
                r["p"] = qp
                if r["k"] != "7+":
                    cum += qp
                    r["cum"] = cum
                r["fair"] = finite(1 / qp) if qp > 0 else None
            goal_rows[-1]["cum"] = 1.0
            best_goal = max(goal_rows, key=lambda r: r["p"])
        exp_meta["markets"]["goals"] = "expert" if m_exp.get("enabled") else "matrix"

        # 双方均进球
        m_exp = mk.get("btts") or {}
        if m_exp.get("enabled"):
            p_btts = mexp.apply_probs(m_exp, [1.0 - p_btts, p_btts])[1]
        exp_meta["markets"]["btts"] = "expert" if m_exp.get("enabled") else "matrix"

        # 半全场：9 档独立校准（半场样本不足时自动是矩阵）
        m_exp = mk.get("htft") or {}
        if m_exp.get("enabled"):
            q = mexp.apply_probs(m_exp, [r["p"] for r in hf_rows])
            for r, qp in zip(hf_rows, q):
                r["p"] = qp
                r["fair"] = finite(1 / qp) if qp > 0 else None
            hf_top = max(hf_rows, key=lambda r: r["p"])
            half_full = {"share": h1_share, "rows": hf_rows,
                         "top": hf_top["key"], "topP": hf_top["p"],
                         "topFair": hf_top["fair"]}
        exp_meta["markets"]["htft"] = "expert" if m_exp.get("enabled") else "matrix"

        # 让球：三档概率按 |让球线| 分桶独立校准，推荐线仍由矩阵公平线决定
        m_exp = mk.get("hcap") or {}
        for row in hcap_int:
            q = mexp.apply_hcap(m_exp, [row["pWin"], row["pDraw"], row["pLose"]],
                                row["line"])
            row["pWin"], row["pDraw"], row["pLose"] = q
            row["fairWin"] = finite(1 / q[0]) if q[0] > 0 else None
            row["fairDraw"] = finite(1 / q[1]) if q[1] > 0 else None
            row["fairLose"] = finite(1 / q[2]) if q[2] > 0 else None
        hcap_pick = min(hcap_int, key=lambda r: (abs(r["line"] - fair_hcap_line), r["line"]))
        exp_meta["markets"]["hcap"] = "expert" if m_exp.get("enabled") else "matrix"

    # ---- AI 融合层：小神经网络叠在矩阵/专家之上（仅验证有增益的玩法启用）----
    exp_meta["aiTrained"] = bool(ai_data)
    if ai_data:
        try:
            ai_mk = ai_data.get("markets") or {}
            m_ai = ai_mk.get("1x2") or {}
            if m_ai.get("enabled"):
                p_h, p_d, p_a = ai_layer.apply_probs(
                    m_ai, base_1x2, [p_h, p_d, p_a],
                    lh, la, league_ratio, draw_boost, formd)
                exp_meta["markets"]["1x2"] = "ai"
            m_ai = ai_mk.get("goals") or {}
            if m_ai.get("enabled"):
                q = ai_layer.apply_probs(
                    m_ai, base_goals, [r["p"] for r in goal_rows],
                    lh, la, league_ratio, draw_boost, formd)
                cum = 0.0
                for r, qp in zip(goal_rows, q):
                    r["p"] = qp
                    if r["k"] != "7+":
                        cum += qp
                        r["cum"] = cum
                    r["fair"] = finite(1 / qp) if qp > 0 else None
                goal_rows[-1]["cum"] = 1.0
                best_goal = max(goal_rows, key=lambda r: r["p"])
                exp_meta["markets"]["goals"] = "ai"
            m_ai = ai_mk.get("btts") or {}
            if m_ai.get("enabled"):
                q = ai_layer.apply_probs(
                    m_ai, base_btts, [1.0 - p_btts, p_btts],
                    lh, la, league_ratio, draw_boost, formd)
                p_btts = q[1]
                exp_meta["markets"]["btts"] = "ai"
        except Exception:
            pass

    # ---- 竞彩比分：31 个选项未列出的部分归入胜其他 / 平其他 / 负其他 ----
    win_cells = [(1, 0), (2, 0), (2, 1), (3, 0), (3, 1), (3, 2),
                 (4, 0), (4, 1), (4, 2), (5, 0), (5, 1), (5, 2)]
    draw_cells = [(0, 0), (1, 1), (2, 2), (3, 3)]

    def _sum_cells(cells):
        return sum(P[i][j] for i, j in cells if i < n and j < n)

    listed_home = _sum_cells(win_cells)
    listed_draw = _sum_cells(draw_cells)
    listed_away = _sum_cells([(j, i) for i, j in win_cells])
    score_other = {
        "home": {"p": max(p_h - listed_home, 0.0)},
        "draw": {"p": max(p_d - listed_draw, 0.0)},
        "away": {"p": max(p_a - listed_away, 0.0)},
    }
    for item in score_other.values():
        item["fair"] = finite(1 / item["p"]) if item["p"] > 0 else None

    # ---- 矩阵 ----
    matrix = [[P[i][j] for j in range(n)] for i in range(n)]

    # ---- 实力榜 ----
    ah = model.get("attack_split") or {}
    dh = model.get("defense_split") or {}
    lteams = linfo.get("teams") or {}
    lstr = linfo.get("strength") or {}
    # 实力榜的含金量按静态联赛强度口径（与球队卡/对比页完全一致）：
    # 基础行与名次按数据集/模型缓存，分析页只做展示层字段拼装
    base_rank = _rank_base(ds, model)
    rank = []
    for i, br in enumerate(base_rank["order"], 1):
        t = br["team"]
        lg = lteams.get(t)
        strength = lstr.get(lg) if lg else None
        overall = br["overall"]
        rank.append({
            "team": t, "games": br["games"],
            "league": lg,
            "strength": round(strength, 3) if strength else None,
            "attack": br["attack"], "defense": br["defense"],
            "overall": overall,
            # 跨联赛对比口径：综合 × 联赛强度（未分配联赛为空）
            "crossOverall": round(overall * strength, 3) if strength else None,
            # 含金量折算：赛程含金量 sos、样本可信度 trust、参考综合
            "sos": round(br["sos"], 3),
            "trust": round(br["trust"], 3),
            "refOverall": round(br["refOverall"], 3),
            # 主场倍数：进攻越大越好，失球越小越好；客场取倒数
            "splitAttack": round(math.exp(ah.get(t, 0.0)), 3) if t in ah else None,
            "splitDefense": round(math.exp(dh.get(t, 0.0)), 3) if t in dh else None,
            # 权威名次：前端行号/球队卡/对比页统一用它
            "rankNo": i,
        })

    # ---- 综合判定 ----
    lean_key, lean_p = max((("home", p_h), ("draw", p_d), ("away", p_a)), key=lambda x: x[1])
    verdict = {
        "lean": {"key": lean_key, "p": lean_p},
        "predScore": "%s %d-%d %s" % (home, round(lh), round(la), away),
        "topScore": scores[0]["score"] if scores else "-",
        "hcapPick": {"line": hcap_pick["line"], "pWin": hcap_pick["pWin"],
                     "pDraw": hcap_pick["pDraw"], "pLose": hcap_pick["pLose"],
                     "fairWin": hcap_pick["fairWin"], "fairDraw": hcap_pick["fairDraw"],
                     "fairLose": hcap_pick["fairLose"]},
        "goalPick": {"k": best_goal["k"], "p": best_goal["p"], "fair": best_goal["fair"]},
        "halfFullPick": {"key": hf_top["key"], "p": hf_top["p"], "fair": hf_top["fair"]},
    }

    # ---- 相似队名提醒：只提示，绝不自动改数据 ----
    name_hints = name_hints_for(model)

    # ---- 两队历史交锋（按当前主客视角统计，走球队索引避免全量扫描）----
    pairs = [m for m in team_match_index(ds).get(home, [])
             if m["home"] == away or m["away"] == away]
    pairs.sort(key=lambda m: m["date"], reverse=True)
    home_w = draw_n = away_w = 0
    gf_sum = ga_sum = 0
    h2h_recent = []
    for m in pairs:
        gh, ga_ = (m["hg"], m["ag"]) if m["home"] == home else (m["ag"], m["hg"])
        gf_sum += gh
        ga_sum += ga_
        if gh > ga_:
            home_w += 1
        elif gh == ga_:
            draw_n += 1
        else:
            away_w += 1
        if len(h2h_recent) < 8:
            h2h_recent.append({"date": m["date"].isoformat(),
                               "home": m["home"], "away": m["away"],
                               "hg": m["hg"], "ag": m["ag"],
                               "res": "W" if gh > ga_ else ("D" if gh == ga_ else "L")})
    h2h = {
        "games": len(pairs),
        "homeWins": home_w, "draws": draw_n, "awayWins": away_w,
        "avgHome": (gf_sum / len(pairs)) if pairs else 0.0,
        "avgAway": (ga_sum / len(pairs)) if pairs else 0.0,
        "recent": h2h_recent,
    }

    # ---- 特殊场景（动机差异）：杯赛 / 降级区（只提示 + 建议预设，实证不显著不进模型）----
    # 杯赛：对阵表带入的赛事名像杯赛（含「杯」/「欧」等且不是联赛名），或跨联赛对阵，
    # 或两队数据里最近一次交手来自杯赛；降级：两队任一在所在联赛当前赛季积分榜降级区。
    match_league = str(req.get("matchLeague") or "").strip()[:20]
    scenario = {"league": match_league, "isCupName": False, "crossLeague": False,
                "lastCup": False, "relegation": {"home": None, "away": None}}
    try:
        if match_league:
            lg_names = (set(load_league_cfg().get("leagues") or {})
                        | set(DEFAULT_LEAGUE_STRENGTH) | set(LEAGUE_GUESS.values()))
            if match_league not in lg_names and CUP_NAME_RE.search(match_league):
                scenario["isCupName"] = True
        scenario["crossLeague"] = bool((home_league or away_league)
                                       and home_league != away_league)
        if pairs:
            m0 = pairs[0]
            scenario["lastCup"] = (m0["date"].isoformat(), m0["home"], m0["away"],
                                   m0["hg"], m0["ag"]) in ck
        try:
            for side, lg, team in (("home", home_league, home),
                                   ("away", away_league, away)):
                if not lg or not team:
                    continue
                if lg not in season_cache:
                    season_cache[lg] = current_season_rows(ds["matches"], tmap, ck, lg)
                rel = relegation_info(season_cache[lg], team)
                if rel:
                    rel["league"] = lg
                    scenario["relegation"][side] = rel
        except Exception:
            pass
    except Exception:
        pass

    # ---- 推理可信度：样本量、两队场次、数据时效的综合评估 ----
    g_h = model["games"].get(home, 0)
    g_a = model["games"].get(away, 0)
    tin = team_match_index(ds)
    last_seen = {}
    hrows = tin.get(home) or []
    arows = tin.get(away) or []
    if hrows:
        last_seen["home"] = max(m["date"] for m in hrows)
    if arows:
        last_seen["away"] = max(m["date"] for m in arows)
    ref_day = fm._parse_date(model["ref_date"]) if isinstance(model["ref_date"], str) else model["ref_date"]
    days_h = (ref_day - last_seen["home"]).days if last_seen.get("home") else None
    days_a = (ref_day - last_seen["away"]).days if last_seen.get("away") else None
    days_any = min([d for d in (days_h, days_a) if d is not None] or [999])
    s_total = min(40.0, model["n_matches"] / 5.0)       # 200 场封顶
    s_teams = min(30.0, (g_h + g_a) * 2.0)              # 两队合计 15 场封顶
    s_fresh = min(15.0, max(0.0, (60.0 - days_any) / 4.0))
    s_split = 10.0 if model.get("home_away_split") else 4.0
    score = int(round(max(5.0, min(98.0, s_total + s_teams + s_fresh + s_split))))
    level, label = (("high", "高") if score >= 72 else
                    ("mid", "中等") if score >= 48 else ("low", "低"))
    notes = []
    if min(g_h, g_a) < 6:
        notes.append("两队历史样本偏少（%s %d 场 / %s %d 场），预测波动会明显" % (home, g_h, away, g_a))
    if model["n_matches"] < 80:
        notes.append("整体样本 %d 场，建议补到 100 场以上" % model["n_matches"])
    if days_any > 60:
        notes.append("最近比赛距今 %d 天，状态可能已有变化" % days_any)
    if not model.get("home_away_split"):
        notes.append("主客场拆分未启用（样本不足时自动关闭）")
    if not notes:
        notes.append("样本量与数据时效都不错")
    reliability = {
        "score": score, "level": level, "label": label,
        "teamGames": {"home": g_h, "away": g_a},
        "lastDays": {"home": days_h, "away": days_a},
        "notes": notes,
    }

    # ---- 预测不确定性区间：Laplace 对角 Fisher 信息 + 蒙特卡洛传播 ----
    # 与最终 λ 完全同口径（含赛前修正与联赛强度比）；只反映参数估计误差，
    # 失败时返回 None，不影响点预测与其它字段。
    try:
        uncertainty = fm.prediction_interval(
            model, home, away, neutral,
            home_att * away_def * home_adj,
            away_att * home_def * away_adj,
            league_ratio, samples=160, max_goals=mg)
    except Exception:
        uncertainty = None

    return {
        "meta": {
            "dataFile": info["file"],
            "dataName": info["name"],
            "dataMatches": info["matches"],
            "dataTeams": info["teams"],
            "dataFrom": info["from"],
            "dataTo": info["to"],
            "model": model["model"],
            "halfLife": model["half_life_days"],
            "ridge": model["ridge"],
            "rho": model["rho"],
            "homeAdv": model["home_adv"],
            "homeAdvMult": math.exp(model["home_adv"]),
            "leagueAvg": model["league_avg_goals"],
            "nMatches": model["n_matches"],
            "nTeams": len(teams),
            "refDate": model["ref_date"],
            "fittedAt": model["fitted_at"],
            "loglik": model["loglik"],
            "homeAwaySplit": bool(model.get("home_away_split")),
            "gamesPerTeam": model.get("games_per_team"),
            "cached": cached,
            "mode": ("manual" if info["file"] == MANUAL_KEY else "trained"),
            "elapsedMs": round((time.time() - t0) * 1000, 1),
            "nameHints": name_hints,
        },
        "fixture": {
            "home": home, "away": away, "neutral": neutral,
            "homeAttAdj": home_att, "homeDefAdj": home_def,
            "awayAttAdj": away_att, "awayDefAdj": away_def,
            "homeAdj": home_adj, "awayAdj": away_adj,
            "homeLeague": home_league, "awayLeague": away_league,
            "leagueRatio": round(league_ratio, 4),
            "leagueStrength": {"home": finite(linfo["homeStrength"]),
                               "away": finite(linfo["awayStrength"])},
            "leagueBase": {"home": finite(linfo["homeBase"]),
                           "away": finite(linfo["awayBase"])},
            "leagueDynamic": linfo["dynamic"],
            "leagueGames": linfo["games"],
            "leagueAutoFilled": linfo["autoFilled"],
            "unknownSide": linfo.get("unknownSide"),
            "unknownStrength": finite(linfo.get("unknownStrength")),
        },
        "teams": teams,
        "h2h": h2h,
        "recentForm": {"home": rf_home if rf_home is not None else recent_form(ds, home),
                       "away": rf_away if rf_away is not None else recent_form(ds, away)},
        "formShift": {"home": form_shift(ds, home),
                      "away": form_shift(ds, away)},
        "standings": standings,
        "scenario": scenario,
        "schedule": schedule,
        "lambdas": {"home": lh, "away": la, "total": lh + la, "diff": lh - la},
        "drawBoost": draw_boost,
        "factors": factors,
        "outcomes": {
            "home": {"p": p_h, "fair": finite(1 / p_h) if p_h > 0 else None},
            "draw": {"p": p_d, "fair": finite(1 / p_d) if p_d > 0 else None},
            "away": {"p": p_a, "fair": finite(1 / p_a) if p_a > 0 else None},
        },
        "hcapInt": hcap_int,
        "scores": scores,
        "scoreOther": score_other,
        "goals": goal_rows,
        "diffs": diff_rows,
        "btts": {"p": p_btts, "fair": finite(1 / p_btts) if p_btts > 0 else None},
        "half": half,
        "halfFull": half_full,
        "experts": exp_meta,
        "reliability": reliability,
        "uncertainty": uncertainty,
        "matrix": matrix,
        "maxGoals": mg,
        "rank": rank,
        "verdict": verdict,
    }


# ---------------------------------------------------------------------
# 回测
# ---------------------------------------------------------------------
def run_backtest(req):
    t0 = time.time()
    if req.get("dataFile") == RATINGS_KEY:
        raise ValueError("评分模式没有历史比赛，无法回测")
    ds = (manual_dataset(req) if req.get("dataFile") == MANUAL_KEY
          else load_dataset(resolve_data(req.get("dataFile"))))
    ms = ds["matches"]
    half_life = num(req.get("halfLife"), 120.0, 30, 3000)
    ridge = num(req.get("ridge"), 0.16, 0.0, 1.0)
    max_tests = int(num(req.get("maxTests"), 50, 10, 300))

    if len(ms) < 30:
        raise ValueError("数据太少（%d 场），回测至少需要 30 场以上" % len(ms))

    start = req.get("start")
    if start:
        start_date = fm._parse_date(start)
    else:
        # 默认留出最后 1/4 做测试；数据少时对半开，否则训练集太薄
        start_date = (ms[int(len(ms) * 0.75)]["date"] if len(ms) > 100
                      else ms[len(ms) // 2]["date"])
    # 每队至少积累约 8 场再开考，否则早期滚动的预测基本是噪声；
    # 球队很多时自动降级（不超过一半数据），免得没得回测。
    n_teams = len({m["home"] for m in ms} | {m["away"] for m in ms})
    min_train = min(len(ms) // 2, max(60, n_teams * 8))

    # 联赛强度（与实盘口径一致）：配置 + 内置词典补位，跨联赛对阵按强度折算。
    # 回测里用固定强度而不是每场动态校准：动态校准要跑完整优化，太慢且时点难对齐。
    league_cfg = load_league_cfg()
    league_of = dict(league_cfg["teams"])
    league_str = dict(league_cfg["leagues"])
    for t in {m["home"] for m in ms} | {m["away"] for m in ms}:
        if t not in league_of and LEAGUE_GUESS.get(t):
            league_of[t] = LEAGUE_GUESS[t]
    for lg in set(league_of.values()):
        league_str.setdefault(lg, DEFAULT_LEAGUE_STRENGTH.get(lg, 0.8))

    records = []
    exp_data = None
    try:
        exp_data = mexp.load_experts()
    except Exception:
        pass
    try:
        ai_data = ai_layer.load_ai()
    except Exception:
        ai_data = None

    def _formd(prefix, home_team, away_team):
        """截至该场之前的两队近 5 场积分率差（AI 层特征，与训练同口径）。"""
        def rate(t):
            pts = cnt = 0
            for x in reversed(prefix):
                if x["home"] != t and x["away"] != t:
                    continue
                if x["home"] == t:
                    gf, ga = x["hg"], x["ag"]
                else:
                    gf, ga = x["ag"], x["hg"]
                pts += 3 if gf > ga else (1 if gf == ga else 0)
                cnt += 1
                if cnt >= 5:
                    break
            return pts / (cnt * 3) if cnt else 0.5
        return rate(home_team) - rate(away_team)

    # 候选场次按时间均匀抽样：此前先到先得会让默认 50 场挤在留出期开头
    # 两三天内（2580 场时只覆盖 2026-11-05~11-07），与整个留出期严重错位。
    cand = [k for k, m in enumerate(ms)
            if m["date"] >= start_date and k >= min_train]
    if not cand:
        raise ValueError("回测样本不足，请把起始日期提前或提供更多数据")
    if len(cand) > max_tests:
        if max_tests <= 1:
            cand = [cand[-1]]
        else:
            step = (len(cand) - 1) / float(max_tests - 1)
            cand = sorted({cand[int(round(i * step))] for i in range(max_tests)})
    for k in cand:
        m = ms[k]
        try:
            model = fm.fit_model(ms[:k], half_life, ridge, max_iter=120, tol=1e-6,
                                 ref_date=m["date"] - timedelta(days=1))
        except Exception:
            continue
        try:
            lh, la = fm.expected_goals(model, m["home"], m["away"])
        except KeyError:
            # 新队按联赛平均兜底，与实盘口径一致（不能跳过，否则回测偏乐观）
            lh = math.exp(model["mu"] + model["home_adv"])
            la = math.exp(model["mu"])
        ratio = fm.league_ratio_static(league_of, league_str, m["home"], m["away"])
        if ratio != 1.0:
            lh, la = lh * ratio, la / ratio
        P = fm.score_matrix(lh, la, model["rho"], 10)
        P = fm.draw_calibrate(P, model.get("draw_boost", 1.0))
        p_h = sum(P[i][j] for i in range(11) for j in range(11) if i > j)
        p_d = sum(P[i][i] for i in range(11))
        p_a = max(0.0, 1.0 - p_h - p_d)
        probs = [p_h, p_d, p_a]
        actual = 0 if m["hg"] > m["ag"] else (1 if m["hg"] == m["ag"] else 2)
        # 总进球八档（0~6 / 7+），O/U 2.5 = 3+ 累计
        g8 = [0.0] * 8
        for i in range(11):
            for j in range(11):
                g8[min(i + j, 7)] += P[i][j]
        p_over = sum(g8[3:])
        # 比分层：Top1 / Top3 命中、BTTS、让球方向（按模型推荐整数线）
        cells = sorted(((P[i][j], i, j) for i in range(11) for j in range(11)),
                       reverse=True)
        pick_score = "%d-%d" % (cells[0][1], cells[0][2])
        top3 = {"%d-%d" % (i, j) for _, i, j in cells[:3]}
        actual_score = "%d-%d" % (m["hg"], m["ag"])
        p_btts = sum(P[i][j] for i in range(1, 11) for j in range(1, 11))
        actual_btts = 1 if (m["hg"] > 0 and m["ag"] > 0) else 0
        hc_line = min(range(-3, 4), key=lambda l: (abs(l - fm.fair_line(P)), l))
        hc_win = sum(P[i][j] for i in range(11) for j in range(11)
                     if (i - j) + hc_line > 0)
        hc_draw = sum(P[i][j] for i in range(11) for j in range(11)
                      if (i - j) + hc_line == 0)
        hc_lose = max(0.0, 1.0 - hc_win - hc_draw)
        # ---- 市场专家层：与实盘同一份参数，逐市场独立校准 ----
        base_probs = list(probs)
        base_g8 = list(g8)
        base_btts = [1.0 - p_btts, p_btts]
        if exp_data:
            mk_exp = exp_data.get("markets") or {}
            probs = mexp.apply_probs(mk_exp.get("1x2"), probs)
            g8 = mexp.apply_probs(mk_exp.get("goals"), g8)
            p_over = sum(g8[3:])
            p_btts = mexp.apply_probs(mk_exp.get("btts"), [1.0 - p_btts, p_btts])[1]
            hc_win, hc_draw, hc_lose = mexp.apply_hcap(
                mk_exp.get("hcap"), [hc_win, hc_draw, hc_lose], hc_line)
        # ---- AI 融合层：与实盘同一套参数 ----
        if ai_data:
            try:
                ai_mk = ai_data.get("markets") or {}
                fmd = _formd(ms[:k], m["home"], m["away"])
                boost = model.get("draw_boost", 1.0)
                m_ai = ai_mk.get("1x2") or {}
                if m_ai.get("enabled"):
                    probs = ai_layer.apply_probs(m_ai, base_probs, probs,
                                                 lh, la, ratio, boost, fmd)
                m_ai = ai_mk.get("goals") or {}
                if m_ai.get("enabled"):
                    g8 = ai_layer.apply_probs(m_ai, base_g8, g8,
                                              lh, la, ratio, boost, fmd)
                    p_over = sum(g8[3:])
                m_ai = ai_mk.get("btts") or {}
                if m_ai.get("enabled"):
                    q = ai_layer.apply_probs(m_ai, base_btts, [1.0 - p_btts, p_btts],
                                             lh, la, ratio, boost, fmd)
                    p_btts = q[1]
            except Exception:
                pass
        hc_pick = max(range(3), key=lambda i: (hc_win, hc_draw, hc_lose)[i])
        margin = m["hg"] - m["ag"] + hc_line
        hc_actual = 0 if margin > 0 else (1 if margin == 0 else 2)
        records.append({
            "date": m["date"].isoformat(),
            "home": m["home"], "away": m["away"],
            "score": actual_score,
            "probs": probs,
            "actual": actual,
            "pick": max(range(3), key=lambda i: probs[i]),
            "overProb": p_over,
            "actualOver": 1 if m["hg"] + m["ag"] > 2.5 else 0,
            "pickScore": pick_score,
            "hitScore1": 1 if pick_score == actual_score else 0,
            "hitScore3": 1 if actual_score in top3 else 0,
            "bttsProb": p_btts, "actualBtts": actual_btts,
            "hcapLine": hc_line, "hcapPick": hc_pick, "hcapActual": hc_actual,
            "lamH": lh, "lamA": la,
        })
        time.sleep(0)              # 长循环让出 GIL，避免阻塞同进程其它接口请求

    n = len(records)
    if n == 0:
        raise ValueError("回测样本不足，请把起始日期提前或提供更多数据")

    ll1 = -sum(math.log(max(r["probs"][r["actual"]], 1e-12)) for r in records) / n
    brier1 = sum(sum((r["probs"][i] - (1.0 if i == r["actual"] else 0.0)) ** 2
                     for i in range(3)) for r in records) / n
    acc1 = sum(1 for r in records if r["pick"] == r["actual"]) / n

    ll2 = -sum(math.log(max(r["overProb"] if r["actualOver"] else 1 - r["overProb"], 1e-12))
               for r in records) / n
    brier2 = sum(sum((p - (1.0 if i == r["actualOver"] else 0.0)) ** 2
                     for i, p in enumerate([1 - r["overProb"], r["overProb"]]))
                 for r in records) / n
    acc2 = sum(1 for r in records if (r["overProb"] > 0.5) == bool(r["actualOver"])) / n

    base = [0.45, 0.25, 0.30]
    ll_base = -sum(math.log(max(base[r["actual"]], 1e-12)) for r in records) / n

    # 比分层与衍生玩法命中率
    acc_score1 = sum(r["hitScore1"] for r in records) / n
    acc_score3 = sum(r["hitScore3"] for r in records) / n
    acc_btts = sum(1 for r in records
                   if (r["bttsProb"] > 0.5) == bool(r["actualBtts"])) / n
    acc_hcap = sum(1 for r in records if r["hcapPick"] == r["hcapActual"]) / n
    # 参照线：永远猜 1-1 的命中率（比分层要先超过它才算有信息量）
    score11_base = sum(1 for r in records if r["score"] == "1-1") / n

    buckets = [(0.0, 0.3), (0.3, 0.4), (0.4, 0.5), (0.5, 0.6), (0.6, 0.7), (0.7, 1.01)]
    calibration = []
    for lo, hi in buckets:
        sub = [r for r in records if lo <= r["probs"][0] < hi]
        calibration.append({
            "label": "%d%%~%d%%" % (round(lo * 100), min(round(hi * 100), 100)),
            "n": len(sub),
            "actual": (sum(1 for r in sub if r["actual"] == 0) / len(sub)) if sub else None,
            "predicted": (sum(r["probs"][0] for r in sub) / len(sub)) if sub else None,
        })

    # 市场层状态：专家 + AI 融合（谁最终生效以模式字符串为准）
    exp_modes = ({k: v.get("mode") for k, v in mexp.status(exp_data)["markets"].items()}
                 if exp_data else {})
    if ai_data:
        for k, m in (ai_data.get("markets") or {}).items():
            if (m or {}).get("enabled"):
                exp_modes[k] = "ai"
    return {
        "n": n,
        "startDate": records[0]["date"],
        "endDate": records[-1]["date"],
        "acc1x2": acc1, "ll1x2": ll1, "brier1x2": brier1,
        "accOU": acc2, "llOU": ll2, "brierOU": brier2,
        "accScore1": acc_score1, "accScore3": acc_score3,
        "accBtts": acc_btts, "accHcap": acc_hcap,
        "score11Base": score11_base,
        "llBase": ll_base,
        "improvement": 1 - ll1 / ll_base if ll_base else 0,
        "calibration": calibration,
        "experts": {"applied": bool(exp_data) or bool(ai_data),
                    "markets": exp_modes},
        "records": list(reversed(records)),
        "elapsedMs": round((time.time() - t0) * 1000, 1),
    }


# ---------------------------------------------------------------------
# 模型表现摘要（回测缓存 + 精简结果，供 /api/model/performance 与 Agent 工具使用）
# ---------------------------------------------------------------------
_PERF_CACHE = {}
_PERF_LOCK = threading.RLock()
_PERF_TTL = 600.0


def model_performance(req):
    """模型历史回测表现摘要（不带逐场 records）。

    复用 run_backtest 的时间前向滚动回测，按（数据源路径 / mtime / halfLife / ridge /
    maxTests / MODEL_VERSION）缓存 10 分钟，避免 Agent 重复查询时多次重训；
    返回命中率、对数损失、概率校准分桶与叠加层状态，便于向用户解释模型可靠性。
    """
    req = req if isinstance(req, dict) else {}
    data_file = str(req.get("dataFile") or "").strip()
    if data_file == RATINGS_KEY:
        raise ValueError("评分模式没有历史比赛，无法回测")
    if not data_file:
        data_file = rel_name(DB_FILE)
    ds = (manual_dataset({"matches": req.get("matches")}) if data_file == MANUAL_KEY
          else load_dataset(resolve_data(data_file)))
    half_life = num(req.get("halfLife"), 120.0, 30, 3000)
    ridge = num(req.get("ridge"), 0.16, 0.0, 1.0)
    max_tests = int(num(req.get("maxTests"), 60, 20, 150))
    key = (ds["path"], ds["mtime"], round(half_life, 3), round(ridge, 5),
           max_tests, MODEL_VERSION)
    now = time.time()
    with _PERF_LOCK:
        hit = _PERF_CACHE.get(key)
        if hit and now - hit[0] < _PERF_TTL:
            out = dict(hit[1])
            out["cached"] = True
            out["cacheAgeMs"] = int(round((now - hit[0]) * 1000))
            return out
    bt = run_backtest({"dataFile": data_file, "halfLife": half_life,
                       "ridge": ridge, "maxTests": max_tests})
    keys = ("n", "startDate", "endDate",
            "acc1x2", "ll1x2", "brier1x2",
            "accOU", "llOU", "brierOU",
            "accScore1", "accScore3", "score11Base",
            "accBtts", "accHcap", "llBase", "improvement",
            "calibration", "experts", "elapsedMs")
    out = {k: bt.get(k) for k in keys}
    out.update({
        "dataFile": ds["info"].get("file") or data_file,
        "halfLife": half_life,
        "ridge": ridge,
        "maxTests": max_tests,
        "modelVersion": MODEL_VERSION,
        "recordsCount": len(bt.get("records") or []),
        "cached": False,
        "cacheAgeMs": 0,
        "note": ("回测为时间前向滚动评估（每场只用该场之前的数据训练，不含未来信息）；"
                 "acc1x2/accOU/accBtts 为最高概率选项与实际结果的命中率，"
                 "ll1x2/llOU 为对数损失（越低越好），improvement 为相对固定基准 "
                 "[0.45,0.25,0.30] 的对数损失改进幅度。"),
    })
    with _PERF_LOCK:
        if len(_PERF_CACHE) > 8:
            _PERF_CACHE.clear()
        _PERF_CACHE[key] = (now, dict(out))
    return out


# ---------------------------------------------------------------------
# 模型评测中心：统计显著性评测 / 模型卡 / 漂移监控 / 版本注册表
# ---------------------------------------------------------------------
_BENCH_CACHE = {}
_BENCH_LOCK = threading.RLock()
_BENCH_TTL = 600.0
_DRIFT_CACHE = {}
_DRIFT_LOCK = threading.RLock()
_DRIFT_TTL = 600.0


def _earliest_start(ms):
    """最早可行回测起点：与 run_backtest 的 min_train 约束（每队约 8 场）对齐。

    run_backtest 默认从最后 25% 数据起算，样本窗口偏短；评测中心自动取满足
    最小训练样本的最早候选起点，以在无未来信息的前提下覆盖尽可能长的留出期。
    """
    try:
        n = len(ms or [])
        if n < 30:
            return ""
        n_teams = len({m["home"] for m in ms} | {m["away"] for m in ms})
        min_train = min(n // 2, max(60, n_teams * 8))
        if n > min_train:
            return ms[min_train]["date"].isoformat()
    except Exception:
        pass
    return ""


def _model_eval_req(req, default_max=150, lo=20, hi=150):
    """解析模型评测类请求的公共参数：数据集 / halfLife / ridge / maxTests / start。"""
    req = req if isinstance(req, dict) else {}
    data_file = str(req.get("dataFile") or "").strip()
    if data_file == RATINGS_KEY:
        raise ValueError("评分模式没有历史比赛，无法回测")
    if not data_file:
        data_file = rel_name(DB_FILE)
    if data_file == MANUAL_KEY and not req.get("matches"):
        raise ValueError("手动录入数据请用 POST 提交 matches 列表")
    ds = (manual_dataset({"matches": req.get("matches")}) if data_file == MANUAL_KEY
          else load_dataset(resolve_data(data_file)))
    half_life = num(req.get("halfLife"), 120.0, 30, 3000)
    ridge = num(req.get("ridge"), 0.16, 0.0, 1.0)
    max_tests = int(num(req.get("maxTests"), default_max, lo, hi))
    start = str(req.get("start") or "").strip()
    if not start:
        start = _earliest_start(ds["matches"])
    return ds, data_file, half_life, ridge, max_tests, start


def model_benchmark(req):
    """统计显著性评测：95% Bootstrap 置信区间 + Diebold-Mariano + ECE/可靠度/月度稳定性。

    在 run_backtest 的时间前向 records 上做统计评测，按（数据源 / halfLife / ridge /
    maxTests / MODEL_VERSION）缓存 10 分钟；结果不带逐场明细，供前端评测中心与 Agent 使用。
    """
    t0 = time.time()
    ds, data_file, half_life, ridge, max_tests, start = _model_eval_req(req)
    key = (ds["path"], ds["mtime"], round(half_life, 3), round(ridge, 5),
           max_tests, start, MODEL_VERSION)
    now = time.time()
    with _BENCH_LOCK:
        hit = _BENCH_CACHE.get(key)
        if hit and now - hit[0] < _BENCH_TTL:
            out = dict(hit[1])
            out["cached"] = True
            out["cacheAgeMs"] = int(round((now - hit[0]) * 1000))
            return out
    bt_req = {"dataFile": data_file, "halfLife": half_life,
              "ridge": ridge, "maxTests": max_tests}
    if start:
        bt_req["start"] = start
    if data_file == MANUAL_KEY:
        bt_req["matches"] = req.get("matches") if isinstance(req, dict) else None
    bt = run_backtest(bt_req)
    summary = model_ops.summarize(bt.get("records") or [], n_boot=240)
    out = dict(summary)
    out.update({
        "dataFile": ds["info"].get("file") or data_file,
        "halfLife": half_life,
        "ridge": ridge,
        "maxTests": max_tests,
        "evalStart": start or None,
        "modelVersion": MODEL_VERSION,
        "experts": bt.get("experts"),
        "elapsedMs": round((time.time() - t0) * 1000, 1),
        "generatedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        "cached": False,
        "cacheAgeMs": 0,
        "note": ("统计评测基于时间前向滚动回测（每场只用该场之前的数据训练），"
                 "默认自动取满足每队最小训练样本的最早可行起点以拉长留出期；"
                 "ci95 为配对 Bootstrap 95% 置信区间，significance 为 Diebold-Mariano "
                 "检验（对比固定基准 [0.45,0.25,0.30]，p<0.05 视为显著），"
                 "ece/reliability 衡量概率校准，monthly/stability 衡量时间稳定性。"),
    })
    with _BENCH_LOCK:
        if len(_BENCH_CACHE) > 6:
            _BENCH_CACHE.clear()
        _BENCH_CACHE[key] = (now, dict(out))
    return out


def model_card(req):
    """模型卡（Model Card）：当前拟合模型的结构、超参、数据范围、参数不确定性与专家层状态。"""
    req = req if isinstance(req, dict) else {}
    data_file = str(req.get("dataFile") or "").strip()
    if data_file == RATINGS_KEY:
        raise ValueError("评分模式没有拟合模型")
    if not data_file:
        data_file = rel_name(DB_FILE)
    ds = (manual_dataset(req) if data_file == MANUAL_KEY
          else load_dataset(resolve_data(data_file)))
    half_life = num(req.get("halfLife"), 120.0, 30, 3000)
    ridge = num(req.get("ridge"), 0.16, 0.0, 1.0)
    model, cached = get_model(ds, half_life, ridge)
    info = ds["info"]
    teams = sorted(model.get("attack") or {})
    ps = model.get("param_se") or {}
    se_att = ps.get("attack") or {}
    se_def = ps.get("defense") or {}

    def _avg_se(d):
        vals = [float(v) for v in d.values()
                if isinstance(v, (int, float)) and math.isfinite(float(v))]
        return round(sum(vals) / len(vals), 5) if vals else None

    att_sorted = sorted(((t, float(v)) for t, v in se_att.items()
                         if isinstance(v, (int, float))),
                        key=lambda kv: kv[1], reverse=True)[:5]
    def_sorted = sorted(((t, float(v)) for t, v in se_def.items()
                         if isinstance(v, (int, float))),
                        key=lambda kv: kv[1], reverse=True)[:5]

    # 若 10 分钟内跑过同参数的统计评测，直接附带摘要（不重复跑回测）
    bench = None
    now = time.time()
    with _BENCH_LOCK:
        for k, (ts, val) in _BENCH_CACHE.items():
            if (k[0] == ds["path"] and k[1] == ds["mtime"]
                    and k[2] == round(half_life, 3) and k[3] == round(ridge, 5)
                    and now - ts < _BENCH_TTL):
                bench = {
                    "n": val.get("n"),
                    "metrics": val.get("metrics"),
                    "ci95": val.get("ci95"),
                    "significance": val.get("significance"),
                    "maxTests": val.get("maxTests"),
                    "generatedAt": val.get("generatedAt"),
                }
                break

    try:
        exp = experts_status()
        experts = {
            "trained": bool(exp.get("trained")),
            "trainedAt": exp.get("trainedAt"),
            "markets": exp.get("markets") or {},
            "aiTrained": bool((exp.get("ai") or {}).get("trained")),
        }
    except Exception:
        experts = {"trained": False, "markets": {}, "aiTrained": False}

    return {
        "model": model.get("model"),
        "modelVersion": MODEL_VERSION,
        "dataFile": info.get("file"),
        "dataName": info.get("name"),
        "dataMatches": info.get("matches"),
        "dataTeams": info.get("teams"),
        "dataFrom": info.get("from"),
        "dataTo": info.get("to"),
        "structure": {
            "nMatches": model.get("n_matches"),
            "nTeams": len(teams),
            "refDate": model.get("ref_date"),
            "fittedAt": model.get("fitted_at"),
            "loglik": model.get("loglik"),
            "leagueAvg": model.get("league_avg_goals"),
            "homeAdvMult": (round(math.exp(model.get("home_adv", 0.0)), 3)
                            if model.get("home_adv") is not None else None),
            "rho": model.get("rho"),
            "drawBoost": model.get("draw_boost"),
        },
        "hyperparams": {
            "halfLife": half_life, "ridge": ridge,
            "homeAwaySplit": bool(model.get("home_away_split")),
            "gamesPerTeam": model.get("games_per_team"),
        },
        "uncertainty": {
            "method": "laplace-diagonal-fisher",
            "paramSe": {
                "mu": ps.get("mu"),
                "home_adv": ps.get("home_adv"),
                "avgAttack": _avg_se(se_att),
                "avgDefense": _avg_se(se_def),
            },
            "mostUncertainAttack": [{"team": t, "se": round(v, 5)} for t, v in att_sorted],
            "mostUncertainDefense": [{"team": t, "se": round(v, 5)} for t, v in def_sorted],
            "note": ("参数标准误来自加权 MAP 的 Laplace 对角 Fisher 信息近似（越小越确定），"
                     "预测区间由蒙特卡洛传播到概率与 λ。"),
        },
        "experts": experts,
        "benchmark": bench,
        "cached": cached,
        "generatedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        "note": ("模型卡描述当前数据拟合的加权 Dixon-Coles 双泊松模型："
                 "点预测之外给出统计评测（置信区间/显著性/校准）与参数不确定性，便于复现与对比。"),
    }


def model_drift(req):
    """漂移监控：数据时效 / 分布偏移 + 性能漂移 + 校准偏差。

    复用 model_benchmark（10 分钟缓存）的统计评测结果与当前拟合模型；
    告警只提示复核，不会自动改动模型或数据。
    """
    t0 = time.time()
    ds, data_file, half_life, ridge, max_tests, start = _model_eval_req(req)
    key = (ds["path"], ds["mtime"], round(half_life, 3), round(ridge, 5),
           max_tests, start, MODEL_VERSION)
    now = time.time()
    with _DRIFT_LOCK:
        hit = _DRIFT_CACHE.get(key)
        if hit and now - hit[0] < _DRIFT_TTL:
            out = dict(hit[1])
            out["cached"] = True
            out["cacheAgeMs"] = int(round((now - hit[0]) * 1000))
            return out
    bench_req = {"dataFile": data_file, "halfLife": half_life,
                 "ridge": ridge, "maxTests": max_tests}
    if start:
        bench_req["start"] = start
    if data_file == MANUAL_KEY:
        bench_req["matches"] = req.get("matches") if isinstance(req, dict) else None
    bench = model_benchmark(bench_req)
    model, _ = get_model(ds, half_life, ridge)
    report = model_ops.drift_report(ds["matches"], summary=bench, model=model)
    report.update({
        "dataFile": ds["info"].get("file") or data_file,
        "halfLife": half_life,
        "ridge": ridge,
        "maxTests": max_tests,
        "modelVersion": MODEL_VERSION,
        "elapsedMs": round((time.time() - t0) * 1000, 1),
        "cached": False,
        "cacheAgeMs": 0,
    })
    with _DRIFT_LOCK:
        if len(_DRIFT_CACHE) > 6:
            _DRIFT_CACHE.clear()
        _DRIFT_CACHE[key] = (now, dict(report))
    return report


def _registry_storage():
    return os.environ.get("FOOTDAD_MODEL_REGISTRY") or "数据/模型注册表.json"


def model_registry_list():
    """读取本地模型注册表（版本快照列表 + Champion 标记）。"""
    reg = model_ops.load_registry()
    champion = next((v for v in reg.get("versions") or [] if v.get("champion")), None)
    return {
        "registry": reg,
        "champion": champion,
        "count": len(reg.get("versions") or []),
        "storage": _registry_storage(),
        "modelVersion": MODEL_VERSION,
    }


def model_registry_register(req):
    """把当前参数下的评测结果登记为模型版本快照（首个版本自动成为 Champion）。"""
    req = req if isinstance(req, dict) else {}
    ds, data_file, half_life, ridge, max_tests, start = _model_eval_req(req)
    bench_req = {"dataFile": data_file, "halfLife": half_life,
                 "ridge": ridge, "maxTests": max_tests}
    if start:
        bench_req["start"] = start
    if data_file == MANUAL_KEY:
        bench_req["matches"] = req.get("matches")
    bench = model_benchmark(bench_req)
    model, _ = get_model(ds, half_life, ridge)
    label = str(req.get("label") or "").strip()[:60]
    if not label:
        label = "模型快照 %s" % time.strftime("%Y-%m-%d %H:%M")
    notes = str(req.get("notes") or "").strip()[:400]
    entry = {
        "label": label,
        "notes": notes,
        "dataFile": ds["info"].get("file") or data_file,
        "fingerprint": model_ops.data_fingerprint(ds["matches"]),
        "modelVersion": MODEL_VERSION,
        "params": {
            "halfLife": half_life,
            "ridge": ridge,
            "rho": model.get("rho"),
            "drawBoost": model.get("draw_boost"),
            "nMatches": model.get("n_matches"),
            "nTeams": len(model.get("attack") or {}),
            "homeAwaySplit": bool(model.get("home_away_split")),
        },
        "metrics": {k: (bench.get("metrics") or {}).get(k) for k in
                    ("n", "acc1x2", "ll1x2", "brier1x2", "ece1x2",
                     "accOU", "llOU", "accBtts", "accHcap", "improvement")},
        "ci95": bench.get("ci95"),
        "significance": bench.get("significance"),
        "benchmarkN": bench.get("n"),
        "maxTests": max_tests,
        "createdBy": "web",
    }
    out = model_ops.register_version(entry)
    out["modelVersion"] = MODEL_VERSION
    return out


def model_registry_champion(req):
    """将指定版本设为 Champion。"""
    vid = str((req if isinstance(req, dict) else {}).get("id") or "").strip()
    out = model_ops.set_champion(vid)
    out["modelVersion"] = MODEL_VERSION
    return out


def model_registry_delete(req):
    """删除指定版本；删 Champion 时自动提升最新剩余版本。"""
    vid = str((req if isinstance(req, dict) else {}).get("id") or "").strip()
    out = model_ops.delete_version(vid)
    out["modelVersion"] = MODEL_VERSION
    return out


# ---------------------------------------------------------------------
# 市场专家：状态与训练
# ---------------------------------------------------------------------
def experts_status():
    try:
        exp = mexp.load_experts()
    except Exception:
        exp = None
    st = mexp.status(exp)
    try:
        ai = ai_layer.load_ai()
    except Exception:
        ai = None
    st["ai"] = ai_layer.status(ai)
    return st


def train_experts(req):
    """用当前数据集重新训练市场专家（时间前向样本，约半分钟）。"""
    ds = (manual_dataset(req) if req.get("dataFile") == MANUAL_KEY
          else load_dataset(resolve_data(req.get("dataFile"))))
    if len(ds["matches"]) < 120:
        raise ValueError("市场专家训练至少需要 120 场比赛（当前 %d 场）" % len(ds["matches"]))
    half_life = num(req.get("halfLife"), 120.0, 30, 3000)
    ridge = num(req.get("ridge"), 0.16, 0.0, 1.0)
    league_cfg = load_league_cfg()
    league_of = dict(league_cfg["teams"])
    league_str = dict(league_cfg["leagues"])
    for t in {m["home"] for m in ds["matches"]} | {m["away"] for m in ds["matches"]}:
        if t not in league_of and LEAGUE_GUESS.get(t):
            league_of[t] = LEAGUE_GUESS[t]
    for lg in set(league_of.values()):
        league_str.setdefault(lg, DEFAULT_LEAGUE_STRENGTH.get(lg, 0.8))
    lg_m = os.path.getmtime(LEAGUE_FILE) if os.path.isfile(LEAGUE_FILE) else 0
    # v4：未分配联赛按虚拟强度折算，跨联赛样本概率口径变化，旧缓存自动失效
    key = "%s|%s|%s|%s|%s|v4" % (ds["path"], ds["mtime"],
                                   round(half_life, 3), round(ridge, 5), lg_m)
    rep = mexp.train(ds["matches"], half_life, ridge, key, league_of, league_str)
    # AI 融合层：复用同一份时间前向样本（刚写入缓存，直接命中），训练小神经网络
    try:
        rows = mexp.collect_samples(ds["matches"], half_life, ridge, key,
                                    league_of, league_str)
        ai_rep = ai_layer.train(rows, rep.get("markets") or {})
        rep["ai"] = {
            "markets": {k: {kk: v.get(kk) for kk in
                             ("enabled", "prodLL", "bestLL", "mlpLL", "w",
                              "method", "validN", "reason")}
                        for k, v in (ai_rep.get("markets") or {}).items()},
            "elapsed": ai_rep.get("elapsed"),
        }
    except Exception as e:
        rep["ai"] = {"error": str(e)}
    rep["status"] = experts_status()
    return rep


# ---------------------------------------------------------------------
# 上传
# ---------------------------------------------------------------------
SCORE_COLS = fm.COL_ALIAS["score"]      # 合成比分列名，与模型读取逻辑共用一份


def _n(s):
    return str(s).strip().lower().replace(" ", "").replace("_", "")


def _detect_delim(text):
    sample = text[:4000]
    counts = [(sample.count(d), d) for d in (",", "\t", ";")]
    counts.sort(reverse=True)
    return counts[0][1] if counts[0][0] > 0 else ","


def _split_score(v):
    m = re.search(r"(\d+)\s*[-:：]\s*(\d+)", str(v))
    return (int(m.group(1)), int(m.group(2))) if m else None


def normalize_table(text):
    """把外部常见的比分表转成「日期,主队,客队,主队进球,客队进球」。

    外部数据常见两种写法：
      1) 主队进球 / 客队进球 分两列 —— 原格式已支持，返回 None
      2) 只有一列「比分」写成 2-1 —— 拆成两列后重写
    无法识别时也返回 None，交给原解析逻辑报具体错误。
    """
    try:
        rows = list(csv.reader(io.StringIO(text), delimiter=_detect_delim(text)))
    except csv.Error:
        return None
    rows = [[str(c).strip() for c in r] for r in rows]
    rows = [r for r in rows if any(r)]
    if len(rows) < 2:
        return None

    head = [_n(c) for c in rows[0]]

    def col(names):
        wanted = {_n(n) for n in names}
        for i, h in enumerate(head):
            if h in wanted:
                return i
        return None

    di = col(fm.COL_ALIAS["date"])
    hi = col(fm.COL_ALIAS["home"])
    ai = col(fm.COL_ALIAS["away"])
    hgi = col(fm.COL_ALIAS["hg"])
    agi = col(fm.COL_ALIAS["ag"])
    si = col(SCORE_COLS)

    if di is None or hi is None or ai is None:
        return None
    if hgi is not None and agi is not None:
        return None
    if si is None:
        return None

    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["日期", "主队", "客队", "主队进球", "客队进球"])
    need = max(di, hi, ai, si)
    n = 0
    for r in rows[1:]:
        if len(r) <= need:
            continue
        if not r[di] or not r[hi] or not r[ai]:
            continue
        sc = _split_score(r[si])
        if sc is None:
            continue
        w.writerow([r[di], r[hi], r[ai], sc[0], sc[1]])
        n += 1
    return buf.getvalue() if n else None


def save_manual(req):
    """把页面里录入的对阵存成真正的 CSV，之后可以直接当下拉框数据源复用。"""
    matches = manual_matches(req.get("matches"))
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    name = "手动录入-%s.csv" % time.strftime("%Y%m%d-%H%M%S")
    dst = os.path.join(UPLOAD_DIR, name)
    fm.save_matches(matches, dst)
    info = load_dataset(dst)["info"]
    return {"file": info["file"], "name": info["name"],
            "imported": len(matches), "teams": info["teams"]}


def save_upload(name, b64):
    """导入 CSV：解析后合并进唯一数据库（去重追加），不再产生新的数据源文件。"""
    raw = base64.b64decode(b64)
    if not raw:
        raise ValueError("文件是空的")
    text = None
    for enc in ("utf-8-sig", "gbk", "utf-8", "utf-16"):
        try:
            text = raw.decode(enc)
            break
        except (UnicodeDecodeError, UnicodeError):
            continue
    if text is None:
        raise ValueError("无法识别文件编码，请另存为 UTF-8 或 GBK")

    fixed = normalize_table(text)
    if fixed is not None:
        text = fixed

    os.makedirs(UPLOAD_DIR, exist_ok=True)
    tmp = os.path.join(UPLOAD_DIR, "_导入临时-%s.csv" % time.strftime("%H%M%S%f"))
    with open(tmp, "w", encoding="utf-8-sig", newline="") as f:
        f.write(text)
    try:
        ms = fm.load_matches(tmp)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass

    res = append_matches(ms)
    res["imported"] = len(ms)
    res["normalized"] = fixed is not None
    res["fileName"] = safe_name(name)
    return res


# ---------------------------------------------------------------------
# 球队详情
# ---------------------------------------------------------------------
def team_detail(req):
    """单支球队的完整档案：指数、排名、战绩、主客拆分、近期比赛。"""
    ds = (manual_dataset(req) if req.get("dataFile") == MANUAL_KEY
          else load_dataset(resolve_data(req.get("dataFile"))))
    info = ds["info"]
    half_life = num(req.get("halfLife"), 120.0, 30, 3000)
    ridge = num(req.get("ridge"), 0.16, 0.0, 1.0)
    model, cached = get_model(ds, half_life, ridge)

    team = str(req.get("team") or "").strip()
    if team not in model["attack"]:
        raise ValueError("模型里没有这支球队：%s" % (team or "（空）"))

    rows = []
    cfg = load_league_cfg()
    base = _rank_base(ds, model)
    rows = base["rows"]
    me = base["by_team"][team]
    # 与实力榜默认口径一致：按「参考综合」精确值排序后枚举名次
    rank_overall = base["rank_overall"][team]
    rank_attack = base["rank_attack"][team]
    rank_defense = base["rank_defense"][team]

    def blank():
        return {"games": 0, "w": 0, "d": 0, "l": 0, "gf": 0, "ga": 0}

    total, home, away = blank(), blank(), blank()
    recent = []
    for m in team_match_index(ds).get(team) or []:
        if m["home"] == team:
            venue, gf, ga, opp, box = "H", m["hg"], m["ag"], m["away"], home
        elif m["away"] == team:
            venue, gf, ga, opp, box = "A", m["ag"], m["hg"], m["home"], away
        else:
            continue
        res = "W" if gf > ga else ("D" if gf == ga else "L")
        for b in (total, box):
            b["games"] += 1
            b["gf"] += gf
            b["ga"] += ga
            b[res.lower()] += 1
        recent.append({"date": m["date"].isoformat(), "opp": opp, "venue": venue,
                       "gf": gf, "ga": ga, "res": res,
                       "ht": ("%d-%d" % tuple(m["ht"][::1] if m["home"] == team
                                               else m["ht"][::-1])) if m.get("ht") else None})

    for b in (total, home, away):
        g = b["games"] or 1
        b["gfAvg"] = round(b["gf"] / g, 2)
        b["gaAvg"] = round(b["ga"] / g, 2)
        b["pts"] = b["w"] * 3 + b["d"]

    recent.sort(key=lambda r: (r["date"], r["opp"]))
    recent = list(reversed(recent[-10:]))

    # 对「联赛平均对手」的预期得失球（不含任何赛前修正）
    base = model["league_avg_goals"] / 2.0
    hadv = math.exp(model["home_adv"])
    vs_avg = {
        "homeFor": round(base * me["attack"] * hadv, 2),
        "homeAgainst": round(base * me["defense"], 2),
        "awayFor": round(base * me["attack"], 2),
        "awayAgainst": round(base * me["defense"] * hadv, 2),
    }

    # 主客拆分（样本够才有）：主/客场各自的进攻倍率与失球倍率
    ah = model.get("attack_split") or {}
    dh = model.get("defense_split") or {}
    split = None
    if model.get("home_away_split") and team in ah:
        split = {"homeAtt": round(math.exp(ah[team]), 3),
                 "awayAtt": round(math.exp(-ah[team]), 3),
                 "homeDef": round(math.exp(dh.get(team, 0.0)), 3),
                 "awayDef": round(math.exp(-dh.get(team, 0.0)), 3)}

    # 联赛归属与选项（用于球队卡里的分配下拉）
    lg_saved = cfg["teams"].get(team)
    return {
        "team": team,
        "dataName": info["name"],
        "nTeams": len(rows),
        "games": me["games"],
        "attack": round(me["attack"], 3),
        "defense": round(me["defense"], 3),
        "overall": round(me["overall"], 3),
        "sos": round(me["sos"], 3),
        "trust": round(me["trust"], 3),
        "refOverall": round(me["refOverall"], 3),
        "rankOverall": rank_overall, "rankAttack": rank_attack,
        "rankDefense": rank_defense,
        "total": total, "home": home, "away": away,
        "recent": recent,
        "split": split,
        "vsAvg": vs_avg,
        "leagueAvg": model["league_avg_goals"],
        "homeAdvMult": round(hadv, 3),
        "halfLife": model["half_life_days"],
        "ridge": model["ridge"],
        "refDate": model["ref_date"],
        "cached": cached,
        "manual": info["file"] == MANUAL_KEY,
        "league": lg_saved,
        "leagueGuess": None if lg_saved else LEAGUE_GUESS.get(team),
        "leagueOptions": sorted(set(cfg["leagues"]) | set(DEFAULT_LEAGUE_STRENGTH)),
        "similar": [
            {"team": (p["b"] if p["a"] == team else p["a"]),
             "games": (p["bGames"] if p["a"] == team else p["aGames"]),
             "reason": p["reason"]}
            for p in name_hints_for(model)
            if team in (p["a"], p["b"])
        ],
    }


# ---------------------------------------------------------------------
# 球队对比
# ---------------------------------------------------------------------
def compare_teams(req):
    """两队横向对比：实力指数、战绩、近期状态、历史交锋与中立场对决概率。

    对比口径与实力榜一致：跨联综合 = 综合 × 静态联赛强度（配置 + 内置词典补位），
    动态校准太重，这里不用；中立场对决不含任何赛前修正。
    """
    ds = (manual_dataset(req) if req.get("dataFile") == MANUAL_KEY
          else load_dataset(resolve_data(req.get("dataFile"))))
    half_life = num(req.get("halfLife"), 120.0, 30, 3000)
    ridge = num(req.get("ridge"), 0.16, 0.0, 1.0)
    model, cached = get_model(ds, half_life, ridge)

    a = str(req.get("teamA") or "").strip()
    b = str(req.get("teamB") or "").strip()
    for t in (a, b):
        if t not in model["attack"]:
            raise ValueError("模型里没有这支球队：%s" % (t or "（空）"))
    if a == b:
        raise ValueError("选两支不同的球队才能对比")

    # 联赛归属与强度（静态配置口径，与实力榜「跨联综合」一致）
    base = _rank_base(ds, model)
    rows = base["rows"]
    league_of = base["league_of"]
    league_str = base["league_str"]

    def profile(team):
        me = base["by_team"][team]
        # 与实力榜默认口径一致：按「参考综合」精确值排序后枚举名次
        rank_overall = base["rank_overall"][team]
        rank_attack = base["rank_attack"][team]
        rank_defense = base["rank_defense"][team]

        def blank():
            return {"games": 0, "w": 0, "d": 0, "l": 0, "gf": 0, "ga": 0}

        total, home, away = blank(), blank(), blank()
        for m in team_match_index(ds).get(team) or []:
            if m["home"] == team:
                gf, ga, box = m["hg"], m["ag"], home
            elif m["away"] == team:
                gf, ga, box = m["ag"], m["hg"], away
            else:
                continue
            res = "W" if gf > ga else ("D" if gf == ga else "L")
            for bx in (total, box):
                bx["games"] += 1
                bx["gf"] += gf
                bx["ga"] += ga
                bx[res.lower()] += 1
        for bx in (total, home, away):
            g = bx["games"] or 1
            bx["gfAvg"] = round(bx["gf"] / g, 2)
            bx["gaAvg"] = round(bx["ga"] / g, 2)
            bx["pts"] = bx["w"] * 3 + bx["d"]
            bx["ppg"] = round(bx["pts"] / g, 2)

        # 对「联赛平均对手」的预期得失球（不含赛前修正）
        avg_base = model["league_avg_goals"] / 2.0
        hadv = math.exp(model["home_adv"])
        vs_avg = {
            "homeFor": round(avg_base * me["attack"] * hadv, 2),
            "homeAgainst": round(avg_base * me["defense"], 2),
            "awayFor": round(avg_base * me["attack"], 2),
            "awayAgainst": round(avg_base * me["defense"] * hadv, 2),
        }
        lg = league_of.get(team)
        strength = league_str.get(lg) if lg else None
        return {
            "team": team,
            "games": me["games"],
            "attack": round(me["attack"], 3),
            "defense": round(me["defense"], 3),
            "overall": round(me["overall"], 3),
            "sos": round(me["sos"], 3),
            "trust": round(me["trust"], 3),
            "refOverall": round(me["refOverall"], 3),
            "rankOverall": rank_overall,
            "rankAttack": rank_attack,
            "rankDefense": rank_defense,
            "nTeams": len(rows),
            "total": total, "home": home, "away": away,
            "recentForm": recent_form(ds, team),
            "vsAvg": vs_avg,
            "league": lg, "strength": strength,
            "crossOverall": round(me["overall"] * strength, 3) if strength else None,
        }

    pa, pb = profile(a), profile(b)

    # 历史交锋（A 视角，走球队索引）
    pairs = [m for m in team_match_index(ds).get(a, [])
             if m["home"] == b or m["away"] == b]
    pairs.sort(key=lambda m: m["date"], reverse=True)
    a_wins = draws = b_wins = 0
    gf_a = ga_a = 0
    h2h_recent = []
    for m in pairs:
        ga_, gb_ = (m["hg"], m["ag"]) if m["home"] == a else (m["ag"], m["hg"])
        gf_a += ga_
        ga_a += gb_
        if ga_ > gb_:
            a_wins += 1
        elif ga_ == gb_:
            draws += 1
        else:
            b_wins += 1
        if len(h2h_recent) < 8:
            h2h_recent.append({"date": m["date"].isoformat(),
                               "home": m["home"], "away": m["away"],
                               "hg": m["hg"], "ag": m["ag"],
                               "res": "W" if ga_ > gb_ else ("D" if ga_ == gb_ else "L")})
    h2h = {"games": len(pairs), "aWins": a_wins, "draws": draws,
           "bWins": b_wins, "recent": h2h_recent,
           "avgA": round(gf_a / len(pairs), 2) if pairs else 0.0,
           "avgB": round(ga_a / len(pairs), 2) if pairs else 0.0}

    # 中立场对决（不含赛前修正）：跨联赛按静态强度折算
    ratio = fm.league_ratio_static(league_of, league_str, a, b)
    lam_a, lam_b = fm.expected_goals(model, a, b, True)
    if ratio != 1.0:
        lam_a = max(0.05, min(lam_a * ratio, 8.0))
        lam_b = max(0.05, min(lam_b / ratio, 8.0))
    mg = max(10, min(14, int(math.ceil(lam_a + lam_b + 5.0))))
    P = fm.score_matrix(lam_a, lam_b, model["rho"], mg)
    P = fm.draw_calibrate(P, model.get("draw_boost", 1.0))
    n = mg + 1
    p_a = sum(P[i][j] for i in range(n) for j in range(n) if i > j)
    p_d = sum(P[i][j] for i in range(n) for j in range(n) if i == j)
    p_b = max(0.0, 1.0 - p_a - p_d)
    top = max(((P[i][j], i, j) for i in range(n) for j in range(n)))
    matchup = {
        "lambdaA": round(lam_a, 2), "lambdaB": round(lam_b, 2),
        "pA": p_a, "pD": p_d, "pB": p_b,
        "topScore": "%d-%d" % (top[1], top[2]),
        "topScoreP": top[0],
        "leagueRatio": round(ratio, 4),
    }

    return {
        "a": pa, "b": pb, "h2h": h2h, "matchup": matchup,
        "dataName": ds["info"]["name"],
        "nMatches": model["n_matches"], "nTeams": len(rows),
        "halfLife": model["half_life_days"], "ridge": model["ridge"],
        "refDate": model["ref_date"], "cached": cached,
        "leagueAvg": model["league_avg_goals"],
    }


# ---------------------------------------------------------------------
# 修改比赛 / 合并队名（写回数据文件，先自动备份）
# ---------------------------------------------------------------------
def _find_match(matches, ref):
    try:
        day = fm._parse_date(ref.get("date"))
        hg, ag = int(ref.get("hg")), int(ref.get("ag"))
    except (TypeError, ValueError):
        return -1
    home = str(ref.get("home") or "").strip()
    away = str(ref.get("away") or "").strip()
    for i, m in enumerate(matches):
        if (m["date"] == day and m["home"] == home and m["away"] == away
                and m["hg"] == hg and m["ag"] == ag):
            return i
    return -1


def _write_matches(matches, full):
    """把比赛写回数据文件：.json 保持 JSON 格式，其余按 CSV 写。"""
    if full.lower().endswith(".json"):
        rows = []
        for m in matches:
            row = {"date": m["date"].isoformat(), "home": m["home"], "away": m["away"],
                   "hg": m["hg"], "ag": m["ag"]}
            if m.get("ht"):
                row["ht"] = "%d-%d" % (m["ht"][0], m["ht"][1])
            rows.append(row)
        with open(full, "w", encoding="utf-8") as f:
            json.dump({"matches": rows}, f, ensure_ascii=False, indent=1)
    else:
        fm.save_matches(matches, full)


def add_match(req):
    """分析页「记下赛果」/ 球队卡补录：把一场新比赛追加进唯一数据库（先备份）。"""
    if req.get("dataFile") == MANUAL_KEY:
        raise ValueError("手动录入模式请直接在页面里加入")
    home = str(req.get("home") or "").strip()[:24]
    away = str(req.get("away") or "").strip()[:24]
    if not home or not away:
        raise ValueError("主队和客队都要填")
    if home == away:
        raise ValueError("主队和客队不能是同一支球队")
    try:
        hg, ag = int(req.get("hg")), int(req.get("ag"))
    except (TypeError, ValueError):
        raise ValueError("比分必须是两个整数")
    if not (0 <= hg <= 30 and 0 <= ag <= 30):
        raise ValueError("比分要在 0~30 之间")
    ht = fm._parse_ht(req.get("ht"))
    if ht and (ht[0] > hg or ht[1] > ag):
        raise ValueError("半场比分不能大于全场比分")
    day = fm._parse_date(req.get("date"))

    entry = {"date": day, "home": home, "away": away, "hg": hg, "ag": ag, "ht": ht}
    res = append_matches([entry])
    if not res["added"]:
        raise ValueError("这场 %s %d-%d %s 已经在数据库里了" % (home, hg, ag, away))
    return {"dataset": res["dataset"], "added": res["added"]}


def add_team_batch(req):
    """添加球队：把一批以该队为中心的比赛写进唯一数据库。

    每场只需给 {date, venue: 'H'/'A', opp, gf, ga, ht(可选)}：
    本队固定，主/客只影响本队在数据里的主客位置；重复场跳过，非法行计数。
    """
    team = str(req.get("team") or "").strip()[:24]
    if not team:
        raise ValueError("先填球队名")
    rows = req.get("matches")
    if not isinstance(rows, list) or not rows:
        raise ValueError("至少添加一场比赛")
    if len(rows) > 500:
        raise ValueError("一次最多 500 场，更多请存成 CSV 导入")

    entries = []
    bad = 0
    for it in rows:
        if not isinstance(it, dict):
            bad += 1
            continue
        opp = str(it.get("opp") or "").strip()[:24]
        try:
            gf, ga = int(it.get("gf")), int(it.get("ga"))
        except (TypeError, ValueError):
            bad += 1
            continue
        if not opp or opp == team or not (0 <= gf <= 30 and 0 <= ga <= 30):
            bad += 1
            continue
        try:
            day = fm._parse_date(it.get("date") or "")
        except (ValueError, TypeError):
            bad += 1
            continue
        ht = fm._parse_ht(it.get("ht"))
        if ht and (ht[0] > gf or ht[1] > ga):
            ht = None          # 半场不可能大于全场，非法就忽略
        venue = "A" if str(it.get("venue")).upper() == "A" else "H"
        if venue == "H":
            entries.append({"date": day, "home": team, "away": opp,
                            "hg": gf, "ag": ga, "ht": ht})
        else:
            entries.append({"date": day, "home": opp, "away": team,
                            "hg": ga, "ag": gf,
                            "ht": (ht[1], ht[0]) if ht else None})
    if not entries:
        raise ValueError("没有可用的比赛行：每场至少要有对手和两队进球")

    ms_now = load_dataset(DB_FILE)["matches"] if os.path.isfile(DB_FILE) else []
    before = {m["home"] for m in ms_now} | {m["away"] for m in ms_now}
    res = append_matches(entries)
    res.update({"team": team, "teamNew": team not in before, "bad": bad})
    return res


def update_team_match(req):
    """修改一场比赛的日期/主客队/比分，写回数据文件前先备份。"""
    if req.get("dataFile") == MANUAL_KEY:
        raise ValueError("手动录入模式请直接在页面里修改")
    full = resolve_data(req.get("dataFile"))
    ms = [dict(m) for m in load_dataset(full)["matches"]]
    old = req.get("old") or {}
    new = req.get("new") or {}
    i = _find_match(ms, old)
    if i < 0:
        raise ValueError("找不到要修改的这场比赛，可能数据已变化，请刷新后再试")

    home = str(new.get("home") or "").strip()[:24]
    away = str(new.get("away") or "").strip()[:24]
    if not home or not away:
        raise ValueError("主队和客队都要填")
    if home == away:
        raise ValueError("主队和客队不能是同一支球队")
    try:
        hg, ag = int(new.get("hg")), int(new.get("ag"))
    except (TypeError, ValueError):
        raise ValueError("比分必须是两个整数")
    if not (0 <= hg <= 30 and 0 <= ag <= 30):
        raise ValueError("比分要在 0~30 之间")
    ht = fm._parse_ht(new.get("ht"))
    if ht and (ht[0] > hg or ht[1] > ag):
        raise ValueError("半场比分不能大于全场比分")
    day = fm._parse_date(new.get("date"))

    ms[i] = {"date": day, "home": home, "away": away, "hg": hg, "ag": ag, "ht": ht}
    ms.sort(key=lambda m: m["date"])
    bak = backup_file(full)
    _write_matches(ms, full)
    drop_cache(full)
    return {"dataset": load_dataset(full)["info"],
            "backup": os.path.basename(bak)}


def save_fixture_score(req):
    """首页对阵表：录入赛后比分，同时同步进唯一数据库。

    对阵表本身只留档（score/state 字段，行永不自动删除）；比分同时 upsert
    进数据库：同日同主客已有比赛且比分不同 → 更新那场比分（先备份），
    没有 → 追加；完全相同 → 跳过。数据库一变模型自动重算。
    """
    row = fixtures_mod.manual_score(req.get("id"), req.get("hg"), req.get("ag"))
    hg, ag = (int(x) for x in row["score"].split("-"))
    day = fm._parse_date(row["date"])
    home, away = row["home"], row["away"]

    if not os.path.isfile(DB_FILE):
        ensure_db()
    ms = ([dict(m) for m in load_dataset(DB_FILE)["matches"]]
          if os.path.isfile(DB_FILE) else [])
    hit = next((m for m in ms if m["date"] == day and m["home"] == home
                and m["away"] == away), None)
    if hit is not None:
        if hit["hg"] == hg and hit["ag"] == ag:
            action = "dup"
        else:
            hit["hg"], hit["ag"] = hg, ag
            if hit.get("ht") and (hit["ht"][0] > hg or hit["ht"][1] > ag):
                hit["ht"] = None       # 半场不可能大于新的全场比分
            ms.sort(key=lambda m: m["date"])
            backup_file(DB_FILE)
            _write_matches(ms, DB_FILE)
            drop_cache(DB_FILE)
            action = "updated"
    else:
        res = append_matches([{"date": day, "home": home, "away": away,
                               "hg": hg, "ag": ag, "ht": None}])
        action = "added" if res["added"] else "dup"
    return {"row": row, "db": action,
            "dataset": (load_dataset(DB_FILE)["info"]
                        if os.path.isfile(DB_FILE) else None)}


def merge_team_names(req):
    """把 drop 队的全部比赛改名到 keep 队（含主客两侧），先备份再写回。"""
    if req.get("dataFile") == MANUAL_KEY:
        raise ValueError("手动录入模式请直接在页面里合并")
    full = resolve_data(req.get("dataFile"))
    keep = str(req.get("keep") or "").strip()
    drop = str(req.get("drop") or "").strip()
    if not keep or not drop or keep == drop:
        raise ValueError("合并的两支球队不合法")

    ms = [dict(m) for m in load_dataset(full)["matches"]]
    hit = removed = 0
    out = []
    for m in ms:
        if m["home"] == drop:
            m["home"] = keep
            hit += 1
        if m["away"] == drop:
            m["away"] = keep
            hit += 1
        if m["home"] == m["away"]:
            removed += 1          # 合并后自己打自己，属于脏数据，去掉
            continue
        out.append(m)
    if not hit:
        raise ValueError("数据集里没有「%s」的比赛" % drop)
    if len(out) < 10:
        raise ValueError("合并后只剩 %d 场，不够建模（至少 10 场）" % len(out))

    bak = backup_file(full)
    _write_matches(out, full)
    drop_cache(full)
    return {"dataset": load_dataset(full)["info"], "merged": hit,
            "removed": removed, "backup": os.path.basename(bak)}


def rename_team(req):
    """把一支球队改名为新名字（所有比赛的主客两侧同步改），先备份再写回。"""
    if req.get("dataFile") == MANUAL_KEY:
        raise ValueError("手动录入模式请直接在页面里改名")
    full = resolve_data(req.get("dataFile"))
    old = str(req.get("old") or "").strip()
    new = str(req.get("new") or "").strip()[:24]
    if not old or not new:
        raise ValueError("旧队名和新队名都要填")
    if old == new:
        raise ValueError("新旧队名一样，不用改")

    ms = [dict(m) for m in load_dataset(full)["matches"]]
    teams = set()
    for m in ms:
        teams.add(m["home"])
        teams.add(m["away"])
    if old not in teams:
        raise ValueError("数据集里没有「%s」这支球队" % old)
    if new in teams:
        raise ValueError("已经有「%s」这支球队了，若确实是同一支请用合并" % new)

    hit = 0
    for m in ms:
        if m["home"] == old:
            m["home"] = new
            hit += 1
        if m["away"] == old:
            m["away"] = new
            hit += 1

    bak = backup_file(full)
    _write_matches(ms, full)
    drop_cache(full)

    # 联赛归属跟着队名走（配置里存过的话）
    cfg = load_league_cfg()
    if old in cfg["teams"]:
        cfg["teams"][new] = cfg["teams"].pop(old)
        os.makedirs(UPLOAD_DIR, exist_ok=True)
        with open(LEAGUE_FILE, "w", encoding="utf-8") as f:
            json.dump({"leagues": cfg["leagues"], "teams": cfg["teams"]}, f,
                      ensure_ascii=False, indent=1)
        _invalidate_league_cfg()

    return {"dataset": load_dataset(full)["info"], "renamed": hit,
            "team": new, "backup": os.path.basename(bak)}


def set_team_league(req):
    """给球队分配联赛（写进 联赛配置.json；空值 = 取消分配）。"""
    team = str(req.get("team") or "").strip()[:24]
    league = str(req.get("league") or "").strip()[:20]
    if not team:
        raise ValueError("没指定球队")
    cfg = load_league_cfg()
    if league:
        cfg["teams"][team] = league
        if league not in cfg["leagues"]:
            cfg["leagues"][league] = DEFAULT_LEAGUE_STRENGTH.get(league, 0.8)
    else:
        cfg["teams"].pop(team, None)
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    with open(LEAGUE_FILE, "w", encoding="utf-8") as f:
        json.dump({"leagues": cfg["leagues"], "teams": cfg["teams"]}, f,
                  ensure_ascii=False, indent=1)
    _invalidate_league_cfg()
    return {"team": team, "league": league or None}


def _last_user_text(messages):
    """取最后一条 user 消息的纯文本（兼容多模态 content 数组）。"""
    for m in reversed(messages or []):
        if not isinstance(m, dict) or str(m.get("role") or "") != "user":
            continue
        content = m.get("content")
        if isinstance(content, str):
            return content.strip()
        if isinstance(content, list):
            parts = [str(p.get("text") or "") for p in content
                     if isinstance(p, dict) and p.get("type") == "text"]
            return "\n".join(x for x in parts if x).strip()
        return str(content or "").strip()
    return ""


def _public_multimodal(mm):
    """多模态转述结果的对外精简视图（同步 JSON 用）。"""
    src = mm if isinstance(mm, dict) else {}
    rows = []
    for it in src.get("items") or []:
        if not isinstance(it, dict):
            continue
        rows.append({
            "index": int(it.get("index") or 0),
            "ok": bool(it.get("ok")),
            "chars": int(it.get("chars") or 0),
            "ms": int(it.get("ms") or 0),
            "error": str(it.get("error") or ""),
            "image": it.get("image") if isinstance(it.get("image"), dict) else {},
        })
    return {
        "enabled": bool(src.get("enabled")),
        "count": int(src.get("count") or 0),
        "model": str(src.get("model") or ""),
        "ms": int(src.get("ms") or 0),
        "error": str(src.get("error") or ""),
        "items": rows,
    }


# ---------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "FootballConsole/1.0"
    timeout = 60                     # 单连接读写超时，防止僵死客户端长期占用线程
    MAX_BODY_BYTES = 50 * 1024 * 1024

    def log_message(self, fmt, *args):
        sys.stderr.write("  %s\n" % (fmt % args))

    # ---------- 基础 ----------
    def send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass                     # 浏览器/客户端已断开，不必再写

    def send_error_json(self, msg, status=400):
        self.send_json({"error": str(msg).strip("'\"")}, status)

    def read_json(self):
        raw_len = self.headers.get("Content-Length")
        try:
            length = int(raw_len) if raw_len else 0
        except (TypeError, ValueError):
            raise ValueError("请求头 Content-Length 不合法")
        if length < 0:
            raise ValueError("请求头 Content-Length 不合法")
        if length == 0:
            return {}
        if length > self.MAX_BODY_BYTES:
            raise ValueError("请求内容太大（超过 50MB）")
        raw = self.rfile.read(length)
        if len(raw) < length:
            raise ValueError("请求内容不完整，请重试")
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ValueError("请求内容不是合法的 JSON")

    def serve_static(self, path):
        if path in ("/", ""):
            path = "/index.html"
        full = os.path.normpath(os.path.join(WEB_DIR, path.lstrip("/")))
        if not full.startswith(WEB_DIR) or not os.path.isfile(full):
            self.send_error_json("页面不存在：%s" % path, 404)
            return
        ext = os.path.splitext(full)[1].lower()
        with open(full, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", MIME.get(ext, "application/octet-stream"))
        self.send_header("Content-Length", str(len(body)))
        # 前端改版后不能让浏览器拿旧 JS/CSS（no-cache 在国内部分浏览器仍会被复用）
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _ai_chat(self, req):
        """AI 助手对话：LangGraph/AutoGen/RAG/多模态编排，默认 NDJSON 流式，stream=False 走同步 JSON。"""
        messages = req.get("messages")
        if not isinstance(messages, list) or not messages:
            raise ValueError("缺少对话内容（messages）")
        cfg = llm_agent.load_config()
        llm_agent.ensure_ready(cfg)      # 未配置时抛 LLMError(ValueError) → 400
        tool_specs, registry = agent_tools.build_tools()
        context = req.get("context") if isinstance(req.get("context"), dict) else {}
        engine = req.get("engine") if req.get("engine") else None
        raw_images = req.get("images")
        images = multimodal.validate_images(raw_images) if raw_images else []
        question = _last_user_text(messages)
        if req.get("stream") is False:
            call_messages = messages
            mm_info = None
            if images:
                mm_info = multimodal.process_images(images, question=question,
                                                    config=cfg)
                call_messages = multimodal.inject_into_messages(
                    messages, mm_info.get("context") or "")
            result = agent_graph.run_chat(
                call_messages, tool_specs, registry, config=cfg, context=context,
                engine=engine)
            if mm_info is not None and isinstance(result, dict):
                result = dict(result)
                result["multimodal"] = _public_multimodal(mm_info)
            self.send_json(result)
            return

        # HTTP/1.0 无 Content-Length：靠 Connection: close 告知客户端流结束
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        closed = [False]

        def write_ev(ev):
            if closed[0]:
                return
            line = json.dumps(ev, ensure_ascii=False) + "\n"
            try:
                self.wfile.write(line.encode("utf-8"))
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                closed[0] = True

        try:
            call_messages = messages
            if images:
                try:
                    mm_info = multimodal.process_images(
                        images, question=question, config=cfg, on_event=write_ev)
                except multimodal.ImageError as e:
                    write_ev({"type": "error", "error": str(e)})
                    return
                call_messages = multimodal.inject_into_messages(
                    messages, mm_info.get("context") or "")
            agent_graph.run_chat(call_messages, tool_specs, registry,
                                 on_event=write_ev, config=cfg, context=context,
                                 engine=engine)
        except llm_agent.LLMError as e:
            write_ev({"type": "error", "error": str(e)})
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception as e:
            traceback.print_exc()
            write_ev({"type": "error", "error": "服务端错误：%s" % e})

    # ---------- 路由 ----------
    def do_GET(self):
        path = self.path.split("?")[0]
        try:
            if path == "/api/bootstrap":
                catalog = dataset_catalog()
                db_file = rel_name(DB_FILE)
                first = (next((d for d in catalog if d["file"] == db_file), None)
                         or (catalog[0] if catalog else None))
                teams = first["teamList"] if first else []
                home = "曼城" if "曼城" in teams else (teams[0] if teams else "")
                away = "阿森纳" if "阿森纳" in teams else next(
                    (t for t in teams if t != home), "")
                self.send_json({
                    "datasets": catalog,
                    "defaults": {
                        "dataFile": first["file"] if first else "",
                        "home": home, "away": away,
                        "neutral": False,
                        "homeAdj": 1.0, "awayAdj": 1.0,
                        "homeAttAdj": 1.0, "homeDefAdj": 1.0,
                        "awayAttAdj": 1.0, "awayDefAdj": 1.0,
                        "halfLife": 120, "ridge": 0.16,
                        "maxTests": 50,
                    },
                })
                return
            if path == "/api/datasets":
                self.send_json({"datasets": dataset_catalog()})
                return
            if path == "/api/leagues":
                self.send_json({"cfg": load_league_cfg(),
                                "defaults": DEFAULT_LEAGUE_STRENGTH,
                                "guess": LEAGUE_GUESS})
                return
            if path == "/api/health":
                qs = parse_qs(urlparse(self.path).query)
                self.send_json(data_health((qs.get("file") or [""])[0]))
                return
            if path == "/api/experts":
                self.send_json(experts_status())
                return
            if path == "/api/intel":
                qs = parse_qs(urlparse(self.path).query)
                home = (qs.get("home") or [""])[0]
                away = (qs.get("away") or [""])[0]
                force = (qs.get("refresh") or [""])[0] in ("1", "true", "yes")
                try:
                    out = intel_mod.intel(home, away, refresh=force)
                except ValueError as e:
                    self.send_error_json(e, 400)
                    return
                self.send_json(out)
                return
            if path == "/api/fixtures":
                # 对阵表：纯手动录入（数据/对阵表.json），不再自动抓取
                try:
                    self.send_json(fixtures_mod.payload())
                except ValueError as e:
                    self.send_error_json(e, 400)
                return
            if path == "/api/players":
                self.send_json({"data": player_stats.load(),
                                "status": player_stats.status()})
                return
            if path == "/api/ai/config":
                cfg_view = llm_agent.public_config()
                cfg_view["stack"] = agent_graph.stack_status()
                self.send_json(cfg_view)
                return
            if path == "/api/ai/status":
                self.send_json(agent_graph.stack_status())
                return
            if path == "/api/ai/prompts":
                qs = parse_qs(urlparse(self.path).query)
                q = (qs.get("q") or [""])[0]
                cat = (qs.get("category") or [""])[0]
                items = prompt_templates.list_templates(category=cat, q=q)
                self.send_json({
                    "query": q, "category": cat, "total": len(items),
                    "items": items,
                    "categories": prompt_templates.list_categories(),
                    "stats": prompt_templates.stats(),
                })
                return
            if path == "/api/ai/glossary":
                qs = parse_qs(urlparse(self.path).query)
                q = (qs.get("q") or [""])[0]
                cat = (qs.get("category") or [""])[0]
                try:
                    limit = int((qs.get("limit") or ["200"])[0])
                except ValueError:
                    limit = 200
                terms = ai_glossary.search_terms(q, category=cat, limit=limit)
                out = {
                    "query": q, "category": cat, "total": len(terms),
                    "items": terms,
                    "categories": ai_glossary.list_categories(),
                    "stats": ai_glossary.stats(),
                }
                term_key = (qs.get("term") or [""])[0].strip()
                if term_key:
                    out["detail"] = ai_glossary.explain_term(term_key)
                self.send_json(out)
                return
            if path == "/api/model/performance":
                qs = parse_qs(urlparse(self.path).query)
                req = {
                    "dataFile": (qs.get("file") or [""])[0],
                    "halfLife": (qs.get("halfLife") or [""])[0],
                    "ridge": (qs.get("ridge") or [""])[0],
                    "maxTests": (qs.get("maxTests") or [""])[0],
                }
                self.send_json(model_performance(req))
                return
            if path in ("/api/model/card", "/api/model/benchmark",
                        "/api/model/drift", "/api/model/registry"):
                if path == "/api/model/registry":
                    self.send_json(model_registry_list())
                    return
                qs = parse_qs(urlparse(self.path).query)
                req = {
                    "dataFile": (qs.get("file") or [""])[0],
                    "halfLife": (qs.get("halfLife") or [""])[0],
                    "ridge": (qs.get("ridge") or [""])[0],
                    "maxTests": (qs.get("maxTests") or [""])[0],
                }
                if path == "/api/model/card":
                    self.send_json(model_card(req))
                elif path == "/api/model/benchmark":
                    self.send_json(model_benchmark(req))
                else:
                    self.send_json(model_drift(req))
                return
            if path == "/api/kb/status":
                self.send_json(knowledge_base.status())
                return
            if path == "/api/kb/docs":
                self.send_json({"docs": knowledge_base.list_docs(),
                                "status": knowledge_base.status(light=True)})
                return
            if path == "/api/kb/doc":
                qs = parse_qs(urlparse(self.path).query)
                doc_id = (qs.get("id") or [""])[0]
                self.send_json(knowledge_base.get_doc(doc_id))
                return
            if path == "/api/kb/search":
                qs = parse_qs(urlparse(self.path).query)
                q = (qs.get("q") or [""])[0]
                try:
                    k = int((qs.get("k") or ["5"])[0])
                except ValueError:
                    k = 5
                hits = knowledge_base.search(q, top_k=k) if q.strip() else []
                out = [{"id": h["id"], "doc": h["doc"], "title": h["title"],
                        "heading": h["heading"], "score": h["score"],
                        "snippet": h["snippet"]} for h in hits]
                self.send_json({"query": q, "count": len(out), "hits": out})
                return
            if path == "/api/logos":
                # 队徽：已解析的 中文队名→FotMob id；缺失的触发后台增量解析
                try:
                    ds0 = load_dataset(DB_FILE)
                    team_logos.resolve_missing(list(ds0["info"].get("teamList") or []))
                except Exception:
                    pass
                self.send_json({"logos": team_logos.get_all(),
                                "status": team_logos.status()})
                return
            if path == "/api/preview":
                qs = parse_qs(urlparse(self.path).query)
                ds = load_dataset(resolve_data((qs.get("file") or [""])[0]))
                ms = ds["matches"]
                try:
                    limit = int((qs.get("limit") or ["80"])[0])
                except ValueError:
                    limit = 80
                rows = [{"date": m["date"].isoformat(), "home": m["home"],
                         "away": m["away"], "hg": m["hg"], "ag": m["ag"],
                         "ht": ("%d-%d" % (m["ht"][0], m["ht"][1])) if m.get("ht") else ""}
                        for m in (ms if limit <= 0 else ms[-limit:])]
                self.send_json({"file": ds["info"]["file"],
                                "total": len(ms), "rows": list(reversed(rows))})
                return
            self.serve_static(path)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except ValueError as e:
            self.send_error_json(e, 400)
        except Exception as e:
            traceback.print_exc()
            self.send_error_json(e, 500)

    def do_POST(self):
        path = self.path.split("?")[0]
        try:
            req = self.read_json()
            if path == "/api/ai/chat":
                self._ai_chat(req)
                return
            if path == "/api/ai/config":
                saved = llm_agent.save_config(req)
                saved["stack"] = agent_graph.stack_status()
                self.send_json(saved)
            elif path == "/api/ai/test":
                self.send_json(llm_agent.test_connection(req))
            elif path == "/api/ai/prompts/preview":
                tid = str(req.get("id") or req.get("template") or "").strip()
                if not tid:
                    raise ValueError("缺少模板 id")
                tpl = prompt_templates.get_template(tid)
                merged = dict(tpl.get("sample") or {})
                raw_vars = req.get("variables")
                if isinstance(raw_vars, dict):
                    for k, v in raw_vars.items():
                        merged[str(k)] = "" if v is None else str(v)
                rendered = prompt_templates.render(tid, merged)
                self.send_json({
                    "id": tpl["id"], "name": tpl["name"],
                    "version": tpl["version"], "category": tpl["category"],
                    "categoryLabel": tpl["categoryLabel"],
                    "variables": tpl["variables"], "content": rendered,
                    "chars": len(rendered),
                    "estimatedTokens": prompt_templates.estimate_tokens(rendered),
                })
            elif path == "/api/ai/langchain/rag":
                q = str(req.get("question") or req.get("q") or "").strip()
                if not q:
                    raise ValueError("缺少问题（question）")
                ctx = req.get("context")
                self.send_json(langchain_bridge.rag_qa(
                    q, context=None if ctx is None else str(ctx)))
            elif path == "/api/kb/add":
                out = knowledge_base.upsert_doc(req.get("title"), req.get("content"),
                                                doc_id=req.get("id"))
                out["status"] = knowledge_base.status(light=True)
                self.send_json(out)
            elif path == "/api/kb/delete":
                out = knowledge_base.delete_doc(req.get("id"))
                out["status"] = knowledge_base.status(light=True)
                self.send_json(out)
            elif path == "/api/kb/rebuild":
                self.send_json(knowledge_base.rebuild())
            elif path == "/api/analyze":
                self.send_json(analyze(req))
            elif path == "/api/backtest":
                self.send_json(run_backtest(req))
            elif path == "/api/model/benchmark":
                self.send_json(model_benchmark(req))
            elif path == "/api/model/card":
                self.send_json(model_card(req))
            elif path == "/api/model/drift":
                self.send_json(model_drift(req))
            elif path == "/api/model/registry":
                self.send_json(model_registry_register(req))
            elif path == "/api/model/registry/champion":
                self.send_json(model_registry_champion(req))
            elif path == "/api/model/registry/delete":
                self.send_json(model_registry_delete(req))
            elif path == "/api/upload":
                self.send_json({"dataset": save_upload(req.get("name"), req.get("data") or "")})
            elif path == "/api/manual/save":
                self.send_json({"dataset": save_manual(req)})
            elif path == "/api/team":
                self.send_json(team_detail(req))
            elif path == "/api/compare":
                self.send_json(compare_teams(req))
            elif path == "/api/team/add":
                self.send_json(add_team_batch(req))
            elif path == "/api/team/match":
                self.send_json(update_team_match(req))
            elif path == "/api/match/add":
                self.send_json(add_match(req))
            elif path == "/api/team/merge":
                self.send_json(merge_team_names(req))
            elif path == "/api/team/rename":
                self.send_json(rename_team(req))
            elif path == "/api/team/league":
                self.send_json(set_team_league(req))
            elif path == "/api/dataset/delete":
                self.send_json(delete_dataset(req))
            elif path == "/api/health/cleanup":
                self.send_json(archive_backups(req.get("keep")))
            elif path == "/api/teammap":
                self.send_json(intel_mod.save_mapping(req.get("cn"), req.get("en")))
            elif path == "/api/tune":
                self.send_json(tune_request(req))
            elif path == "/api/leagues/save":
                self.send_json(league_save(req))
            elif path == "/api/leagues/guess":
                self.send_json(league_guess(req))
            elif path == "/api/leagues/fit":
                self.send_json(league_fit(req))
            elif path == "/api/experts/train":
                self.send_json(train_experts(req))
            elif path == "/api/standings":
                self.send_json(standings_request(req))
            elif path == "/api/players/refresh":
                self.send_json({"started": player_stats.refresh_async(),
                                "status": player_stats.status()})
            elif path == "/api/fixtures/add":
                row = fixtures_mod.manual_add(req)
                self.send_json({"row": row, "count": len(fixtures_mod.manual_list())})
            elif path == "/api/fixtures/delete":
                self.send_json({"count": fixtures_mod.manual_delete(req.get("id"))})
            elif path == "/api/fixtures/score":
                self.send_json(save_fixture_score(req))
            else:
                self.send_error_json("未知接口：%s" % path, 404)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except (ValueError, KeyError, FileNotFoundError) as e:
            self.send_error_json(e, 400)
        except Exception as e:
            traceback.print_exc()
            self.send_error_json("服务端错误：%s" % e, 500)


def main():
    port = DEFAULT_PORT
    auto_open = True
    for arg in sys.argv[1:]:
        if arg in ("--no-open", "-n"):
            auto_open = False
        elif arg.isdigit():
            port = int(arg)

    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    try:                             # 缩短 GIL 切换间隔，长计算时其它请求更易穿插
        sys.setswitchinterval(0.002)
    except Exception:
        pass

    ensure_db()                      # 首次启动：旧数据源合并成唯一数据库

    def _prewarm():
        # 知识库 RAG 索引 + AI 栈（langgraph / autogen）后台预热，避免首个请求卡顿
        for fn in (lambda: knowledge_base.status(light=True),
                   autogen_agents.prewarm,
                   langchain_bridge.prewarm,
                   multimodal.status,
                   agent_graph.stack_status):
            try:
                fn()
            except Exception:
                pass

    try:
        threading.Thread(target=_prewarm, daemon=True).start()
    except Exception:
        pass
    player_stats.start_scheduler()   # 球员榜：每天 00:05 自动爬取，启动时缺数据就补抓
    try:                             # 队徽：启动后台补全缺失的 FotMob id（不阻塞启动）
        ds0 = load_dataset(DB_FILE)
        teams0 = ds0["info"].get("teamList") or []
        team_logos.resolve_missing(list(teams0))
    except Exception:
        traceback.print_exc()

    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    srv.daemon_threads = True        # 退出时不等待长请求线程，避免 Ctrl+C 卡住
    url = "http://127.0.0.1:%d" % port
    print("=" * 60)
    print("  足球分析控制台已启动")
    print("  %s" % url)
    print("  数据目录：%s" % BASE_DIR)
    print("  Ctrl+C 停止")
    print("=" * 60)
    if auto_open:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
