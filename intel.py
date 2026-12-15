# -*- coding: utf-8 -*-
"""
=====================================================================
赛前情报 · FotMob 数据通道
---------------------------------------------------------------------
从 FotMob（fotmob.com，英文名）抓取赛前情报：
  - 预计首发（lineupType=predicted）/ 官方首发（standard）
  - 伤停/停赛名单（unavailability.type / expectedReturn / seasonRating）
  - 球场 / 裁判 / 上座（matchFacts.infoBox，随阵容页一起缓存）
  - 比赛状态 / 红牌 / 点球等比赛内事件（matchFacts.events，仅提示：赛前模型不包含）
  - 球员赛季评分 → 位置分组 → 对位评分
  - 折算成「赛前修正」建议系数（att/def），由前端确认后应用

零第三方依赖：urllib 抓页面 → 解析内嵌 __NEXT_DATA__ JSON。
懂球帝等站点对脚本请求有 WAF 拦截（实测 403/567），FotMob 稳定可达，
队名走「数据/队名对照.json」（中文 → 英文，用户可改）。

抓取失败一律抛 ValueError，由接口层转成可读提示，绝不影响分析主流程。
网络层带指数退避重试（限流时等更久并轮换 UA）；成功的球队页 /
阵容页 / 整份情报会落盘到 数据/情报缓存/，实时抓取失败时自动回退
最近的缓存并在结果里标注 stale，保证「有时候抓不到」也能继续用。
=====================================================================
"""

import json
import math
import os
import re
import threading
import time
import urllib.parse as uparse
import urllib.request as ureq
from concurrent.futures import ThreadPoolExecutor

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MAP_FILE = os.path.join(BASE_DIR, "数据", "队名对照.json")

TIMEOUT = 15                   # 搜索接口很快；比赛页单独用 TIMEOUT_PAGE
TIMEOUT_PAGE = 40              # 比赛/球队页 1.8MB，慢时容易超时
CACHE_TTL = 300                 # 阵容临场会变，缓存 5 分钟
CACHE_DIR = os.path.join(BASE_DIR, "数据", "情报缓存")
DISK_TTL_TEAM = 6 * 3600        # 球队页落盘缓存：赛程/名单变化慢
DISK_TTL_LU = 2 * 3600          # 阵容页落盘缓存
STALE_MAX = 14 * 24 * 3600      # 实时失败时最多回退 14 天前的整份情报
_LOCK = threading.Lock()
_CACHE = {}                     # key -> (ts, data)

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}
# 重试时轮换的备选 UA（偶尔被 WAF 盯上时换身份能绕过）
_UA_ALT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
           "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# 内置队名对照（中文 → FotMob 英文名）；文件里同名的键优先
