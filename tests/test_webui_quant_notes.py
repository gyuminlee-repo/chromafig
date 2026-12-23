"""Round-3 quantification notes through the HTTP API.

R3-01 Not detected counts as stands in for every sample without a value to report;
R3-02 the Prism tables say what the copied numbers do not; R3-03 Save lists the fits to
check first; R3-14 statistics say why nothing was tested; R3-16 n.d. counted in summary.csv.
"""

from __future__ import annotations

import csv
import os
import unittest

from chromafig.webui import server as server_module
from tests.test_webui_calibration_limits import LIMIT_RUN, _LimitCase

# LIMIT_RUN (LOD 2.16, LOQ 6.54; samples low 1.18 < LOD, near 4.69 < LOQ, fine 29.8) with a
# sample without the peak and one whose area lies under the intercept (below 0).
QUANT_RUN = LIMIT_RUN + (
    ("010-P1-A10-S10.D", "gone", None, None),
    ("011-P1-A11-S11.D", "neg", None, 1.0),
)


def _dicts(table: dict) -> list[dict]:
    return [dict(zip(table["columns"], row)) for row in table["rows"]]


class _QuantCase(_LimitCase):
    injections = QUANT_RUN

    def options(self, **body) -> dict:
        return self.call("POST", "/api/figure-options", body)

    def results(self) -> dict:
        return self.call("GET", "/api/results")

    def treated(self) -> dict:
        (row,) = _dicts(self.results()["concentration_summary"]["Peak A"])
        return row


class FillEveryUnquantifiedTest(_QuantCase):
    def test_fixture_holds_nd_below_lod_and_below_zero(self) -> None:
        flags = {
            s["sample_name"]: (s["flag"], s["limit"])
            for s in self.calibration()["samples"]
        }
        self.assertEqual(flags["gone"][0], "not detected")
        self.assertEqual(flags["neg"][0], "< 0 (below range)")
        self.assertEqual(flags["low"][1], "< LOD")

    def test_left_out_keeps_measured_values_under_the_lod(self) -> None:
        row = self.treated()
        self.assertEqual(
            (row["n_quantified"], row["n_not_detected"], row["n_below_zero"]),
            (3, 1, 1),
        )
        self.assertEqual(row["n_filled"], 0)

    def test_lod_half_stands_in_for_nd_below_lod_and_below_zero(self) -> None:
        self.options(not_detected="lod_half")
        lod = self.calibration()["fit"]["lod"]
        row = self.treated()
        self.assertEqual((row["n_quantified"], row["n_filled"]), (2, 3))
        measured = [
            s["concentration"]
            for s in self.calibration()["samples"]
            if s["sample_name"] in ("near", "fine")
        ]
        self.assertAlmostEqual(
            row["mean_concentration"], (sum(measured) + 3 * lod / 2) / 5
        )
        self.assertIn("(n.d., < LOD and < 0)", row["not_detected_as"])
        (values,) = self.results()["prism"]["Peak A"]["concentration"]["values"]
        filled = [v for v in values if v == lod / 2]
        self.assertEqual(len(filled), 3)
        # A substituted value never lies above a measured one of the same group.
        self.assertLess(max(filled), min(v for v in values if v != lod / 2))
        svg = self.svg("concentration")
        self.assertIn("× n.d., &lt; LOD, &lt; 0 counted as LOD/2", svg)
        self.assertIn("n=2 +3 &lt;LOD=LOD/2", svg)

    def test_zero_takes_the_same_samples(self) -> None:
        self.options(not_detected="zero")
        row = self.treated()
        self.assertEqual((row["n_quantified"], row["n_filled"]), (2, 3))


