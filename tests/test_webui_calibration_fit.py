"""Calibration fit choices in the Calibration panel and peak window checks.

CF-25 windows outside the run, empty and overlapping windows; CF-26 a 0-level standard in
weighted and power fits; CF-36 one summary row per standard level; CF-43 a standard left
out of one peak's fit while Include keeps it in the figures and the summary.
"""

from __future__ import annotations

import csv
import os
import shutil
import tempfile
import threading
import unittest
import urllib.parse
from unittest import mock

import numpy as np

from chromafig import calibration, figure
from chromafig.webui.server import LEFT_OUT_REASON, ChromafigServer, create_server
from tests.test_reader import _write_cdf, _write_d
from tests.test_webui import SIGNAL_POINTS, _Client, _peak, _start, _stop

# Standards at 0, 1 (twice), 2 and 4 with areas that follow the level, then one sample.
# 900 points at 0.4 s make a run that ends at 899 * 0.4 / 60 = 5.99 min.
INJECTIONS = (
    ("001-P1-A1-S1.D", "blank", 0.0, 1.0),
    ("002-P1-A2-S2.D", "std 1a", 1.0, 100.0),
    ("003-P1-A3-S3.D", "std 1b", 1.0, 104.0),
    ("004-P1-A4-S4.D", "std 2", 2.0, 200.0),
    ("005-P1-A5-S5.D", "std 4", 4.0, 400.0),
    ("006-P1-A6-S6.D", "sample", None, 150.0),
)
STANDARDS = [i[0] for i in INJECTIONS if i[2] is not None]
PEAK = {"name": "Peak A", "lo": 1.9, "hi": 2.1}


def build_sequence(root: str) -> str:
    seq = os.path.join(root, "SEQ fit")
    aia = os.path.join(seq, "SEQ.aia")
    os.makedirs(aia)
    for i, (d_name, sample, _, area) in enumerate(INJECTIONS, start=1):
        _write_d(seq, d_name, sample, "")
        _write_cdf(
            os.path.join(aia, f"SIGNAL{i:02d}.cdf"),
            d_name,
            [_peak(120.0, area)],
            n_points=SIGNAL_POINTS,
        )
    return seq


def _query(**params: str) -> str:
    return urllib.parse.urlencode(params)