DEFAULT_MAP = {
    # 英超 / 英冠
    "曼城": "Manchester City", "阿森纳": "Arsenal", "利物浦": "Liverpool",
    "切尔西": "Chelsea", "曼联": "Manchester United", "托特纳姆热刺": "Tottenham",
    "纽卡斯尔联": "Newcastle United", "阿斯顿维拉": "Aston Villa", "埃弗顿": "Everton",
    "富勒姆": "Fulham", "布莱顿": "Brighton", "布伦特福德": "Brentford",
    "水晶宫": "Crystal Palace", "诺丁汉森林": "Nottingham Forest", "狼队": "Wolverhampton",
    "西汉姆": "West Ham", "伯恩茅斯": "Bournemouth", "伯恩利": "Burnley",
    "利兹联": "Leeds United", "桑德兰": "Sunderland", "伊普斯维奇": "Ipswich Town",
    "莱斯特": "Leicester City", "南安普顿": "Southampton", "沃特福德": "Watford",
    "米德尔斯堡": "Middlesbrough", "谢菲联": "Sheffield United", "考文垂": "Coventry City",
    "诺维奇": "Norwich City", "赫尔城": "Hull City",
    # 西甲
    "皇家马德里": "Real Madrid", "巴塞罗那": "Barcelona", "马德里竞技": "Atlético Madrid",
    "塞维利亚": "Sevilla", "比利亚雷亚尔": "Villarreal", "皇家社会": "Real Sociedad",
    "皇家贝蒂斯": "Real Betis", "瓦伦西亚": "Valencia", "塞尔塔": "Celta Vigo",
    "赫塔菲": "Getafe", "阿拉维斯": "Alavés", "巴列卡诺": "Rayo Vallecano",
    "莱万特": "Levante", "埃尔切": "Elche", "西班牙人": "Espanyol",
    "奥萨苏纳": "Osasuna", "马拉加": "Málaga", "拉科鲁尼亚": "Deportivo La Coruña",
    "桑坦德竞技": "Racing Santander",
    # 意甲
    "AC米兰": "AC Milan", "国际米兰": "Inter Milan", "尤文图斯": "Juventus",
    "罗马": "Roma", "拉齐奥": "Lazio", "那不勒斯": "Napoli", "佛罗伦萨": "Fiorentina",
    "亚特兰大": "Atalanta", "乌迪内斯": "Udinese", "卡利亚里": "Cagliari",
    "热那亚": "Genoa", "都灵": "Torino", "莱切": "Lecce", "萨索洛": "Sassuolo",
    "蒙扎": "Monza", "帕尔马": "Parma", "科莫": "Como", "克勒莫纳": "Cremonese",
    "威尼斯": "Venezia", "博洛尼亚": "Bologna", "维罗纳": "Hellas Verona",
    "弗洛西诺内": "Frosinone",
    # 德甲
    "拜仁慕尼黑": "Bayern München", "多特蒙德": "Borussia Dortmund",
    "勒沃库森": "Bayer Leverkusen", "莱比锡红牛": "RB Leipzig",
    "法兰克福": "Eintracht Frankfurt", "斯图加特": "VfB Stuttgart",
    "弗赖堡": "SC Freiburg", "门兴格拉德巴赫": "Borussia Mönchengladbach",
    "美因茨": "Mainz 05", "科隆": "1. FC Köln", "云达不莱梅": "Werder Bremen",
    "柏林联合": "Union Berlin", "奥格斯堡": "FC Augsburg", "霍芬海姆": "TSG Hoffenheim",
    "沙尔克04": "Schalke 04", "汉堡": "Hamburger SV", "柏林赫塔": "Hertha BSC",
    "埃尔弗斯贝格": "SV Elversberg", "德累斯顿": "Dynamo Dresden",
    "马格德堡": "1. FC Magdeburg", "帕德博恩": "SC Paderborn", "埃森": "Rot-Weiss Essen",
    # 法甲
    "巴黎圣日耳曼": "Paris Saint-Germain", "巴黎FC": "Paris FC", "马赛": "Marseille",
    "里昂": "Lyon", "摩纳哥": "Monaco", "尼斯": "Nice", "雷恩": "Rennes",
    "朗斯": "Lens", "里尔": "Lille", "图卢兹": "Toulouse", "布雷斯特": "Brest",
    "斯特拉斯堡": "Strasbourg", "昂热": "Angers", "洛里昂": "Lorient",
    "勒阿弗尔": "Le Havre", "欧塞尔": "Auxerre", "特鲁瓦": "Troyes", "勒芒": "Le Mans",
    # 荷甲 / 葡超
    "埃因霍温": "PSV", "费耶诺德": "Feyenoord", "阿贾克斯": "Ajax",
    "特温特": "Twente", "海伦芬": "Heerenveen", "奈梅亨": "NEC Nijmegen",
    "威廉二世": "Willem II",
    "波尔图": "Porto", "本菲卡": "Benfica", "葡萄牙体育": "Sporting CP",
    "莫雷拉人": "Moreirense", "马德拉航线": "Marítimo", "托里什人联合": "Torreense",
    # 土超 / 比甲 / 奥甲 / 苏超
    "加拉塔萨雷": "Galatasaray", "贝西克塔斯": "Beşiktaş", "费内巴切": "Fenerbahçe",
    "萨姆松体育": "Samsunspor", "里泽体育": "Çaykur Rizespor",
    "圣吉罗斯联合": "Union Saint-Gilloise", "安德莱赫特": "Anderlecht",
    "布鲁日": "Club Brugge", "林茨": "LASK", "萨尔茨堡红牛": "Red Bull Salzburg",
    "凯尔特人": "Celtic",
    # 捷克 / 丹麦
    "布拉格斯巴达": "Sparta Prague", "布拉格斯拉维亚": "Slavia Prague",
    "比尔森胜利": "Viktoria Plzeň", "桑德捷斯基": "Sønderjyske",
    # 挪超
    "博德闪耀": "Bodø/Glimt", "维京": "Viking", "罗森博格": "Rosenborg",
    "莫尔德": "Molde", "布兰": "Brann", "萨普斯堡": "Sarpsborg 08",
    "特罗姆瑟": "Tromsø", "腓特烈斯塔": "Fredrikstad", "克里斯蒂安松": "Kristiansund",
    "利勒斯特罗姆": "Lillestrøm", "桑讷菲尤尔": "Sandefjord", "汉坎": "HamKam",
    "奥勒松": "Aalesund", "瓦勒伦加": "Vålerenga", "斯达": "Start",
    # 乌超 / 克罗地亚 / 斯洛伐克 / 阿塞拜疆 / 希腊 / 以色列 / 保加利亚 / 波兰 / 斯洛文尼亚 / 匈牙利 / 亚美尼亚
    "顿涅茨克矿工": "Shakhtar Donetsk", "萨格勒布迪那摩": "Dinamo Zagreb",
    "布拉迪斯拉发斯洛万": "Slovan Bratislava",
    "萨巴巴库": "Sabah", "济拉": "Zira", "萨姆加耶特": "Sumqayit",
    "雅典AEK": "AEK Athens", "奥林匹克亚斯": "Olympiacos",
    "莱瓦贾科斯": "Levadiakos", "OFI克里特": "OFI Crete",
    "贝尔谢巴工人": "Hapoel Be'er Sheva", "索菲亚列夫斯基": "Levski Sofia",
    "雅盖隆": "Jagiellonia", "波兹南莱赫": "Lech Poznań", "采列": "Celje",
    "费伦兹瓦罗斯": "Ferencváros", "阿拉拉特亚美尼亚": "Ararat-Armenia",
    "AEL": "AEL Limassol", "SBV": "Excelsior", "Sestao": "Sestao River",
    "乌尼奥山": "União de Leiria",
}

