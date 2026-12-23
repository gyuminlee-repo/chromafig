"""Significance tests (CF-21) and the outlier and exclusion columns of the summary (CF-18)."""

from __future__ import annotations

import unittest

import numpy as np
from scipy import stats as scistats

from chromafig import figure, stats
from chromafig.models import Injection, Peak, PeakHit
from chromafig.peaks import grubbs_outlier, summarize

GROUPS = {
    "ctrl": [10.0, 11.0, 9.5, 10.5],
    "low": [12.0, 12.5, 11.8, 12.2],
    "high": [20.0, 21.0, 19.0, 20.5],
}


class CompareTest(unittest.TestCase):
    def test_welch_against_the_reference_matches_scipy(self) -> None:
        result = stats.compare(GROUPS, "welch", "reference", "ctrl")
        self.assertEqual(result["reference"], "ctrl")
        self.assertEqual(
            [(r["group_a"], r["group_b"]) for r in result["rows"]],
            [("ctrl", "low"), ("ctrl", "high")],
        )
        t, p = scistats.ttest_ind(GROUPS["ctrl"], GROUPS["high"], equal_var=False)
        row = result["rows"][1]
        self.assertAlmostEqual(row["p_value"], float(np.asarray(p)))
        self.assertAlmostEqual(row["statistic"], float(np.asarray(t)))
        self.assertEqual(row["mark"], stats.stars(row["p_value"]))
        self.assertEqual((row["n_a"], row["n_b"]), (4, 4))
        self.assertAlmostEqual(row["mean_b"], 20.125)
        self.assertIsNone(result["anova_p"])

    def test_anova_with_tukey_over_all_pairs_matches_scipy(self) -> None:
        result = stats.compare(GROUPS, "anova", "all")
        self.assertIsNone(result["reference"])
        self.assertEqual(len(result["rows"]), 3)
        tukey = scistats.tukey_hsd(*GROUPS.values())
        self.assertAlmostEqual(result["rows"][2]["p_value"], float(tukey.pvalue[1][2]))
        anova = scistats.f_oneway(*GROUPS.values())
        self.assertAlmostEqual(result["anova_p"], float(anova.pvalue))
        self.assertAlmostEqual(result["anova_f"], float(anova.statistic))
        self.assertEqual(result["method"], "one-way ANOVA, Tukey HSD")

    def test_anova_with_dunnett_against_the_reference_matches_scipy(self) -> None:
        result = stats.compare(GROUPS, "anova", "reference", "high")
        self.assertEqual(
            [(r["group_a"], r["group_b"]) for r in result["rows"]],
            [("high", "ctrl"), ("high", "low")],
        )
        dunnett = scistats.dunnett(
            GROUPS["ctrl"],
            GROUPS["low"],
            control=GROUPS["high"],
            rng=stats.DUNNETT_SEED,
        )
        self.assertAlmostEqual(result["rows"][1]["p_value"], float(dunnett.pvalue[1]))
        # The p value is a seeded integral, so the same data gives the same p every time.
        again = stats.compare(GROUPS, "anova", "reference", "high")
        self.assertEqual(again["rows"], result["rows"])

    def test_groups_with_one_value_are_skipped_and_reference_falls_back(self) -> None:
        result = stats.compare({**GROUPS, "single": [5.0]}, "welch", "reference", "x")
        self.assertEqual(result["skipped"], ["single"])
        self.assertEqual(result["reference"], "ctrl")
        self.assertEqual(len(result["rows"]), 2)
        self.assertEqual(stats.compare({"a": [1.0, 2.0]})["rows"], [])

    def test_stars_follow_graphpad_thresholds(self) -> None:
        self.assertEqual(
            [stats.stars(p) for p in (0.00001, 0.0005, 0.005, 0.03, 0.05, None)],
            ["****", "***", "**", "*", "ns", ""],
        )

    def test_brackets_leave_out_ns_unless_asked_and_write_p_values(self) -> None:
        result = {
            "rows": [
                {"group_a": "a", "group_b": "b", "p_value": 0.003, "mark": "**"},
                {"group_a": "a", "group_b": "c", "p_value": 0.4, "mark": "ns"},
            ]
        }
        self.assertEqual(stats.brackets(result), [{"a": "a", "b": "b", "text": "**"}])
        self.assertEqual(
            [b["text"] for b in stats.brackets(result, "p", show_ns=True)],
            ["p = 0.003", "p = 0.400"],
        )
        with self.assertRaises(ValueError):
            stats.brackets(result, "letters")


def _inj(injection_id: str, condition: str) -> Injection:
    return Injection(
        injection_id=injection_id,
        vial="",
        sample_name=injection_id,
        condition=condition,
        injected_at="",
        detector="",
        wavelength_nm=None,
        time=np.zeros(0),
        signal=np.zeros(0),
        peaks=[],
    )