class FitCase(_Client):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="chromafig_fit_")
        self.addCleanup(shutil.rmtree, self.tmp)
        patcher = mock.patch.dict(
            os.environ, {"CHROMAFIG_CONFIG_DIR": os.path.join(self.tmp, "config")}
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.seq = build_sequence(self.tmp)
        self.thread: threading.Thread | None = None
        self.addCleanup(self._stop_current)
        self.restart()
        self.call("POST", "/api/open", {"path": self.seq})
        edits = [
            {"injection_id": d_name, "field": field, "value": value}
            for d_name, _, conc, _ in INJECTIONS
            if conc is not None
            for field, value in (("role", "standard"), ("concentration", conc))
        ]
        self.call("POST", "/api/edit", {"edits": edits})
        self.call("POST", "/api/peaks", {"definitions": [PEAK]})

    def restart(self) -> None:
        self._stop_current()
        self.server: ChromafigServer = create_server()
        self.thread = _start(self.server)

    def _stop_current(self) -> None:
        if self.thread is not None:
            _stop(self.server, self.thread)
            self.thread = None

    def calibration(self, **change) -> dict:
        if change:
            return self.call("POST", "/api/calibration", {"peak": "Peak A", **change})
        return self.call("GET", f"/api/calibration?{_query(peak='Peak A')}")

    @staticmethod
    def standard(payload: dict, injection_id: str) -> dict:
        return next(
            s for s in payload["standards"] if s["injection_id"] == injection_id
        )


class ZeroLevelTest(FitCase):
    def test_weighted_and_power_fits_leave_the_zero_level_out_by_default(self) -> None:
        unweighted = self.calibration()
        self.assertTrue(unweighted["skip_zero"])
        self.assertTrue(unweighted["has_zero_level"])
        self.assertEqual(unweighted["fit"]["n"], 5)
        self.assertTrue(self.standard(unweighted, STANDARDS[0])["used"])

        weighted = self.calibration(weight="1/x")
        self.assertIsNone(weighted["error"])
        self.assertEqual(weighted["fit"]["n"], 4)
        blank = self.standard(weighted, STANDARDS[0])
        self.assertFalse(blank["used"])
        self.assertEqual(blank["reason"], calibration.ZERO_LEVEL_REASON)
        self.assertEqual(
            {c["model"]: c["error"] for c in weighted["compare"]},
            {"linear": None, "origin": None, "power": None},
        )

        power = self.calibration(model="power", weight="none")
        self.assertIsNone(power["error"])
        self.assertEqual(power["fit"]["n"], 4)

    def test_keeping_the_zero_level_restores_the_old_refusal_and_is_saved(self) -> None:
        self.calibration(weight="1/x")
        kept = self.calibration(skip_zero=False)
        self.assertFalse(kept["skip_zero"])
        self.assertIsNone(kept["fit"])
        self.assertIn("above 0", kept["error"])
        self.assertIn("Tick Leave 0 levels out", kept["error"])
        self.call(
            "POST",
            "/api/calibration",
            {"peak": "Peak A", "skip_zero": "yes"},
            expect=400,
        )

        out = os.path.join(self.tmp, "out")
        self.call("POST", "/api/save", {"output_dir": out})
        self.restart()
        self.call("POST", "/api/open", {"path": self.seq})
        self.call("POST", "/api/restore", {"path": out})
        restored = self.calibration()
        self.assertEqual((restored["weight"], restored["skip_zero"]), ("1/x", False))


class UseInFitTest(FitCase):
    def test_a_standard_left_out_of_the_fit_stays_included(self) -> None:
        before = self.calibration()
        left = self.calibration(use_in_fit={"injection_id": STANDARDS[4], "use": False})
        row = self.standard(left, STANDARDS[4])
        self.assertEqual(
            (row["used"], row["use_in_fit"], row["reason"]),
            (False, False, LEFT_OUT_REASON),
        )
        self.assertEqual(left["fit"]["n"], before["fit"]["n"] - 1)
        self.assertIsNotNone(row["back"])
        self.assertIsNotNone(row["error_pct"])

        snap = self.call("GET", "/api/injections")
        include = {r["injection_id"]: r["include"] for r in snap["injections"]}
        self.assertTrue(include[STANDARDS[4]])
        self.assertEqual(snap["definitions"][0]["included"], len(INJECTIONS))

        back = self.calibration(use_in_fit={"injection_id": STANDARDS[4], "use": True})
        self.assertTrue(self.standard(back, STANDARDS[4])["used"])

    def test_only_a_standard_can_be_left_out(self) -> None:
        for change, text in (
            ({"injection_id": INJECTIONS[5][0], "use": False}, "not a standard"),
            ({"injection_id": "nope.D", "use": False}, "unknown injection_id"),
            ({"injection_id": STANDARDS[0]}, "use_in_fit must be"),
        ):
            status, _, raw = self.request(
                "POST", "/api/calibration", {"peak": "Peak A", "use_in_fit": change}
            )
            self.assertEqual(status, 400)
            self.assertIn(text, raw.decode("utf-8"))

    def test_left_out_standards_follow_a_rename_and_are_saved(self) -> None:
        self.calibration(use_in_fit={"injection_id": STANDARDS[4], "use": False})
        self.call(
            "POST",
            "/api/peaks",
            {"definitions": [{**PEAK, "name": "IAA", "was": "Peak A"}]},
        )
        payload = self.call("GET", f"/api/calibration?{_query(peak='IAA')}")
        self.assertEqual(
            self.standard(payload, STANDARDS[4])["reason"], LEFT_OUT_REASON
        )

        out = os.path.join(self.tmp, "out")
        self.call("POST", "/api/save", {"output_dir": out})
        with open(os.path.join(out, "IAA_calibration.csv"), encoding="utf-8-sig") as fh:
            used = {
                r["injection_id"]: r["used"]
                for r in csv.DictReader(fh)
                if r["row_type"] == "standard"
            }
        self.assertEqual(used[STANDARDS[4]], "false")
        self.restart()
        self.call("POST", "/api/open", {"path": self.seq})
        self.call("POST", "/api/restore", {"path": out})
        payload = self.call("GET", f"/api/calibration?{_query(peak='IAA')}")
        self.assertFalse(self.standard(payload, STANDARDS[4])["use_in_fit"])

    def test_the_figure_draws_a_left_out_standard_as_an_open_circle(self) -> None:
        payload = self.calibration(
            use_in_fit={"injection_id": STANDARDS[4], "use": False}
        )
        fig = figure.calibration_curve(payload)
        open_points = [
            c
            for c in fig.axes[0].collections
            if np.asarray(c.get_facecolor()).size == 0
        ]
        self.assertEqual(len(open_points), 1)
        self.assertEqual(
            np.asarray(open_points[0].get_offsets()).tolist(), [[4.0, 400.0]]
        )


class LevelRowsTest(FitCase):
    def test_one_row_per_level_with_n_mean_rsd_and_error(self) -> None:
        levels = self.calibration()["levels"]
        self.assertEqual([lv["concentration"] for lv in levels], [0.0, 1.0, 2.0, 4.0])
        one = levels[1]
        self.assertEqual((one["n"], one["n_used"]), (2, 2))
        self.assertAlmostEqual(one["mean_area"], 102.0)
        # SD of 100 and 104 is 2.828; 2.828 / 102 = 2.77 %.
        self.assertAlmostEqual(one["rsd_pct"], 100 * 8**0.5 / 102, places=6)
        self.assertIsNotNone(one["mean_error_pct"])
        self.assertIsNone(levels[0]["rsd_pct"])

    def test_level_rows_are_written_after_the_standards(self) -> None:
        out = os.path.join(self.tmp, "out")
        self.call("POST", "/api/save", {"output_dir": out})
        with open(
            os.path.join(out, "Peak A_calibration.csv"), encoding="utf-8-sig"
        ) as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(
            [r["row_type"] for r in rows], ["standard"] * 5 + ["level"] * 4
        )
        one = rows[6]
        self.assertEqual(
            (one["concentration"], one["level_n"], one["used"], one["injection_id"]),
            ("1.0", "2", "2", ""),
        )
        self.assertAlmostEqual(float(one["area"]), 102.0)
        self.assertAlmostEqual(float(one["level_rsd_percent"]), 100 * 8**0.5 / 102)


class WindowCheckTest(FitCase):
    def warnings(self) -> dict[str, list[str]]:
        snap = self.call("GET", "/api/injections")
        return {d["name"]: d["warnings"] for d in snap["definitions"]}

    def test_a_window_outside_the_run_is_refused(self) -> None:
        status, _, raw = self.request(
            "POST",
            "/api/peaks",
            {"definitions": [PEAK, {"name": "Late", "lo": 12.0, "hi": 13.0}]},
        )
        self.assertEqual(status, 400)
        self.assertIn("the run ends at 5.99 min", raw.decode("utf-8"))
        self.assertEqual(list(self.warnings()), ["Peak A"])

    def test_window_past_the_end_and_empty_window_are_warned(self) -> None:
        self.call(
            "POST",
            "/api/peaks",
            {
                "definitions": [
                    PEAK,
                    {"name": "Tail", "lo": 5.5, "hi": 7.0},
                    {"name": "Empty", "lo": 3.0, "hi": 3.5},
                ]
            },
        )
        notes = self.warnings()
        self.assertEqual(notes["Peak A"], [])
        self.assertEqual(
            notes["Tail"],
            [
                "Ends after the run, which ends at 5.99 min.",
                f"No peak in this window in any of {len(INJECTIONS)} included injections.",
            ],
        )
        self.assertEqual(
            notes["Empty"],
            [
                f"No peak in this window in any of {len(INJECTIONS)} included injections."
            ],
        )

    def test_overlapping_windows_list_the_shared_peaks(self) -> None:
        self.call(
            "POST",
            "/api/peaks",
            {"definitions": [PEAK, {"name": "Peak B", "lo": 2.0, "hi": 2.4}]},
        )
        notes = self.warnings()
        self.assertEqual(len(notes["Peak A"]), 1)
        self.assertTrue(
            notes["Peak A"][0].startswith(
                f"Overlaps Peak B (2 to 2.4 min): {len(INJECTIONS)} ChemStation peaks "
                "are counted for both (001-P1-A1-S1.D at 2.00 min"
            ),
            notes["Peak A"][0],
        )
        self.assertTrue(notes["Peak A"][0].endswith("and 3 more)."))
        self.assertTrue(
            notes["Peak B"][0].startswith("Overlaps Peak A (1.9 to 2.1 min)")
        )


if __name__ == "__main__":
    unittest.main()
