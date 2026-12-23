"""Calibration limits seen per sample and per standard level.

RA-03 samples under the LOD or LOQ flagged in the table, the CSV and the figure, with a
choice to report them as < LOQ text; RA-05 a 0-level standard kept out of the ±15 %
back-calculation check; RA-12 the levels without a detected standard named when a fit
fails; RA-17 fitted peaks without a unit listed; RA-25 the equation and R² option.
"""

from __future__ import annotations

import csv
import json
import os
import shutil
import tempfile
import threading
import unittest
import urllib.parse
from unittest import mock

from chromafig import calibration
from chromafig.webui.server import ChromafigServer, create_server
from tests.test_reader import _write_cdf, _write_d
from tests.test_webui import SIGNAL_POINTS, _Client, _peak, _start, _stop

PEAK = {"name": "Peak A", "lo": 1.9, "hi": 2.1}
# A blank standard, standards at 10 to 100 and three samples. The unweighted line gives
# LOD 2.16 and LOQ 6.54: the samples read 1.18 (< LOD), 4.69 (< LOQ) and 29.8.
LIMIT_RUN = (
    ("001-P1-A1-S1.D", "blank", 0.0, 40.0),
    ("002-P1-A2-S2.D", "std 10a", 10.0, 1000.0),
    ("003-P1-A3-S3.D", "std 10b", 10.0, 1060.0),
    ("004-P1-A4-S4.D", "std 30", 30.0, 2950.0),
    ("005-P1-A5-S5.D", "std 60", 60.0, 6100.0),
    ("006-P1-A6-S6.D", "std 100", 100.0, 9950.0),
    ("007-P1-A7-S7.D", "low", None, 150.0),
    ("008-P1-A8-S8.D", "near", None, 500.0),
    ("009-P1-A9-S9.D", "fine", None, 3000.0),
)
# Four levels listed, the peak found only at 10 (area None: no peak in the run).
ONE_LEVEL_RUN = (
    ("001-P1-A1-S1.D", "std 10a", 10.0, 1000.0),
    ("002-P1-A2-S2.D", "std 10b", 10.0, 1040.0),
    ("003-P1-A3-S3.D", "std 30", 30.0, None),
    ("004-P1-A4-S4.D", "std 60", 60.0, None),
    ("005-P1-A5-S5.D", "std 100a", 100.0, None),
    ("006-P1-A6-S6.D", "std 100b", 100.0, None),
    ("007-P1-A7-S7.D", "sample", None, 500.0),
)


def build_sequence(root: str, run: tuple) -> str:
    seq = os.path.join(root, "SEQ limits")
    aia = os.path.join(seq, "SEQ.aia")
    os.makedirs(aia)
    for i, (d_name, sample, _, area) in enumerate(run, start=1):
        _write_d(seq, d_name, sample, "")
        _write_cdf(
            os.path.join(aia, f"SIGNAL{i:02d}.cdf"),
            d_name,
            [] if area is None else [_peak(120.0, area)],
            n_points=SIGNAL_POINTS,
        )
    return seq