# FotMob 的 usualPlayingPositionId：0 门将 / 1 后卫 / 2 中场 / 3 前锋
POS_GROUP = {0: "gk", 1: "def", 2: "mid", 3: "att"}
POS_LABEL = {"gk": "门将", "def": "后卫", "mid": "中场", "att": "前锋"}
# squad 页的分组标题 → 位置组
SQUAD_GROUP = {"keepers": "gk", "defenders": "def",
               "midfielders": "mid", "attackers": "att"}
POS_ID = {"gk": 0, "def": 1, "mid": 2, "att": 3}
# 常规首发估算：按 1-4-4-2 逐位置取能力分最高的
SQUAD_NEED = {"gk": 1, "def": 4, "mid": 4, "att": 2}
# 缺阵影响：评分高于 6.9 的球员才计入，按 (评分-6.9)×0.45 折算
MISS_BASE = 6.9
MISS_K = 0.45


# ---------------------------------------------------------------------
# 基础抓取
# ---------------------------------------------------------------------
def _fetch(url, timeout=None):
    """抓 URL 文本；失败自动重试两次（退避 + 轮换 UA），限流时等更久。"""
    last = None
    for i in range(3):
        try:
            headers = dict(_HEADERS)
            if i:
                headers["User-Agent"] = _UA_ALT
            req = ureq.Request(url, headers=headers)
            with ureq.urlopen(req, timeout=timeout or TIMEOUT) as r:
                return r.read().decode("utf-8", "ignore")
        except Exception as e:   # 超时/连接重置/5xx/限流都值得再试
            last = e
            if i < 2:
                code = getattr(e, "code", None)
                # 403/429 是限流信号，等久一点；普通网络错误快速重试
                time.sleep(3.0 if code in (403, 429) else (1.0 if i == 0 else 2.5))
    code = getattr(last, "code", None)
    if code in (403, 429):
        hint = "FotMob 限流（HTTP %s），建议约 30 秒后再试" % code
    else:
        hint = "网络超时或 FotMob 拒绝请求，已自动重试 3 次"
    raise ValueError("抓取失败（%s）：%s" % (hint, str(last)[:80]))


def _next_data(url, timeout=None):
    txt = _fetch(url, timeout=timeout or TIMEOUT_PAGE)
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', txt, re.S)
    if not m:
        raise ValueError("FotMob 页面结构变化，解析不到内嵌数据（稍后重试或手动录入）")
    return json.loads(m.group(1))


def _cache_get(key):
    with _LOCK:
        hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < CACHE_TTL:
        return hit[1]
    return None


def _cache_put(key, data):
    with _LOCK:
        if len(_CACHE) > 64:
            _CACHE.clear()
        _CACHE[key] = (time.time(), data)


def _disk_path(key):
    safe = re.sub(r'[\\/:*?"<>|\s]+', "_", key)
    return os.path.join(CACHE_DIR, safe + ".json")


def _disk_put(key, data):
    """把缓存写盘（原子替换）；落盘只是兜底，失败静默不影响主流程。"""
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        path = _disk_path(key)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"ts": time.time(), "data": data}, f, ensure_ascii=False)
        os.replace(tmp, path)
        _disk_prune()
    except OSError:
        pass


def _disk_get(key, max_age):
    """读盘上缓存，返回 (ts, data)；不存在或过期返回 None。"""
    try:
        with open(_disk_path(key), "r", encoding="utf-8") as f:
            box = json.load(f)
        ts = float(box.get("ts") or 0)
        if ts and time.time() - ts <= max_age:
            return ts, box.get("data")
    except (OSError, ValueError, TypeError):
        pass
    return None


def _disk_prune(limit=400):
    """缓存文件过多时删最旧的，避免目录无限增长。"""
    try:
        names = [os.path.join(CACHE_DIR, n) for n in os.listdir(CACHE_DIR)
                 if n.endswith(".json")]
        if len(names) <= limit:
            return
        names.sort(key=os.path.getmtime)
        for p in names[:len(names) - limit]:
            os.remove(p)
    except OSError:
        pass


def suggest(term):
    """FotMob 搜索建议：球队与比赛两类（缓存 5 分钟）。"""
    term = str(term or "").strip()
    key = "sug:" + term.lower()
    cached = _cache_get(key)
    if cached:
        return cached
    url = ("https://apigw.fotmob.com/searchapi/suggest?term=%s&lang=en"
           % uparse.quote(term))
    try:
        d = json.loads(_fetch(url))
    except json.JSONDecodeError:
        raise ValueError("FotMob 搜索接口返回异常（可能被限流），请稍后重试")
    teams, matches = [], []
    for g in d.get("teamSuggest") or []:
        for o in g.get("options") or []:
            p = o.get("payload") or {}
            name = str(o.get("text") or "").split("|")[0].strip()
            if p.get("id") and name:
                teams.append({"id": str(p["id"]), "name": name,
                              "league": p.get("leagueName") or ""})
    for g in d.get("matchSuggest") or []:
        for o in g.get("options") or []:
            p = o.get("payload") or {}
            if not p.get("id"):
                continue
            matches.append({
                "id": str(p["id"]), "home": p.get("homeName") or "",
                "away": p.get("awayName") or "",
                "homeId": str(p.get("homeTeamId") or ""),
                "awayId": str(p.get("awayTeamId") or ""),
                "date": p.get("matchDate") or "", "league": p.get("leagueName") or "",
                "status": p.get("statusId"),
            })
    out = {"teams": teams, "matches": matches}
    _cache_put(key, out)
    return out


