"""
=====================================================================
市场专家层 · 每个竞彩玩法一个独立校准模型
---------------------------------------------------------------------
系统默认所有玩法从同一个比分矩阵派生（完全自洽）。本模块把这层
拆开：1X2、总进球、BTTS、让球、半全场各自训练一组独立参数
（softmax 温度 + 类别偏置），逐市场用时间前向验证决定启用或回退。

训练样本：对每场历史比赛，只用「该场之前」的数据拟合 Dixon-Coles，
得到当时的比分矩阵与各市场基础概率——与回测同口径、无未来信息。
校准器：  z_k = a·log(p_k) + b_k  → softmax；Adam + 向基线收缩的 L2。
启用规则：验证集（时间后 25%）logloss 相对改善 ≥0.2% 且样本充足。

比分榜单与半场 1X2 保持矩阵：比分 Top1 是 argmax 玩法（校准只改
排名不改信息，已实证无增益）；半场样本不足时半全场自动回退矩阵。

纯标准库实现，训练结果落盘 数据/市场专家.json，分析时按文件
mtime 缓存加载，不影响任何现有主流程。
=====================================================================
"""

import json
import math
import os
import threading
import time

import football_model as fm

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
EXPERT_FILE = os.path.join(BASE_DIR, "数据", "市场专家.json")
SAMPLE_FILE = os.path.join(BASE_DIR, "数据", "市场专家-样本.json")

MIN_VALID = 80          # 验证集样本下限：低于它不做决定
HCAP_MIN_VALID = 40     # 让球每个让球线桶的验证样本下限
MIN_GAIN = 0.998        # 验证 logloss 至少改善 0.2% 才启用
MARKETS = ("1x2", "goals", "btts", "hcap", "htft")

_LOCK = threading.Lock()
_CACHE = {"mtime": None, "data": None}


# ---------------------------------------------------------------------
# 校准器：softmax 温度 + 偏置（b 的最后一类固定 0 消除平移不定性）
# ---------------------------------------------------------------------
def _forward(lp, cal):
    """lp = 各市场基础概率的 log；cal = (a, b)；返回校准后的概率。"""
    a, b = cal
    k = len(lp)
    z = [a * lp[j] + (b[j] if j < k - 1 else 0.0) for j in range(k)]
    mx = max(z)
    e = [math.exp(x - mx) for x in z]
    s = sum(e)
    return [x / s for x in e]


def _logloss(lp_rows, ys, cal):
    ll = 0.0
    for lp, t in zip(lp_rows, ys):
        q = _forward(lp, cal)
        ll -= math.log(max(q[t], 1e-12))
    return ll / len(lp_rows) if lp_rows else 0.0


def _fit_softmax(lp_rows, ys, k, lam=1.0, iters=900, lr=0.08):
    """Adam 拟合 (a, b)：交叉熵 + lam·[(a-1)² + Σb²]（向基线收缩）。"""
    n = len(lp_rows)
    a, b = 1.0, [0.0] * (k - 1)
    par = [a] + b                      # 参数向量，长度 k
    m1 = [0.0] * k
    m2 = [0.0] * k
    beta1, beta2, eps = 0.9, 0.999, 1e-8
    for it in range(1, iters + 1):
        ga = 0.0
        gb = [0.0] * (k - 1)
        for lp, t in zip(lp_rows, ys):
            q = _forward(lp, (par[0], par[1:]))
            for j in range(k):
                g = q[j] - (1.0 if j == t else 0.0)
                ga += g * lp[j]
                if j < k - 1:
                    gb[j] += g
        grad = [ga / n + 2.0 * lam * (par[0] - 1.0) / n]
        grad += [gb[j] / n + 2.0 * lam * par[j + 1] / n for j in range(k - 1)]
        for j in range(k):
            m1[j] = beta1 * m1[j] + (1 - beta1) * grad[j]
            m2[j] = beta2 * m2[j] + (1 - beta2) * grad[j] * grad[j]
            mh = m1[j] / (1 - beta1 ** it)
            vh = m2[j] / (1 - beta2 ** it)
            par[j] -= lr * mh / (math.sqrt(vh) + eps)
    return par[0], [round(x, 6) for x in par[1:]]