class _LimitCase(_Client):
    injections: tuple = LIMIT_RUN

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="chromafig_limits_")
        self.addCleanup(shutil.rmtree, self.tmp)
        patcher = mock.patch.dict(
            os.environ, {"CHROMAFIG_CONFIG_DIR": os.path.join(self.tmp, "config")}
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.seq = build_sequence(self.tmp, self.injections)
        self.server: ChromafigServer = create_server()
        self.thread: threading.Thread = _start(self.server)
        self.addCleanup(_stop, self.server, self.thread)
        self.call("POST", "/api/open", {"path": self.seq})
        edits = []
        for d_name, _, conc, _ in self.injections:
            if conc is None:
                edits.append(
                    {"injection_id": d_name, "field": "condition", "value": "treated"}
                )
                continue
            edits += [
                {"injection_id": d_name, "field": "role", "value": "standard"},
                {"injection_id": d_name, "field": "concentration", "value": conc},
            ]
        self.call("POST", "/api/edit", {"edits": edits})
        self.call("POST", "/api/peaks", {"definitions": [PEAK]})

    def calibration(self) -> dict:
        query = urllib.parse.urlencode({"peak": "Peak A"})
        return self.call("GET", f"/api/calibration?{query}")

    def sample(self, payload: dict, name: str) -> dict:
        return next(s for s in payload["samples"] if s["sample_name"] == name)

    def save(self) -> str:
        out = os.path.join(self.tmp, "out")
        self.call("POST", "/api/save", {"output_dir": out, "overwrite": True})
        return out

    def svg(self, kind: str) -> str:
        query = urllib.parse.urlencode({"kind": kind, "peak": "Peak A"})
        status, _, raw = self.request("GET", f"/api/figure?{query}")
        self.assertEqual(status, 200, raw[:300])
        return raw.decode("utf-8")


class ZeroLevelCheckTest(_LimitCase):
    def test_a_blank_standard_does_not_fail_the_back_calculation(self) -> None:
        fit = self.calibration()["fit"]
        self.assertEqual(fit["n"], 6)
        self.assertEqual((fit["status"], fit["warnings"]), ("ok", []))


class SampleLimitTest(_LimitCase):
    def test_samples_under_lod_and_loq_carry_their_own_flag(self) -> None:
        payload = self.calibration()
        self.assertAlmostEqual(payload["fit"]["lod"], 2.159, places=3)
        self.assertEqual(
            {s["sample_name"]: (s["flag"], s["limit"]) for s in payload["samples"]},
            {
                "low": ("", calibration.BELOW_LOD),
                "near": ("", calibration.BELOW_LOQ),
                "fine": ("", ""),
            },
        )
        table = self.call("GET", "/api/results")["concentrations"]["Peak A"]
        rows = {r[2]: dict(zip(table["columns"], r)) for r in table["rows"]}
        self.assertEqual(rows["low"]["flag"], "< LOD")
        self.assertEqual(rows["near"]["flag"], "< LOQ")
        self.assertAlmostEqual(rows["near"]["concentration"], 4.693, places=3)

    def test_below_loq_as_text_replaces_the_value_and_is_saved(self) -> None:
        self.call("POST", "/api/figure-options", {"below_loq": "text"})
        out = self.save()
        with open(
            os.path.join(out, "Peak A_concentrations.csv"), encoding="utf-8"
        ) as fh:
            rows = {r["sample_name"]: r for r in csv.DictReader(fh)}
        self.assertEqual(rows["low"]["concentration"], "< LOD")
        self.assertEqual(rows["near"]["concentration"], "< LOQ")
        self.assertAlmostEqual(float(rows["fine"]["concentration"]), 29.8, places=1)
        self.assertEqual(rows["near"]["flag"], "< LOQ")
        # The summary still averages the values; only the reported cells change.
        with open(
            os.path.join(out, "Peak A_concentration_summary.csv"), encoding="utf-8"
        ) as fh:
            (summary,) = list(csv.DictReader(fh))
        self.assertEqual(summary["n_quantified"], "3")
        with open(os.path.join(out, "chromafig.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["figure"]["below_loq"], "text")
        self.call("POST", "/api/figure-options", {"below_loq": "never"}, expect=400)

    def test_concentration_figure_marks_points_under_the_loq(self) -> None:
        svg = self.svg("concentration")
        self.assertIn("below the LOQ", svg)


class UnitTest(_LimitCase):
    def test_results_list_fitted_peaks_without_a_unit(self) -> None:
        self.assertEqual(
            self.call("GET", "/api/results")["unitless_calibrated"], ["Peak A"]
        )
        self.call("POST", "/api/unit", {"unit": "µM", "peak": "Peak A"})
        self.assertEqual(self.call("GET", "/api/results")["unitless_calibrated"], [])


class AnnotateTest(_LimitCase):
    def test_equation_option_reaches_the_preview_save_and_session(self) -> None:
        self.assertNotIn("R²", self.svg("calibration"))
        before = self.call("GET", "/api/injections")["edit_count"]
        snap = self.call("POST", "/api/figure-options", {"annotate": True})
        self.assertTrue(snap["figure_options"]["annotate"])
        self.assertEqual(snap["edit_count"], before + 1)
        self.assertIn("R² = ", self.svg("calibration"))
        out = self.save()
        with open(os.path.join(out, "Peak A_calibration.svg"), encoding="utf-8") as fh:
            self.assertIn("R² = ", fh.read())
        self.call("POST", "/api/open", {"path": self.seq, "discard": True})
        self.assertFalse(
            self.call("GET", "/api/injections")["figure_options"]["annotate"]
        )
        restored = self.call("POST", "/api/restore", {"path": out})
        self.assertTrue(restored["figure_options"]["annotate"])
        self.call("POST", "/api/figure-options", {"annotate": "yes"}, expect=400)


class LevelNoteTest(_LimitCase):
    injections = ONE_LEVEL_RUN

    def test_the_failed_fit_names_the_levels_without_a_detected_standard(self) -> None:
        payload = self.calibration()
        self.assertIsNone(payload["fit"])
        self.assertEqual(
            payload["error"],
            "Only 1 level has the peak detected (10); 30, 60 and 100 have no detected "
            "standard. A calibration needs standards with the peak detected at two or "
            "more concentrations.",
        )
        self.assertEqual(
            {c["model"]: c["error"] for c in payload["compare"]},
            dict.fromkeys(calibration.MODELS, payload["error"]),
        )


if __name__ == "__main__":
    unittest.main()