def _hit(injection_id: str, area: float) -> PeakHit:
    peak = Peak(
        index=1,
        rt=5.0,
        start=4.9,
        end=5.1,
        width=0.1,
        area=area,
        height=1.0,
        symmetry=1.0,
    )
    return PeakHit(injection_id, "IAA", True, peak, 1, None)


class SummaryFlagTest(unittest.TestCase):
    def test_audit_case_is_flagged_and_exclusion_is_counted(self) -> None:
        areas = [128.0, 130.0, 125.0, 127.0, 132.0, 8358.0]
        ids = [f"{i:03d}.D" for i in range(1, 7)]
        injections = [_inj(i, "Trp2.5") for i in ids]
        hits = [_hit(i, a) for i, a in zip(ids, areas)]

        (row,) = summarize(hits, injections, ids)
        self.assertEqual(row["n_excluded"], 0)
        self.assertGreater(row["cv_percent"], 200)
        self.assertEqual(row["outlier_id"], "006.D")
        self.assertIn("CV above 20 %", row["suggestion"])
        self.assertIn("possible outlier 006.D (Grubbs", row["suggestion"])

        (row,) = summarize(hits, injections, ids[:5], excluded=ids[5:])
        self.assertEqual((row["n_total"], row["n_excluded"]), (5, 1))
        self.assertEqual(row["suggestion"], "")
        self.assertIsNone(row["outlier_id"])

    def test_grubbs_needs_three_values_and_spread(self) -> None:
        self.assertIsNone(grubbs_outlier([1.0, 100.0]))
        self.assertIsNone(grubbs_outlier([5.0, 5.0, 5.0]))
        self.assertIsNone(grubbs_outlier([10.0, 11.0, 12.0, 13.0]))
        self.assertEqual(grubbs_outlier([10.0, 10.2, 9.9, 10.1, 30.0]), 4)


def _bar_row(condition: str, mean: float) -> dict:
    return {
        "condition": condition,
        "peak_name": "IAA",
        "n_detected": 3,
        "n_missing": 0,
        "mean_area": mean,
        "sd_area": 1.0,
        "sem_area": 0.5,
    }


class FigureBracketTest(unittest.TestCase):
    def test_brackets_sit_above_the_bars_and_skip_undrawn_conditions(self) -> None:
        rows = [_bar_row("a", 10.0), _bar_row("b", 20.0), _bar_row("c", 15.0)]
        plain = figure.quant_bar(rows, "IAA").axes[0]
        marked = figure.quant_bar(
            rows,
            "IAA",
            options={
                "brackets": [
                    {"a": "a", "b": "b", "text": "**"},
                    {"a": "a", "b": "c", "text": "*"},
                    {"a": "a", "b": "gone", "text": "ns"},
                ]
            },
        ).axes[0]
        texts = {t.get_text(): t.get_position()[1] for t in marked.texts}
        self.assertNotIn("ns", texts)
        self.assertGreater(texts["**"], 21.0)
        # The wider pair is stacked above the narrower one.
        self.assertGreater(texts["*"], texts["**"])
        self.assertGreater(marked.get_ylim()[1], texts["*"])
        self.assertGreater(marked.get_ylim()[1], plain.get_ylim()[1])


class StatisticKindTest(unittest.TestCase):
    """rv-science finding 3: the statistic column holds a t-like value or nothing."""

    def test_tukey_rows_leave_the_statistic_empty(self) -> None:
        result = stats.compare(GROUPS, "anova", "all")
        self.assertEqual(
            [(r["statistic"], r["statistic_kind"]) for r in result["rows"]],
            [(None, "")] * 3,
        )
        tukey = scistats.tukey_hsd(*GROUPS.values())
        self.assertAlmostEqual(result["rows"][0]["p_value"], float(tukey.pvalue[0][1]))

    def test_welch_and_dunnett_name_their_statistic(self) -> None:
        welch = stats.compare(GROUPS, "welch", "reference", "ctrl")
        self.assertEqual({r["statistic_kind"] for r in welch["rows"]}, {"Welch t"})
        dunnett = stats.compare(GROUPS, "anova", "reference", "ctrl")
        self.assertEqual({r["statistic_kind"] for r in dunnett["rows"]}, {"Dunnett t"})

    def test_stats_csv_carries_the_kind_next_to_the_statistic(self) -> None:
        from chromafig import export

        columns, rows = export.build_stats_rows(
            "IAA", "area", stats.compare(GROUPS, "anova", "all")
        )
        at = columns.index("statistic")
        self.assertEqual(columns[at + 1], "statistic_kind")
        self.assertEqual({(r[at], r[at + 1]) for r in rows}, {(None, "")})


if __name__ == "__main__":
    unittest.main()
