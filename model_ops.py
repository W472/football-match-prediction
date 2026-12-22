# -*- coding: utf-8 -*-
"""
=====================================================================
模型评测与治理（纯标准库，零第三方依赖）
---------------------------------------------------------------------
- metrics_from_records / bootstrap_ci / diebold_mariano / summarize：
  对时间前向回测 records 做统计评测（95% Bootstrap 置信区间、
  Diebold-Mariano 显著性检验、ECE / 可靠度 / 月度稳定性）。
- data_fingerprint：数据集内容指纹（模型版本可追溯）。
- load_registry / register_version / set_champion / delete_version：
  本地模型注册表（版本记录 + Champion 标记，默认 数据/模型注册表.json，
  可用环境变量 FOOTDAD_MODEL_REGISTRY 覆盖路径）。
- drift_report：数据分布漂移 + 性能漂移 + 校准偏差监控。

所有函数只做评估与记录，不会自动修改模型或数据文件。
=====================================================================
"""

import datetime
import hashlib
import json
import math
import os
import random
import threading
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# 固定基准（永远猜主胜 45% / 平 25% / 客胜 30%），与 run_backtest 的 llBase 同口径
BASE_PROBS = (0.45, 0.25, 0.30)

# 漂移监控阈值（集中放在这里，报告里会带上，便于解释告警）
DRIFT_STALE_WARN_DAYS = 14
DRIFT_STALE_CRIT_DAYS = 30
DRIFT_GOALS_WARN = 0.45
DRIFT_GOALS_CRIT = 0.80
DRIFT_HOME_WARN = 0.10
DRIFT_HOME_CRIT = 0.18
DRIFT_PERF_WARN = 0.15
DRIFT_PERF_CRIT = 0.30
DRIFT_CALIB_WARN = 0.06
DRIFT_CALIB_CRIT = 0.12
DRIFT_SHORT_SAMPLES = 100
DRIFT_MIN_DATA = 40          # 少于此场数不做分布偏移判断，避免小样本误报


# ---------------------------------------------------------------------
# 数学小工具
# ---------------------------------------------------------------------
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


def _mean(vals):
    return sum(vals) / len(vals) if vals else 0.0


def _std(vals):
    if not vals:
        return 0.0
    m = _mean(vals)
    return math.sqrt(max(0.0, sum((v - m) ** 2 for v in vals) / len(vals)))