def _senior(teams):
    """去掉女足/青年队/二队，返回第一个正式队。"""
    bad = ("(W)", " U21", " U19", " U23", " U20", " U18", " II", " B")
    good = [t for t in teams if not any(b in t["name"] for b in bad)]
    return (good or teams or [None])[0]


def team_lookup(en_name):
    """按英文名找 FotMob 球队；搜不到返回 None。"""
    ts = suggest(en_name).get("teams") or []
    return _senior(ts)


# ---------------------------------------------------------------------
# 队名对照：内置表 + 数据/队名对照.json（用户可改）
# ---------------------------------------------------------------------
def load_map():
    m = dict(DEFAULT_MAP)
    try:
        with open(MAP_FILE, "r", encoding="utf-8-sig") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            for k, v in raw.items():
                k, v = str(k or "").strip(), str(v or "").strip()
                if k and v:
                    m[k] = v
    except FileNotFoundError:
        pass
    except Exception:
        pass
    return m


def dump_map(mapping):
    os.makedirs(os.path.dirname(MAP_FILE), exist_ok=True)
    with open(MAP_FILE, "w", encoding="utf-8") as f:
        json.dump(mapping, f, ensure_ascii=False, indent=2, sort_keys=True)


def save_mapping(cn, en):
    """校验英文名可搜到后写入队名对照.json，返回官方名。"""
    cn = str(cn or "").strip()[:24]
    en = str(en or "").strip()[:60]
    if not cn or not en:
        raise ValueError("队名和英文名都不能为空")
    hit = team_lookup(en)
    if not hit:
        raise ValueError("FotMob 搜不到「%s」，换个英文写法试试" % en)
    user = {}
    try:
        with open(MAP_FILE, "r", encoding="utf-8-sig") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            user = raw
    except Exception:
        pass
    user[cn] = hit["name"]
    dump_map(user)
    return {"cn": cn, "en": hit["name"], "id": hit["id"]}


def _map_entry(cn, m=None):
    """映射表取出 (英文名, FotMob id)。值形如 "Nacional|10214"；
    不带 | 时 id 为空，仍按名字搜索（老映射完全兼容）。"""
    m = m if m is not None else load_map()
    v = m.get(str(cn or "").strip())
    if not v:
        return None, None
    name, _, tid = str(v).partition("|")
    name, tid = name.strip(), tid.strip()
    return (name or None), (tid if tid.isdigit() else None)


def resolve_team(cn):
    """中文队名 → FotMob 英文名。映射表优先；没有映射时用中文搜索兜底。

    返回 (en_name, auto)：auto=True 表示是搜索自动识别的，用户应核对。
    """
    cn = str(cn or "").strip()
    if not cn:
        raise ValueError("球队名不能为空")
    name, _ = _map_entry(cn)
    if name:
        return name, False
    # 兜底：FotMob 也支持部分中文检索，取第一个正式队
    try:
        ts = suggest(cn).get("teams") or []
    except Exception:
        ts = []
    hit = _senior(ts)
    if hit:
        return hit["name"], True
    raise ValueError("队名对照里没有「%s」：请绑定它的 FotMob 英文名（例如 \"Manchester City\"）" % cn)


# ---------------------------------------------------------------------
# 比赛定位与阵容解析
# ---------------------------------------------------------------------
def _now_utc():
    return time.time()


def _match_ts(iso):
    """'2026-12-12T17:30:00Z'（可带毫秒）→ epoch 秒；解析失败返回 0。"""
    try:
        return (time.mktime(time.strptime(str(iso)[:19], "%Y-%m-%dT%H:%M:%S"))
                - time.timezone)
    except (TypeError, ValueError):
        return 0.0


def _walk_first(obj, key, depth=0):
    """在嵌套 dict/list 里找第一个名为 key 的值。"""
    if depth > 14:
        return None
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            r = _walk_first(v, key, depth + 1)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj[:12]:
            r = _walk_first(v, key, depth + 1)
            if r is not None:
                return r
    return None


