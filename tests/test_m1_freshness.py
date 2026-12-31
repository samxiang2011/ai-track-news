from dataclasses import replace
from datetime import timedelta
from unittest import TestCase

from pipeline.report_m1_health import build_report, format_markdown
from tests.test_m1_health import _clean_runs, _time


class Cadence(TestCase):
    now = _time("2026-12-31T01:40:00Z")

    def evaluate(self, runs):
        return build_report(runs, self.now, 72, 0.8, 14)

    def test_short_streak_does_not_hide_observed_gap(self):
        result = self.evaluate(_clean_runs(self.now, [19.05, 2.03]))
        self.assertEqual(result["verdict"]["status"], "fail")
        self.assertIn("17.02h", result["verdict"]["reason"])
        self.assertIn("Latest qualified run age", format_markdown(result))

    def test_open_gap_before_next_run(self):
        result = self.evaluate(_clean_runs(self.now, [85, 73, 61, 49, 37, 25, 15]))
        self.assertEqual(result["verdict"]["status"], "fail")
        self.assertIn("15.00h", result["verdict"]["reason"])

    def test_old_only_and_brand_new(self):
        self.assertEqual(self.evaluate([])["verdict"]["status"], "pending")
        self.assertEqual(self.evaluate(_clean_runs(self.now, [96]))["verdict"]["status"], "fail")
        self.assertEqual(self.evaluate(_clean_runs(self.now, [3, 1]))["verdict"]["status"], "pending")

    def test_gate_reset_cannot_hide_interval(self):
        runs = _clean_runs(self.now, [19, 11, 2])
        runs[1] = replace(runs[1], gate_passed=False, health_ratio=0.5)
        r = self.evaluate(runs)
        self.assertEqual(r["verdict"]["status"], "fail")
        self.assertEqual(r["cadence"]["max_qualified_gap_hours"], 17)
        self.assertEqual(r["cadence"]["max_observed_gap_hours"], 9)
        self.assertEqual(r["current_clean_streak"]["runs"], 1)

    def test_boundary_and_expiry(self):
        runs = _clean_runs(self.now, [84, 70, 56, 42, 28, 14])
        self.assertEqual(self.evaluate(runs)["verdict"]["status"], "pass")
        runs[-1] = replace(runs[-1], started_at=runs[-1].started_at-timedelta(seconds=1))
        self.assertEqual(self.evaluate(runs)["verdict"]["status"], "fail")
        self.assertEqual(self.evaluate(_clean_runs(self.now, [114, 95, 82, 71, 59, 47, 35, 23, 11]))["verdict"]["status"], "pass")

    def test_window_uses_last_pre_window_anchor_and_ignores_future_runs(self):
        rows = _clean_runs(self.now, [86, 71, 60, 49, 38, 27, 16, 5, -0.02])
        data = self.evaluate(rows)
        self.assertEqual(data["cadence"]["max_qualified_gap_hours"], 15)
        self.assertEqual(data["cadence"]["latest_qualified_age_hours"], 5)
        self.assertTrue(data["cadence"]["overdue"])
