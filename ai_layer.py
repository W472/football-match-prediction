"""
=====================================================================
AI 融合层 · 纯标准库小型神经网络（MLP）叠在比分矩阵 / 市场专家之上
---------------------------------------------------------------------
定位：市场专家层是「线性校准」（softmax 温度 + 类别偏置），本模块
把它升级为非线性学习器——每个玩法（1X2 / 总进球 / BTTS）训练一个
小神经网络，输入 = 矩阵基础概率 + 本场赛况特征，输出 = 各档概率，
再与生产概率（矩阵或专家校准后）按验证集选出的权重融合。

特征（全部取自「该场之前」的信息，与专家层同一份时间前向样本）：
    矩阵基础概率的 log、ln λ主、ln λ客、ln(λ总)、ln 联赛强度比、
    平局校准系数、两队近 5 场积分率差。

启用门槛（比专家更严，因为验证集上还要选融合权重）：
验证集 LogLoss 相对生产基线改善 ≥ 0.3% 才启用，否则该玩法保持现状。
3 个固定种子的网络取平均降低方差；全流程纯标准库，训练结果落盘
数据/AI层.json，分析/回测按文件 mtime 缓存加载。
=====================================================================
"""

import json
import math
import os
import random
import threading
import time

import market_experts as mexp

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
AI_FILE = os.path.join(BASE_DIR, "数据", "AI层.json")

MIN_TRAIN = 120          # 训练样本下限
MIN_VALID = 80           # 验证样本下限
MIN_GAIN = 0.997         # 验证 LogLoss 至少改善 0.3% 才启用
HIDDEN = 12              # 隐层宽度（纯标准库训练速度与容量折中）
ITERS = 520              # 全批量 Adam 迭代
LR = 0.02
LAM = 5e-4               # 权重 L2
SEEDS = (42, 43)         # 双种子集成
BLEND_WS = (0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8)

MARKETS = {"1x2": ("y1x2", 3), "goals": ("ygoals", 8), "btts": ("ybtts", 2)}

_LOCK = threading.Lock()
_CACHE = {"mtime": None, "data": None}


# ---------------------------------------------------------------------
# 特征构造：矩阵基础概率 + 赛况特征
# ---------------------------------------------------------------------
def _feats(base_probs, lh, la, ratio, boost, formd):
    lh = max(lh or 0.05, 1e-4)
    la = max(la or 0.05, 1e-4)
    return ([math.log(max(p, 1e-12)) for p in base_probs] +
            [math.log(lh), math.log(la), math.log(lh + la),
             math.log(max(ratio or 1.0, 1e-4)),
             boost if boost is not None else 1.0,
             formd if formd is not None else 0.0])


def _row_feats(row, key):
    if row.get("lh") is None:
        return None
    return _feats(row[key], row.get("lh"), row.get("la"),
                  row.get("ratio"), row.get("boost"), row.get("formd"))


def _standardize(feats):
    nin = len(feats[0])
    n = len(feats)
    mu = [sum(f[j] for f in feats) / n for j in range(nin)]
    sd = []
    for j in range(nin):
        v = sum((f[j] - mu[j]) ** 2 for f in feats) / n
        sd.append(max(math.sqrt(v), 1e-6))
    return mu, sd


def _apply_std(x, mu, sd):
    return [(x[j] - mu[j]) / sd[j] for j in range(len(x))]


# ---------------------------------------------------------------------
# MLP：tanh 隐层 + softmax 输出，全批量 Adam + L2
# ---------------------------------------------------------------------
def _init_net(nin, nh, nout, seed):
    rng = random.Random(seed)
    s1 = 1.0 / math.sqrt(nin)
    s2 = 1.0 / math.sqrt(nh)
    return {
        "W1": [[rng.gauss(0.0, s1) for _ in range(nin)] for _ in range(nh)],
        "b1": [0.0] * nh,
        "W2": [[rng.gauss(0.0, s2) for _ in range(nh)] for _ in range(nout)],
        "b2": [0.0] * nout,
    }


def _forward(net, x):
    W1, b1, W2, b2 = net["W1"], net["b1"], net["W2"], net["b2"]
    h = [math.tanh(sum(W1[i][j] * x[j] for j in range(len(x))) + b1[i])
         for i in range(len(W1))]
    z = [sum(W2[k][i] * h[i] for i in range(len(h))) + b2[k]
         for k in range(len(W2))]
    mx = max(z)
    e = [math.exp(v - mx) for v in z]
    s = sum(e)
    return [v / s for v in e], h


