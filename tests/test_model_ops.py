# -*- coding: utf-8 -*-
"""model_ops.py 单元测试：评测指标 / Bootstrap / DM 检验 / 指纹 / 注册表 / 漂移监控。"""

import datetime
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import model_ops  # noqa: E402


def rec(date="2026-11-01", probs=(0.5, 0.25, 0.25), actual=0,
        over=0.6, actual_over=1, btts=0.55, actual_btts=1,
        hcap_pick=0, hcap_actual=0, hit1=True, hit3=False):
    return {
        "date": date, "probs": list(probs), "actual": actual,
        "overProb": over, "actualOver": actual_over,
        "bttsProb": btts, "actualBtts": actual_btts,
        "hcapPick": hcap_pick, "hcapActual": hcap_actual,
        "hitScore1": hit1, "hitScore3": hit3,
    }


class MetricsTest(unittest.TestCase):
    def test_metrics_from_records_basic(self):
        # 两条：第 1 条主胜命中（conf 0.7，桶 70%~80%），第 2 条猜主未中（conf 0.6，桶 60%~70%）
        rs = [
            rec(probs=(0.7, 0.2, 0.1), actual=0, over=0.6, actual_over=1,
                btts=0.55, actual_btts=1, hcap_pick=0, hcap_actual=0,
                hit1=True, hit3=False),
            rec(probs=(0.6, 0.3, 0.1), actual=1, over=0.4, actual_over=0,
                btts=0.45, actual_btts=0, hcap_pick=1, hcap_actual=2,
                hit1=False, hit3=True),
        ]
        m = model_ops.metrics_from_records(rs)
        self.assertEqual(m["n"], 2)
        self.assertEqual(m["acc1x2"], 0.5)
        self.assertAlmostEqual(m["ll1x2"],
                               (-__import__("math").log(0.7)
                                - __import__("math").log(0.3)) / 2, places=6)
        self.assertAlmostEqual(m["llBase"],
                               (-__import__("math").log(0.45)
                                - __import__("math").log(0.25)) / 2, places=6)
        self.assertAlmostEqual(
            m["improvement"], 1.0 - m["ll1x2"] / m["llBase"], places=6)
        self.assertAlmostEqual(m["brier1x2"], 0.5, places=6)
        # ECE = (|1-0.7| + |0-0.6|) / 2 = 0.45（两个桶各 1 条，等权）
        self.assertAlmostEqual(m["ece1x2"], 0.45, places=6)
        self.assertEqual(m["accOU"], 1.0)
        self.assertEqual(m["accBtts"], 1.0)
        self.assertEqual(m["accHcap"], 0.5)
        self.assertEqual(m["accScore1"], 0.5)
        self.assertEqual(m["accScore3"], 0.5)
        self.assertGreater(m["llOU"], 0.0)
        self.assertGreater(m["brierOU"], 0.0)

    def test_metrics_from_records_empty_and_bad(self):
        out = model_ops.metrics_from_records([])
        self.assertEqual(out["n"], 0)
        self.assertEqual(out["ll1x2"], 0.0)
        # 非 dict 记录被忽略（n 只计 dict 条数），无效 probs/actual 自动跳过
        out2 = model_ops.metrics_from_records([None, "bad", {}, {"probs": [1]},
                                               {"probs": [0.5, 0.3, 0.2], "actual": 9}])
        self.assertEqual(out2["n"], 3)
        self.assertEqual(out2["ll1x2"], 0.0)

    def test_ece_buckets(self):
        rs = [rec(probs=(0.92, 0.05, 0.03), actual=0) for _ in range(4)]
        buckets = model_ops.ece_buckets(rs)
        self.assertEqual(len(buckets), 1)
        b = buckets[0]
        self.assertEqual(b["label"], "90%~100%")
        self.assertEqual(b["n"], 4)
        self.assertAlmostEqual(b["confidence"], 0.92, places=4)
        self.assertEqual(b["accuracy"], 1.0)
        self.assertAlmostEqual(b["gap"], 0.08, places=4)
        self.assertEqual(model_ops.ece_buckets([]), [])

    def test_bootstrap_ci_deterministic(self):
        rs = [rec(actual=i % 3, probs=(0.4, 0.3, 0.3)) for i in range(30)]
        fn = lambda s: model_ops.metrics_from_records(s)["acc1x2"]
        a = model_ops.bootstrap_ci(rs, fn, n_boot=60, seed=11)
        b = model_ops.bootstrap_ci(rs, fn, n_boot=60, seed=11)
        self.assertEqual(a, b)
        self.assertEqual(a["nBoot"], 60)
        self.assertLessEqual(a["low"], a["high"])
        self.assertGreaterEqual(a["low"], 0.0)
        self.assertLessEqual(a["high"], 1.0)
        const = model_ops.bootstrap_ci(rs, lambda s: 0.5, n_boot=40)
        self.assertEqual(const["low"], 0.5)
        self.assertEqual(const["high"], 0.5)
        empty = model_ops.bootstrap_ci([], fn)
        self.assertEqual(empty["nBoot"], 0)

    def test_diebold_mariano(self):
        lm = [0.5 + 0.01 * (i % 5) for i in range(30)]
        lb = [1.0 + 0.01 * (i % 5) for i in range(30)]
        dm = model_ops.diebold_mariano(lm, lb)
        self.assertTrue(dm["significant"])
        self.assertEqual(dm["better"], "model")
        self.assertLess(dm["stat"], 0.0)
        self.assertLess(dm["pValue"], 0.05)
        self.assertAlmostEqual(dm["meanDiff"], -0.5, places=5)
        self.assertEqual(dm["lag"], 3)

        dm_base = model_ops.diebold_mariano(lb, lm)
        self.assertTrue(dm_base["significant"])
        self.assertEqual(dm_base["better"], "baseline")
        self.assertGreater(dm_base["stat"], 0.0)

        # 样本 < 10 即使差异明显也不判显著
        dm_small = model_ops.diebold_mariano(lm[:6], lb[:6])
        self.assertFalse(dm_small["significant"])
        self.assertEqual(dm_small["better"], "tie")
        self.assertEqual(dm_small["n"], 6)

        dm_tiny = model_ops.diebold_mariano([0.5], [1.0])
        self.assertEqual(dm_tiny["better"], "tie")
        self.assertEqual(dm_tiny["pValue"], 1.0)
        self.assertIn("Diebold-Mariano", dm_tiny["method"])

    def test_summarize(self):
        rs = []
        for i in range(20):
            rs.append(rec(date="2026-11-%02d" % (i + 1), actual=i % 3,
                          probs=(0.5, 0.25, 0.25), over=0.6,
                          actual_over=(1 if i % 2 else 0)))
        for i in range(20):
            rs.append(rec(date="2026-12-%02d" % (i + 1), actual=(i + 1) % 3,
                          probs=(0.45, 0.3, 0.25), over=0.55,
                          actual_over=(1 if i % 3 else 0)))
        out = model_ops.summarize(rs, n_boot=40, seed=20261223)
        self.assertEqual(out["n"], 40)
        self.assertEqual(out["startDate"], "2026-11-01")
        self.assertEqual(out["endDate"], "2026-12-20")
        self.assertEqual(sorted(out["metrics"].keys()), sorted([
            "n", "acc1x2", "ll1x2", "brier1x2", "ece1x2", "accOU", "llOU",
            "brierOU", "accBtts", "accHcap", "accScore1", "accScore3",
            "llBase", "improvement"]))
        self.assertEqual(sorted(out["ci95"].keys()),
                         ["acc1x2", "brier1x2", "ll1x2", "llOU"])
        for ci in out["ci95"].values():
            self.assertEqual(ci["nBoot"], 40)
            self.assertLessEqual(ci["low"], ci["high"])
        sig = out["significance"]
        for key in ("benchmark", "n", "meanDiff", "dmStat", "pValue",
                    "significant", "better", "lag", "method"):
            self.assertIn(key, sig)
        self.assertEqual(sig["n"], 40)
        self.assertEqual(sorted(out["reliability"].keys()),
                         ["away", "btts", "draw", "home", "over25"])
        self.assertEqual(out["reliability"]["btts"]["n"], 40)
        self.assertAlmostEqual(out["reliability"]["btts"]["predicted"], 0.55, places=4)
        self.assertEqual(out["reliability"]["btts"]["actual"], 1.0)
        self.assertEqual(out["ece"], round(out["metrics"]["ece1x2"], 5))
        self.assertIsInstance(out["eceBuckets"], list)
        self.assertEqual([m["month"] for m in out["monthly"]],
                         ["2026-11", "2026-12"])
        self.assertEqual(out["monthly"][0]["n"], 20)
        st = out["stability"]
        self.assertEqual(st["months"], 2)
        self.assertEqual(st["latestMonth"], "2026-12")
        self.assertLessEqual(st["ll1x2Min"], st["ll1x2Max"])
        self.assertGreaterEqual(st["ll1x2Std"], 0.0)
        self.assertEqual(out["nBoot"], 40)
        self.assertEqual(out["seed"], 20261223)

        empty = model_ops.summarize([])
        self.assertEqual(empty["n"], 0)
        self.assertIsNone(empty["startDate"])
        self.assertEqual(empty["monthly"], [])
        self.assertEqual(empty["stability"]["months"], 0)
        self.assertEqual(empty["significance"]["better"], "tie")


