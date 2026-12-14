# -*- coding: utf-8 -*-
"""
=====================================================================
队徽解析 · 中文队名 → FotMob 队徽 id（数据/队徽.json）
---------------------------------------------------------------------
FotMob 队徽 CDN：https://images.fotmob.com/image_resources/logo/teamlogo/{id}.png
解析顺序：队名对照里带 |id 的直接用；否则按英文名搜索 FotMob 取官方 id；
都没有的队前端回退「队名缩写」圆形徽章，不影响任何功能。

服务启动后后台增量补全（线程池并发），解析结果落盘，重启不丢；
页面刷新即出新徽章。纯标准库实现，零依赖。
=====================================================================
"""

import json
import os
import threading
import time

import intel

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOGO_FILE = os.path.join(BASE_DIR, "数据", "队徽.json")

_LOCK = threading.Lock()
_MEM = None                 # {中文队名: FotMob id}
_BUSY = False               # 后台解析是否在跑（单飞）
_LAST = {"at": 0, "ts": 0, "resolved": 0, "missed": 0}


def _load():
    global _MEM
    with _LOCK:
        if _MEM is not None:
            return _MEM
        mem = {}
        try:
            with open(LOGO_FILE, "r", encoding="utf-8-sig") as f:
                raw = json.load(f)
            mem = {str(k).strip(): str(v).strip()
                   for k, v in (raw or {}).items()
                   if str(k).strip() and str(v).strip().isdigit()}
        except (OSError, ValueError):
            pass
        _MEM = mem
        return _MEM


def _save(mem):
    os.makedirs(os.path.dirname(LOGO_FILE), exist_ok=True)
    tmp = LOGO_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(mem, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, LOGO_FILE)


def get_all():
    """当前已解析的队徽映射（中文队名 → FotMob 数字 id）。"""
    return dict(_load())


def status():
    return {"busy": _BUSY, "resolved": len(_load()),
            "lastAt": _LAST["at"], "lastResolved": _LAST["resolved"],
            "lastMissed": _LAST["missed"]}


# 俱乐部前后缀：FotMob 只认官方短名（FC Augsburg → Augsburg）
_SKIP = {"fc", "sc", "sv", "tsg", "vfb", "vfl", "fsv", "ssv", "ac", "as",
         "ss", "us", "cf", "cd", "ca", "afc", "calcio", "club"}


def _variants(en):
    """英文名变体：原名 → 空格化（Saint→St.、连字符换空格）→ 去前缀 → 尾词。"""
    norm = " ".join(str(en).replace("Saint", "St.").replace("-", " ").split())
    toks = norm.split()
    keep = [t for t in toks
            if t.lower().rstrip(".") not in _SKIP
            and not t.lower().rstrip(".").isdigit()]
    out = [en, norm]
    if keep and keep != toks:
        out.append(" ".join(keep))
    if len(keep) > 1:
        out.append(keep[-1])
    seen, res = set(), []
    for v in out:
        if v and v.strip() and v.lower() not in seen:
            seen.add(v.lower())
            res.append(v.strip())
    return res


def _resolve_one(cn):
    """解析单支球队的 FotMob id；成功返回 (id, True)。"""
    en, tid = intel._map_entry(cn)
    if tid:
        return tid, True
    names = _variants(en) if en else [cn]
    for q in names:
        try:
            ts = intel.suggest(q).get("teams") or []
        except Exception:
            continue
        hit = intel._senior(ts)
        if hit:
            return str(hit["id"]), True
    return None, False


def _worker(teams, workers):
    global _BUSY
    mem = _load()
    todo = [t for t in teams if t and t not in mem]
    resolved = missed = 0
    try:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(_resolve_one, cn): cn for cn in todo}
            for fu, cn in futs.items():
                try:
                    tid = fu.result(timeout=40)[0]
                except Exception:
                    tid = None
                if tid:
                    mem[cn] = tid
                    resolved += 1
                else:
                    missed += 1
        if resolved:
            _save(mem)
        _LAST.update({"at": time.strftime("%Y-%m-%d %H:%M:%S"),
                      "ts": time.time(),
                      "resolved": resolved, "missed": missed})
    finally:
        with _LOCK:
            _BUSY = False


def resolve_missing(teams, workers=4):
    """后台批量解析缺失队徽（单飞；失败过的队 10 分钟内不再重试）。"""
    global _BUSY
    mem = _load()
    todo = [t for t in teams if t and t not in mem]
    if not todo:
        return False
    if _LAST["ts"] and time.time() - _LAST["ts"] < 600:
        return False          # 刚跑过一轮，别让每次刷新页面都去打接口
    with _LOCK:
        if _BUSY:
            return False
        _BUSY = True
    threading.Thread(target=_worker, args=(todo, workers), daemon=True).start()
    return True