def team_page(team_id):
    """球队页 → 全部赛程 + 全队名单（缓存 5 分钟）。

    返回 {"fixtures": [{id, opponent, isHome, ts, date, finished, league}],
          "squad": {gk: [...], def: [...], mid: [...], att: [...]}}
    赛程按时间升序。squad 每项：name/rating/value/goals/assists/age/injured。
    """
    team_id = str(team_id or "")
    if not team_id:
        return {"fixtures": [], "squad": {}}
    key = "team:" + team_id
    cached = _cache_get(key)
    if cached:
        return cached
    hit = _disk_get(key, DISK_TTL_TEAM)
    if hit:                      # 重启服务/内存缓存失效时，先吃盘上缓存
        _cache_put(key, hit[1])
        return hit[1]
    url = "https://www.fotmob.com/teams/%s/overview" % team_id
    d = _next_data(url)
    pp = (d.get("props") or {}).get("pageProps") or {}
    node = (pp.get("fallback") or {}).get("team-" + team_id) or {}
    if not node:
        node = _walk_first(pp, "team-" + team_id) or {}
    # ---- 全部赛程 ----
    fx = (((node.get("fixtures") or {}).get("allFixtures") or {})
          .get("fixtures")) or []
    out = []
    for x in fx:
        st = x.get("status") or {}
        utc = st.get("utcTime") or ""
        out.append({
            "id": str(x.get("id") or ""),
            "opponent": (x.get("opponent") or {}).get("name") or "",
            "isHome": str((x.get("home") or {}).get("id") or "") == team_id,
            "ts": _match_ts(utc), "date": utc,
            "finished": bool(st.get("finished")),
            "league": (x.get("tournament") or {}).get("name") or "",
        })
    out.sort(key=lambda m: m["ts"])
    # ---- 全队名单：赛季评分 + 伤停 + 身价 ----
    squad = {"gk": [], "def": [], "mid": [], "att": []}
    for grp in ((node.get("squad") or {}).get("squad") or []):
        g = SQUAD_GROUP.get(grp.get("title"))
        if not g:
            continue
        for p in grp.get("members") or []:
            inj = p.get("injury") or {}
            squad[g].append({
                "name": p.get("name") or "",
                "rating": p.get("rating"),
                "value": p.get("transferValue"),
                "goals": p.get("goals") or 0,
                "assists": p.get("assists") or 0,
                "age": p.get("age"),
                "injured": bool(p.get("injured")),
                "injury_ret": inj.get("expectedReturn") or "",
            })
    data = {"fixtures": out, "squad": squad}
    _cache_put(key, data)
    _disk_put(key, data)
    return data


def find_match(home_en, away_en, home_team=None, away_team=None):
    """用球队页完整赛程找这对对阵：优先最近的未来场，否则最近的历史场。

    主队赛程里找不到时（杯赛/跨国赛事偶尔只出现在客队页），
    再用客队赛程找一遍，并翻转主客标记。
    """
    hit = home_team or team_lookup(home_en)
    if not hit:
        raise ValueError("FotMob 搜不到球队「%s」" % home_en)
    cands = [m for m in team_page(hit["id"])["fixtures"]
             if _same(m["opponent"], away_en) and m["id"]]
    if not cands and (away_team or {}).get("id"):
        cands = []
        for m in team_page(away_team["id"])["fixtures"]:
            if _same(m["opponent"], home_en) and m["id"]:
                mm = dict(m)
                mm["isHome"] = not m["isHome"]   # 客队页视角 → 翻转主客
                cands.append(mm)
    if not cands:
        raise ValueError("FotMob 赛程里找不到「%s vs %s」" % (home_en, away_en))
    now = _now_utc()
    future = [m for m in cands if not m["finished"] and m["ts"] > now - 3 * 3600]
    m = future[0] if future else cands[-1]
    return {
        "id": m["id"], "home": home_en, "away": away_en,
        "date": m["date"], "league": m["league"],
        "isFuture": m["ts"] > now,
        "homeIsHome": m["isHome"],
    }


def _info_box_from(content):
    """从比赛页 content.matchFacts.infoBox 提取球场 / 裁判信息（没有返回 None）。"""
    ib = ((content.get("matchFacts") or {}).get("infoBox") or {})
    st = ib.get("Stadium") or {}
    rf = ib.get("Referee") or {}
    out = {
        "stadium": st.get("name") or "", "city": st.get("city") or "",
        "country": st.get("country") or "", "capacity": st.get("capacity"),
        "surface": st.get("surface") or "",
        "referee": str(rf.get("text") or "").strip(),
        "attendance": ib.get("Attendance"),
    }
    return out if (out["stadium"] or out["referee"]) else None


def _match_events_from(pp):
    """从比赛页提取比赛状态与红牌 / 点球事件（赛前模型不包含，仅作提示）。

    FotMob 的 matchFacts.events.events 里：红牌 = type "Card" + card "Red" /
    "YellowRed"；点球进球 = type "Goal" + goalDescription "Penalty"；
    射失点球 = type "MissedPenalty"。点球大战（PenaltyShootout）不在这里处理。
    """
    gen = pp.get("general") or {}
    content = pp.get("content") or {}
    raw = (((content.get("matchFacts") or {}).get("events") or {})
           .get("events") or [])
    events = []
    for e in raw:
        typ = str(e.get("type") or "")
        card = str(e.get("card") or "")
        gd = str(e.get("goalDescription") or "")
        side = "home" if e.get("isHome") is True else ("away" if e.get("isHome") is False else "")
        name = str(e.get("nameStr") or (e.get("player") or {}).get("name") or "").strip()
        minute = e.get("time")
        if typ == "Card" and "red" in card.lower():
            label = "两黄变一红" if "yellow" in card.lower() else "红牌"
            events.append({"time": minute, "kind": "red", "label": label,
                           "side": side, "player": name})
        elif typ == "Goal" and "penalty" in gd.lower():
            events.append({"time": minute, "kind": "pen", "label": "点球进球",
                           "side": side, "player": name})
        elif typ == "MissedPenalty":
            events.append({"time": minute, "kind": "pen_miss", "label": "点球未进",
                           "side": side, "player": name})
    events.sort(key=lambda x: (x["time"] if isinstance(x["time"], (int, float)) else 999))

    def cnt(kind, side=None):
        return sum(1 for x in events if x["kind"] == kind and (side is None or x["side"] == side))

    started = bool(gen.get("started"))
    finished = bool(gen.get("finished"))
    return {
        "started": started, "finished": finished,
        "live": started and not finished,
        "events": events,
        "counts": {
            "redHome": cnt("red", "home"), "redAway": cnt("red", "away"),
            "penHome": cnt("pen", "home"), "penAway": cnt("pen", "away"),
            "penMissHome": cnt("pen_miss", "home"),
            "penMissAway": cnt("pen_miss", "away"),
        },
    }