# ---------------------------------------------------------------------
# 样本收集：时间前向拟合（与回测同口径），带文件缓存
# ---------------------------------------------------------------------
def _to_log(probs):
    return [math.log(max(p, 1e-12)) for p in probs]


def _h1_share(train):
    share, _ = fm.estimate_h1_share(train)
    return share


def _htft_probs(P1, P2, mg=10):
    """两段比分矩阵 → 9 档半全场（顺序：半场主/平/客 × 全场主/平/客）。"""
    n = mg + 1
    grid = [[0.0] * 3 for _ in range(3)]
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
                    grid[a][b] += ph * pk
    return [grid[a][b] for a in range(3) for b in range(3)]


def collect_samples(matches, half_life, ridge, sample_key,
                    league_of=None, league_strength=None):
    """逐场用「该场之前」的数据拟合 → 各市场基础概率与真实结果。

    结果按 sample_key 缓存到 SAMPLE_FILE；数据/参数/联赛配置变了才重算。
    """
    try:
        with open(SAMPLE_FILE, "r", encoding="utf-8") as f:
            cached = json.load(f)
        if cached.get("key") == sample_key:
            return cached.get("rows") or []
    except (OSError, ValueError):
        pass

    ms = matches
    n_teams = len({m["home"] for m in ms} | {m["away"] for m in ms})
    min_train = min(len(ms) // 2, max(60, n_teams * 8))
    rows = []
    for k in range(min_train, len(ms)):
        m = ms[k]
        try:
            model = fm.fit_model(ms[:k], half_life, ridge, max_iter=120,
                                 tol=1e-6, ref_date=m["date"])
        except Exception:
            continue
        try:
            lh, la = fm.expected_goals(model, m["home"], m["away"])
        except KeyError:
            lh = math.exp(model["mu"] + model["home_adv"])
            la = math.exp(model["mu"])
        ratio = fm.league_ratio_static(league_of, league_strength,
                                       m["home"], m["away"])
        if ratio != 1.0:
            lh, la = lh * ratio, la / ratio
        P = fm.score_matrix(lh, la, model["rho"], 10)
        P = fm.draw_calibrate(P, model.get("draw_boost", 1.0))
        n = 11

        # 近期 5 场积分率（截至该场之前），AI 融合层用作特征
        def form_rate(t):
            pts = cnt = 0
            for x in reversed(ms[:k]):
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
        p_h = sum(P[i][j] for i in range(n) for j in range(n) if i > j)
        p_d = sum(P[i][i] for i in range(n))
        p_a = max(0.0, 1.0 - p_h - p_d)
        goals = [0.0] * 8
        for i in range(n):
            for j in range(n):
                goals[min(i + j, 7)] += P[i][j]
        p_yes = sum(P[i][j] for i in range(1, n) for j in range(1, n))
        fl = fm.fair_line(P)
        line = min(range(-3, 4), key=lambda l: (abs(l - fl), l))
        hc = [0.0, 0.0, 0.0]
        for i in range(n):
            for j in range(n):
                s = (i - j) + line
                hc[0 if s > 0 else (1 if s == 0 else 2)] += P[i][j]
        margin = m["hg"] - m["ag"] + line
        row = {
            "d": m["date"].isoformat(),
            "home": m["home"], "away": m["away"],
            "lh": lh, "la": la, "ratio": ratio,
            "boost": model.get("draw_boost", 1.0),
            "formd": form_rate(m["home"]) - form_rate(m["away"]),
            "1x2": [p_h, p_d, p_a],
            "y1x2": 0 if m["hg"] > m["ag"] else (1 if m["hg"] == m["ag"] else 2),
            "goals": goals,
            "ygoals": min(m["hg"] + m["ag"], 7),
            "btts": [1.0 - p_yes, p_yes],
            "ybtts": 1 if (m["hg"] > 0 and m["ag"] > 0) else 0,
            "hcap": hc, "hcapLine": line,
            "yhcap": 0 if margin > 0 else (1 if margin == 0 else 2),
        }
        ht = m.get("ht")
        if ht:
            share = _h1_share(ms[:k])
            P1 = fm.score_matrix(lh * share, la * share, model["rho"], 10)
            P2 = fm.score_matrix(lh * (1 - share), la * (1 - share), model["rho"], 10)
            row["htft"] = _htft_probs(P1, P2)
            ha = 0 if ht[0] > ht[1] else (1 if ht[0] == ht[1] else 2)
            fa = row["y1x2"]
            row["yhtft"] = ha * 3 + fa
        rows.append(row)
    try:
        os.makedirs(os.path.dirname(SAMPLE_FILE), exist_ok=True)
        with open(SAMPLE_FILE, "w", encoding="utf-8") as f:
            json.dump({"key": sample_key, "rows": rows}, f, ensure_ascii=False)
    except OSError:
        pass
    return rows


# ---------------------------------------------------------------------
# 训练：逐市场拟合 + 时间前向验证决定启用
# ---------------------------------------------------------------------
def _split(rows):
    cut = int(len(rows) * 0.75)
    return rows[:cut], rows[cut:]


def _fit_market(rows, key, target, k, min_valid=MIN_VALID):
    """单市场：训练集拟合，验证集与基线比较，返回参数与报告。"""
    train, valid = _split(rows)
    lp_tr = [_to_log(r[key]) for r in train]
    y_tr = [r[target] for r in train]
    lp_va = [_to_log(r[key]) for r in valid]
    y_va = [r[target] for r in valid]
    out = {"enabled": False, "a": 1.0, "b": [0.0] * (k - 1),
           "validN": len(valid), "trainN": len(train)}
    if len(valid) < min_valid:
        out["reason"] = "验证样本不足（%d < %d）" % (len(valid), min_valid)
        return out
    a, b = _fit_softmax(lp_tr, y_tr, k)
    base_ll = _logloss(lp_va, y_va, (1.0, [0.0] * (k - 1)))
    exp_ll = _logloss(lp_va, y_va, (a, b))
    out.update({"a": a, "b": b, "baseLL": round(base_ll, 5),
                "expertLL": round(exp_ll, 5)})
    out["enabled"] = exp_ll < base_ll * MIN_GAIN
    if not out["enabled"]:
        out["reason"] = "验证无增益（%.4f → %.4f）" % (base_ll, exp_ll)
    return out


def train(matches, half_life, ridge, sample_key,
          league_of=None, league_strength=None, progress=None):
    """训练全部市场专家，落盘并返回报告。"""
    t0 = time.time()
    if progress:
        progress("收集时间前向样本…")
    rows = collect_samples(matches, half_life, ridge, sample_key,
                           league_of, league_strength)
    if len(rows) < 60:
        raise ValueError("可用于训练的历史样本只有 %d 场（至少 60 场），"
                         "请补充更多比赛数据" % len(rows))
    report = {"n": len(rows), "markets": {}}
    specs = (("1x2", "1x2", "y1x2", 3), ("goals", "goals", "ygoals", 8),
             ("btts", "btts", "ybtts", 2), ("htft", "htft", "yhtft", 9))
    for name, key, target, k in specs:
        if progress:
            progress("训练 %s 专家…" % name)
        sub = [r for r in rows if key in r]
        if not sub:
            report["markets"][name] = {"enabled": False, "reason": "没有该市场样本"}
            continue
        report["markets"][name] = _fit_market(sub, key, target, k)
    # 让球：按 |line| 分桶独立拟合
    if progress:
        progress("训练让球专家…")
    train, valid = _split(rows)
    buckets = {}
    for bk in range(4):
        tr = [r for r in train if min(3, abs(r["hcapLine"])) == bk]
        va = [r for r in valid if min(3, abs(r["hcapLine"])) == bk]
        out = {"enabled": False, "a": 1.0, "b": [0.0, 0.0],
               "validN": len(va), "trainN": len(tr)}
        if len(va) < HCAP_MIN_VALID:
            out["reason"] = "验证样本不足（%d < %d）" % (len(va), HCAP_MIN_VALID)
        else:
            a, b = _fit_softmax([_to_log(r["hcap"]) for r in tr],
                                [r["yhcap"] for r in tr], 3)
            base_ll = _logloss([_to_log(r["hcap"]) for r in va],
                               [r["yhcap"] for r in va], (1.0, [0.0, 0.0]))
            exp_ll = _logloss([_to_log(r["hcap"]) for r in va],
                              [r["yhcap"] for r in va], (a, b))
            out.update({"a": a, "b": b, "baseLL": round(base_ll, 5),
                        "expertLL": round(exp_ll, 5)})
            out["enabled"] = exp_ll < base_ll * MIN_GAIN
            if not out["enabled"]:
                out["reason"] = "验证无增益（%.4f → %.4f）" % (base_ll, exp_ll)
        buckets[str(bk)] = out
    report["markets"]["hcap"] = {
        "enabled": any(v.get("enabled") for v in buckets.values()),
        "buckets": buckets,
    }
    data = {
        "trainedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        "sampleKey": sample_key,
        "n": len(rows),
        "markets": report["markets"],
    }
    os.makedirs(os.path.dirname(EXPERT_FILE), exist_ok=True)
    with open(EXPERT_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    report["trainedAt"] = data["trainedAt"]
    report["elapsed"] = round(time.time() - t0, 1)
    return report


# ---------------------------------------------------------------------
# 加载与应用
# ---------------------------------------------------------------------
def load_experts():
    """读专家文件（按 mtime 缓存）；不存在返回 None。"""
    try:
        mtime = os.path.getmtime(EXPERT_FILE)
    except OSError:
        return None
    with _LOCK:
        if _CACHE["mtime"] == mtime:
            return _CACHE["data"]
    try:
        with open(EXPERT_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    with _LOCK:
        _CACHE["mtime"] = mtime
        _CACHE["data"] = data
    return data


def apply_probs(market, probs):
    """概率列表 → 校准后的概率列表（市场未启用时原样返回）。"""
    if not (market or {}).get("enabled"):
        return list(probs)
    return _forward(_to_log(probs), (market["a"], market["b"]))


def apply_hcap(hcap_market, probs, line):
    """让球三档按 |line| 桶校准；该桶未启用时原样返回。"""
    if not (hcap_market or {}).get("enabled"):
        return list(probs)
    bucket = (hcap_market.get("buckets") or {}).get(str(min(3, abs(int(line))))) or {}
    if not bucket.get("enabled"):
        return list(probs)
    return _forward(_to_log(probs), (bucket["a"], bucket["b"]))


def status(experts):
    """给前端/接口的紧凑状态。"""
    if not experts:
        return {"trained": False, "markets": {}}
    out = {"trained": True, "trainedAt": experts.get("trainedAt"),
           "n": experts.get("n"), "markets": {}}
    for name, m in (experts.get("markets") or {}).items():
        if name == "hcap":
            buckets = m.get("buckets") or {}
            used = sum(1 for b in buckets.values() if b.get("enabled"))
            base = [b for b in buckets.values() if b.get("baseLL") is not None]
            out["markets"][name] = {
                "mode": "expert" if m.get("enabled") else "matrix",
                "bucketsUsed": used, "buckets": len(buckets),
                "baseLL": round(sum(b["baseLL"] for b in base) / len(base), 4) if base else None,
                "expertLL": round(sum(b["expertLL"] for b in base if b.get("expertLL") is not None)
                                  / max(1, len([b for b in base if b.get("expertLL") is not None])), 4) if base else None,
            }
        else:
            out["markets"][name] = {
                "mode": "expert" if m.get("enabled") else "matrix",
                "baseLL": m.get("baseLL"), "expertLL": m.get("expertLL"),
                "validN": m.get("validN"), "reason": m.get("reason"),
            }
    return out