class FingerprintTest(unittest.TestCase):
    def test_fingerprint_order_independent_and_sensitive(self):
        ms = [
            {"date": datetime.date(2026, 1, 1), "home": "A", "away": "B", "hg": 2, "ag": 1},
            {"date": "2026-01-03", "home": "B", "away": "C", "hg": 0, "ag": 0},
        ]
        fp = model_ops.data_fingerprint(ms)
        self.assertEqual(len(fp), 16)
        self.assertEqual(fp, model_ops.data_fingerprint(list(reversed(ms))))
        changed = [dict(ms[0], hg=3), ms[1]]
        self.assertNotEqual(fp, model_ops.data_fingerprint(changed))
        renamed = [dict(ms[0], home="D"), ms[1]]
        self.assertNotEqual(fp, model_ops.data_fingerprint(renamed))
        self.assertEqual(model_ops.data_fingerprint([]),
                         model_ops.data_fingerprint([]))
        self.assertEqual(len(model_ops.data_fingerprint([])), 16)


class RegistryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "注册表.json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_load_missing_returns_empty(self):
        reg = model_ops.load_registry(self.path)
        self.assertEqual(reg, {"versions": [], "championId": "",
                               "updatedAt": ""})

    def test_register_champion_delete_flow(self):
        r1 = model_ops.register_version({"label": "版本一", "metrics": {"ll1x2": 1.0}},
                                        path=self.path)
        v1 = r1["version"]["id"]
        self.assertTrue(r1["version"]["champion"])
        self.assertEqual(r1["championId"], v1)
        self.assertTrue(r1["version"]["createdAt"])
        raw = model_ops._read_raw(self.path)
        self.assertNotIn("champion", raw["versions"][0])

        r2 = model_ops.register_version({"label": "版本二", "champion": True},
                                        path=self.path)
        v2 = r2["version"]["id"]
        self.assertNotEqual(v1, v2)
        self.assertFalse(r2["version"]["champion"])
        self.assertEqual(r2["championId"], v1)

        reg = model_ops.load_registry(self.path)
        self.assertEqual([v["label"] for v in reg["versions"]], ["版本一", "版本二"])
        self.assertEqual([v["champion"] for v in reg["versions"]], [True, False])
        raw = model_ops._read_raw(self.path)
        self.assertNotIn("champion", raw["versions"][0])
        self.assertEqual(raw["championId"], v1)

        sw = model_ops.set_champion(v2, path=self.path)
        self.assertTrue(sw["ok"])
        self.assertEqual(sw["championId"], v2)
        self.assertEqual([v["champion"] for v in sw["registry"]["versions"]],
                         [False, True])

        # 删除 Champion 自动提升最新剩余版本
        dl = model_ops.delete_version(v2, path=self.path)
        self.assertTrue(dl["ok"])
        self.assertEqual(dl["deleted"], v2)
        self.assertEqual(dl["championId"], v1)
        self.assertEqual(len(dl["registry"]["versions"]), 1)

        # 删除最后一个 → 清空 Champion
        dl2 = model_ops.delete_version(v1, path=self.path)
        self.assertEqual(dl2["championId"], "")
        self.assertEqual(dl2["registry"]["versions"], [])

        # 删除不存在的版本
        with self.assertRaises(ValueError):
            model_ops.delete_version("不存在", path=self.path)
        with self.assertRaises(ValueError):
            model_ops.set_champion("不存在", path=self.path)
        with self.assertRaises(ValueError):
            model_ops.set_champion("", path=self.path)
        with self.assertRaises(ValueError):
            model_ops.register_version("bad", path=self.path)

    def test_registry_survives_corrupt_file(self):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("{坏的 json")
        reg = model_ops.load_registry(self.path)
        self.assertEqual(reg["versions"], [])
        out = model_ops.register_version({"label": "恢复"}, path=self.path)
        self.assertEqual(out["registry"]["versions"][0]["label"], "恢复")


