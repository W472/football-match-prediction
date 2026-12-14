# -*- coding: utf-8 -*-
"""
=====================================================================
球员数据排行 · FotMob 联赛榜单抓取（进球 / 助攻 / 场均评分）
---------------------------------------------------------------------
数据链路：
  1. 抓联赛统计页 __NEXT_DATA__ → 当前赛季 + 各榜单的 fetchAllUrl
  2. 抓 data.fotmob.com 的榜单 JSON（gzip，完整 Top N）
落盘 数据/球员数据.json；每日 00:05 自动刷新（后台线程），
页面请求发现缓存缺失或超过 24 小时也会自动补一次。
同一时间只跑一个抓取任务（单飞），失败不覆盖旧数据。
纯标准库实现，零依赖。
=====================================================================
"""

import gzip
import json
import os
import re
import threading
import time
import urllib.request

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PLAYER_FILE = os.path.join(BASE_DIR, "数据", "球员数据.json")
TOP_N = 15                     # 每个榜单保留前 N 名
STALE_HOURS = 24               # 超过 24 小时视为过期

# 联赛：中文名 → FotMob 联赛 id + 站点别名（榜单页 URL 需要）
LEAGUES = [
    {"cn": "英超", "id": 47, "slug": "premier-league"},
    {"cn": "西甲", "id": 87, "slug": "laliga"},
    {"cn": "意甲", "id": 55, "slug": "serie-a"},
    {"cn": "德甲", "id": 54, "slug": "bundesliga"},
    {"cn": "法甲", "id": 53, "slug": "ligue-1"},
    {"cn": "荷甲", "id": 57, "slug": "eredivisie"},
    {"cn": "葡超", "id": 61, "slug": "primeira-liga"},
    {"cn": "欧冠", "id": 42, "slug": "champions-league"},
]

# 抓哪些榜：FotMob 统计名 → 中文标题
STATS = {"goals": "进球", "goal_assist": "助攻", "rating": "场均评分"}

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Referer": "https://www.fotmob.com/",
}

_UA_ALT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
           "(KHTML, like Gecko) Version/17.4 Safari/605.1.15")

_LOCK = threading.Lock()
_STATE = {"busy": False, "lastError": None}
_CACHE = {"mtime": None, "data": None}


# ---------------------------------------------------------------------
# 抓取与解析
# ---------------------------------------------------------------------
def _fetch(url):
    """抓 URL 文本；data.fotmob.com 会返回 gzip，需手动解压。

    偶发连接重置/限流很正常：自动重试两次（退避 + 轮换 UA），
    限流（403/429）时等更久。
    """
    last = None
    for i in range(3):
        try:
            headers = dict(_HEADERS)
            if i:
                headers["User-Agent"] = _UA_ALT
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read()
                if (r.headers.get("Content-Encoding") or "").lower() == "gzip":
                    raw = gzip.decompress(raw)
            return raw.decode("utf-8", "ignore")
        except Exception as e:        # 连接重置/超时/5xx/限流都值得再试
            last = e
            if i < 2:
                code = getattr(e, "code", None)
                time.sleep(3.0 if code in (403, 429) else (1.0 if i == 0 else 2.5))
    raise ValueError("抓取失败（已重试 3 次）：%s" % str(last)[:90])


def _next_data(url):
    txt = _fetch(url)
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', txt, re.S)
    if not m:
        raise ValueError("FotMob 页面结构变化，解析不到内嵌数据")
    return json.loads(m.group(1))


def _league_stat_urls(league):
    """联赛统计页 → (season 名称, {统计名: fetchAllUrl})。"""
    d = _next_data("https://www.fotmob.com/leagues/%d/stats/%s"
                   % (league["id"], league["slug"]))
    pp = (d.get("props") or {}).get("pageProps") or {}
    st = pp.get("stats") or {}
    season = ""
    links = st.get("seasonStatLinks") or []
    if links:
        season = str(links[0].get("Name") or "")
    urls = {}
    for item in st.get("players") or []:
        name = item.get("name")
        u = item.get("fetchAllUrl")
        if name in STATS and u:
            urls[name] = u
    if not urls:
        raise ValueError("没找到榜单链接（联赛可能未开赛）")
    return season, urls


