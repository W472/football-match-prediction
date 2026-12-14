# -*- coding: utf-8 -*-
"""
=====================================================================
对阵表 · 手动录入（数据/对阵表.json）
---------------------------------------------------------------------
「未来两日对阵」不再自动抓取，完全由用户自己维护：
日期 / 时间 / 联赛 / 主队 / 客队，独立于比分数据库，可随时增删。
按日期分组输出（今天 / 明天 / 周几 / 已过），前端直接渲染。
纯标准库实现，零依赖。
=====================================================================
"""

import json
import os
import re
import threading
import time
from datetime import datetime, timedelta

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FIX_FILE = os.path.join(BASE_DIR, "数据", "对阵表.json")

_LOCK = threading.Lock()
_WEEK = "一二三四五六日"


def _read():
    try:
        with open(FIX_FILE, "r", encoding="utf-8") as f:
            j = json.load(f)
        rows = j.get("rows") if isinstance(j, dict) else j
        return [r for r in (rows or [])
                if isinstance(r, dict) and r.get("home") and r.get("away")]
    except (OSError, ValueError):
        return []


def _save(rows):
    os.makedirs(os.path.dirname(FIX_FILE), exist_ok=True)
    tmp = FIX_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"rows": rows}, f, ensure_ascii=False, indent=1)
    os.replace(tmp, FIX_FILE)


def manual_add(row):
    """录入一场对阵：日期 / 时间 / 联赛 / 主队 / 客队，全部存本地文件。"""
    date = str(row.get("date") or "").strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", date):
        raise ValueError("日期要写成 YYYY-MM-DD")
    home = str(row.get("home") or "").strip()[:24]
    away = str(row.get("away") or "").strip()[:24]
    if not home or not away:
        raise ValueError("主队和客队都要填")
    if home == away:
        raise ValueError("主队和客队不能是同一支球队")
    tm = str(row.get("time") or "").strip()
    if tm and not re.match(r"^\d{2}:\d{2}$", tm):
        raise ValueError("时间要写成 HH:MM，或者留空")
    new = {
        "id": "m%d" % time.time_ns(),
        "date": date, "time": tm,
        "league": str(row.get("league") or "").strip()[:12],
        "home": home, "away": away,
        "note": str(row.get("note") or "").strip()[:40],
    }
    with _LOCK:
        rows = _read()
        for r in rows:
            if (r.get("date") == date and r.get("home") == home
                    and r.get("away") == away):
                raise ValueError("这场对阵（%s %s vs %s）已经录过了" % (date, home, away))
        rows.append(new)
        _save(rows)
    return new


def manual_delete(mid):
    with _LOCK:
        rows = _read()
        left = [r for r in rows if r.get("id") != mid]
        if len(left) == len(rows):
            raise ValueError("没找到这场对阵（可能已删除）")
        _save(left)
    return len(left)


def manual_score(mid, hg, ag):
    """给一场对阵录入 / 修改赛后比分：只写对阵表的 score 与 state 字段。

    对阵行永远不会因为日期过了被自动删除；录了比分就标成 done，
    前端用醒目样式展示，可随时再改。
    """
    try:
        hg, ag = int(hg), int(ag)
    except (TypeError, ValueError):
        raise ValueError("比分必须是两个整数")
    if not (0 <= hg <= 30 and 0 <= ag <= 30):
        raise ValueError("比分要在 0~30 之间")
    with _LOCK:
        rows = _read()
        for r in rows:
            if r.get("id") == mid:
                r["score"] = "%d-%d" % (hg, ag)
                r["state"] = "done"
                _save(rows)
                return {"id": mid, "date": r.get("date"),
                        "home": r.get("home"), "away": r.get("away"),
                        "score": r["score"], "state": "done"}
        raise ValueError("没找到这场对阵（可能已删除）")


def manual_list():
    """全部手动对阵，按日期 + 时间排序，补齐默认字段。"""
    rows = _read()
    for r in rows:
        r.setdefault("time", "")
        r.setdefault("league", "")
        r.setdefault("note", "")
        r.setdefault("state", "pre")
        r.setdefault("score", "")
    rows.sort(key=lambda r: (r.get("date") or "", r.get("time") or "99:99",
                             r.get("home") or ""))
    return rows


def _day_label(day):
    today = datetime.now().date()
    if day == today:
        return "今天"
    if day == today + timedelta(days=1):
        return "明天"
    if day == today - timedelta(days=1):
        return "昨天"
    if day < today:
        return "已过"
    return "周" + _WEEK[day.weekday()]


def payload(refresh=False):
    """按日期分组的手动对阵表，供首页直接渲染。

    refresh 参数仅为兼容旧接口保留，手动数据每次都是实时读文件。
    """
    today = datetime.now().date()
    rows = manual_list()
    groups = {}
    for r in rows:
        groups.setdefault(r.get("date") or "", []).append(r)
    days = []
    for date in sorted(groups):
        try:
            day = datetime.strptime(date, "%Y-%m-%d").date()
        except ValueError:
            continue
        days.append({
            "date": date,
            "label": _day_label(day),
            "weekday": "周" + _WEEK[day.weekday()],
            "past": day < today,
            "matches": groups[date],
        })
    return {
        "days": days,
        "updatedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        "manualCount": len(rows),
    }