def _fit_net(feats, ys, k, seed):
    nin = len(feats[0])
    n = len(feats)
    net = _init_net(nin, HIDDEN, k, seed)
    par = (net["W1"], net["b1"], net["W2"], net["b2"])
    m1 = [[[0.0] * len(r) for r in net["W1"]], [0.0] * HIDDEN,
          [[0.0] * len(r) for r in net["W2"]], [0.0] * k]
    m2 = [[[0.0] * len(r) for r in net["W1"]], [0.0] * HIDDEN,
          [[0.0] * len(r) for r in net["W2"]], [0.0] * k]
    beta1, beta2, eps = 0.9, 0.999, 1e-8
    for it in range(1, ITERS + 1):
        gW1 = [[0.0] * nin for _ in range(HIDDEN)]
        gb1 = [0.0] * HIDDEN
        gW2 = [[0.0] * HIDDEN for _ in range(k)]
        gb2 = [0.0] * k
        for x, t in zip(feats, ys):
            q, h = _forward(net, x)
            dz = [q[c] - (1.0 if c == t else 0.0) for c in range(k)]
            for c in range(k):
                gb2[c] += dz[c]
                for i in range(HIDDEN):
                    gW2[c][i] += dz[c] * h[i]
            dh = [0.0] * HIDDEN
            for i in range(HIDDEN):
                s = sum(dz[c] * net["W2"][c][i] for c in range(k))
                dh[i] = s * (1.0 - h[i] * h[i])
            for i in range(HIDDEN):
                gb1[i] += dh[i]
                row = gW1[i]
                for j in range(nin):
                    row[j] += dh[i] * x[j]
        grads = (gW1, gb1, gW2, gb2)
        params = (par[0], par[1], par[2], par[3])
        moments1, moments2 = m1, m2
        for grp in range(4):
            P, G, A, B = params[grp], grads[grp], moments1[grp], moments2[grp]
            lam = LAM if grp in (0, 2) else 0.0     # 只对权重做 L2
            if isinstance(P[0], list):
                for i in range(len(P)):
                    for j in range(len(P[i])):
                        g = G[i][j] / n + 2.0 * lam * P[i][j] / n
                        A[i][j] = beta1 * A[i][j] + (1 - beta1) * g
                        B[i][j] = beta2 * B[i][j] + (1 - beta2) * g * g
                        ah = A[i][j] / (1 - beta1 ** it)
                        bh = B[i][j] / (1 - beta2 ** it)
                        P[i][j] -= LR * ah / (math.sqrt(bh) + eps)
            else:
                for i in range(len(P)):
                    g = G[i] / n + 2.0 * lam * P[i] / n
                    A[i] = beta1 * A[i] + (1 - beta1) * g
                    B[i] = beta2 * B[i] + (1 - beta2) * g * g
                    ah = A[i] / (1 - beta1 ** it)
                    bh = B[i] / (1 - beta2 ** it)
                    P[i] -= LR * ah / (math.sqrt(bh) + eps)
    return {"W1": [[round(v, 6) for v in r] for r in net["W1"]],
            "b1": [round(v, 6) for v in net["b1"]],
            "W2": [[round(v, 6) for v in r] for r in net["W2"]],
            "b2": [round(v, 6) for v in net["b2"]]}


def _net_probs(nets, x):
    q = [0.0] * len(nets[0]["b2"])
    for net in nets:
        p, _ = _forward(net, x)
        for c in range(len(q)):
            q[c] += p[c]
    return [v / len(nets) for v in q]


def _blend(p, q, w):
    return [w * a + (1.0 - w) * b for a, b in zip(p, q)]


def _logloss(probs_rows, ys):
    return -sum(math.log(max(p[t], 1e-12))
                for p, t in zip(probs_rows, ys)) / len(probs_rows)