def _parse_top(j):
    """榜单 JSON → Top N 行。结构：TopLists[0].StatList[]。"""
    lists = j.get("TopLists") or []
    if not lists:
        return []
    rows = []
    for it in (lists[0].get("StatList") or [])[:TOP_N]:
        v = it.get("StatValue")
        rows.append({
            "rank": it.get("Rank"),
            "name": it.get("ParticipantName") or "",
            "team": it.get("TeamName") or "",
            "value": round(v, 2) if isinstance(v, float) else v,
            "matches": it.get("MatchesPlayed"),
            "minutes": it.get("MinutesPlayed"),
        })
    return rows


def _collect():
    """逐联赛抓三个榜；单联赛失败不影响其他联赛。"""
    out = {"updatedAt": "", "leagues": {}}
    errors = []
    for lg in LEAGUES:
        try:
            season, urls = _league_stat_urls(lg)
            stats = {}
            for key in STATS:
                u = urls.get(key)
                if not u:
                    continue
                stats[key] = _parse_top(json.loads(_fetch(u)))
            if stats:
                out["leagues"][lg["cn"]] = {
                    "id": lg["id"], "season": season, "stats": stats}
            else:
                errors.append("%s：无数据" % lg["cn"])
        except Exception as e:
            errors.append("%s：%s" % (lg["cn"], str(e)[:70]))
    if not out["leagues"]:
        raise ValueError("全部联赛抓取失败——" + "；".join(errors[:3]))
    out["updatedAt"] = time.strftime("%Y-%m-%d %H:%M:%S")
    out["errors"] = errors
    return out


# ---------------------------------------------------------------------
# 落盘 / 加载
# ---------------------------------------------------------------------
def _save(data):
    os.makedirs(os.path.dirname(PLAYER_FILE), exist_ok=True)
    tmp = PLAYER_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, PLAYER_FILE)


def load():
    try:
        mtime = os.path.getmtime(PLAYER_FILE)
    except OSError:
        return None
    with _LOCK:
        if _CACHE["mtime"] == mtime:
            return _CACHE["data"]
    try:
        with open(PLAYER_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    with _LOCK:
        _CACHE["mtime"] = mtime
        _CACHE["data"] = data
    return data


def _age_hours(data):
    try:
        ts = time.mktime(time.strptime(data.get("updatedAt") or "",
                                       "%Y-%m-%d %H:%M:%S"))
        return (time.time() - ts) / 3600.0
    except (TypeError, ValueError):
        return 1e9


def status():
    """给前端的状态：是否在抓、上次错误、更新时间、是否过期。"""
    data = load()
    with _LOCK:
        busy = _STATE["busy"]
        err = _STATE["lastError"]
    return {
        "busy": busy,
        "lastError": err,
        "updatedAt": (data or {}).get("updatedAt"),
        "stale": data is None or _age_hours(data) >= STALE_HOURS,
        "nLeagues": len((data or {}).get("leagues") or {}),
    }


# ---------------------------------------------------------------------
# 刷新：单飞后台任务
# ---------------------------------------------------------------------
def _bg_run():
    try:
        data = _collect()
        _save(data)
        with _LOCK:
            _STATE["lastError"] = "；".join((data.get("errors") or [])[:3]) or None
    except Exception as e:
        with _LOCK:
            _STATE["lastError"] = str(e)[:200]
    finally:
        with _LOCK:
            _STATE["busy"] = False


def refresh_async():
    """启动一次后台抓取；已有任务在跑时返回 False。"""
    with _LOCK:
        if _STATE["busy"]:
            return False
        _STATE["busy"] = True
    threading.Thread(target=_bg_run, daemon=True).start()
    return True


def ensure_fresh():
    """缓存缺失或过期时自动补一次（非阻塞）。"""
    data = load()
    if data is None or _age_hours(data) >= STALE_HOURS:
        refresh_async()


def start_scheduler():
    """后台守护线程：每天 00:05 自动爬一次（服务器当时在跑的话）。

    服务器没在跑也没关系——下次启动或打开球员榜时，
    ensure_fresh() 会发现数据过期并自动补抓。
    """
    ensure_fresh()

    def loop():
        while True:
            try:
                now = time.localtime()
                if now.tm_hour == 0 and now.tm_min >= 5:
                    data = load()
                    today = time.strftime("%Y-%m-%d")
                    if data is None or (data.get("updatedAt") or "")[:10] != today:
                        refresh_async()
            except Exception:
                pass
            time.sleep(60)

    threading.Thread(target=loop, daemon=True).start()
