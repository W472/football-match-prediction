# -*- coding: utf-8 -*-
"""
=====================================================================
赛前情报 · ESPN 公共数据接口通道
---------------------------------------------------------------------
从 ESPN 公开的 soccer API（无密钥、无需登录）抓取赛前情报：
  - 对阵定位：核心 API 球队日程（单次 350 天窗口）+ 赛季赛程兜底
  - 常规首发：本场已公布/已赛用比赛摘要真实首发；赛前未发布时取最近
    1~2 场已赛比赛的真实首发（lineupType=squad），再不行按球队名单估算
  - 伤停名单：球队名单 injuries + status；英超额外叠加 FPL 公共接口的
    伤病 / 停赛 / 存疑 / 回避条款数据（ESPN 足球接口该字段常年为空）
  - 球员数据：赛季出场 / 进球 / 助攻 / 扑救等 → 估算能力分（basis=stats）
  - 球场 / 裁判 / 上座（比赛摘要 gameInfo）
  - 比赛状态 / 红牌 / 点球等比赛内事件（keyEvents，仅提示）
  - 折算成「赛前修正」建议系数（att/def），由前端确认后应用

零第三方依赖：urllib 请求 JSON 接口。队名走「数据/队名对照.json」
（中文 → 英文|FotMob id|ESPN id，用户可改；后两段可留空）。
FotMob 的搜索建议接口仅保留给队徽解析（team_logos.py）使用。

抓取失败一律抛 ValueError，由接口层转成可读提示，绝不影响分析主流程。
各接口结果落盘到 数据/情报缓存/，实时抓取失败时自动回退最近的缓存，
整份情报回退时在结果里标注 stale。
=====================================================================
"""

import datetime
import gzip
import io
import json
import os
import re
import threading
import time
import unicodedata
import urllib.parse as uparse
import urllib.request as ureq
from concurrent.futures import ThreadPoolExecutor

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MAP_FILE = os.path.join(BASE_DIR, "数据", "队名对照.json")
LEAGUE_FILE = os.path.join(BASE_DIR, "数据", "联赛配置.json")
CACHE_DIR = os.path.join(BASE_DIR, "数据", "情报缓存")

ESPN_SITE = "https://site.web.api.espn.com/apis/site/v2/sports/soccer"
ESPN_CORE = "https://sports.core.api.espn.com/v2/sports/soccer"
ESPN_SEARCH = "https://site.web.api.espn.com/apis/search/v2"