def make_matches(n=120, end=datetime.date(2026, 12, 20), pattern=None):
    ms = []
    if pattern is None:
        pattern = [(2, 1), (1, 1), (1, 0), (0, 1), (2, 2), (1, 2),
                   (3, 0), (0, 0), (2, 0), (0, 2)]
    base = end - datetime.timedelta(days=n - 1)
    for i in range(n):
        hg, ag = pattern[i % len(pattern)]
        ms.append({"date": base + datetime.timedelta(days=i),
                   "home": "主%d" % (i % 6), "away": "客%d" % ((i + 1) % 6),
                   "hg": hg, "ag": ag})
    return ms


class DriftTest(unittest.TestCase):
    def test_empty_matches(self):
        rep = model_ops.drift_report([], today=datetime.date(2026, 12, 23))
        self.assertEqual(rep["status"]["level"], "critical")
        self.assertEqual(rep["alerts"][0]["code"], "empty_data")
        self.assertFalse(rep["performance"]["available"])

    def test_healthy_dataset(self):
        ms = make_matches(120)
        rep = model_ops.drift_report(ms, today=datetime.date(2026, 12, 23))
        self.assertEqual(rep["status"]["level"], "ok")
        self.assertEqual(rep["status"]["warnings"], 0)
        self.assertEqual(rep["alerts"], [])
        self.assertEqual(rep["data"]["n"], 120)
        self.assertEqual(rep["data"]["endDate"], "2026-12-20")
        self.assertEqual(rep["data"]["lastMatchDaysAgo"], 3)
        self.assertEqual(len(rep["data"]["fingerprint"]), 16)
        self.assertEqual(rep["dataDrift"]["window"], 36)
        self.assertFalse(rep["performance"]["available"])
        self.assertIn("goalsWarn", rep["thresholds"])

    def test_stale_and_short_samples(self):
        ms = make_matches(60, end=datetime.date(2026, 10, 1))
        rep = model_ops.drift_report(ms, today=datetime.date(2026, 12, 23))
        codes = {a["code"]: a["level"] for a in rep["alerts"]}
        self.assertEqual(codes.get("stale_data"), "critical")
        self.assertEqual(codes.get("short_samples"), "warn")
        self.assertEqual(rep["status"]["level"], "critical")
        self.assertGreater(rep["data"]["lastMatchDaysAgo"], 30)

    def test_goals_distribution_shift(self):
        ms = []
        base = datetime.date(2026, 9, 1)
        for i in range(100):
            if i < 70:
                hg, ag = (0, 0)
            else:
                hg, ag = (5, 5)
            ms.append({"date": base + datetime.timedelta(days=i),
                       "home": "A", "away": "B", "hg": hg, "ag": ag})
        rep = model_ops.drift_report(ms, today=datetime.date(2026, 12, 23))
        codes = {a["code"]: a["level"] for a in rep["alerts"]}
        self.assertEqual(codes.get("goals_shift"), "critical")
        self.assertGreater(rep["dataDrift"]["goalsShift"], 0.80)
        self.assertEqual(rep["status"]["level"], "critical")

    def test_perf_and_calibration_drift_alerts(self):
        ms = make_matches(120)
        summary = {
            "n": 100,
            "startDate": "2026-09-01",
            "endDate": "2026-12-20",
            "metrics": {"acc1x2": 0.45, "ll1x2": 1.1, "brier1x2": 0.6,
                        "ece1x2": 0.08, "accOU": 0.6, "llOU": 0.65,
                        "accBtts": 0.55},
            "monthly": [
                {"month": "2026-11", "n": 50, "ll1x2": 1.0, "acc1x2": 0.5,
                 "brier1x2": 0.6, "llOU": 0.65, "accOU": 0.6, "accBtts": 0.55},
                {"month": "2026-12", "n": 50, "ll1x2": 1.4, "acc1x2": 0.4,
                 "brier1x2": 0.7, "llOU": 0.7, "accOU": 0.55, "accBtts": 0.5},
            ],
            "reliability": {
                "home": {"predicted": 0.5, "actual": 0.65, "diff": 0.15, "n": 50},
                "draw": {"predicted": 0.25, "actual": 0.25, "diff": 0.0, "n": 50},
                "away": {"predicted": 0.25, "actual": 0.2, "diff": -0.05, "n": 50},
                "over25": {"predicted": 0.6, "actual": 0.55, "diff": -0.05, "n": 50},
                "btts": {"predicted": 0.55, "actual": 0.5, "diff": -0.05, "n": 50},
            },
        }
        model = {"model": "Dixon-Coles", "n_matches": 120, "attack": {"A": 0.1},
                 "defense": {"A": -0.1}, "half_life_days": 120, "ridge": 0.16,
                 "rho": -0.01, "draw_boost": 1.0, "ref_date": "2026-12-20",
                 "home_away_split": False}
        rep = model_ops.drift_report(ms, summary=summary, model=model,
                                     today=datetime.date(2026, 12, 23))
        codes = {a["code"]: a["level"] for a in rep["alerts"]}
        self.assertEqual(codes.get("perf_drift"), "critical")
        self.assertEqual(codes.get("calibration"), "critical")
        self.assertEqual(rep["status"]["level"], "critical")
        perf = rep["performance"]
        self.assertTrue(perf["available"])
        self.assertEqual(perf["n"], 100)
        self.assertEqual(perf["perfDrift"]["month"], "2026-12")
        self.assertAlmostEqual(perf["perfDrift"]["delta"], 0.4, places=4)
        self.assertAlmostEqual(perf["perfDrift"]["baselineLL"], 1.0, places=4)
        self.assertEqual(perf["latestMonth"]["month"], "2026-12")
        self.assertIsNotNone(rep["model"])
        self.assertEqual(rep["model"]["nMatches"], 120)

    def test_warn_threshold_perf_drift(self):
        ms = make_matches(120)
        summary = {
            "n": 100,
            "startDate": "2026-09-01", "endDate": "2026-12-20",
            "metrics": {},
            "monthly": [
                {"month": "2026-11", "n": 50, "ll1x2": 1.0},
                {"month": "2026-12", "n": 50, "ll1x2": 1.20},
            ],
            "reliability": {},
        }
        rep = model_ops.drift_report(ms, summary=summary,
                                     today=datetime.date(2026, 12, 23))
        codes = {a["code"]: a["level"] for a in rep["alerts"]}
        self.assertEqual(codes.get("perf_drift"), "warn")
        self.assertEqual(rep["status"]["level"], "warn")
        self.assertEqual(rep["status"]["label"], "关注")


if __name__ == "__main__":
    unittest.main()