def _venue_for(match_id):
    """球场/裁判信息（随阵容页一起缓存，只读不单独发请求；没有返回 None）。"""
    key = "ib:" + str(match_id)
    cached = _cache_get(key)
    if cached is not None:
        return cached
    hit = _disk_get(key, 7 * 24 * 3600)
    if hit:
        _cache_put(key, hit[1])
        return hit[1]
    return None


def _events_for(match_id):
    """比赛状态与红牌 / 点球事件（随比赛页抓取一起缓存；没有返回 None）。"""
    key = "ev:" + str(match_id)
    cached = _cache_get(key)
    if cached is not None:
        return cached
    hit = _disk_get(key, 7 * 24 * 3600)
    if hit:
        _cache_put(key, hit[1])
        return hit[1]
    return None


def fetch_lineup(match_id, force=False):
    """抓比赛页 → 内嵌 lineup（预计首发 / 伤停名单），缓存 10 分钟。

    force=True 跳过内存/磁盘缓存强制重抓：官方首发公布后点「重新获取」
    必须能拿到最新阵容，否则会被 2 小时的盘上缓存挡住。
    抓页面的同时把 infoBox 里的球场/裁判信息、比赛状态与红牌 / 点球
    事件一并缓存（不影响阵容解析）。
    """
    key = "lu:" + str(match_id)
    if not force:
        cached = _cache_get(key)
        if cached:
            return cached
        if _cache_get("nl:" + str(match_id)):   # 刚抓过且无阵容，别重复抓同一页
            raise ValueError("这场还没有可用阵容（FotMob 未发布预计首发），"
                             "一般开赛前几小时才更新")
        hit = _disk_get(key, DISK_TTL_LU)
        if hit:                      # 重启服务/内存缓存失效时，先吃盘上缓存
            _cache_put(key, hit[1])
            return hit[1]
    url = "https://www.fotmob.com/match/%s" % str(match_id)
    d = _next_data(url)
    pp = (d.get("props") or {}).get("pageProps") or {}
    content = pp.get("content") or {}
    lu = content.get("lineup") or {}
    # 球场/裁判先于阵容检查缓存：首发还没发布（走 squad 兜底）时场地信息也拿得到
    ib = _info_box_from(content)
    if ib:
        _cache_put("ib:" + str(match_id), ib)
        _disk_put("ib:" + str(match_id), ib)
    ev = _match_events_from(pp)
    _cache_put("ev:" + str(match_id), ev)
    _disk_put("ev:" + str(match_id), ev)
    if not (lu.get("homeTeam") or {}).get("starters"):
        _cache_put("nl:" + str(match_id), True)
        raise ValueError("这场还没有可用阵容（FotMob 未发布预计首发），"
                         "一般开赛前几小时才更新")
    _cache_put(key, lu)
    _disk_put(key, lu)
    return lu


def _same(a, b):
    a = (a or "").strip().lower()
    b = (b or "").strip().lower()
    return bool(a and b) and (a == b or a in b or b in a)


def _block_for(lu, team_en):
    """从 lineup 里取出某队的阵容块（主客都可能）。"""
    for side in ("homeTeam", "awayTeam"):
        b = lu.get(side) or {}
        if _same(b.get("name"), team_en):
            return b
    return None


def recent_block(team_en, team_id=None):
    """兜底：用球队页 squad 组「常规首发 11 人」画像（含当前伤停）。

    比抓已结束比赛页快得多（球队页已缓存），且评分是赛季口径、伤停是当前状态。
    """
    try:
        tid = team_id or (team_lookup(team_en) or {}).get("id")
        if not tid:
            return None, None
        data = team_page(tid)
    except Exception:
        return None, None
    mem = data.get("squad") or {}
    starters, absent = [], []
    for g, n in SQUAD_NEED.items():
        pool = []
        for m in mem.get(g) or []:
            fake = {
                "name": m["name"], "age": m["age"],
                "usualPlayingPositionId": POS_ID[g],
                "marketValue": m["value"],
                "performance": {"seasonRating": m["rating"],
                                "seasonGoals": m["goals"],
                                "seasonAssists": m["assists"]},
            }
            if m["injured"]:
                absent.append({
                    "name": m["name"], "marketValue": m["value"],
                    "unavailability": {"type": "injury",
                                       "expectedReturn": m["injury_ret"]},
                })
                continue
            pool.append(fake)
        pool.sort(key=lambda p: (_score(p) or 0), reverse=True)
        starters += pool[:n]
    if len(starters) < 9:
        return None, None
    return ({"name": team_en, "formation": "常规首发",
             "starters": starters, "unavailable": absent}, None)