# ---------------------------------------------------------------------
# 训练：逐市场拟合 + 时间前向验证决定启用
# ---------------------------------------------------------------------
def train(rows, prod_markets):
    """rows = market_experts.collect_samples 的样本（含 lh/la 等特征）；
    prod_markets = 市场专家报告（含 enabled/a/b），用作生产基线。"""
    t0 = time.time()
    out = {"trainedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
           "n": len(rows), "markets": {}}
    for key, (target, k) in MARKETS.items():
        rep = {"enabled": False}
        sub = [r for r in rows if key in r and r.get("lh") is not None]
        if len(sub) < MIN_TRAIN:
            rep["reason"] = "样本不足（%d < %d）" % (len(sub), MIN_TRAIN)
            out["markets"][key] = rep
            continue
        cut = int(len(sub) * 0.75)
        tr, va = sub[:cut], sub[cut:]
        rep.update({"trainN": len(tr), "validN": len(va)})
        if len(va) < MIN_VALID:
            rep["reason"] = "验证样本不足（%d < %d）" % (len(va), MIN_VALID)
            out["markets"][key] = rep
            continue
        Xtr_raw = [_row_feats(r, key) for r in tr]
        Xva_raw = [_row_feats(r, key) for r in va]
        mu, sd = _standardize(Xtr_raw)
        Xtr = [_apply_std(x, mu, sd) for x in Xtr_raw]
        Xva = [_apply_std(x, mu, sd) for x in Xva_raw]
        ytr = [r[target] for r in tr]
        yva = [r[target] for r in va]
        nets = [_fit_net(Xtr, ytr, k, seed) for seed in SEEDS]
        # 生产基线：专家已启用则用校准后概率，否则矩阵概率
        pm = prod_markets.get(key) or {}
        if pm.get("enabled") and pm.get("a") is not None:
            prod_va = [mexp._forward([math.log(max(p, 1e-12)) for p in r[key]],
                                     (pm["a"], pm["b"])) for r in va]
            prod_name = "专家"
        else:
            prod_va = [list(r[key]) for r in va]
            prod_name = "矩阵"
        prod_ll = _logloss(prod_va, yva)
        mlp_va = [_net_probs(nets, x) for x in Xva]
        mlp_ll = _logloss(mlp_va, yva)
        best_ll, best_w, best_probs = prod_ll, 0.0, prod_va
        for w in BLEND_WS:
            bl = [_blend(m, p, w) for m, p in zip(mlp_va, prod_va)]
            ll = _logloss(bl, yva)
            if ll < best_ll:
                best_ll, best_w, best_probs = ll, w, bl
        rep.update({"prodName": prod_name,
                    "prodLL": round(prod_ll, 5),
                    "mlpLL": round(mlp_ll, 5),
                    "bestLL": round(best_ll, 5),
                    "w": best_w})
        # 融合后 vs 纯 MLP：谁在验证集上更好用谁
        rep["method"] = "blend" if best_w else ("mlp" if mlp_ll < prod_ll else "prod")
        rep["enabled"] = best_ll < prod_ll * MIN_GAIN
        if rep["enabled"]:
            rep.update({"nets": nets, "mu": mu, "sd": sd, "k": k})
        else:
            rep["reason"] = "验证无增益（%s %.4f → 融合 %.4f，需改善 %.1f%%）" % (
                prod_name, prod_ll, best_ll, (1 - MIN_GAIN) * 100)
        out["markets"][key] = rep
    try:
        os.makedirs(os.path.dirname(AI_FILE), exist_ok=True)
        with open(AI_FILE, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
    except OSError:
        pass
    out["elapsed"] = round(time.time() - t0, 1)
    return out


# ---------------------------------------------------------------------
# 加载与应用
# ---------------------------------------------------------------------
def load_ai():
    try:
        mtime = os.path.getmtime(AI_FILE)
    except OSError:
        return None
    with _LOCK:
        if _CACHE["mtime"] == mtime:
            return _CACHE["data"]
    try:
        with open(AI_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    with _LOCK:
        _CACHE["mtime"] = mtime
        _CACHE["data"] = data
    return data


def apply_probs(market, base_probs, prod_probs, lh, la, ratio, boost, formd):
    """市场启用时返回「神经网络 × 生产概率」的融合概率，否则原样返回生产概率。"""
    if not (market or {}).get("enabled"):
        return list(prod_probs)
    x = _apply_std(_feats(base_probs, lh, la, ratio, boost, formd),
                   market["mu"], market["sd"])
    q = _net_probs(market["nets"], x)
    w = market.get("w") or 0.0
    if w <= 0:
        return q
    return _blend(q, list(prod_probs), w)


def status(ai):
    """给前端/接口的紧凑状态。"""
    if not ai:
        return {"trained": False, "markets": {}}
    out = {"trained": True, "trainedAt": ai.get("trainedAt"),
           "n": ai.get("n"), "markets": {}}
    for key, m in (ai.get("markets") or {}).items():
        out["markets"][key] = {
            "mode": "ai" if m.get("enabled") else "matrix",
            "enabled": bool(m.get("enabled")),
            "prodLL": m.get("prodLL"), "aiLL": m.get("bestLL"),
            "mlpLL": m.get("mlpLL"), "w": m.get("w"),
            "validN": m.get("validN"), "reason": m.get("reason"),
        }
    return out
