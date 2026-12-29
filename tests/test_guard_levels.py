"""Regression coverage for CF-02, CF-10 and CF-03."""

import csv
from pathlib import Path

from tests.test_webui_peak_levels import (
    IAA,
    IAA_LEVELS,
    ROW_LEVELS,
    STANDARDS,
    TRP,
    PeakLevelsCase,
)
from tests.test_webui_statistics import _StatsCase


class PeakHistoryTest(PeakLevelsCase):
    def test_renamed_levels_survive_multiple_undos_and_refit(self) -> None:
        self.set_iaa_levels()
        fit = self.calibration("IAA")["fit"]
        for condition in ("first", "second"):
            self.call("POST", "/api/edit", {
                "injection_id": STANDARDS[0], "field": "condition", "value": condition,
            })
        self.call("POST", "/api/peaks", {
            "definitions": [TRP, {**IAA, "name": "new", "was": "IAA"}],
        })
        for _ in range(2):
            self.call("POST", "/api/undo", {})
            self.assertEqual(self.levels("new"), [(v, "peak") for v in IAA_LEVELS])
            self.assertEqual(self.calibration("new")["fit"], fit)
        self.call("POST", "/api/undo", {})
        self.assertEqual(self.levels("new"), [(v, "row") for v in ROW_LEVELS])

    def test_deleted_levels_and_fit_do_not_return_on_name_reuse(self) -> None:
        self.set_iaa_levels()
        self.call("POST", "/api/calibration", {
            "peak": "IAA", "model": "origin", "weight": "1/x",
        })
        self.call("POST", "/api/edit", {
            "injection_id": STANDARDS[0], "field": "condition", "value": "edited",
        })
        self.call("POST", "/api/peaks", {"definitions": [TRP]})
        self.call("POST", "/api/undo", {})
        self.call("POST", "/api/peaks", {"definitions": [TRP, IAA]})
        cal = self.calibration("IAA")
        with self.subTest("fit"):
            self.assertEqual((cal["model"], cal["weight"]), ("linear", "none"))
        self.assertEqual(self.levels("IAA"), [(v, "row") for v in ROW_LEVELS])

    def test_axis_titles_move_and_are_removed_with_the_peak(self) -> None:
        titles = {"quant": {"y": "Custom area"}, "calibration": {"x": "Level"}}
        self.call("POST", "/api/figure-options", {"axis_labels": {"IAA": titles}})
        snap = self.call("POST", "/api/peaks", {
            "definitions": [TRP, {**IAA, "name": "new", "was": "IAA"}],
        })
        self.assertEqual(snap["figure_options"]["axis_labels"], {"new": titles})
        snap = self.call("POST", "/api/peaks", {"definitions": [TRP]})
        self.assertEqual(snap["figure_options"]["axis_labels"], {})


class ReferenceTest(_StatsCase):
    def test_singleton_blocks_reference_only(self) -> None:
        groups = {"A": [1.0], "B": [2.0, 3.0], "C": [20.0, 21.0]}
        state = self.server.state
        for test in ("welch", "anova"):
            with self.subTest(test=test):
                self.statistics(enabled=True, test=test, reference="A", comparison="reference")
                result = state.significance(groups)
                self.assertEqual(result["rows"], [])
                self.assertIsNone(result["anova_p"])
                self.assertIn("A", state.untested_note(groups, result))
                self.statistics(reference="")
                self.assertEqual(state.significance(groups)["reference"], "B")
                self.statistics(reference="A", comparison="all")
                self.assertEqual(len(state.significance(groups)["rows"]), 1)

    def test_missing_reference_explained_in_results_and_csv_without_brackets(self) -> None:
        self.statistics(enabled=True, reference="missing", marks="p", show_ns=True)
        table = self.call("GET", "/api/results")["statistics"]["Peak A"]
        self.assertEqual(table["rows"], [])
        self.assertIn("missing", table["note"])
        self.assertNotIn("p = ", self.svg())
        with (Path(self.save()) / "Peak A_stats.csv").open(encoding="utf-8-sig") as fh:
            (row,) = csv.DictReader(fh)
        self.assertEqual(row["note"], table["note"])
        self.assertEqual(row["p_value"], "")