# ---------------------------------------------------------------------
# 对位评分与修正系数
# ---------------------------------------------------------------------
def _rating(p):
    """球员赛季评分（只在预计首发/官方首发页面里有）；无效返回 None。"""
    try:
        r = float((p.get("performance") or {}).get("seasonRating"))
    except (TypeError, ValueError):
        return None
    return r if 3.0 < r <= 10.0 else None


def _score(p):
    """球员能力分：优先赛季评分；没有时用身价对数折算。

    已结束比赛的页面只有「本场评分」（波动太大，不可用作基线），
    但 marketValue 两边都有，与球员水平强相关，适合做稳定兜底。
    """
    r = _rating(p)
    if r is not None:
        return r
    try:
        mv = float(p.get("marketValue") or 0)
    except (TypeError, ValueError):
        return None
    if mv < 1e5:
        return None
    return max(5.8, min(7.8, 1.35 + 0.72 * math.log10(mv)))


def _avg(v):
    return (sum(v) / len(v)) if v else None


def _profile(block):
    """单队阵容概况：分组均分、弱环、伤停损失、关键球员。

    basis = "rating"：用赛季评分；"value"：评分缺失时用身价折算的估算分。
    """
    groups = {"gk": [], "def": [], "mid": [], "att": []}
    starters = []
    weak = 0
    n_rating = 0
    for p in block.get("starters") or []:
        g = POS_GROUP.get(p.get("usualPlayingPositionId"))
        r = _rating(p)
        s = _score(p)
        perf = p.get("performance") or {}
        if r is not None:
            n_rating += 1
        if s is None or s < 6.6:
            weak += 1
        if g and s is not None:
            groups[g].append(s)
        starters.append({
            "name": p.get("name") or "", "group": g or "?",
            "pos": POS_LABEL.get(g, "?"), "rating": s,
            "goals": perf.get("seasonGoals", 0),
            "assists": perf.get("seasonAssists", 0),
            "age": p.get("age"),
        })
    basis = "rating" if n_rating >= 8 else "value"
    avg = {g: _avg(v) for g, v in groups.items()}
    all_rated = [r for g in groups.values() for r in g]
    # 攻防两端的代表分：锋线权重更高
    attack = None
    if avg["att"] is not None or avg["mid"] is not None:
        attack = (2 * (avg["att"] or avg["mid"]) + (avg["mid"] or avg["att"])) / 3
    defense = None
    if avg["def"] is not None or avg["gk"] is not None:
        defense = (2 * (avg["def"] or avg["gk"]) + (avg["gk"] or avg["def"])) / 3
    # 伤停：只有能力分高于基准的球员计入损失，单队上限 5%
    loss = 0.0
    absent = []
    for p in block.get("unavailable") or []:
        s = _score(p)
        un = p.get("unavailability") or {}
        item = {"name": p.get("name") or "", "type": un.get("type") or "",
                "return": un.get("expectedReturn") or "", "rating": s}
        if s is not None and s > MISS_BASE:
            loss += (s - MISS_BASE) * MISS_K
            item["key"] = True
        absent.append(item)
    loss = min(loss, 0.05)
    top = max((s for s in starters if s["rating"]), key=lambda s: s["rating"], default=None)
    return {
        "name": block.get("name") or "",
        "formation": block.get("formation") or "",
        "basis": basis,
        "avg": _avg(all_rated),
        "attack": attack, "defense": defense,
        "groups": avg, "weak": weak, "loss": loss,
        "absent": absent, "starters": starters,
        "top": top,
        "age": block.get("averageStarterAge"),
        "value": block.get("totalStarterMarketValue"),
    }


def _coef(edge):
    """对位差 → 单个乘数（夹在 0.90~1.10，滑块范围之内）。"""
    return max(0.90, min(1.10, 1.0 + edge))


def _advice(home, away):
    """把两队画像折算成四个赛前修正系数。

    主队进球 λ = homeAttAdj × awayDefAdj，因此两个系数各承担
    一半的「主队进攻 vs 客队防守」对位差，避免平方放大。
    兜底画像（basis=value）信息量弱，幅度乘 0.75。
    """
    scale = 1.0 if (home["basis"] == "rating" and away["basis"] == "rating") else 0.75
    edges = {}
    if home["attack"] is not None and away["defense"] is not None:
        edges["home"] = (home["attack"] - away["defense"]) * 0.06 * scale
    if away["attack"] is not None and home["defense"] is not None:
        edges["away"] = (away["attack"] - home["defense"]) * 0.06 * scale
    # 缺阵不对称：自己伤停拉低自己的进攻，对方伤停抬高自己的进球
    eh = edges.get("home", 0.0) - home["loss"] * 0.6 + away["loss"] * 0.6
    ea = edges.get("away", 0.0) - away["loss"] * 0.6 + home["loss"] * 0.6
    eh = max(-0.14, min(0.14, eh))
    ea = max(-0.14, min(0.14, ea))
    return {
        "homeAttAdj": round(_coef(eh * 0.5), 2),
        "awayDefAdj": round(_coef(eh * 0.5), 2),
        "awayAttAdj": round(_coef(ea * 0.5), 2),
        "homeDefAdj": round(_coef(ea * 0.5), 2),
        "edgeHome": round(eh, 3), "edgeAway": round(ea, 3),
    }


