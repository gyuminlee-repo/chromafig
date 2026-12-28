"""Exclusion counts and outlier suggestions in Results (CF-18) and significance tests with
figure brackets and <peak>_stats.csv (CF-21) through the HTTP API."""

from __future__ import annotations

import csv
import json
import os

import numpy as np
from scipy import stats as scistats

from tests.test_webui import IDS
from tests.test_webui_options import _OptionsCase, _query, assign_conditions


class _StatsCase(_OptionsCase):
    def setUp(self) -> None:
        super().setUp()
        assign_conditions(self)
        # Peak A over 1.9 to 4.1 min finds all four peaks; S4 joins trp 5, so both
        # conditions have two areas: trp 0 100 and 120, trp 5 80 and 90.
        self.edit(IDS[3], "condition", "trp 5")
        self.call(
            "POST",
            "/api/peaks",
            {"definitions": [{"name": "Peak A", "lo": 1.9, "hi": 4.1}]},
        )

    def statistics(self, expect: int = 200, **body) -> dict:
        return self.call("POST", "/api/statistics", body, expect=expect)

    def summary(self) -> list[dict]:
        table = self.call("GET", "/api/results")["summary"]
        return [dict(zip(table["columns"], row)) for row in table["rows"]]

    def svg(self, kind: str = "quant") -> str:
        status, _, raw = self.request(
            "GET", f"/api/figure?{_query(kind=kind, peak='Peak A')}"
        )
        self.assertEqual(status, 200, raw[:300])
        return raw.decode("utf-8")

    def save(self) -> str:
        out = os.path.join(self.tmp, "out")
        self.call("POST", "/api/save", {"output_dir": out, "overwrite": True})
        return out


class ExclusionTest(_StatsCase):
    def test_excluding_a_replicate_is_counted_in_summary_and_csv(self) -> None:
        rows = {r["condition"]: r for r in self.summary()}
        self.assertEqual(
            (rows["trp 0"]["n_total"], rows["trp 0"]["n_excluded"]), (2, 0)
        )
        self.edit(IDS[1], "include", False)
        rows = {r["condition"]: r for r in self.summary()}
        self.assertEqual(
            (rows["trp 0"]["n_total"], rows["trp 0"]["n_excluded"]), (1, 1)
        )
        self.assertEqual(rows["trp 5"]["n_excluded"], 0)
        with open(os.path.join(self.save(), "summary.csv"), encoding="utf-8-sig") as fh:
            saved = {r["condition"]: r for r in csv.DictReader(fh)}
        self.assertEqual(saved["trp 0"]["n_excluded"], "1")
        self.assertEqual(saved["trp 0"]["suggestion"], "")

    def test_results_list_no_outlier_for_two_replicates(self) -> None:
        self.assertEqual(self.call("GET", "/api/results")["outliers"], [])


class StatisticsTest(_StatsCase):
    def test_off_by_default_with_no_brackets_tables_or_files(self) -> None:
        snap = self.call("GET", "/api/injections")
        self.assertFalse(snap["statistics"]["enabled"])
        self.assertEqual(snap["statistics"]["tests"], ["welch", "anova"])
        self.assertEqual(self.call("GET", "/api/results")["statistics"], {})
        self.assertNotIn("p = ", self.svg())
        self.assertFalse(os.path.exists(os.path.join(self.save(), "Peak A_stats.csv")))

    def test_welch_writes_table_bracket_and_csv(self) -> None:
        snap = self.statistics(enabled=True, reference="trp 0", marks="p", show_ns=True)
        self.assertTrue(snap["statistics"]["enabled"])
        table = self.call("GET", "/api/results")["statistics"]["Peak A"]
        (row,) = [dict(zip(table["columns"], r)) for r in table["rows"]]
        t, p = (
            float(np.asarray(v))
            for v in scistats.ttest_ind([100.0, 120.0], [80.0, 90.0], equal_var=False)
        )
        self.assertEqual((row["group_a"], row["group_b"]), ("trp 0", "trp 5"))
        self.assertAlmostEqual(row["p_value"], p, places=6)
        self.assertAlmostEqual(row["statistic"], t, places=6)
        self.assertEqual(row["quantity"], "area (mAU·s)")
        self.assertIn(f"p = {p:.3f}", self.svg())

        out = self.save()
        with open(os.path.join(out, "Peak A_stats.csv"), encoding="utf-8-sig") as fh:
            (saved,) = list(csv.DictReader(fh))
        self.assertEqual(saved["method"], "Welch t-test vs reference, uncorrected")
        self.assertAlmostEqual(float(saved["p_value"]), p, places=6)
        with open(os.path.join(out, "chromafig.json"), encoding="utf-8") as fh:
            self.assertTrue(json.load(fh)["statistics"]["enabled"])

    def test_not_significant_pairs_have_no_bracket_unless_asked(self) -> None:
        self.statistics(enabled=True, marks="p")
        self.assertNotIn("p = ", self.svg())
        self.statistics(show_ns=True)
        self.assertIn("p = ", self.svg())

    def test_groups_follow_figure_order_when_the_first_injection_is_not_detected(
        self,
    ) -> None:
        # Over 2.01 to 4.1 min S1 (2.00 min) is not detected, so trp 0 has no value
        # before trp 5 does; it must still come first, as in the figure.
        self.edit(IDS[1], "condition", "trp 5")
        self.edit(IDS[2], "condition", "trp 0")
        self.call(
            "POST",
            "/api/peaks",
            {"definitions": [{"name": "Peak A", "lo": 2.01, "hi": 4.1}]},
        )
        state = self.server.state
        with state.lock:
            groups = state.area_groups(state.views(), state.definition("Peak A"))
        self.assertEqual(list(groups), ["trp 0", "trp 5"])
        self.assertEqual(groups, {"trp 0": [80.0], "trp 5": [120.0]})

    def test_bad_values_change_nothing(self) -> None:
        for body, message in (
            ({"test": "mann"}, "test must be one of"),
            ({"enabled": "yes"}, "enabled must be true or false"),
            ({"colour": 1}, "Unknown statistics option"),
            ({"reference": 3}, "reference must be a condition"),
        ):
            err = self.statistics(expect=400, **body)
            self.assertIn(message, err["error"])
        self.assertEqual(
            self.call("GET", "/api/injections")["statistics"]["test"], "welch"
        )

    def test_saved_statistics_come_back_on_restore(self) -> None:
        self.statistics(enabled=True, test="anova", comparison="all", marks="p")
        out = self.save()
        self.statistics(enabled=False, test="welch")
        snap = self.call(
            "POST", "/api/restore", {"path": os.path.join(out, "chromafig.json")}
        )
        restored = snap["statistics"]
        self.assertEqual(
            (restored["enabled"], restored["test"], restored["comparison"]),
            (True, "anova", "all"),
        )
