# -*- coding: utf-8 -*-
"""football_model 不确定性量化单元测试：param_se 与 prediction_interval。"""

import datetime
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import football_model as fm  # noqa: E402

TEAMS = ["A队", "B队", "C队", "D队"]
PAIRS = [("A队", "B队"), ("C队", "D队"), ("A队", "C队"), ("B队", "D队"),
         ("A队", "D队"), ("B队", "C队")]
SCORES = [(2, 1), (1, 1), (1, 0), (0, 1), (2, 2), (1, 2)]


def make_matches(rounds=10):
    ms = []
    base = datetime.date(2026, 1, 1)
    k = 0
    for _ in range(rounds):
        for i, (h, a) in enumerate(PAIRS):
            hg, ag = SCORES[k % len(SCORES)]
            ms.append({"date": base + datetime.timedelta(days=k * 2),
                       "home": h, "away": a, "hg": hg, "ag": ag})
            k += 1
    return ms


class ModelUncertaintyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.matches = make_matches()
        cls.model = fm.fit_model(cls.matches, 120.0, 0.16)

    def test_fit_model_param_se_structure(self):
        ps = self.model.get("param_se")
        self.assertIsInstance(ps, dict)
        self.assertGreater(ps["mu"], 0.0)
        self.assertGreater(ps["home_adv"], 0.0)
        self.assertEqual(set(ps["attack"].keys()), set(TEAMS))
        self.assertEqual(set(ps["defense"].keys()), set(TEAMS))
        for t in TEAMS:
            self.assertGreater(ps["attack"][t], 0.0)
            self.assertGreater(ps["defense"][t], 0.0)
        # 参数标准误不影响点预测口径：模型核心字段仍在
        for key in ("mu", "home_adv", "attack", "defense", "rho", "draw_boost"):
            self.assertIn(key, self.model)

    def test_prediction_interval_structure(self):
        u = fm.prediction_interval(self.model, "A队", "B队", samples=60)
        self.assertEqual(u["method"], "laplace-monte-carlo")
        self.assertEqual(u["confidence"], 0.9)
        self.assertEqual(u["quantiles"], {"low": 0.05, "high": 0.95})
        self.assertEqual(u["samples"], 60)
        self.assertEqual(u["seed"], 20261223)
        self.assertEqual(sorted(u["basis"].keys()),
                         ["lambdaAway", "lambdaHome", "leagueRatio", "neutral"])
        self.assertFalse(u["basis"]["neutral"])
        self.assertGreater(u["basis"]["lambdaHome"], 0.0)
        self.assertGreater(u["basis"]["lambdaAway"], 0.0)

        def check_dist(item):
            for key in ("mean", "sd", "low", "p10", "p50", "p90", "high"):
                self.assertIn(key, item)
            self.assertLessEqual(item["low"], item["p10"])
            self.assertLessEqual(item["p10"], item["p50"])
            self.assertLessEqual(item["p50"], item["p90"])
            self.assertLessEqual(item["p90"], item["high"])
            self.assertGreaterEqual(item["sd"], 0.0)

        for key in ("home", "away", "total"):
            check_dist(u["lambdas"][key])
        self.assertAlmostEqual(u["lambdas"]["total"]["mean"],
                               u["lambdas"]["home"]["mean"] + u["lambdas"]["away"]["mean"],
                               places=3)
        for key in ("home", "draw", "away"):
            check_dist(u["outcomes"][key])
            self.assertGreaterEqual(u["outcomes"][key]["low"], 0.0)
            self.assertLessEqual(u["outcomes"][key]["high"], 1.0)
        self.assertAlmostEqual(
            u["outcomes"]["home"]["mean"] + u["outcomes"]["draw"]["mean"]
            + u["outcomes"]["away"]["mean"], 1.0, places=3)
        for key in ("over25", "btts"):
            check_dist(u[key])
            self.assertGreaterEqual(u[key]["low"], 0.0)
            self.assertLessEqual(u[key]["high"], 1.0)
        self.assertIn("参数", u["note"])

    def test_prediction_interval_deterministic_and_clamps(self):
        a = fm.prediction_interval(self.model, "A队", "B队", samples=40, seed=7)
        b = fm.prediction_interval(self.model, "A队", "B队", samples=40, seed=7)
        self.assertEqual(a, b)
        c = fm.prediction_interval(self.model, "A队", "B队", samples=40, seed=8)
        self.assertNotEqual(a["outcomes"], c["outcomes"])

        # samples 下限 20，confidence 夹在 0.5~0.99
        lo = fm.prediction_interval(self.model, "A队", "B队", samples=5,
                                    confidence=0.2)
        self.assertEqual(lo["samples"], 20)
        self.assertEqual(lo["confidence"], 0.5)
        self.assertEqual(lo["quantiles"], {"low": 0.25, "high": 0.75})
        hi = fm.prediction_interval(self.model, "A队", "B队", samples=25,
                                    confidence=1.5)
        self.assertEqual(hi["confidence"], 0.99)

    def test_prediction_interval_missing_team_raises(self):
        with self.assertRaises(KeyError):
            fm.prediction_interval(self.model, "不存在的队", "B队", samples=20)

    def test_prediction_interval_without_param_se_falls_back(self):
        old = {k: v for k, v in self.model.items() if k != "param_se"}
        u = fm.prediction_interval(old, "A队", "B队", samples=30, seed=1)
        self.assertEqual(u["method"], "laplace-monte-carlo")
        self.assertGreater(u["lambdas"]["home"]["sd"], 0.0)
        self.assertLessEqual(u["outcomes"]["home"]["low"], u["outcomes"]["home"]["high"])

    def test_prediction_interval_neutral_and_adjustments(self):
        u_adj = fm.prediction_interval(self.model, "A队", "B队", samples=40,
                                       home_adj=0.8, away_adj=1.2,
                                       league_ratio=1.1, seed=3)
        base = fm.expected_goals(self.model, "A队", "B队", False, 0.8, 1.2)
        self.assertAlmostEqual(u_adj["basis"]["lambdaHome"],
                               round(base[0] * 1.1, 4), places=4)
        self.assertAlmostEqual(u_adj["basis"]["lambdaAway"],
                               round(base[1] / 1.1, 4), places=4)
        self.assertEqual(u_adj["basis"]["leagueRatio"], 1.1)

        u_n = fm.prediction_interval(self.model, "A队", "B队", neutral=True,
                                     samples=30, seed=3)
        self.assertTrue(u_n["basis"]["neutral"])
        u_h = fm.prediction_interval(self.model, "A队", "B队", samples=30, seed=3)
        self.assertFalse(u_h["basis"]["neutral"])
        # basis 的 λ 口径必须与 expected_goals 一致（含/不含主场优势）
        gh_n = fm.expected_goals(self.model, "A队", "B队", True)
        gh_h = fm.expected_goals(self.model, "A队", "B队", False)
        self.assertAlmostEqual(u_n["basis"]["lambdaHome"], round(gh_n[0], 4), places=4)
        self.assertAlmostEqual(u_n["basis"]["lambdaAway"], round(gh_n[1], 4), places=4)
        self.assertAlmostEqual(u_h["basis"]["lambdaHome"], round(gh_h[0], 4), places=4)
        self.assertAlmostEqual(u_h["basis"]["lambdaAway"], round(gh_h[1], 4), places=4)
        self.assertNotEqual(u_h["basis"]["lambdaHome"], u_n["basis"]["lambdaHome"])


class UncertaintyRegressionTest(unittest.TestCase):
    def test_param_se_positive_for_every_team(self):
        model = fm.fit_model(make_matches(rounds=4), 180.0, 0.24)
        ps = model["param_se"]
        self.assertTrue(all(v > 0 for v in ps["attack"].values()))
        self.assertTrue(all(v > 0 for v in ps["defense"].values()))
        # 半衰期越长，时间权重整体越高 → 全局 mu 的标准误不应更大
        short = fm.fit_model(make_matches(rounds=4), 30.0, 0.24)
        self.assertLessEqual(ps["mu"], short["param_se"]["mu"] + 1e-9)


if __name__ == "__main__":
    unittest.main()