CACHE_TTL = 300                  # 整份情报内存缓存：临场阵容会变，5 分钟
STALE_MAX = 14 * 24 * 3600       # 实时失败时最多回退 14 天前的整份情报
DISK_TTL_ROSTER = 6 * 3600       # 球队名单落盘缓存：赛季数据变化慢
DISK_TTL_SCHED = 6 * 3600        # 赛程 / 常规首发落盘缓存
DISK_TTL_SUMMARY = 2 * 3600      # 比赛摘要落盘缓存
DISK_TTL_EVENTS = 6 * 3600       # 球队跨赛事事件列表落盘缓存
DISK_TTL_LOOKUP = 7 * 24 * 3600  # 队名 → ESPN 球队 / 联赛球队列表落盘缓存
FPL_URL = "https://fantasy.premierleague.com/api/bootstrap-static/"
DISK_TTL_FPL = 6 * 3600          # 英超 FPL 伤停数据落盘缓存
_LOCK = threading.Lock()
_CACHE = {}                      # key -> (ts, data)
_FETCH_LOCAL = threading.local() # 线程内截止时间（整份情报总时限）
INTEL_BUDGET = 35.0              # 整份情报抓取总预算（秒），超时走缓存回退或明确报错

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept": "application/json,text/plain,*/*",
    "Accept-Encoding": "gzip",
    "Accept-Language": "en-US,en;q=0.9",
}
# 重试时轮换的备选 UA
_UA_ALT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
           "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# 内置队名对照（中文 → 英文名）；文件里同名的键优先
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
    # 南非
    "马姆洛迪日落": "Mamelodi Sundowns", "马姆洛迪": "Mamelodi Sundowns",
    "马梅洛迪日落": "Mamelodi Sundowns", "马梅洛迪": "Mamelodi Sundowns",
}

POS_LABEL = {"gk": "门将", "def": "后卫", "mid": "中场", "att": "前锋"}
# 常规首发估算：按 1-4-4-2 逐位置取能力分最高的
SQUAD_NEED = {"gk": 1, "def": 4, "mid": 4, "att": 2}
# 缺阵影响：评分高于 6.9 的球员才计入，按 (评分-6.9)×0.45 折算
MISS_BASE = 6.9
MISS_K = 0.45


# ---------------------------------------------------------------------
# 基础抓取与缓存
# ---------------------------------------------------------------------
def _deadline_left():
    """当前线程剩余的抓取时间预算（秒）；无预算限制返回 None。"""
    dl = getattr(_FETCH_LOCAL, "deadline", None)
    if dl is None:
        return None
    return dl - time.time()


def _submit(ex, fn, *args, **kwargs):
    """提交线程池任务并继承当前线程的截止时间，避免子线程无限重试。"""
    dl = getattr(_FETCH_LOCAL, "deadline", None)
    if dl is None:
        return ex.submit(fn, *args, **kwargs)

    def run():
        _FETCH_LOCAL.deadline = dl
        try:
            return fn(*args, **kwargs)
        finally:
            _FETCH_LOCAL.__dict__.pop("deadline", None)

    return ex.submit(run)


def _fetch(url, timeout=20):
    """抓 URL 文本；失败自动重试（退避 + 轮换 UA），404 立即返回。

    若当前线程设置了整体截止时间（intel() 总预算），每次尝试与退避都
    受剩余预算约束，避免多个慢接口串联把请求拖到几十秒甚至无穷。
    """
    last = None
    for i in range(3):
        left = _deadline_left()
        if left is not None:
            if left <= 0.05:
                raise ValueError("抓取失败（赛前情报抓取超时，已提前中止）：%s" % url[:100])
            timeout = min(timeout, max(0.05, left))
        try:
            headers = dict(_HEADERS)
            if i % 2:
                headers["User-Agent"] = _UA_ALT
            req = ureq.Request(url, headers=headers)
            with ureq.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                enc = str(r.headers.get("Content-Encoding") or "").lower()
                if "gzip" in enc:
                    raw = gzip.GzipFile(fileobj=io.BytesIO(raw)).read()
                return raw.decode("utf-8", "ignore")
        except Exception as e:
            last = e
            code = getattr(e, "code", None)
            if code == 404:
                break
            if i < 2:
                wait = 1.2 if code in (403, 429) else (0.5 if i == 0 else 1.2)
                left = _deadline_left()
                if left is not None:
                    if left <= 0.1:
                        break
                    wait = min(wait, max(0.05, left - 0.05))
                time.sleep(wait)
    code = getattr(last, "code", None)
    left = _deadline_left()
    if left is not None and left <= 0.05:
        hint = "赛前情报抓取超时（已用尽整体抓取时限）"
    elif code in (403, 429):
        hint = "数据接口限流（HTTP %s），建议约 30 秒后再试" % code
    elif code == 404:
        hint = "数据源没有这项数据（HTTP 404）"
    else:
        hint = "网络超时或数据源拒绝请求，已自动重试 3 次"
    raise ValueError("抓取失败（%s）：%s" % (hint, str(last)[:80]))


def _get_json(url, timeout=20):
    txt = _fetch(url, timeout=timeout)
    try:
        return json.loads(txt)
    except (ValueError, TypeError):
        raise ValueError("数据接口返回异常（可能被限流），请稍后重试")


def _cache_get(key, ttl=None):
    with _LOCK:
        hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < (ttl if ttl is not None else CACHE_TTL):
        return hit[1]
    return None


def _cache_put(key, data):
    with _LOCK:
        if len(_CACHE) > 128:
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


def _disk_prune(limit=900):
    """缓存文件过多时删最旧的，避免目录无限增长；整份情报回退缓存不参与淘汰。"""
    try:
        names = [os.path.join(CACHE_DIR, n) for n in os.listdir(CACHE_DIR)
                 if n.endswith(".json") and not n.startswith("intel_")]
        if len(names) <= limit:
            return
        names.sort(key=os.path.getmtime)
        for p in names[:len(names) - limit]:
            os.remove(p)
    except OSError:
        pass


def suggest(term):
    """FotMob 搜索建议（队徽解析 team_logos.py 仍在用；缓存 5 分钟）。"""
    term = str(term or "").strip()
    key = "sug:" + term.lower()
    cached = _cache_get(key)
    if cached:
        return cached
    url = ("https://apigw.fotmob.com/searchapi/suggest?term=%s&lang=en"
           % uparse.quote(term))
    try:
        d = json.loads(_fetch(url, timeout=10))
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


# ---------------------------------------------------------------------
# 队名对照：内置表 + 数据/队名对照.json（用户可改）
# 值格式：English|FotMobId|ESPNId（后两段可为空，老的两段格式兼容）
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


def _map_parts(cn, m=None):
    """解析映射值，返回 (英文名, FotMob id, ESPN id)。"""
    m = m if m is not None else load_map()
    v = m.get(str(cn or "").strip())
    if not v:
        return None, None, None
    parts = [x.strip() for x in str(v).split("|")]
    name = parts[0] if parts and parts[0] else None
    fm_id = parts[1] if len(parts) > 1 and parts[1].isdigit() else None
    espn_id = parts[2] if len(parts) > 2 and parts[2].isdigit() else None
    return name, fm_id, espn_id


def _map_entry(cn, m=None):
    """映射表取出 (英文名, FotMob id)（team_logos.py 仍依赖此签名）。"""
    name, fm_id, _ = _map_parts(cn, m)
    return name, fm_id


def _map_espn_id(cn, m=None):
    return _map_parts(cn, m)[2]


# ---------------------------------------------------------------------
# 中文队名 → 联赛 → ESPN 联赛 slug（用于搜索消歧与名单接口路径）
# ---------------------------------------------------------------------
LEAGUE_SLUG = {
    "英超": "eng.1", "西甲": "esp.1", "意甲": "ita.1", "德甲": "ger.1", "法甲": "fra.1",
    "荷甲": "ned.1", "葡超": "por.1", "土超": "tur.1", "比甲": "bel.1", "奥甲": "aut.1",
    "苏超": "sco.1", "瑞士超": "sui.1", "希超": "gre.1", "捷甲": "cze.1", "丹超": "den.1",
    "挪超": "nor.1", "乌超": "ukr.1", "塞超": "srb.1", "斯洛伐克超": "svk.1",
    "阿塞拜疆超": "aze.1", "南非超": "rsa.1",
}


def _league_cfg_cached():
    """数据/联赛配置.json 的 teams（中文 → 联赛），缓存 60 秒。"""
    cached = _cache_get("lgcfg", 60)
    if cached is not None:
        return cached
    teams = {}
    try:
        with open(LEAGUE_FILE, "r", encoding="utf-8-sig") as f:
            raw = json.load(f)
        teams = raw.get("teams") or {}
        if not isinstance(teams, dict):
            teams = {}
    except Exception:
        teams = {}
    _cache_put("lgcfg", teams)
    return teams


def _hint_slug(cn):
    lg = _league_cfg_cached().get(str(cn or "").strip())
    return LEAGUE_SLUG.get(lg) if lg else None


# ---------------------------------------------------------------------
# ESPN 队名搜索与消歧
# ---------------------------------------------------------------------
# 实测 ESPN 搜索的别名/异名（小写原文 → 候选查询词，命中后按可信查询计分）
_ALIAS = {
    "inter milan": ["Internazionale"],
    "rennes": ["Stade Rennais"],
    "1. fc köln": ["Cologne"],
    "1. fc koln": ["Cologne"],
    "koln": ["Cologne"],
    "fc copenhagen": ["København"],
    "red bull salzburg": ["RB Salzburg", "Salzburg"],
    "hamburger sv": ["Hamburg SV", "Hamburg"],
    "hertha bsc": ["Hertha Berlin"],
    "hamkam": ["Hamarkameratene"],
    "deportivo la coruña": ["Deportivo La Coruna", "Deportivo"],
    "sabah": ["Sabah FK"],
    "araz pfk": ["Araz"],
    "amed sportif": ["Amed SFK"],
    "willem ii": ["Willem II"],
    "nîmes": ["Nimes"],
}
# 不同语言写法 → ESPN 使用的英文写法
_EXONYM = {
    "münchen": "munich", "munchen": "munich", "københavn": "kobenhavn",
    "nîmes": "nimes", "málaga": "malaga",
}
# 俱乐部前后缀等泛化词，匹配时权重低、可省略
_GENERIC = {
    "fc", "sc", "sv", "vfb", "vfl", "tsg", "fsv", "ssv", "ac", "as", "afc",
    "cf", "cd", "ca", "cl", "club", "de", "do", "calcio", "cp", "sl", "sd",
    "ud", "rcd", "ad", "fk", "bk", "sk", "if", "ik", "nk", "hnk", "krc",
    "rsc", "ogc", "aj", "sm", "ea", "ff", "aik", "sad", "pfk", "rb", "the",
    "of", "team",
}
# 过滤女足/青年队/二队（注意不按 "II"/单字母过滤：Willem II 是真实俱乐部）
_BAD_NAME = re.compile(
    r"(women|ladies|feminin|femenino|femminile|frauen|女足|women's|youth|"
    r"juniors?\b|reserves?\b|academy\b|castilla|jong\b|\bu-?\d{2}\b|\bu\d{2}\b)",
    re.I)
_BAD_SLUG_KEYS = ("wchampions", "w.europa", "w.copa", "w.qualifiers",
                  "w.champions", "wwc", "women", "nwsl", "w.knvb", "w.coupe")


def _norm_ascii(s):
    s = unicodedata.normalize("NFKD", str(s or ""))
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    for a, b in (("ø", "o"), ("Ø", "O"), ("æ", "ae"), ("Æ", "AE"),
                 ("ß", "ss"), ("ł", "l"), ("Ł", "L")):
        s = s.replace(a, b)
    return re.sub(r"[^0-9A-Za-z]+", " ", s).strip()


def _tokens(s):
    return [t for t in _norm_ascii(s).lower().split() if len(t) > 1]


def _is_bad_slug(slug):
    s = str(slug or "").lower()
    if not s:
        return False
    if s.endswith(".w.1") or ".w." in s:
        return True
    return any(k in s for k in _BAD_SLUG_KEYS)


def _score_name(q, cand):
    """查询词与候选队名的相似度（0~100）。"""
    qn = " ".join(_tokens(q))
    cn = " ".join(_tokens(cand))
    if not qn or not cn:
        return 0
    if qn == cn:
        return 100
    if qn in cn or cn in qn:
        return 82
    qt, ct = qn.split(), cn.split()
    qs, cs = set(qt), set(ct)
    inter = qs & cs
    if inter:
        cov = len(inter) / len(qs)
        extra = [t for t in (cs - qs) if t not in _GENERIC]
        pen = len(extra) / max(len(cs), 1)
        return max(0.0, 50 + 35 * cov - 45 * pen)
    best = 0.0
    for a in qs:
        if len(a) < 3:
            continue
        for b in cs:
            if len(b) < 3:
                continue
            if b.startswith(a) or a.startswith(b):
                best = max(best, 40 + 20 * min(len(a), len(b)) / max(len(a), len(b)))
    return best


def _espn_search(term):
    """ESPN 搜索球队：只保留足球球队（s:600~t:），过滤女足/青年队。"""
    url = "%s?query=%s&sport=soccer&limit=20" % (ESPN_SEARCH, uparse.quote(term))
    d = _get_json(url, timeout=15)
    teams = []
    for grp in d.get("results") or []:
        if grp.get("type") != "team":
            continue
        for c in grp.get("contents") or []:
            uid = str(c.get("uid") or "")
            m = re.match(r"^s:600~t:(\d+)$", uid)
            if not m:
                continue
            name = str(c.get("displayName") or "").strip()
            slug = str(c.get("defaultLeagueSlug") or "")
            if not name or _BAD_NAME.search(name) or _is_bad_slug(slug):
                continue
            teams.append({"id": m.group(1), "name": name, "slug": slug,
                          "league": str(c.get("subtitle") or "")})
    return teams


def _query_variants(en):
    """生成搜索词变体 [(query, trusted)]：trusted 表示别名/异名查询。"""
    en = str(en or "").strip()
    out = []

    def add(v, trusted):
        v = str(v or "").strip()
        if not v:
            return
        low = v.lower()
        for i, (q, t) in enumerate(out):
            if q.lower() == low:
                if trusted and not t:
                    out[i] = (q, True)
                return
        out.append((v, bool(trusted)))

    add(en, False)
    for v in _ALIAS.get(en.lower(), []):
        add(v, True)
    ex = en
    changed = False
    for a, b in _EXONYM.items():
        if a in ex.lower():
            ex = re.sub(re.escape(a), b, ex, flags=re.I)
            changed = True
    if changed and ex != en:
        add(ex, True)
    na = _norm_ascii(en)
    add(na, False)
    toks = na.split()
    keep = [t for t in toks if t.lower() not in _GENERIC and len(t) > 1]
    if keep and len(keep) < len(toks):
        add(" ".join(keep), False)
    if keep and len(keep) > 1:
        add(keep[0], False)
        add(keep[-1], False)
    return out


def _best_of(pool, hint):
    best = None
    for c in pool:
        sc = c.get("score") or 0
        ranked = sc + (100 if hint and c.get("slug") == hint and sc >= 55 else 0)
        if best is None or ranked > best.get("rank", -1):
            item = dict(c)
            item["rank"] = ranked
            best = item
    return best


def _league_teams(slug):
    """ESPN 联赛球队列表（用于 hint 联赛内消歧兜底；缓存 6h + 7 天）。"""
    slug = str(slug or "").strip()
    if not slug:
        return []
    key = "elt:" + slug
    cached = _cache_get(key, DISK_TTL_LOOKUP)
    if cached is not None:
        return list(cached)
    hit = _disk_get(key, DISK_TTL_LOOKUP)
    if hit is not None:
        _cache_put(key, hit[1])
        return list(hit[1] or [])
    try:
        d = _get_json("%s/%s/teams" % (ESPN_SITE, slug), timeout=20)
    except Exception:
        return []
    out = []
    for grp in d.get("sports") or []:
        for lg in grp.get("leagues") or []:
            for t in lg.get("teams") or []:
                tm = t.get("team") or {}
                tid = str(tm.get("id") or "").strip()
                name = str(tm.get("displayName") or "").strip()
                if tid and name:
                    out.append({"id": tid, "name": name, "slug": slug,
                                "league": str(lg.get("name") or "")})
    if out:
        _cache_put(key, out)
        _disk_put(key, out)
    return out


def _team_detail(tid):
    """ESPN 球队详情 → {id, name, slug, league}（slug 从 defaultLeague.links 提取）。"""
    tid = str(tid or "").strip()
    if not tid or not tid.isdigit():
        return None
    key = "etd:" + tid
    cached = _cache_get(key, DISK_TTL_LOOKUP)
    if cached is not None:
        return dict(cached) if cached else None
    hit = _disk_get(key, DISK_TTL_LOOKUP)
    if hit is not None:
        _cache_put(key, hit[1])
        return dict(hit[1]) if hit[1] else None
    try:
        d = _get_json("%s/all/teams/%s" % (ESPN_SITE, tid), timeout=20)
    except Exception:
        return None
    team = d.get("team") or {}
    name = str(team.get("displayName") or "").strip()
    dlg = team.get("defaultLeague") or {}
    slug = ""
    for link in dlg.get("links") or []:
        m = re.search(r"/league/_/name/([^/?#]+)", str(link.get("href") or ""))
        if m:
            slug = m.group(1)
            break
    if not slug:
        for link in team.get("links") or []:
            m = re.search(r"/league/_/name/([^/?#]+)", str(link.get("href") or ""))
            if m:
                slug = m.group(1)
                break
    if not slug:
        slug = str(team.get("defaultLeagueSlug") or "")
    out = {"id": tid, "name": name, "slug": slug,
           "league": str(dlg.get("name") or "")}
    if name or slug:
        _cache_put(key, out)
        _disk_put(key, out)
    return out


def team_lookup(en, hint=None):
    """按英文名找 ESPN 球队；hint 为联赛 slug（如 eng.1），用于消歧。

    返回 {id, name, slug, league, score}，搜不到返回 None。多查询变体累计候选，
    每个候选按「原英文名 vs 候选名」和「可信别名查询 vs 候选名」取较高分。
    """
    en = str(en or "").strip()
    if not en:
        return None
    key = "etm:%s|%s" % (en.lower(), hint or "")
    cached = _cache_get(key, DISK_TTL_LOOKUP)
    if cached is not None:
        return dict(cached)
    if _cache_get("etmn:" + key, 1800):
        return None
    hit = _disk_get(key, DISK_TTL_LOOKUP)
    if hit is not None and hit[1]:
        _cache_put(key, hit[1])
        return dict(hit[1])
    pool = {}
    found_any = False
    best = None

    def merge(res, q, trusted):
        nonlocal found_any
        for c in res:
            found_any = True
            cid = c["id"]
            sc = _score_name(en, c["name"])
            if trusted:
                sc = max(sc, _score_name(q, c["name"]))
            prev = pool.get(cid)
            if prev is None:
                item = dict(c)
                item["score"] = sc
                pool[cid] = item
            elif sc > prev["score"]:
                prev["score"] = sc

    for q, trusted in _query_variants(en):
        try:
            res = _espn_search(q)
        except Exception:
            res = []
        merge(res, q, trusted)
        best = _best_of(list(pool.values()), hint)
        if best and best["score"] >= 88:
            break
    if hint and (not best or best["score"] < 55):
        for c in _league_teams(hint):
            found_any = True
            cid = c["id"]
            sc = _score_name(en, c["name"])
            prev = pool.get(cid)
            if prev is None:
                item = dict(c)
                item["score"] = sc
                pool[cid] = item
            elif sc > prev["score"]:
                prev["score"] = sc
        best = _best_of(list(pool.values()), hint)
    if best and best["score"] >= 55:
        out = {"id": best["id"], "name": best["name"],
               "slug": best.get("slug") or "",
               "league": best.get("league") or "",
               "score": round(float(best["score"]), 1)}
        _cache_put(key, out)
        _disk_put(key, out)
        return out
    if found_any:
        _cache_put(key, {})
        _disk_put(key, {})
    else:
        _cache_put("etmn:" + key, True)
    return None


def _team_info(cn, en):
    """解析球队的 ESPN 信息 → {id, name, slug, slugs, league}。"""
    hint = _hint_slug(cn)
    _, _, eid = _map_parts(cn)
    key = "einfo:%s|%s|%s" % (eid or "", str(en).lower(), hint or "")
    cached = _cache_get(key, DISK_TTL_LOOKUP)
    if cached is not None:
        return dict(cached)
    hit = _disk_get(key, DISK_TTL_LOOKUP)
    if hit is not None and hit[1]:
        _cache_put(key, hit[1])
        return dict(hit[1])
    detail = None
    found = None
    if eid:
        detail = _team_detail(eid)
        if detail and detail.get("name"):
            found = {"id": eid, "name": detail["name"],
                     "slug": detail.get("slug") or "",
                     "league": detail.get("league") or ""}
    if not found:
        found = team_lookup(en, hint)
    if not found:
        raise ValueError("队名对照里没有「%s」：ESPN 没搜到英文名「%s」，"
                         "请绑定它的英文名（例如 \"Manchester City\"）" % (cn, en))
    tid = str(found["id"])
    if not detail:
        detail = _team_detail(tid)
    name = (detail or {}).get("name") or found.get("name") or en
    slug = (detail or {}).get("slug") or found.get("slug") or ""
    league = (detail or {}).get("league") or found.get("league") or ""
    slugs = []
    for s in (slug, found.get("slug") or "", hint or ""):
        s = str(s or "").strip()
        if s and s not in slugs:
            slugs.append(s)
    out = {"id": tid, "name": name, "slug": slug, "slugs": slugs, "league": league}
    _cache_put(key, out)
    _disk_put(key, out)
    return out


def resolve_team(cn):
    """中文队名 → 英文名。映射表优先；没有映射时用中文搜索兜底。

    返回 (en_name, auto)：auto=True 表示是搜索自动识别的，用户应核对。
    """
    cn = str(cn or "").strip()
    if not cn:
        raise ValueError("球队名不能为空")
    name, _, _ = _map_parts(cn)
    if name:
        return name, False
    try:
        ts = suggest(cn).get("teams") or []
    except Exception:
        ts = []
    hit = _senior(ts)
    if hit:
        return hit["name"], True
    raise ValueError("队名对照里没有「%s」：请绑定它的英文名（例如 \"Manchester City\"）" % cn)


def save_mapping(cn, en):
    """校验英文名能在 ESPN 搜到后写入队名对照.json（保留原 FotMob id）。"""
    cn = str(cn or "").strip()[:24]
    en = str(en or "").strip()[:60]
    if not cn or not en:
        raise ValueError("队名和英文名都不能为空")
    hit = team_lookup(en, _hint_slug(cn))
    if not hit:
        raise ValueError("ESPN 搜不到「%s」，换个英文写法试试" % en)
    _, fm_id, _ = _map_parts(cn)
    user = {}
    try:
        with open(MAP_FILE, "r", encoding="utf-8-sig") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            user = raw
    except Exception:
        pass
    user[cn] = "%s|%s|%s" % (hit["name"], fm_id or "", hit["id"])
    dump_map(user)
    return {"cn": cn, "en": hit["name"], "id": hit["id"]}


# ---------------------------------------------------------------------
# 时间 / 摘要解析
# ---------------------------------------------------------------------
def _now_utc():
    return time.time()


def _match_ts(iso):
    """ESPN ISO 时间（可无秒、可带毫秒）→ epoch 秒；解析失败返回 0。"""
    s = str(iso or "").strip()
    if not s:
        return 0.0
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.timestamp()
    except (TypeError, ValueError):
        return 0.0


def _score_value(s):
    """ESPN 的比分可能是 dict(displayValue/value) 或字符串 → 整数。"""
    if isinstance(s, dict):
        v = s.get("value", s.get("displayValue"))
        try:
            return int(v)
        except (TypeError, ValueError):
            return None
    if s is None or s == "":
        return None
    try:
        return int(str(s).strip())
    except (TypeError, ValueError):
        return None


def _pos_group(abbr, name=""):
    """ESPN 位置（如 G / CD-L / LB / DM / AM-L / CF-L / F）→ 位置组。"""
    a = str(abbr or "").strip().upper()
    n = str(name or "").strip().lower()
    if a in ("G", "GK") or "goalkeeper" in n or "keeper" in n:
        return "gk"
    if a in ("M", "DM", "CDM", "CM", "AM", "LM", "RM") or a.startswith(
            ("DM", "CDM", "CM", "AM", "LM", "RM")):
        return "mid"
    if "midfielder" in n:
        return "mid"
    if a in ("D", "SW", "CD", "CB", "LB", "RB", "LWB", "RWB") or a.startswith(
            ("CD", "CB", "LB", "RB", "LWB", "RWB")):
        return "def"
    if "defender" in n or "back" in n:
        return "def"
    if a in ("F", "W", "ST", "CF", "LW", "RW", "FW", "SS") or a.startswith(
            ("CF", "ST", "LW", "RW", "FW", "SS")):
        return "att"
    if "forward" in n or "striker" in n or "winger" in n or "attacker" in n:
        return "att"
    if a.startswith("M"):
        return "mid"
    if a.startswith("D"):
        return "def"
    if a.startswith(("F", "W")):
        return "att"
    return None


def _parse_summary(d, eid):
    """ESPN 比赛摘要 → 供情报使用的中性结构。"""
    header = d.get("header") or {}
    comps = header.get("competitions") or []
    comp = comps[0] if comps else {}
    status = ((comp.get("status") or header.get("status") or {})
              .get("type") or {})
    league = (header.get("league") or {}).get("name") or ""
    date = str(comp.get("date") or header.get("date") or "")
    competitors = {}
    for c in comp.get("competitors") or []:
        side = str(c.get("homeAway") or "").lower()
        if side not in ("home", "away"):
            order = str(c.get("order"))
            side = "home" if order == "0" else ("away" if order == "1" else "")
        if not side:
            continue
        tm = c.get("team") or {}
        competitors[side] = {
            "id": str(tm.get("id") or c.get("id") or ""),
            "name": str(tm.get("displayName") or tm.get("name") or ""),
            "score": _score_value(c.get("score")),
            "winner": bool(c.get("winner")),
        }
    # 球场 / 裁判 / 上座
    gi = d.get("gameInfo") or {}
    v = gi.get("venue") or comp.get("venue") or {}
    addr = v.get("address") or {}
    cap = v.get("capacity")
    if isinstance(cap, dict):
        cap = _score_value(cap)
    att = gi.get("attendance")
    if att is None:
        att = comp.get("attendance")
    if isinstance(att, dict):
        att = _score_value(att)
    venue = {
        "stadium": str(v.get("fullName") or v.get("name") or "").strip(),
        "city": str(addr.get("city") or v.get("city") or "").strip(),
        "country": str(addr.get("country") or "").strip(),
        "capacity": cap,
        "surface": str(v.get("surface") or "").strip() if isinstance(v.get("surface"), str) else "",
        "referee": "",
        "attendance": att,
    }
    officials = gi.get("officials") or d.get("officials") or comp.get("officials") or []
    for o in officials:
        pos = o.get("position") or {}
        if str(pos.get("name") or "").strip().lower() == "referee":
            venue["referee"] = str(o.get("fullName") or o.get("displayName") or "").strip()
            break
    # 关键事件：红牌 / 两黄变一红 / 点球进球 / 点球未进（点球大战不处理）
    events = []
    for e in d.get("keyEvents") or []:
        if e.get("shootout"):
            continue
        typ = str((e.get("type") or {}).get("type") or "").lower()
        txt = str(e.get("text") or "")
        low = (typ + " " + txt).lower()
        clock = e.get("clock") or {}
        mm = re.search(r"(\d+)", str(clock.get("displayValue") or ""))
        minute = int(mm.group(1)) if mm else None
        if minute is None and clock.get("value") is not None:
            try:
                minute = int(float(clock.get("value")) // 60)
            except (TypeError, ValueError):
                minute = None
        try:
            order = float(clock.get("value"))
        except (TypeError, ValueError):
            order = (minute * 60.0) if minute is not None else 9999.0
        kind = label = ""
        # 注意先判点球："penalty---scored" 里含子串 "red"（scored）
        if "penalty" in typ or "penalty" in txt.lower():
            if "miss" in low or "saved" in low or "save" in low:
                kind, label = "pen_miss", "点球未进"
            elif "scor" in low or "goal" in low:
                kind, label = "pen", "点球进球"
        elif ("red" in typ or "red card" in low or "yellow-red" in low
              or "yellowred" in typ or "second-yellow" in typ):
            is_second = ("second" in low or "yellow-red" in low
                         or "yellowred" in typ or "second-yellow" in typ)
            kind, label = "red", ("两黄变一红" if is_second else "红牌")
        if not kind:
            continue
        tid = str((e.get("team") or {}).get("id") or "")
        player = ""
        for p in e.get("participants") or []:
            nm = str((p.get("athlete") or {}).get("displayName") or "").strip()
            if nm:
                player = nm
                break
        if not player:
            player = txt.split(" (")[0].strip()
        events.append({"time": minute, "kind": kind, "label": label,
                       "teamId": tid, "player": player, "order": order})
    events.sort(key=lambda x: x.get("order") if x.get("order") is not None else 9999)
    # 阵容（已赛有首发；未开赛通常为空）
    rosters = {}
    for r in d.get("rosters") or []:
        tm = r.get("team") or {}
        tid = str(tm.get("id") or "")
        raw = r.get("roster") or []
        if not tid or not raw:
            continue
        has_flag = any(isinstance(p, dict) and ("starter" in p) for p in raw)
        players = []
        for p in raw:
            if not isinstance(p, dict):
                continue
            ath = p.get("athlete") or {}
            pos = p.get("position") or {}
            abbr = str(pos.get("abbreviation") or "")
            pname = str(pos.get("name") or "")
            grp = _pos_group(abbr, pname)
            try:
                fp = int(p.get("formationPlace"))
            except (TypeError, ValueError):
                fp = None
            if has_flag:
                is_starter = bool(p.get("starter"))
            else:
                is_starter = fp is not None and 1 <= fp <= 11
            players.append({
                "athlete_id": str(ath.get("id") or ""),
                "name": str(ath.get("displayName") or ath.get("shortName") or "").strip(),
                "group": grp or "?",
                "pos_name": pname, "pos_abbr": abbr,
                "starter": is_starter,
                "formationPlace": fp if fp is not None else 99,
            })
        players.sort(key=lambda x: (0 if x["starter"] else 1, x["formationPlace"]))
        rosters[tid] = {
            "team": str(tm.get("displayName") or ""),
            "formation": str(r.get("formation") or ""),
            "starters": [p for p in players if p["starter"]],
            "players": players,
        }
    state = str(status.get("state") or "").lower()
    completed = bool(status.get("completed"))
    return {
        "id": str(eid), "date": date, "league": league,
        "state": state, "completed": completed,
        "statusName": str(status.get("name") or ""),
        "competitors": competitors,
        "venue": venue if (venue["stadium"] or venue["referee"]) else None,
        "events": events, "rosters": rosters,
    }


def _summary(event_id, refresh=False):
    """ESPN 比赛摘要（内存 5 分钟 + 磁盘 2 小时；refresh 强制重抓）。"""
    event_id = str(event_id or "")
    if not event_id:
        raise ValueError("比赛 id 不能为空")
    key = "esum:" + event_id
    if not refresh:
        cached = _cache_get(key, 300)
        if cached is not None:
            return cached
        hit = _disk_get(key, DISK_TTL_SUMMARY)
        if hit is not None and hit[1]:
            _cache_put(key, hit[1])
            return hit[1]
    url = "%s/all/summary?event=%s" % (ESPN_SITE, uparse.quote(event_id))
    d = _get_json(url, timeout=25)
    sm = _parse_summary(d, event_id)
    _cache_put(key, sm)
    _disk_put(key, sm)
    return sm


# ---------------------------------------------------------------------
# 跨赛事赛程（核心 API 分片 + 赛季赛程兜底）与对阵定位
# ---------------------------------------------------------------------
def _core_events(team_id, refresh=False):
    """核心 API 球队跨赛事事件列表（today-240 ~ today+110 单窗口，约 350 天）。

    ESPN 核心接口单次日期跨度上限约 365 天，合并成一次请求比原来 3 个
    179 天分片快得多，也避免慢接口把整体预算拖爆。
    """
    tid = str(team_id or "").strip()
    if not tid.isdigit():
        return []
    key = "eev:" + tid
    if not refresh:
        cached = _cache_get(key, 1800)
        if cached is not None:
            return list(cached)
        hit = _disk_get(key, DISK_TTL_EVENTS)
        if hit is not None and hit[1] is not None:
            _cache_put(key, hit[1])
            return list(hit[1])
    today = datetime.date.today()
    start = today - datetime.timedelta(days=240)
    end = today + datetime.timedelta(days=110)
    dates = "%s-%s" % (start.strftime("%Y%m%d"), end.strftime("%Y%m%d"))
    url = "%s/teams/%s/events?dates=%s&limit=400" % (ESPN_CORE, tid, dates)
    try:
        d = _get_json(url, timeout=20)
    except Exception:
        raise ValueError("ESPN 赛程接口暂时不可用，请稍后重试")
    out, seen = [], set()
    for it in d.get("items") or []:
        ref = str(it.get("$ref") or "")
        m = re.search(r"/leagues/([^/]+)/events/(\d+)", ref)
        if m and m.group(2) not in seen:
            seen.add(m.group(2))
            out.append({"id": m.group(2), "league": m.group(1)})
    _cache_put(key, out)
    _disk_put(key, out)
    return list(out)


def _schedule_events(tid, season=None, refresh=False):
    """ESPN 球队赛季赛程（season 为自然年，缺省为当前赛季）→ [{id,date,completed}]。"""
    tid = str(tid or "").strip()
    if not tid.isdigit():
        return []
    key = "esch:%s:%s" % (tid, season if season else "cur")
    if not refresh:
        cached = _cache_get(key, 1800)
        if cached is not None:
            return list(cached)
        hit = _disk_get(key, DISK_TTL_SCHED)
        if hit is not None and hit[1] is not None:
            _cache_put(key, hit[1])
            return list(hit[1])
    url = "%s/all/teams/%s/schedule" % (ESPN_SITE, tid)
    if season:
        url += "?season=%s" % season
    try:
        d = _get_json(url, timeout=25)
    except Exception:
        return []
    out = []
    for ev in d.get("events") or []:
        eid = str(ev.get("id") or "").strip()
        if not eid:
            continue
        comps = ev.get("competitions") or []
        comp = comps[0] if comps else {}
        st = ((ev.get("status") or comp.get("status") or {}).get("type")) or {}
        name = str(st.get("name") or "").upper()
        state = str(st.get("state") or "").lower()
        completed = (bool(st.get("completed")) or state == "post"
                     or name.startswith("STATUS_FULL_TIME")
                     or name.startswith("STATUS_FINAL"))
        out.append({"id": eid,
                    "date": str(ev.get("date") or comp.get("date") or ""),
                    "completed": completed})
    _cache_put(key, out)
    _disk_put(key, out)
    return list(out)


def _find_event(ht, at, home_en, away_en, refresh=False, ev_h=None, ev_a=None):
    """两队共同参加的比赛 → 取最近的未来场（含进行中），否则最近的历史场。"""
    hid = str((ht or {}).get("id") or "")
    aid = str((at or {}).get("id") or "")
    if not hid or not aid:
        raise ValueError("ESPN 搜不到球队「%s」或「%s」" % (home_en, away_en))
    if ev_h is None or ev_a is None:
        with ThreadPoolExecutor(max_workers=2) as ex:
            fh = _submit(ex, _core_events, hid, refresh) if ev_h is None else None
            fa = _submit(ex, _core_events, aid, refresh) if ev_a is None else None
            if fh is not None:
                try:
                    ev_h = fh.result()
                except Exception:
                    ev_h = []
            if fa is not None:
                try:
                    ev_a = fa.result()
                except Exception:
                    ev_a = []
    ev_h = ev_h or []
    ev_a = ev_a or []
    set_a = {e["id"] for e in ev_a}
    ids = [e["id"] for e in ev_h if e["id"] in set_a]
    if not ids:
        with ThreadPoolExecutor(max_workers=2) as ex:
            fh = _submit(ex, _schedule_events, hid, None, refresh)
            fa = _submit(ex, _schedule_events, aid, None, refresh)
            try:
                sch_h = fh.result()
                sch_a = fa.result()
            except Exception:
                sch_h, sch_a = [], []
        set_a = {e["id"] for e in sch_a}
        ids = [e["id"] for e in sch_h if e["id"] in set_a]
    if not ids:
        raise ValueError("ESPN 赛程里找不到「%s vs %s」" % (home_en, away_en))
    now = _now_utc()
    cands = []
    failed = 0
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {_submit(ex, _summary, eid, refresh): eid for eid in ids[:10]}
        for fu, eid in futs.items():
            try:
                sm = fu.result()
            except Exception:
                failed += 1
                continue
            cs = sm.get("competitors") or {}
            hc = str((cs.get("home") or {}).get("id") or "")
            ac = str((cs.get("away") or {}).get("id") or "")
            if {hc, ac} != {hid, aid}:
                continue
            cands.append(sm)
    if not cands:
        left = _deadline_left()
        if failed and left is not None and left <= 0.2:
            raise ValueError("赛前情报抓取超时（ESPN 比赛详情响应较慢），请稍后重试")
        raise ValueError("ESPN 比赛详情获取失败，请稍后重试")

    def _ts(sm):
        return _match_ts(sm.get("date") or "")

    future = [sm for sm in cands if _ts(sm) > now - 4 * 3600]
    if future:
        sm = min(future, key=_ts)
        is_future = _ts(sm) > now
    else:
        sm = max(cands, key=_ts)
        is_future = False
    cs = sm.get("competitors") or {}
    home_is_home = str((cs.get("home") or {}).get("id") or "") == hid
    return {
        "id": sm["id"], "home": home_en, "away": away_en,
        "date": sm.get("date") or "", "league": sm.get("league") or "",
        "isFuture": is_future, "homeIsHome": home_is_home,
        "summary": sm,
    }


def find_match(home_en, away_en, home_team=None, away_team=None, refresh=False):
    """兼容旧签名：按英文名定位这对对阵（不返回摘要大对象）。"""
    ht = home_team or team_lookup(home_en)
    at = away_team or team_lookup(away_en)
    if not ht:
        raise ValueError("ESPN 搜不到球队「%s」" % home_en)
    if not at:
        raise ValueError("ESPN 搜不到球队「%s」" % away_en)
    m = _find_event(ht, at, home_en, away_en, refresh)
    return {k: m[k] for k in ("id", "home", "away", "date", "league",
                               "isFuture", "homeIsHome")}


# ---------------------------------------------------------------------
# 球队名单（赛季数据 + 伤停）与球员能力估算
# ---------------------------------------------------------------------
def _est_rating(group, st):
    """用赛季出场/进球/助攻/扑救等数据估算球员能力分（6.15~7.85）。"""
    st = st or {}
    apps = st.get("apps") or 0
    if apps <= 0:
        return 6.3
    r = 6.55 + min(0.20, 0.015 * min(apps, 12))
    if group == "gk":
        r += min(0.45, 0.10 * (st.get("saves") or 0) / apps)
        r -= min(0.25, 0.04 * (st.get("conceded") or 0) / apps)
    elif group == "def":
        r += 0.25 * min((st.get("goals") or 0) / apps, 0.3)
        r += 0.20 * min((st.get("assists") or 0) / apps, 0.3)
    elif group == "mid":
        r += 0.55 * min((st.get("goals") or 0) / apps, 0.6)
        r += 0.45 * min((st.get("assists") or 0) / apps, 0.6)
    elif group == "att":
        r += 0.80 * min((st.get("goals") or 0) / apps, 0.9)
        r += 0.40 * min((st.get("assists") or 0) / apps, 0.6)
    return round(max(6.15, min(7.85, r)), 2)


def _injury_info(inj):
    """ESPN injuries[] 项 → {type, return}；无伤停信息返回 None。"""
    if not isinstance(inj, dict):
        return None
    tp = inj.get("type")
    if isinstance(tp, dict):
        tp = tp.get("name") or tp.get("description") or tp.get("id") or ""
    low = ("%s %s" % (str(inj.get("status") or ""), str(tp or ""))).lower()
    if "suspend" in low:
        typ = "suspension"
    elif "doubt" in low:
        typ = "doubtful"
    elif "ill" in low:
        typ = "illness"
    else:
        typ = "injury"
    ret = ""
    for k in ("returnDate", "expectedReturn", "return", "date", "endDate"):
        v = inj.get(k)
        if isinstance(v, str) and v.strip():
            ret = v.strip()[:10]
            break
    return {"type": typ, "return": ret}


def _roster_rec(a):
    """ESPN 名单球员 → 内部记录（赛季数据 + 当前伤停 + 估算分）。"""
    if not isinstance(a, dict):
        return None
    ath_id = str(a.get("id") or "").strip()
    name = str(a.get("displayName") or a.get("shortName") or a.get("fullName") or "").strip()
    if not name:
        return None
    pos = a.get("position") or {}
    abbr = str(pos.get("abbreviation") or "")
    pname = str(pos.get("name") or "")
    group = _pos_group(abbr, pname) or "?"
    st = {"apps": 0, "goals": 0, "assists": 0, "saves": 0, "conceded": 0,
          "yellow": 0, "red": 0, "subIns": 0, "shots": 0, "sot": 0}
    stats = a.get("statistics") or {}
    splits = stats.get("splits") if isinstance(stats, dict) else None
    cats = splits.get("categories") if isinstance(splits, dict) else None
    for cat in cats or []:
        for s in cat.get("stats") or []:
            sn = str(s.get("name") or "").strip()
            try:
                val = int(float(s.get("value")))
            except (TypeError, ValueError):
                continue
            if sn == "appearances":
                st["apps"] = val
            elif sn == "subIns":
                st["subIns"] = val
            elif sn == "yellowCards":
                st["yellow"] = val
            elif sn == "redCards":
                st["red"] = val
            elif sn in ("totalGoals", "goals"):
                st["goals"] = val
            elif sn in ("goalAssists", "assists"):
                st["assists"] = val
            elif sn == "saves":
                st["saves"] = val
            elif sn in ("goalsConceded", "conceded"):
                st["conceded"] = val
            elif sn == "totalShots":
                st["shots"] = val
            elif sn == "shotsOnTarget":
                st["sot"] = val
    inj_list = a.get("injuries") or []
    if not isinstance(inj_list, list):
        inj_list = [inj_list] if inj_list else []
    status = a.get("status")
    status_type = ""
    if isinstance(status, dict):
        status_type = str(status.get("type") or "").lower()
        if not status_type:
            status_type = str(status.get("name") or "").lower()
    elif isinstance(status, str):
        status_type = status.lower()
    injured = bool(inj_list)
    if status_type in {"injured", "injury", "suspended", "suspension", "out",
                      "day-to-day", "doubtful"}:
        injured = True
    injury = _injury_info(inj_list[0]) if inj_list else None
    if injured and not injury:
        injury = {"type": "suspension" if "suspend" in status_type else "injury",
                 "return": ""}
    return {
        "id": ath_id, "name": name, "age": a.get("age"),
        "group": group, "pos_name": pname, "pos_abbr": abbr,
        "jersey": a.get("jersey"),
        "injured": injured,
        "injury": injury if injured else {"type": "", "return": ""},
        "stats": st,
        "estRating": _est_rating(group, st),
    }


def _team_roster(info, refresh=False):
    """ESPN 球队名单 → {athlete_id: rec}（内存 5 分钟 + 磁盘 6 小时）。"""
    tid = str((info or {}).get("id") or "").strip()
    if not tid or not tid.isdigit():
        return {}
    key = "ero:" + tid
    if not refresh:
        cached = _cache_get(key, 300)
        if cached is not None:
            return cached
        hit = _disk_get(key, DISK_TTL_ROSTER)
        if hit is not None and isinstance(hit[1], dict):
            _cache_put(key, hit[1])
            return hit[1]
    slugs = list((info or {}).get("slugs") or []) or ["all"]
    out = {}
    ok = False
    for slug in slugs:
        url = "%s/%s/teams/%s/roster" % (ESPN_SITE, slug, tid)
        try:
            d = _get_json(url, timeout=25)
            ok = True
        except Exception:
            continue
        for a in d.get("athletes") or []:
            # ESPN 部分联赛/球队把运动员按位置分组放在 groups[].items 里
            items = [a]
            if isinstance(a, dict) and not a.get("displayName") and not a.get("fullName") \
                    and isinstance(a.get("items"), list):
                items = a.get("items") or []
            for item in items:
                rec = _roster_rec(item)
                if rec and rec.get("id"):
                    out[rec["id"]] = rec
        if out:
            break
    if ok:
        _cache_put(key, out)
        _disk_put(key, out)
    return out


# ---------------------------------------------------------------------
# 英超伤停补充通道（Fantasy Premier League 公共接口）
# ---------------------------------------------------------------------
# ESPN 足球接口的 injuries 字段常年为空，英超伤停/停赛/存疑用 FPL
# 的 bootstrap-static 补齐（仅当 ESPN 名单拉取成功且属于英超时叠加）。
_MONTH_ABBR = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
# FPL 队名（归一化小写）→ ESPN 常见英文队名
_FPL_TEAM_ALIAS = {
    "man utd": "manchester united", "man city": "manchester city",
    "spurs": "tottenham hotspur", "tottenham": "tottenham hotspur",
    "nott m forest": "nottingham forest",
    "newcastle": "newcastle united",
    "brighton": "brighton hove albion",
    "bournemouth": "afc bournemouth",
    "wolves": "wolverhampton wanderers",
    "leeds": "leeds united",
    "west ham": "west ham united",
}


def _parse_fpl(d):
    """FPL bootstrap-static → 只保留伤停/停赛/存疑/回避球员的紧凑结构。"""
    teams = {}
    for t in (d or {}).get("teams") or []:
        tid = t.get("id")
        if tid is None:
            continue
        teams[str(tid)] = {
            "id": tid,
            "name": str(t.get("name") or "").strip(),
            "short": str(t.get("short_name") or "").strip(),
        }
    pos_group = {1: "gk", 2: "def", 3: "mid", 4: "att"}
    players = []
    for e in (d or {}).get("elements") or []:
        st = str(e.get("status") or "").lower()
        # u = 转会/租借离队，不算伤停；只保留 i 伤 / s 停赛 / d 存疑 / n 回避条款
        if st not in ("i", "s", "d", "n"):
            continue
        full = ("%s %s" % (e.get("first_name") or "", e.get("second_name") or "")).strip()
        players.append({
            "id": e.get("id"),
            "team": str(e.get("team") or ""),
            "name": full,
            "web": str(e.get("web_name") or "").strip(),
            "known": str(e.get("known_name") or "").strip(),
            "status": st,
            "news": str(e.get("news") or "").strip(),
            "chance": e.get("chance_of_playing_next_round"),
            "group": pos_group.get(e.get("element_type"), "?"),
        })
    return {"teams": teams, "players": players}


def _fpl_players(refresh=False):
    """FPL 伤停数据（内存 30 分钟 / 磁盘 6 小时）；失败回退旧缓存或返回 None。"""
    key = "efpl"
    if not refresh:
        cached = _cache_get(key, 1800)
        if cached is not None:
            return cached
        hit = _disk_get(key, DISK_TTL_FPL)
        if hit is not None and isinstance(hit[1], dict):
            _cache_put(key, hit[1])
            return hit[1]
    try:
        raw = _get_json(FPL_URL, timeout=30)
        data = _parse_fpl(raw)
    except Exception:
        hit = _disk_get(key, STALE_MAX)
        return hit[1] if hit is not None and isinstance(hit[1], dict) else None
    _cache_put(key, data)
    _disk_put(key, data)
    return data


def _fpl_status_info(status, news, chance=None):
    """FPL 球员状态 → {type, return, detail}。status: i 伤 / s 停赛 / d 存疑 / n 回避。"""
    st = str(status or "").lower()
    news_s = str(news or "").strip()
    low = news_s.lower()
    if st == "s" or "suspend" in low:
        typ = "suspension"
    elif st == "n" or "ineligible" in low:
        typ = "unavailable"
    elif st == "d" or "doubt" in low:
        typ = "doubtful"
    elif re.search(r"\bill\b|\billness\b", low):
        typ = "illness"
    else:
        typ = "injury"
    detail = news_s.split(" - ")[0].strip() if news_s else ""
    ret = ""
    m = re.search(r"(?:expected back|until)\s+(\d{1,2})\s+([A-Za-z]{3,9})", news_s, re.I)
    if m:
        try:
            dd = int(m.group(1))
            mon = _MONTH_ABBR.get(m.group(2)[:3].lower())
            if mon:
                today = datetime.date.today()
                cand = datetime.date(today.year, mon, min(dd, 28))
                if (cand - today).days < -30:
                    cand = datetime.date(today.year + 1, mon, min(dd, 28))
                ret = cand.strftime("%Y-%m-%d")
        except (TypeError, ValueError):
            pass
    if not ret and chance is not None:
        try:
            ch = int(chance)
            if st == "d" and 0 <= ch < 100:
                ret = "%d%% 出场概率" % ch
        except (TypeError, ValueError):
            pass
    return {"type": typ, "return": ret, "detail": detail}


def _is_epl(info):
    info = info or {}
    for s in list(info.get("slugs") or []) + [info.get("slug")]:
        if str(s or "").strip().lower() == "eng.1":
            return True
    return "premier league" in str(info.get("league") or "").lower()


def _fpl_team_id(fpl, info):
    """ESPN 球队信息 → FPL 球队 id（按归一化队名 + 别名匹配）。"""
    teams = (fpl or {}).get("teams") or {}
    nm = str((info or {}).get("name") or "").strip()
    if not teams or not nm:
        return None
    nn = _norm_ascii(nm).lower()
    nn2 = _FPL_TEAM_ALIAS.get(nn, nn)
    nt = set(_tokens(nn2))
    best = None
    for tid, tm in teams.items():
        fn = str(tm.get("name") or "")
        nk = _norm_ascii(fn).lower()
        nk2 = _FPL_TEAM_ALIAS.get(nk, nk)
        fset = set(_tokens(nk2))
        if nn2 == nk2:
            return tid
        if nt and fset and (nt <= fset or fset <= nt):
            sc = len(nt & fset) / max(len(nt | fset), 1)
        else:
            sc = _score_name(nn2, nk2) / 100.0
        if sc >= 0.6 and (best is None or sc > best[0]):
            best = (sc, tid)
    return best[1] if best else None


def _match_roster_record(entry, roster_map, skip=None):
    """FPL 球员 → (score, rid, rec)：按姓名 token 匹配 ESPN 名单记录。"""
    cands = [c for c in (entry.get("known"), entry.get("web"), entry.get("name"))
             if _tokens(c)]
    best = None
    for rid, rec in (roster_map or {}).items():
        if str(rid).startswith("fpl:") or (skip and rid in skip):
            continue
        rt = _tokens(rec.get("name"))
        if not rt:
            continue
        rs = set(rt)
        for nm in cands:
            nt = _tokens(nm)
            ns = set(nt)
            sc = 0
            if ns and ns <= rs:
                sc = 100
            elif len(nt) >= 2 and nt[-1] in rs and (
                    any(t[:1] == nt[0][:1] for t in rs) or len(nt[-1]) >= 4):
                sc = 80
            elif len(nt) == 1 and len(nt[0]) >= 4 and nt[0] in rs:
                sc = 70
            if sc and (best is None or sc > best[0]):
                best = (sc, rid, rec)
            if sc == 100:
                break
    return best if best else (None, None, None)


def _apply_injuries(roster_map, info, fpl):
    """把 FPL 伤停叠加到 ESPN 名单（返回新 dict，不污染缓存的原始记录）。"""
    if not fpl or not _is_epl(info) or not roster_map:
        return roster_map
    ftid = _fpl_team_id(fpl, info)
    if not ftid:
        return roster_map
    entries = [p for p in (fpl.get("players") or [])
               if str(p.get("team")) == str(ftid)]
    if not entries:
        return roster_map
    out = {}
    for rid, rec in roster_map.items():
        item = dict(rec)
        item["injury"] = dict(rec.get("injury") or {})
        out[rid] = item
    used = set()
    for e in entries:
        info_i = _fpl_status_info(e.get("status"), e.get("news"), e.get("chance"))
        _sc, rid, rec = _match_roster_record(e, out, used)
        if rec is not None:
            rec["injured"] = True
            rec["injury"] = {
                "type": info_i["type"], "return": info_i["return"],
                "detail": info_i["detail"], "source": "FPL",
            }
            used.add(rid)
            continue
        nm = str(e.get("known") or "").strip() or str(e.get("name") or "").strip() \
            or str(e.get("web") or "").strip()
        if not nm:
            continue
        nid = "fpl:%s" % e.get("id")
        out[nid] = {
            "id": nid, "name": nm, "age": None,
            "group": e.get("group") or "?", "pos_name": "", "pos_abbr": "",
            "jersey": None, "injured": True,
            "injury": {
                "type": info_i["type"], "return": info_i["return"],
                "detail": info_i["detail"], "source": "FPL",
            },
            "stats": {"apps": 0, "goals": 0, "assists": 0, "saves": 0, "conceded": 0,
                      "yellow": 0, "red": 0, "subIns": 0, "shots": 0, "sot": 0},
            "estRating": None,
        }
    return out


def _inj_sig(roster_map):
    """伤停签名：用于判断常规首发缓存是否需随伤停名单变化重算。"""
    parts = []
    for rec in (roster_map or {}).values():
        if not rec.get("injured"):
            continue
        inj = rec.get("injury") or {}
        parts.append("%s:%s:%s" % (rec.get("id") or "", inj.get("type") or "",
                                   inj.get("return") or ""))
    return ",".join(sorted(parts))


def _rec_score(rec):
    """名单球员能力分 → (分数, 依据)。优先赛季评分（一般没有），其次估算。"""
    if not rec:
        return None, None
    try:
        r = float(rec.get("seasonRating"))
        if 3.0 < r <= 10.0:
            return r, "rating"
    except (TypeError, ValueError):
        pass
    try:
        r = float(rec.get("estRating"))
        if 5.0 < r <= 9.5:
            return r, "stats"
    except (TypeError, ValueError):
        pass
    return None, None


def _starter_from_rec(rec):
    score, basis = _rec_score(rec)
    st = rec.get("stats") or {}
    return {
        "name": rec.get("name") or "",
        "group": rec.get("group") or "?",
        "pos": POS_LABEL.get(rec.get("group"), "?"),
        "score": score, "basis": basis,
        "goals": st.get("goals") or 0,
        "assists": st.get("assists") or 0,
        "age": rec.get("age"),
    }


def _starter_entry(p, roster_map):
    """比赛摘要里的首发 → 内部首发（关联当前名单数据）。"""
    rid = str(p.get("athlete_id") or "")
    rec = roster_map.get(rid) if rid else None
    if rec is None:
        nm = str(p.get("name") or "").strip().lower()
        if nm:
            for r in roster_map.values():
                if str(r.get("name") or "").strip().lower() == nm:
                    rec = r
                    break
    if rec is not None:
        out = _starter_from_rec(rec)
        g = p.get("group")
        if g and g != "?":
            out["group"] = g
            out["pos"] = POS_LABEL.get(g, out.get("pos") or "?")
        return out
    g = p.get("group") or "?"
    return {
        "name": p.get("name") or "",
        "group": g, "pos": POS_LABEL.get(g, "?"),
        "score": _est_rating(g if g in POS_LABEL else None, {}),
        "basis": "stats",
        "goals": 0, "assists": 0, "age": None,
    }


def _unavailable_from_roster(roster_map):
    out = []
    for rec in (roster_map or {}).values():
        if not rec.get("injured"):
            continue
        score, _ = _rec_score(rec)
        inj = rec.get("injury") or {}
        out.append({
            "name": rec.get("name") or "",
            "type": inj.get("type") or "injury",
            "return": inj.get("return") or "",
            "detail": inj.get("detail") or "",
            "score": score,
        })
    out.sort(key=lambda x: x.get("score") or 0, reverse=True)
    return out


def _pick_replacement(roster_map, group, used_ids, inj_ids):
    best, best_sc = None, -1.0
    for rec in (roster_map or {}).values():
        if rec.get("group") != group:
            continue
        rid = str(rec.get("id") or "")
        if rec.get("injured") or rid in used_ids or rid in inj_ids:
            continue
        sc, _ = _rec_score(rec)
        if sc is not None and sc > best_sc:
            best_sc = sc
            best = rec
    return best


def _block_from_summary(sm, team_info, roster_map):
    """已赛/已公布首发的比赛摘要 → 首发块；不足 9 人返回 None。

    上场首发若现在处于伤停名单，尽量用同位置组能力分最高的替补替换
    （找不到替补则保留原人，由伤停损失去体现影响）。
    """
    tid = str((team_info or {}).get("id") or "")
    rb = ((sm or {}).get("rosters") or {}).get(tid)
    if not rb:
        return None
    raw_starters = rb.get("starters") or []
    if len(raw_starters) < 9:
        return None
    inj_ids = {rid for rid, rec in (roster_map or {}).items() if rec.get("injured")}
    used = set()
    starters = []
    for p in raw_starters:
        rid = str(p.get("athlete_id") or "")
        if rid and rid in inj_ids:
            rep = _pick_replacement(roster_map or {}, p.get("group"),
                                    used | inj_ids, inj_ids)
            if rep is not None:
                starters.append(_starter_from_rec(rep))
                used.add(str(rep.get("id") or ""))
                continue
        starters.append(_starter_entry(p, roster_map or {}))
        if rid:
            used.add(rid)
    if len(starters) < 9:
        return None
    starters = starters[:11]
    ages = [s.get("age") for s in starters
            if isinstance(s.get("age"), (int, float)) and s.get("age")]
    return {
        "name": (team_info or {}).get("name") or "",
        "formation": rb.get("formation") or "",
        "starters": starters,
        "unavailable": _unavailable_from_roster(roster_map or {}),
        "averageStarterAge": round(sum(ages) / len(ages), 1) if ages else None,
        "injSig": _inj_sig(roster_map or {}),
    }


def _block_from_roster(team_info, roster_map):
    """按当前名单 1-4-4-2 取能力分最高的未伤球员；不足 9 人返回 None。"""
    if not roster_map:
        return None
    by_group = {}
    for rec in roster_map.values():
        if rec.get("injured"):
            continue
        by_group.setdefault(rec.get("group") or "?", []).append(rec)
    starters = []
    for g, need in SQUAD_NEED.items():
        pool = []
        for rec in by_group.get(g) or []:
            sc, _ = _rec_score(rec)
            if sc is None:
                sc = rec.get("estRating") or 6.3
            pool.append((sc, rec))
        pool.sort(key=lambda x: x[0], reverse=True)
        for _sc, rec in pool[:need]:
            starters.append(_starter_from_rec(rec))
    if len(starters) < 9:
        return None
    ages = [s.get("age") for s in starters
            if isinstance(s.get("age"), (int, float)) and s.get("age")]
    return {
        "name": (team_info or {}).get("name") or "",
        "formation": "常规首发",
        "starters": starters,
        "unavailable": _unavailable_from_roster(roster_map),
        "averageStarterAge": round(sum(ages) / len(ages), 1) if ages else None,
        "injSig": _inj_sig(roster_map),
    }


def _recent_block(team_info, refresh=False, roster_map=None):
    """常规首发兜底：优先取最近 2 场已赛比赛的真实首发，否则按名单估算。"""
    tid = str((team_info or {}).get("id") or "").strip()
    if not tid or not tid.isdigit():
        return None
    if roster_map is None:
        try:
            roster_map = _team_roster(team_info, refresh)
        except Exception:
            roster_map = {}
    sig = _inj_sig(roster_map)
    key = "erec:" + tid
    if not refresh:
        cached = _cache_get(key, 1800)
        if cached is not None and cached.get("injSig") == sig:
            return cached
        hit = _disk_get(key, DISK_TTL_SCHED)
        if hit is not None and hit[1] and hit[1].get("injSig") == sig:
            _cache_put(key, hit[1])
            return hit[1]
    try:
        evs = _schedule_events(tid, None, refresh)
    except Exception:
        evs = []
    done = [e for e in evs if e.get("completed")]
    if not done:
        try:
            evs = _schedule_events(tid, datetime.date.today().year - 1, refresh)
        except Exception:
            evs = []
        done = [e for e in evs if e.get("completed")]
    done.sort(key=lambda x: _match_ts(x.get("date") or ""), reverse=True)
    block = None
    if done:
        with ThreadPoolExecutor(max_workers=2) as ex:
            futs = [_submit(ex, _summary, ev["id"], False) for ev in done[:2]]
            for fu in futs:
                try:
                    sm = fu.result()
                except Exception:
                    continue
                b = _block_from_summary(sm, team_info, roster_map)
                if b:
                    block = b
                    break
    if not block:
        block = _block_from_roster(team_info, roster_map)
    if not block:
        return None
    if not block.get("formation"):
        block["formation"] = "常规首发"
    _cache_put(key, block)
    _disk_put(key, block)
    return block


# ---------------------------------------------------------------------
# 对位评分与修正系数
# ---------------------------------------------------------------------
def _avg(v):
    return (sum(v) / len(v)) if v else None


def _profile(block):
    """单队阵容概况：分组均分、弱环、伤停损失、关键球员。

    basis = "rating"：用赛季评分；"stats"：ESPN 无球员评分，用出场/进球/
    助攻/扑救等赛季数据估算；"value"：数据不足的兜底。
    """
    groups = {"gk": [], "def": [], "mid": [], "att": []}
    starters = []
    weak = 0
    n_rating = 0
    n_est = 0
    for p in block.get("starters") or []:
        g = p.get("group")
        s = p.get("score")
        b = p.get("basis")
        if b == "rating":
            n_rating += 1
        elif b == "stats":
            n_est += 1
        if s is None or s < 6.6:
            weak += 1
        if g in groups and s is not None:
            groups[g].append(s)
        starters.append({
            "name": p.get("name") or "", "group": g or "?",
            "pos": POS_LABEL.get(g, "?"), "rating": s,
            "goals": p.get("goals") or 0,
            "assists": p.get("assists") or 0,
            "age": p.get("age"),
        })
    basis = "rating" if n_rating >= 8 else ("stats" if n_est >= 8 else "value")
    avg = {g: _avg(v) for g, v in groups.items()}
    all_rated = [r for g in groups.values() for r in g]
    attack = None
    if avg["att"] is not None or avg["mid"] is not None:
        attack = (2 * (avg["att"] or avg["mid"]) + (avg["mid"] or avg["att"])) / 3
    defense = None
    if avg["def"] is not None or avg["gk"] is not None:
        defense = (2 * (avg["def"] or avg["gk"]) + (avg["gk"] or avg["def"])) / 3
    loss = 0.0
    absent = []
    for p in block.get("unavailable") or []:
        s = p.get("score")
        item = {"name": p.get("name") or "", "type": p.get("type") or "",
                "return": p.get("return") or "", "detail": p.get("detail") or "",
                "rating": s}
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
        "value": None,
    }


def _coef(edge):
    """对位差 → 单个乘数（夹在 0.90~1.10，滑块范围之内）。"""
    return max(0.90, min(1.10, 1.0 + edge))


def _advice(home, away):
    """把两队画像折算成四个赛前修正系数。

    主队进球 λ = homeAttAdj × awayDefAdj，因此两个系数各承担
    一半的「主队进攻 vs 客队防守」对位差，避免平方放大。
    非真实评分（估算 stats / 兜底 value）信息量弱，幅度乘 0.75。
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


def _events_view(sm, home_tid, away_tid):
    """比赛状态与红牌 / 点球事件（赛前模型不包含，仅作提醒）。"""
    sm = sm or {}
    state = str(sm.get("state") or "").lower()
    completed = bool(sm.get("completed"))
    started = state in ("in", "post") or completed
    finished = completed or state == "post"
    hid, aid = str(home_tid), str(away_tid)
    events = []
    for e in sm.get("events") or []:
        tid = str(e.get("teamId") or "")
        side = "home" if tid == hid else ("away" if tid == aid else "")
        events.append({
            "time": e.get("time"), "kind": e.get("kind"),
            "label": e.get("label"), "side": side,
            "player": e.get("player") or "",
        })

    def cnt(kind, side=None):
        return sum(1 for x in events
                   if x["kind"] == kind and (side is None or x["side"] == side))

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


def _safe_result(fu, default=None):
    try:
        r = fu.result()
        return default if r is None else r
    except Exception:
        return default


def _intel_build(home_cn, away_cn, refresh=False):
    """抓取并组装一份完整情报（无缓存逻辑）；refresh=True 强制重抓。"""
    home_en, auto_h = resolve_team(home_cn)
    away_en, auto_a = resolve_team(away_cn)
    with ThreadPoolExecutor(max_workers=2) as ex:
        fh = _submit(ex, _team_info, home_cn, home_en)
        fa = _submit(ex, _team_info, away_cn, away_en)
        ht = fh.result()
        at = fa.result()
    # 并行预取：名单、跨赛事赛程（_find_event 会直接吃缓存）、英超伤停（FPL）
    with ThreadPoolExecutor(max_workers=5) as ex:
        f_hr = _submit(ex, _team_roster, ht, refresh)
        f_ar = _submit(ex, _team_roster, at, refresh)
        f_he = _submit(ex, _core_events, ht["id"], refresh)
        f_ae = _submit(ex, _core_events, at["id"], refresh)
        f_fpl = _submit(ex, _fpl_players, refresh) if (_is_epl(ht) or _is_epl(at)) else None
        h_roster = _safe_result(f_hr, {}) or {}
        a_roster = _safe_result(f_ar, {}) or {}
        try:
            ev_h = f_he.result()
        except Exception:
            ev_h = None
        try:
            ev_a = f_ae.result()
        except Exception:
            ev_a = None
        fpl = _safe_result(f_fpl) if f_fpl is not None else None
    if fpl:
        h_roster = _apply_injuries(h_roster, ht, fpl) or h_roster
        a_roster = _apply_injuries(a_roster, at, fpl) or a_roster
    ev = _find_event(ht, at, home_en, away_en, refresh, ev_h, ev_a)
    eid = ev["id"]
    sm = ev["summary"]
    # 开赛前后 4 小时内刷一次摘要：拿最新首发（官方公布后）与红牌 / 点球事件
    now = _now_utc()
    ts = _match_ts(sm.get("date") or ev.get("date") or "")
    live_window = bool(ts) and (ts - 15 * 60 <= now <= ts + 4 * 3600)
    if live_window and not refresh:
        try:
            sm = _summary(eid, True)
            ev["summary"] = sm
        except Exception:
            pass
    home_block = _block_from_summary(sm, ht, h_roster)
    away_block = _block_from_summary(sm, at, a_roster)
    if home_block and away_block:
        lineup_type = "standard"
        fallback = None
    else:
        with ThreadPoolExecutor(max_workers=2) as ex:
            fhb = _submit(ex, _recent_block, ht, refresh, h_roster or None) if home_block is None else None
            fab = _submit(ex, _recent_block, at, refresh, a_roster or None) if away_block is None else None
            if fhb is not None:
                home_block = _safe_result(fhb)
            if fab is not None:
                away_block = _safe_result(fab)
        if not home_block or not away_block:
            raise ValueError("本场预计首发未发布（一般赛前 1～2 天更新），"
                             "最近比赛与球队名单也没取到可用球员")
        lineup_type = "squad"
        fallback = {"home": "", "away": ""}
    hp = _profile(home_block)
    ap = _profile(away_block)
    adv = _advice(hp, ap)
    return {
        "suggest": adv,
        "match": {
            "id": eid, "home": home_en, "away": away_en,
            "date": ev.get("date") or sm.get("date") or "",
            "league": ev.get("league") or sm.get("league") or "",
            "isFuture": ev.get("isFuture"),
            "lineupType": lineup_type, "fallback": fallback,
        },
        "home": hp, "away": ap,
        "venue": sm.get("venue") or None,
        "events": _events_view(sm, ht["id"], at["id"]),
        "mapped": {
            "home": {"cn": home_cn, "en": home_en, "auto": auto_h},
            "away": {"cn": away_cn, "en": away_en, "auto": auto_a},
        },
    }


def intel(home_cn, away_cn, refresh=False):
    """主入口：赛前情报 + 对位评分 + 建议系数。

    内存缓存 5 分钟；refresh=True 强制绕过缓存重抓（含磁盘缓存，确保
    「重新获取」能拿到最新发布的官方首发）。实时抓取失败时回退
    数据/情报缓存 里的最近整份结果，并在 cache.stale 标注。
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
    _FETCH_LOCAL.deadline = time.time() + INTEL_BUDGET
    try:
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
            _cache_put(key, data)      # 5 分钟内不重复打 ESPN
            return data
        data["cache"] = {
            "stale": False,
            "cachedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        _cache_put(key, data)
        _disk_put(key, data)
        return data
    finally:
        _FETCH_LOCAL.__dict__.pop("deadline", None)