class PrismFlagNoteTest(_QuantCase):
    def test_note_counts_limits_and_stays_out_of_the_csv(self) -> None:
        note = self.results()["prism"]["Peak A"]["concentration"]["flag_note"]
        self.assertEqual(
            note,
            "Of the 3 measured values copied, 1 is below the LOD and 1 below the LOQ.",
        )
        self.assertEqual(self.results()["prism"]["Peak A"]["area"]["flag_note"], "")
        out = os.path.join(self.tmp, "out")
        saved = self.call("POST", "/api/save", {"output_dir": out, "overwrite": True})
        path = os.path.join(out, "Peak A_concentration_prism.csv")
        self.assertEqual(saved["notes"], {path: note})
        with open(path, encoding="utf-8-sig") as fh:
            rows = list(csv.reader(fh))
        self.assertEqual(rows[0], ["treated"])
        self.assertEqual(len(rows), 1 + 3)

    def test_text_choice_says_prism_gets_numbers(self) -> None:
        self.options(below_loq="text")
        note = self.results()["prism"]["Peak A"]["concentration"]["flag_note"]
        self.assertTrue(note.endswith("Prism gets the numbers, not the < LOQ text."))

    def test_check_fit_and_range_are_named(self) -> None:
        fit = {"status": "check", "r2": -2.369, "warnings": ["R² -2.37 is below 0.99."]}
        measured = [
            {"limit": "< LOD", "flag": "above range"},
            {"limit": "< LOD", "flag": ""},
        ]
        self.assertEqual(
            server_module._prism_flag_note(measured, fit, False),
            "Of the 2 measured values copied, 2 are below the LOD and 1 above the top "
            "standard. The fit is marked Check fit (R² -2.37): R² -2.37 is below 0.99.",
        )
        self.assertEqual(
            server_module._prism_flag_note([], {"status": "ok", "r2": 1.0}, False), ""
        )


class CalibrationNotesTest(_QuantCase):
    def test_shared_conc_peak_is_listed_beside_the_peak_with_own_levels(self) -> None:
        self.assertEqual(self.results()["calibration_notes"], [])
        self.call(
            "POST",
            "/api/peaks",
            {
                "definitions": [
                    {"name": "Peak A", "lo": 1.9, "hi": 2.1},
                    {"name": "Peak B", "lo": 1.9, "hi": 2.1},
                ]
            },
        )
        levels = [
            {"injection_id": d_name, "value": conc}
            for d_name, _, conc, _ in QUANT_RUN
            if conc is not None
        ]
        self.call("POST", "/api/levels", {"peak": "Peak B", "levels": levels})
        (note,) = self.results()["calibration_notes"]
        self.assertEqual(
            (note["peak"], note["shared"], note["owners"], note["check"]),
            ("Peak A", True, ["Peak B"], False),
        )

    def test_check_fit_is_listed_with_r2_and_first_warning(self) -> None:
        payloads = {
            "IAA": {
                "standards": [{"source": "row"}],
                "fit": {
                    "status": "check",
                    "r2": 0.027,
                    "warnings": ["R² 0.027 is low.", "x"],
                },
            },
            "Trp": {"standards": [{"source": "row"}], "fit": None},
        }
        self.assertEqual(
            server_module._calibration_notes(payloads),
            [
                {
                    "peak": "IAA",
                    "check": True,
                    "r2": 0.027,
                    "warning": "R² 0.027 is low.",
                    "shared": False,
                    "owners": [],
                }
            ],
        )


class UntestedNoteTest(_QuantCase):
    def test_note_names_conditions_with_too_few_values(self) -> None:
        self.call(
            "POST",
            "/api/edit",
            {"injection_id": "007-P1-A7-S7.D", "field": "condition", "value": "single"},
        )
        self.call("POST", "/api/statistics", {"enabled": True})
        result = self.results()
        note = result["concentration_statistics"]["Peak A"]["note"]
        self.assertEqual(result["concentration_statistics"]["Peak A"]["rows"], [])
        self.assertEqual(
            note,
            "Not tested: single has 1 value; a test needs two conditions with 2 or "
            "more values.",
        )
        self.call("POST", "/api/figure-options", {"labels": {"single": "One"}})
        note = self.results()["statistics"]["Peak A"]["note"]
        self.assertTrue(note.startswith("Not tested: One has 1 value;"), note)

    def test_no_note_once_a_pair_is_tested(self) -> None:
        for d_name in ("007-P1-A7-S7.D", "008-P1-A8-S8.D"):
            self.call(
                "POST",
                "/api/edit",
                {"injection_id": d_name, "field": "condition", "value": "other"},
            )
        self.call("POST", "/api/statistics", {"enabled": True})
        table = self.results()["statistics"]["Peak A"]
        self.assertTrue(table["rows"])
        self.assertEqual(table["note"], "")


class SummaryNotDetectedTest(_QuantCase):
    def test_summary_csv_counts_not_detected(self) -> None:
        (row,) = _dicts(self.results()["summary"])
        self.assertEqual((row["n_missing"], row["n_not_detected"]), (1, 1))
        with open(os.path.join(self.save(), "summary.csv"), encoding="utf-8-sig") as fh:
            (saved,) = list(csv.DictReader(fh))
        self.assertEqual(saved["n_not_detected"], "1")
        self.assertIn("n=4 +1 n.d.", self.svg("quant"))


if __name__ == "__main__":
    unittest.main()