def _as_prob(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(x) or x < 0.0 or x > 1.0:
        return None
    return x


def _to_date(v):
    """把 date / datetime / ISO 字符串转成 datetime.date，解析失败返回 None。"""
    if v is None:
        return None
    if isinstance(v, datetime.datetime):
        return v.date()
    if isinstance(v, datetime.date):
        return v
    s = str(v).strip()[:10]
    if not s:
        return None
    try:
        return datetime.date.fromisoformat(s)
    except ValueError:
        return None


# ---------------------------------------------------------------------
# 评测指标
# ---------------------------------------------------------------------
def _ece_from_pairs(pairs, bins=10):
    """由 (最大概率置信度, 是否命中) 序列计算 ECE。"""
    stats = [[0, 0.0, 0.0] for _ in range(bins)]
    total = 0
    for conf, correct in pairs:
        b = int(conf * bins)
        if b >= bins:
            b = bins - 1
        if b < 0:
            b = 0
        stats[b][0] += 1
        stats[b][1] += conf
        stats[b][2] += correct
        total += 1
    if not total:
        return 0.0
    ece = 0.0
    for cnt, csum, hsum in stats:
        if cnt:
            ece += cnt * abs(hsum / cnt - csum / cnt)
    return ece / total


def ece_buckets(records, bins=10):
    """1X2 最大概率置信度的 ECE 分桶明细（只返回非空桶）。"""
    stats = [[0, 0.0, 0.0] for _ in range(bins)]
    for r in records or []:
        if not isinstance(r, dict):
            continue
        probs = r.get("probs")
        act = r.get("actual")
        if not isinstance(probs, (list, tuple)) or len(probs) < 3 or act not in (0, 1, 2):
            continue
        try:
            p = [max(0.0, min(1.0, float(probs[i]))) for i in range(3)]
        except (TypeError, ValueError):
            continue
        conf = max(p)
        pick = max(range(3), key=lambda i: p[i])
        b = int(conf * bins)
        if b >= bins:
            b = bins - 1
        if b < 0:
            b = 0
        stats[b][0] += 1
        stats[b][1] += conf
        stats[b][2] += 1.0 if pick == act else 0.0
    rows = []
    for i, (cnt, csum, hsum) in enumerate(stats):
        if not cnt:
            continue
        lo = round(i * 100.0 / bins)
        hi = round((i + 1) * 100.0 / bins)
        conf_avg = csum / cnt
        acc_avg = hsum / cnt
        rows.append({
            "label": "%d%%~%d%%" % (lo, hi),
            "n": cnt,
            "confidence": round(conf_avg, 5),
            "accuracy": round(acc_avg, 5),
            "gap": round(acc_avg - conf_avg, 5),
        })
    return rows


def metrics_from_records(records):
    """从回测 records 计算评测指标（缺字段自动跳过，不抛异常）。

    1X2 / 大小球 / 双方进球 / 让球命中率、对数损失、Brier、ECE，
    以及相对固定基准 [0.45,0.25,0.30] 的对数损失改进幅度。
    """
    rs = [r for r in (records or []) if isinstance(r, dict)]
    out = {
        "n": len(rs),
        "acc1x2": 0.0, "ll1x2": 0.0, "brier1x2": 0.0, "ece1x2": 0.0,
        "accOU": 0.0, "llOU": 0.0, "brierOU": 0.0,
        "accBtts": 0.0, "accHcap": 0.0,
        "accScore1": 0.0, "accScore3": 0.0,
        "llBase": 0.0, "improvement": 0.0,
    }
    if not rs:
        return out

    # ---- 1X2 ----
    hits = cnt = 0
    ll_sum = brier_sum = 0.0
    ll_base_sum = 0.0
    conf_pairs = []
    for r in rs:
        probs = r.get("probs")
        act = r.get("actual")
        if not isinstance(probs, (list, tuple)) or len(probs) < 3 or act not in (0, 1, 2):
            continue
        try:
            p = [max(1e-12, min(1.0, float(probs[i]))) for i in range(3)]
        except (TypeError, ValueError):
            continue
        ll_sum += -math.log(p[act])
        brier_sum += sum((p[i] - (1.0 if i == act else 0.0)) ** 2 for i in range(3))
        pick = max(range(3), key=lambda i: p[i])
        hits += 1 if pick == act else 0
        conf_pairs.append((max(p), 1.0 if pick == act else 0.0))
        ll_base_sum += -math.log(BASE_PROBS[act])
        cnt += 1
    if cnt:
        out["acc1x2"] = hits / cnt
        out["ll1x2"] = ll_sum / cnt
        out["brier1x2"] = brier_sum / cnt
        out["ece1x2"] = _ece_from_pairs(conf_pairs)
        ll_base = ll_base_sum / cnt
        out["llBase"] = ll_base
        out["improvement"] = (1.0 - out["ll1x2"] / ll_base) if ll_base > 0 else 0.0

    # ---- 大小球 2.5 ----
    hits = cnt = 0
    ll_sum = brier_sum = 0.0
    for r in rs:
        p = _as_prob(r.get("overProb"))
        y = r.get("actualOver")
        if p is None or y not in (0, 1, True, False):
            continue
        y = 1 if y else 0
        q = p if y else 1.0 - p
        ll_sum += -math.log(max(q, 1e-12))
        brier_sum += 2.0 * (p - y) ** 2
        hits += 1 if ((p > 0.5) == bool(y)) else 0
        cnt += 1
    if cnt:
        out["accOU"] = hits / cnt
        out["llOU"] = ll_sum / cnt
        out["brierOU"] = brier_sum / cnt

    # ---- 双方均进球 ----
    hits = cnt = 0
    for r in rs:
        p = _as_prob(r.get("bttsProb"))
        y = r.get("actualBtts")
        if p is None or y not in (0, 1, True, False):
            continue
        hits += 1 if ((p > 0.5) == bool(y)) else 0
        cnt += 1
    if cnt:
        out["accBtts"] = hits / cnt

    # ---- 让球 ----
    hits = cnt = 0
    for r in rs:
        pick = r.get("hcapPick")
        act = r.get("hcapActual")
        if pick in (0, 1, 2) and act in (0, 1, 2):
            hits += 1 if pick == act else 0
            cnt += 1
    if cnt:
        out["accHcap"] = hits / cnt

    # ---- 比分层 ----
    for key, field in (("accScore1", "hitScore1"), ("accScore3", "hitScore3")):
        vals = [1.0 if r.get(field) else 0.0 for r in rs if field in r]
        out[key] = _mean(vals)
    return out


# ---------------------------------------------------------------------
# 统计检验：Bootstrap 置信区间 + Diebold-Mariano
# ---------------------------------------------------------------------
def bootstrap_ci(records, fn, n_boot=240, seed=20261223, alpha=0.05):
    """配对 Bootstrap：对 records 有放回重采样，统计 fn(sample) 的分位区间。

    固定 seed 保证同输入同结果（可复现）。返回 low/high/mean/nBoot。
    """
    rs = [r for r in (records or []) if isinstance(r, dict)]
    n = len(rs)
    if n == 0 or fn is None:
        return {"low": 0.0, "high": 0.0, "mean": 0.0, "nBoot": 0}
    n_boot = max(20, min(int(n_boot), 5000))
    rng = random.Random(int(seed))
    vals = []
    for _ in range(n_boot):
        sample = [rs[rng.randrange(n)] for _ in range(n)]
        try:
            v = fn(sample)
        except Exception:
            v = None
        if v is None:
            continue
        try:
            v = float(v)
        except (TypeError, ValueError):
            continue
        if math.isfinite(v):
            vals.append(v)
    if not vals:
        return {"low": 0.0, "high": 0.0, "mean": 0.0, "nBoot": 0}
    vals.sort()
    a = max(0.0, min(0.5, float(alpha)))
    return {
        "low": round(_quantile(vals, a / 2.0), 6),
        "high": round(_quantile(vals, 1.0 - a / 2.0), 6),
        "mean": round(_mean(vals), 6),
        "nBoot": len(vals),
    }


def diebold_mariano(loss_model, loss_base, lag=None, alpha=0.05):
    """Diebold-Mariano 配对损失检验（Newey-West 方差 + 正态双侧 p 值）。

    d_t = loss_model_t - loss_base_t，均值 < 0 表示模型损失更低（更好）。
    返回 meanDiff / stdErr / stat / pValue / significant / better / lag。
    better 取值："model"（模型显著更好）/ "baseline"（基准显著更好）/ "tie"。
    """
    lm = [float(x) for x in (loss_model or [])]
    lb = [float(x) for x in (loss_base or [])]
    n = min(len(lm), len(lb))
    alpha = float(alpha)
    if n < 2:
        return {"n": n, "meanDiff": 0.0, "stdErr": 0.0, "stat": 0.0,
                "pValue": 1.0, "significant": False, "better": "tie",
                "lag": 0, "alpha": alpha,
                "method": "Diebold-Mariano（Newey-West 方差，正态双侧）"}
    d = [lm[i] - lb[i] for i in range(n)]
    dbar = _mean(d)
    if lag is None:
        lag = int(round(n ** (1.0 / 3.0)))
    lag = max(0, min(int(lag), n - 1))
    gamma0 = sum((x - dbar) ** 2 for x in d) / n
    var = gamma0
    for k in range(1, lag + 1):
        gk = sum((d[t] - dbar) * (d[t + k] - dbar) for t in range(n - k)) / n
        var += 2.0 * (1.0 - k / (lag + 1.0)) * gk
    var = max(var, 0.0)
    se = math.sqrt(var / n) if var > 0 else 0.0
    if se > 1e-15:
        stat = dbar / se
        p = math.erfc(abs(stat) / math.sqrt(2.0))
    elif abs(dbar) > 1e-15:
        stat = 99.0 if dbar > 0 else -99.0
        p = 0.0
    else:
        stat = 0.0
        p = 1.0
    significant = bool(p < alpha and n >= 10)
    if significant:
        better = "model" if dbar < 0 else "baseline"
    else:
        better = "tie"
    return {
        "n": n,
        "meanDiff": round(dbar, 6),
        "stdErr": round(se, 6),
        "stat": round(stat, 4),
        "pValue": round(p, 6),
        "significant": significant,
        "better": better,
        "lag": lag,
        "alpha": alpha,
        "method": "Diebold-Mariano（Newey-West 方差，正态双侧）",
    }


def _reliability_item(rs, pred_fn, act_fn):
    ps, ys = [], []
    for r in rs:
        try:
            p = float(pred_fn(r))
        except (KeyError, TypeError, ValueError, IndexError):
            continue
        if not math.isfinite(p) or p < 0.0 or p > 1.0:
            continue
        try:
            y = 1.0 if act_fn(r) else 0.0
        except (KeyError, TypeError, ValueError):
            continue
        ps.append(p)
        ys.append(y)
    if not ps:
        return {"predicted": None, "actual": None, "diff": None, "n": 0}
    mp = _mean(ps)
    ma = _mean(ys)
    return {"predicted": round(mp, 5), "actual": round(ma, 5),
            "diff": round(ma - mp, 5), "n": len(ps)}


def summarize(records, n_boot=240, seed=20261223):
    """评测汇总：指标 + 95% Bootstrap 置信区间 + DM 检验 + 校准 + 月度稳定性。"""
    rs = sorted([r for r in (records or []) if isinstance(r, dict)],
                key=lambda r: str(r.get("date") or ""))
    metrics = metrics_from_records(rs)

    def _metric_ci(key, offset):
        return bootstrap_ci(rs, lambda s: metrics_from_records(s).get(key),
                            n_boot, seed + offset)

    ci95 = {
        "ll1x2": _metric_ci("ll1x2", 0),
        "acc1x2": _metric_ci("acc1x2", 1),
        "brier1x2": _metric_ci("brier1x2", 2),
        "llOU": _metric_ci("llOU", 3),
    }

    # ---- Diebold-Mariano：模型 vs 固定基准 ----
    loss_model, loss_base = [], []
    for r in rs:
        probs = r.get("probs")
        act = r.get("actual")
        if not isinstance(probs, (list, tuple)) or len(probs) < 3 or act not in (0, 1, 2):
            continue
        try:
            p_act = max(1e-12, min(1.0, float(probs[act])))
        except (TypeError, ValueError):
            continue
        loss_model.append(-math.log(p_act))
        loss_base.append(-math.log(BASE_PROBS[act]))
    dm = diebold_mariano(loss_model, loss_base)
    significance = {
        "benchmark": "固定基准 [0.45,0.25,0.30]",
        "n": dm["n"],
        "meanDiff": dm["meanDiff"],
        "dmStat": dm["stat"],
        "pValue": dm["pValue"],
        "significant": dm["significant"],
        "better": dm["better"],
        "lag": dm["lag"],
        "method": dm["method"],
    }

    # ---- 可靠度：预测均值 vs 实际频率 ----
    reliability = {
        "home": _reliability_item(rs, lambda r: r["probs"][0], lambda r: r["actual"] == 0),
        "draw": _reliability_item(rs, lambda r: r["probs"][1], lambda r: r["actual"] == 1),
        "away": _reliability_item(rs, lambda r: r["probs"][2], lambda r: r["actual"] == 2),
        "over25": _reliability_item(rs, lambda r: r["overProb"], lambda r: r["actualOver"]),
        "btts": _reliability_item(rs, lambda r: r["bttsProb"], lambda r: r["actualBtts"]),
    }

    # ---- 月度分解与稳定性 ----
    groups = {}
    for r in rs:
        month = str(r.get("date") or "")[:7] or "未知"
        groups.setdefault(month, []).append(r)
    monthly = []
    for month in sorted(groups):
        m = metrics_from_records(groups[month])
        monthly.append({
            "month": month, "n": m["n"],
            "ll1x2": round(m["ll1x2"], 5),
            "acc1x2": round(m["acc1x2"], 5),
            "brier1x2": round(m["brier1x2"], 5),
            "llOU": round(m["llOU"], 5),
            "accOU": round(m["accOU"], 5),
            "accBtts": round(m["accBtts"], 5),
        })
    lls = [x["ll1x2"] for x in monthly]
    accs = [x["acc1x2"] for x in monthly]
    stability = {
        "months": len(monthly),
        "ll1x2Min": round(min(lls), 5) if lls else None,
        "ll1x2Max": round(max(lls), 5) if lls else None,
        "ll1x2Std": round(_std(lls), 5) if lls else None,
        "acc1x2Min": round(min(accs), 5) if accs else None,
        "acc1x2Max": round(max(accs), 5) if accs else None,
        "latestMonth": monthly[-1]["month"] if monthly else None,
    }

    metrics_out = {k: (round(v, 6) if isinstance(v, float) else v)
                   for k, v in metrics.items()}
    return {
        "n": metrics["n"],
        "startDate": rs[0].get("date") if rs else None,
        "endDate": rs[-1].get("date") if rs else None,
        "metrics": metrics_out,
        "ci95": ci95,
        "significance": significance,
        "reliability": reliability,
        "ece": round(metrics["ece1x2"], 5),
        "eceBuckets": ece_buckets(rs),
        "monthly": monthly,
        "stability": stability,
        "nBoot": int(n_boot),
        "seed": int(seed),
    }


# ---------------------------------------------------------------------
# 数据指纹
# ---------------------------------------------------------------------
def data_fingerprint(matches):
    """数据集内容指纹：按 (日期, 主队, 客队, 比分) 排序后 SHA-256 取前 16 位。

    与输入顺序无关；任何比分/队名/日期变动都会改变指纹。
    """
    rows = []
    for m in (matches or []):
        if not isinstance(m, dict):
            continue
        d = _to_date(m.get("date"))
        ds = d.isoformat() if d else str(m.get("date") or "")
        try:
            hg = int(m.get("hg", 0))
            ag = int(m.get("ag", 0))
        except (TypeError, ValueError):
            hg = ag = 0
        rows.append((ds, str(m.get("home") or ""), str(m.get("away") or ""), hg, ag))
    rows.sort()
    h = hashlib.sha256()
    for ds, home, away, hg, ag in rows:
        h.update(("%s|%s|%s|%d|%d\n" % (ds, home, away, hg, ag)).encode("utf-8"))
    return h.hexdigest()[:16]


# ---------------------------------------------------------------------
# 模型注册表（版本 + Champion）
# ---------------------------------------------------------------------
_REG_LOCK = threading.RLock()


def _registry_path(path=None):
    if path:
        return path
    env = os.environ.get("FOOTDAD_MODEL_REGISTRY")
    if env:
        return env
    return os.path.join(BASE_DIR, "数据", "模型注册表.json")


def _now_str():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _read_raw(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (FileNotFoundError, ValueError, OSError):
        data = None
    if not isinstance(data, dict):
        data = {}
    versions = []
    for v in (data.get("versions") or []):
        if isinstance(v, dict) and v.get("id"):
            item = dict(v)
            item.pop("champion", None)
            versions.append(item)
    champion = str(data.get("championId") or "")
    if champion and not any(str(v.get("id")) == champion for v in versions):
        champion = ""
    return {
        "versions": versions,
        "championId": champion,
        "updatedAt": str(data.get("updatedAt") or ""),
    }


def _write_raw(path, reg):
    """原子写：先写同目录临时文件再 os.replace，避免写一半损坏注册表。"""
    d = os.path.dirname(os.path.abspath(path))
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    payload = {
        "versions": [{k: v for k, v in x.items() if k != "champion"}
                     for x in (reg.get("versions") or [])],
        "championId": reg.get("championId") or "",
        "updatedAt": reg.get("updatedAt") or "",
    }
    tmp = "%s.tmp.%d.%d" % (path, os.getpid(), threading.get_ident())
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _decorate(reg):
    cid = reg.get("championId") or ""
    versions = []
    for v in reg.get("versions") or []:
        item = dict(v)
        item.pop("champion", None)
        item["champion"] = bool(cid and str(v.get("id")) == cid)
        versions.append(item)
    return {
        "versions": versions,
        "championId": cid,
        "updatedAt": reg.get("updatedAt") or "",
    }


def load_registry(path=None):
    """读取注册表；文件不存在或损坏时返回空结构（不报错）。"""
    p = _registry_path(path)
    with _REG_LOCK:
        return _decorate(_read_raw(p))


def register_version(entry, path=None):
    """登记一个新模型版本；首个版本自动设为 Champion。

    entry 由调用方组装（label/notes/dataFile/fingerprint/params/metrics 等），
    id 与 createdAt 由注册表生成。返回 {"version", "championId", "registry"}。
    """
    if not isinstance(entry, dict):
        raise ValueError("模型版本信息格式不对")
    p = _registry_path(path)
    with _REG_LOCK:
        reg = _read_raw(p)
        versions = reg["versions"]
        used = {str(v.get("id")) for v in versions}
        ts = int(time.time() * 1000)
        vid = "v%d" % ts
        if vid in used:
            i = 2
            while ("%s-%d" % (vid, i)) in used:
                i += 1
            vid = "%s-%d" % (vid, i)
        rec = {k: v for k, v in entry.items() if k != "champion"}
        rec["id"] = vid
        rec["createdAt"] = _now_str()
        versions.append(rec)
        champion = reg.get("championId") or ""
        if not champion:
            champion = vid
        # 上限 50 个：超限时淘汰最旧的非 Champion 版本
        while len(versions) > 50:
            removed = False
            for i, v in enumerate(versions):
                if str(v.get("id")) not in (champion, vid):
                    versions.pop(i)
                    removed = True
                    break
            if not removed:
                break
        reg["versions"] = versions
        reg["championId"] = champion
        reg["updatedAt"] = _now_str()
        _write_raw(p, reg)
        decorated = _decorate(reg)
        version = next((v for v in decorated["versions"]
                        if str(v.get("id")) == vid), dict(rec))
        return {"version": version, "championId": champion,
                "registry": decorated}


def set_champion(version_id, path=None):
    """把指定版本设为 Champion。"""
    vid = str(version_id or "").strip()
    if not vid:
        raise ValueError("缺少版本 id")
    p = _registry_path(path)
    with _REG_LOCK:
        reg = _read_raw(p)
        if not any(str(v.get("id")) == vid for v in reg["versions"]):
            raise ValueError("注册表里找不到版本：%s" % vid)
        reg["championId"] = vid
        reg["updatedAt"] = _now_str()
        _write_raw(p, reg)
        return {"ok": True, "championId": vid, "registry": _decorate(reg)}


def delete_version(version_id, path=None):
    """删除指定版本；若删的是 Champion，自动提升最新剩余版本（没有则清空）。"""
    vid = str(version_id or "").strip()
    if not vid:
        raise ValueError("缺少版本 id")
    p = _registry_path(path)
    with _REG_LOCK:
        reg = _read_raw(p)
        versions = reg["versions"]
        kept = [v for v in versions if str(v.get("id")) != vid]
        if len(kept) == len(versions):
            raise ValueError("注册表里找不到版本：%s" % vid)
        champion = reg.get("championId") or ""
        if champion == vid:
            champion = str(kept[-1].get("id")) if kept else ""
        reg["versions"] = kept
        reg["championId"] = champion
        reg["updatedAt"] = _now_str()
        _write_raw(p, reg)
        return {"ok": True, "deleted": vid, "championId": champion,
                "registry": _decorate(reg)}


# ---------------------------------------------------------------------
# 漂移监控
# ---------------------------------------------------------------------
def drift_report(matches, summary=None, model=None, today=None):
    """数据分布漂移 + 性能漂移 + 校准偏差监控报告。

    - 数据漂移：最近 30% 比赛 vs 全量的场均进球、主胜/平局比例差；
    - 时效：最近一场比赛距今天数（today 可传固定日期，保证可复现）；
    - 性能漂移：summary.monthly 最新月份 LogLoss vs 此前月份加权均值；
    - 校准偏差：summary.reliability 的预测均值与实际频率差；
    - 返回 alerts（level=warn/critical）与总体 status。小样本不误报。
    """
    alerts = []

    def add_alert(level, code, title, detail):
        alerts.append({"level": level, "code": code,
                       "title": title, "detail": detail})

    rows = []
    for m in (matches or []):
        if not isinstance(m, dict):
            continue
        try:
            hg = int(m.get("hg", 0))
            ag = int(m.get("ag", 0))
        except (TypeError, ValueError):
            continue
        rows.append((_to_date(m.get("date")), hg, ag, m))
    rows.sort(key=lambda x: (x[0] or datetime.date.min))
    n = len(rows)
    today_d = _to_date(today) or datetime.date.today()

    thresholds = {
        "staleWarnDays": DRIFT_STALE_WARN_DAYS,
        "staleCritDays": DRIFT_STALE_CRIT_DAYS,
        "goalsWarn": DRIFT_GOALS_WARN, "goalsCrit": DRIFT_GOALS_CRIT,
        "homeRateWarn": DRIFT_HOME_WARN, "homeRateCrit": DRIFT_HOME_CRIT,
        "perfWarn": DRIFT_PERF_WARN, "perfCrit": DRIFT_PERF_CRIT,
        "calibWarn": DRIFT_CALIB_WARN, "calibCrit": DRIFT_CALIB_CRIT,
        "shortSamples": DRIFT_SHORT_SAMPLES, "minData": DRIFT_MIN_DATA,
    }

    perf = {"available": False}
    model_info = None
    if isinstance(model, dict):
        model_info = {
            "model": model.get("model"),
            "nMatches": model.get("n_matches"),
            "nTeams": len(model.get("attack") or {}),
            "halfLife": model.get("half_life_days"),
            "ridge": model.get("ridge"),
            "rho": model.get("rho"),
            "drawBoost": model.get("draw_boost"),
            "refDate": model.get("ref_date"),
            "homeAwaySplit": bool(model.get("home_away_split")),
        }

    if n == 0:
        add_alert("critical", "empty_data", "数据集为空",
                  "没有任何比赛记录，无法评估漂移")
        return {
            "generatedAt": _now_str(),
            "data": {
                "n": 0, "teams": 0, "startDate": None, "endDate": None,
                "fingerprint": data_fingerprint([]), "lastMatchDaysAgo": None,
                "avgGoals": None, "recentAvgGoals": None,
                "homeRate": None, "drawRate": None, "awayRate": None,
                "recentHomeRate": None, "recentDrawRate": None,
                "recentAwayRate": None,
            },
            "dataDrift": {"window": 0, "goalsShift": None, "homeRateShift": None,
                          "drawRateShift": None, "avgGoalsOverall": None,
                          "avgGoalsRecent": None},
            "performance": perf,
            "model": model_info,
            "alerts": alerts,
            "status": {"level": "critical", "label": "预警", "warnings": len(alerts)},
            "thresholds": thresholds,
            "note": "漂移监控用于发现数据与模型表现的偏移；告警只提示复核，不会自动改动模型或数据。",
        }

    dates = [x[0] for x in rows if x[0] is not None]
    start_date = dates[0].isoformat() if dates else None
    end_date = dates[-1].isoformat() if dates else None
    days_since = (today_d - dates[-1]).days if dates else None
    teams = len({m.get("home") for _, _, _, m in rows}
                | {m.get("away") for _, _, _, m in rows})

    def _stats(part):
        k = len(part)
        if not k:
            return {"avgGoals": 0.0, "homeRate": 0.0, "drawRate": 0.0, "awayRate": 0.0}
        return {
            "avgGoals": sum(h + a for _, h, a, _ in part) / k,
            "homeRate": sum(1 for _, h, a, _ in part if h > a) / k,
            "drawRate": sum(1 for _, h, a, _ in part if h == a) / k,
            "awayRate": sum(1 for _, h, a, _ in part if h < a) / k,
        }

    overall = _stats(rows)
    recent_n = max(1, int(round(n * 0.30))) if n >= 10 else n
    recent = _stats(rows[-recent_n:])
    goals_shift = recent["avgGoals"] - overall["avgGoals"]
    home_shift = recent["homeRate"] - overall["homeRate"]
    draw_shift = recent["drawRate"] - overall["drawRate"]

    # ---- 时效告警 ----
    if days_since is not None:
        if days_since > DRIFT_STALE_CRIT_DAYS:
            add_alert("critical", "stale_data", "数据过期",
                      "最近一场比赛在 %s，距参考日 %d 天（阈值 %d 天），"
                      "建议先更新赛果再参考模型输出"
                      % (end_date, days_since, DRIFT_STALE_CRIT_DAYS))
        elif days_since > DRIFT_STALE_WARN_DAYS:
            add_alert("warn", "stale_data", "数据偏旧",
                      "最近一场比赛在 %s，距参考日 %d 天（阈值 %d 天）"
                      % (end_date, days_since, DRIFT_STALE_WARN_DAYS))

    # ---- 样本量告警 ----
    if n < DRIFT_SHORT_SAMPLES:
        add_alert("warn", "short_samples", "样本偏少",
                  "当前仅 %d 场（建议 %d 场以上），漂移统计波动较大"
                  % (n, DRIFT_SHORT_SAMPLES))

    # ---- 数据分布漂移告警（样本足够才判定）----
    if n >= DRIFT_MIN_DATA:
        if abs(goals_shift) > DRIFT_GOALS_CRIT:
            add_alert("critical", "goals_shift", "进球分布显著变化",
                      "最近 %d 场场均进球 %.2f，全量 %.2f，变化 %+.2f"
                      % (recent_n, recent["avgGoals"], overall["avgGoals"], goals_shift))
        elif abs(goals_shift) > DRIFT_GOALS_WARN:
            add_alert("warn", "goals_shift", "进球分布偏移",
                      "最近 %d 场场均进球 %.2f，全量 %.2f，变化 %+.2f"
                      % (recent_n, recent["avgGoals"], overall["avgGoals"], goals_shift))
        if abs(home_shift) > DRIFT_HOME_CRIT:
            add_alert("critical", "home_rate_shift", "主胜率显著变化",
                      "最近 %d 场主胜率 %.1f%%，全量 %.1f%%，变化 %+.1f 个百分点"
                      % (recent_n, recent["homeRate"] * 100,
                         overall["homeRate"] * 100, home_shift * 100))
        elif abs(home_shift) > DRIFT_HOME_WARN:
            add_alert("warn", "home_rate_shift", "主胜率偏移",
                      "最近 %d 场主胜率 %.1f%%，全量 %.1f%%，变化 %+.1f 个百分点"
                      % (recent_n, recent["homeRate"] * 100,
                         overall["homeRate"] * 100, home_shift * 100))

    # ---- 性能漂移 + 校准偏差（依赖 benchmark 的 summarize 结果）----
    if isinstance(summary, dict) and summary.get("n"):
        sm = summary.get("metrics") or {}
        monthly = summary.get("monthly") or []
        perf = {
            "available": True,
            "n": summary.get("n"),
            "startDate": summary.get("startDate"),
            "endDate": summary.get("endDate"),
            "metrics": {k: sm.get(k) for k in
                        ("acc1x2", "ll1x2", "brier1x2", "ece1x2",
                         "accOU", "llOU", "accBtts")},
            "reliability": summary.get("reliability"),
            "monthly": monthly,
            "latestMonth": monthly[-1] if monthly else None,
            "perfDrift": None,
        }
        if len(monthly) >= 2 and int(monthly[-1].get("n") or 0) >= 5:
            latest = monthly[-1]
            prev = monthly[:-1]
            prev_n = sum(int(x.get("n") or 0) for x in prev)
            if prev_n > 0:
                prev_ll = sum(float(x.get("ll1x2") or 0.0) * int(x.get("n") or 0)
                              for x in prev) / prev_n
                cur_ll = float(latest.get("ll1x2") or 0.0)
                delta = cur_ll - prev_ll
                perf["perfDrift"] = {
                    "month": latest.get("month"),
                    "n": int(latest.get("n") or 0),
                    "latestLL": round(cur_ll, 5),
                    "baselineLL": round(prev_ll, 5),
                    "delta": round(delta, 5),
                }
                if delta > DRIFT_PERF_CRIT:
                    add_alert("critical", "perf_drift", "近期性能明显下降",
                              "%s 对数损失 %.4f，高于此前加权均值 %.4f（%+.4f）"
                              % (latest.get("month"), cur_ll, prev_ll, delta))
                elif delta > DRIFT_PERF_WARN:
                    add_alert("warn", "perf_drift", "近期性能下滑",
                              "%s 对数损失 %.4f，高于此前加权均值 %.4f（%+.4f）"
                              % (latest.get("month"), cur_ll, prev_ll, delta))

        rel = summary.get("reliability") or {}
        devs = []
        for key, label in (("home", "主胜"), ("draw", "平局"), ("away", "客胜"),
                           ("over25", "大 2.5 球"), ("btts", "双方进球")):
            item = rel.get(key) or {}
            diff = item.get("diff")
            if diff is None:
                continue
            try:
                dv = float(diff)
            except (TypeError, ValueError):
                continue
            devs.append((abs(dv), label, item, dv))
        if devs:
            devs.sort(key=lambda x: x[0], reverse=True)
            worst_abs, label, item, dv = devs[0]
            detail = ("%s 预测均值 %s%% vs 实际 %s%%（偏差 %+.1f 个百分点）"
                      % (label,
                         "%.1f" % (float(item.get("predicted")) * 100)
                         if item.get("predicted") is not None else "—",
                         "%.1f" % (float(item.get("actual")) * 100)
                         if item.get("actual") is not None else "—",
                         dv * 100))
            if worst_abs > DRIFT_CALIB_CRIT:
                add_alert("critical", "calibration", "概率校准偏差过大", detail)
            elif worst_abs > DRIFT_CALIB_WARN:
                add_alert("warn", "calibration", "概率校准轻微偏差", detail)

    levels = [a["level"] for a in alerts]
    if "critical" in levels:
        status = {"level": "critical", "label": "预警", "warnings": len(alerts)}
    elif alerts:
        status = {"level": "warn", "label": "关注", "warnings": len(alerts)}
    else:
        status = {"level": "ok", "label": "健康", "warnings": 0}

    return {
        "generatedAt": _now_str(),
        "data": {
            "n": n, "teams": teams,
            "startDate": start_date, "endDate": end_date,
            "fingerprint": data_fingerprint([x[3] for x in rows]),
            "lastMatchDaysAgo": days_since,
            "avgGoals": round(overall["avgGoals"], 3),
            "recentAvgGoals": round(recent["avgGoals"], 3),
            "homeRate": round(overall["homeRate"], 4),
            "drawRate": round(overall["drawRate"], 4),
            "awayRate": round(overall["awayRate"], 4),
            "recentHomeRate": round(recent["homeRate"], 4),
            "recentDrawRate": round(recent["drawRate"], 4),
            "recentAwayRate": round(recent["awayRate"], 4),
        },
        "dataDrift": {
            "window": recent_n,
            "goalsShift": round(goals_shift, 3),
            "homeRateShift": round(home_shift, 4),
            "drawRateShift": round(draw_shift, 4),
            "avgGoalsOverall": round(overall["avgGoals"], 3),
            "avgGoalsRecent": round(recent["avgGoals"], 3),
        },
        "performance": perf,
        "model": model_info,
        "alerts": alerts,
        "status": status,
        "thresholds": thresholds,
        "note": "漂移监控用于发现数据与模型表现的偏移；告警只提示复核，不会自动改动模型或数据。",
    }