def _intel_build(home_cn, away_cn, refresh=False):
    """抓取并组装一份完整情报（无缓存逻辑）；refresh=True 强制重抓阵容页。"""
    home_en, auto_h = resolve_team(home_cn)
    away_en, auto_a = resolve_team(away_cn)
    # 映射里固定了 FotMob id 的队直接短路搜索（同名队歧义时也靠它）
    _, home_tid = _map_entry(home_cn)
    _, away_tid = _map_entry(away_cn)

    def lookup_by(en, tid):
        if tid:
            return {"id": str(tid), "name": en}
        return team_lookup(en)

    # 两队搜索并行：映射表命中时省掉两次网络往返
    with ThreadPoolExecutor(max_workers=2) as ex:
        th = ex.submit(lookup_by, home_en, home_tid)
        ta = ex.submit(lookup_by, away_en, away_tid)
        ht = th.result()
        at = ta.result()
    # 两队球队页并行预取：后面找赛程和 squad 兜底都要用，冷启动能省一整个页面等待
    with ThreadPoolExecutor(max_workers=2) as ex:
        fh = ex.submit(team_page, (ht or {}).get("id") or "")
        fa = ex.submit(team_page, (at or {}).get("id") or "")
        fh.result()
        fa.result()
    match = find_match(home_en, away_en, ht, at)
    # 开赛前后 4 小时内强制刷新比赛页：拿最新阵容，也拿红牌 / 点球事件
    now = _now_utc()
    ts = _match_ts(match.get("date") or "")
    live_window = bool(ts) and (ts - 15 * 60 <= now <= ts + 4 * 3600)
    fallback = None
    try:
        lu = fetch_lineup(match["id"], force=refresh or live_window)
        home_block = _block_for(lu, home_en)
        away_block = _block_for(lu, away_en)
        if not home_block or not away_block:
            raise ValueError("阵容与对阵不匹配")
        lineup_type = lu.get("lineupType") or ""
    except ValueError:
        # 本场阵容未发布：用球队页 squad 组「常规首发」画像兜底（球队页已缓存）
        with ThreadPoolExecutor(max_workers=2) as ex:
            fh = ex.submit(recent_block, home_en, (ht or {}).get("id"))
            fa = ex.submit(recent_block, away_en, (at or {}).get("id"))
            home_block, _ = fh.result()
            away_block, _ = fa.result()
        if not home_block or not away_block:
            raise ValueError("本场预计首发未发布（一般赛前 1~2 天更新），"
                             "球队阵容页也没取到可用球员")
        lineup_type = "squad"
        fallback = {"home": "", "away": ""}

    hp = _profile(home_block)
    ap = _profile(away_block)
    adv = _advice(hp, ap)
    return {
        "suggest": adv,
        "match": {
            "id": match["id"], "home": match.get("home"), "away": match.get("away"),
            "date": match.get("date"), "league": match.get("league"),
            "isFuture": match.get("isFuture"),
            "lineupType": lineup_type, "fallback": fallback,
        },
        "home": hp, "away": ap,
        "venue": _venue_for(match["id"]),
        "events": _events_for(match["id"]),
        "mapped": {
            "home": {"cn": home_cn, "en": home_en, "auto": auto_h},
            "away": {"cn": away_cn, "en": away_en, "auto": auto_a},
        },
    }


def intel(home_cn, away_cn, refresh=False):
    """主入口：赛前情报 + 对位评分 + 建议系数。

    内存缓存 5 分钟；refresh=True 强制绕过缓存重抓（含阵容页 2 小时盘上
    缓存，确保「重新获取」能拿到最新发布的官方首发）。实时抓取失败时
    回退 数据/情报缓存 里的最近整份结果，并在 cache.stale 标注。
    """
    home_cn = str(home_cn or "").strip()
    away_cn = str(away_cn or "").strip()
    if not home_cn or not away_cn or home_cn == away_cn:
        raise ValueError("需要两支不同的球队")
    key = "intel:%s|%s" % (home_cn, away_cn)
    if not refresh:
        cached = _cache_get(key)
        if cached:
            return cached
    try:
        data = _intel_build(home_cn, away_cn, refresh)
    except Exception:
        hit = _disk_get(key, STALE_MAX)
        if not hit:
            raise
        data = dict(hit[1])
        data["cache"] = {
            "stale": True,
            "cachedAt": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(hit[0])),
        }
        _cache_put(key, data)      # 5 分钟内不重复打 FotMob
        return data
    data["cache"] = {
        "stale": False,
        "cachedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    _cache_put(key, data)
    _disk_put(key, data)
    return data

