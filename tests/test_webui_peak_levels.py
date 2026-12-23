"""Concentration and unit per peak (CF-22): a mixed standard holds a level per analyte."""

from __future__ import annotations

import csv
import os
import shutil
import tempfile
import threading
import unittest
import urllib.parse
from unittest import mock

from chromafig import samplemap
from chromafig.webui.server import ChromafigServer, create_server
from tests.test_webui import IDS, _Client, _start, _stop, build_sequence

# S1, S2 and S4 have their peak near 2.0 min with areas 100, 120 and 90, so two peak
# definitions over that window stand in for the two analytes of a mixed standard. Row
# levels follow the areas so the fit has a positive slope; IAA gets twice those levels.
STANDARDS = (IDS[0], IDS[1], IDS[3])
ROW_LEVELS = (2.0, 3.0, 1.0)
IAA_LEVELS = (4.0, 6.0, 2.0)
TRP = {"name": "Trp", "lo": 1.9, "hi": 2.1}
IAA = {"name": "IAA", "lo": 1.9, "hi": 2.1}


def _query(**params: str) -> str:
    return urllib.parse.urlencode(params)


class PeakLevelsCase(_Client):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="chromafig_levels_")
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
            {"injection_id": i, "field": field, "value": value}
            for i, conc in zip(STANDARDS, ROW_LEVELS)
            for field, value in (("role", "standard"), ("concentration", conc))
        ]
        self.call("POST", "/api/edit", {"edits": edits})
        self.call("POST", "/api/peaks", {"definitions": [TRP, IAA]})

    def restart(self) -> None:
        self._stop_current()
        self.server: ChromafigServer = create_server()
        self.thread = _start(self.server)

    def _stop_current(self) -> None:
        if self.thread is not None:
            _stop(self.server, self.thread)
            self.thread = None

    def calibration(self, peak: str) -> dict:
        return self.call("GET", f"/api/calibration?{_query(peak=peak)}")

    def levels(self, peak: str) -> list:
        return [
            (s["concentration"], s["source"])
            for s in self.calibration(peak)["standards"]
        ]

    def set_iaa_levels(self) -> dict:
        return self.call(
            "POST",
            "/api/levels",
            {
                "peak": "IAA",
                "levels": [
                    {"injection_id": i, "value": v}
                    for i, v in zip(STANDARDS, IAA_LEVELS)
                ],
            },
        )


class PeakLevelsApiTest(PeakLevelsCase):
    def test_a_second_peak_no_longer_inherits_the_first_peaks_levels(self) -> None:
        # Before any level of its own, IAA reads the shared Conc. and says so.
        self.assertEqual(self.levels("IAA"), [(c, "row") for c in ROW_LEVELS])
        self.assertEqual(self.calibration("IAA")["other_peaks"], ["Trp"])

        snap = self.set_iaa_levels()
        self.assertEqual(self.levels("IAA"), [(c, "peak") for c in IAA_LEVELS])
        self.assertEqual(self.levels("Trp"), [(c, "row") for c in ROW_LEVELS])
        rows = {r["injection_id"]: r for r in snap["injections"]}
        self.assertEqual(rows[IDS[0]]["concentration"], 2.0)
        self.assertEqual(rows[IDS[0]]["peak_concentrations"], {"IAA": 4.0})

        trp, iaa = self.calibration("Trp")["fit"], self.calibration("IAA")["fit"]
        # Same areas against doubled levels: half the slope.
        self.assertAlmostEqual(iaa["params"]["slope"], trp["params"]["slope"] / 2)
        self.assertEqual((iaa["lo"], iaa["hi"]), (min(IAA_LEVELS), max(IAA_LEVELS)))

    def test_unit_is_per_peak_with_the_default_as_fallback(self) -> None:
        self.call("POST", "/api/unit", {"unit": "µM"})
        snap = self.call("POST", "/api/unit", {"unit": "mg/L", "peak": "IAA"})
        self.assertEqual(snap["concentration_units"], {"Trp": "µM", "IAA": "mg/L"})
        self.assertEqual(self.calibration("IAA")["unit"], "mg/L")
        self.assertEqual(self.calibration("Trp")["unit"], "µM")
        # An empty unit of a peak makes it use the default again.
        self.call("POST", "/api/unit", {"unit": "", "peak": "IAA"})
        self.assertEqual(self.calibration("IAA")["unit"], "µM")
        self.call("POST", "/api/unit", {"unit": "mM", "peak": "Nope"}, expect=404)

    def test_null_level_drops_the_standard_for_that_peak_only(self) -> None:
        self.call(
            "POST",
            "/api/levels",
            {"peak": "IAA", "levels": [{"injection_id": IDS[3], "value": None}]},
        )
        iaa = {s["injection_id"]: s for s in self.calibration("IAA")["standards"]}
        self.assertEqual(
            (iaa[IDS[3]]["used"], iaa[IDS[3]]["reason"]), (False, "no concentration")
        )
        trp = {s["injection_id"]: s for s in self.calibration("Trp")["standards"]}
        self.assertTrue(trp[IDS[3]]["used"])

    def test_reset_uses_the_row_conc_again(self) -> None:
        self.set_iaa_levels()
        self.call(
            "POST",
            "/api/levels",
            {"peak": "IAA", "levels": [{"injection_id": IDS[0], "reset": True}]},
        )
        self.assertEqual(self.levels("IAA")[0], (2.0, "row"))
        self.assertEqual(self.levels("IAA")[1], (6.0, "peak"))

    def test_one_bad_level_changes_nothing(self) -> None:
        err = self.call(
            "POST",
            "/api/levels",
            {
                "peak": "IAA",
                "levels": [
                    {"injection_id": IDS[0], "value": 9.0},
                    {"injection_id": IDS[1], "value": -1},
                ],
            },
            expect=400,
        )
        self.assertIn("No level was changed", err["error"])
        self.assertEqual(self.levels("IAA")[0], (2.0, "row"))
        self.call(
            "POST",
            "/api/levels",
            {"peak": "Nope", "levels": [{"injection_id": IDS[0], "value": 1}]},
            expect=404,
        )
        for body in (
            {"peak": "IAA", "levels": []},
            {"peak": "IAA", "levels": [{"injection_id": "nope", "value": 1}]},
            {
                "peak": "IAA",
                "levels": [
                    {"injection_id": IDS[0], "value": 1},
                    {"injection_id": IDS[0], "value": 2},
                ],
            },
        ):
            self.call("POST", "/api/levels", body, expect=400)

    def test_levels_and_unit_follow_a_rename_and_go_with_a_removed_peak(self) -> None:
        self.set_iaa_levels()
        self.call("POST", "/api/unit", {"unit": "mg/L", "peak": "IAA"})
        before = self.call("GET", "/api/injections")["edit_count"]
        self.call(
            "POST",
            "/api/peaks",
            {"definitions": [TRP, {**IAA, "name": "IAA-1", "was": "IAA"}]},
        )
        self.assertEqual(self.levels("IAA-1")[0], (4.0, "peak"))
        self.assertEqual(self.calibration("IAA-1")["unit"], "mg/L")

        snap = self.call("POST", "/api/peaks", {"definitions": [TRP]})
        self.assertEqual(
            {r["injection_id"]: r["peak_concentrations"] for r in snap["injections"]}[
                IDS[0]
            ],
            {},
        )
        self.assertEqual(self.server.state.peak_units, {})
        # Three levels, one unit and one peak definition went with the removed peak.
        self.assertEqual(snap["edit_count"], before - 5)

    def test_levels_and_units_are_saved_and_restored(self) -> None:
        self.set_iaa_levels()
        self.call("POST", "/api/unit", {"unit": "mg/L", "peak": "IAA"})
        out = os.path.join(self.tmp, "out")
        self.call("POST", "/api/save", {"output_dir": out})
        with open(os.path.join(out, "IAA_calibration.csv"), encoding="utf-8-sig") as fh:
            saved = list(csv.DictReader(fh))
        self.assertEqual(
            [float(r["concentration"]) for r in saved if r["row_type"] == "standard"],
            list(IAA_LEVELS),
        )
        self.assertEqual({r["unit"] for r in saved}, {"mg/L"})

        self.restart()
        self.call("POST", "/api/open", {"path": self.seq})
        self.call("POST", "/api/restore", {"path": out})
        self.assertEqual(self.levels("IAA"), [(c, "peak") for c in IAA_LEVELS])
        self.assertEqual(self.levels("Trp")[0], (2.0, "row"))
        self.assertEqual(self.calibration("IAA")["unit"], "mg/L")

    def test_sample_map_round_trips_the_levels_of_each_peak(self) -> None:
        self.set_iaa_levels()
        self.call(
            "POST",
            "/api/levels",
            {"peak": "Trp", "levels": [{"injection_id": IDS[3], "value": None}]},
        )
        out = os.path.join(self.tmp, "map")
        (path,) = self.call("POST", "/api/map-export", {"output_dir": out})["files"]
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        header = text.lstrip("\ufeff").splitlines()[0].split(",")
        self.assertEqual(header[-2:], ["concentration:Trp", "concentration:IAA"])

        # Clear the levels, then importing the exported file puts them back.
        for peak in ("Trp", "IAA"):
            self.call(
                "POST",
                "/api/levels",
                {
                    "peak": peak,
                    "levels": [{"injection_id": i, "reset": True} for i in STANDARDS],
                },
            )
        preview = self.call("POST", "/api/map-preview", {"text": text})
        res = self.call(
            "POST", "/api/map-apply", {"text": text, "mapping": preview["guess"]}
        )
        self.assertEqual(
            res["report"]["peak_columns"],
            {"Trp": "concentration:Trp", "IAA": "concentration:IAA"},
        )
        self.assertEqual(self.levels("IAA"), [(c, "peak") for c in IAA_LEVELS])
        trp = {s["injection_id"]: s for s in self.calibration("Trp")["standards"]}
        self.assertEqual(
            (trp[IDS[3]]["concentration"], trp[IDS[3]]["source"]), (None, "peak")
        )
        self.assertEqual(
            (trp[IDS[0]]["concentration"], trp[IDS[0]]["source"]), (2.0, "row")
        )


class PeakColumnPlanTest(unittest.TestCase):
    def test_peak_columns_set_levels_and_blank_cells_are_left_out(self) -> None:
        columns, rows = samplemap.read_table(
            "injection_id,concentration:IAA,concentration:Other\n"
            "a.D,2.5,1\n"
            "b.D,-,1\n"
            "c.D,,1\n"
        )
        updates, report = samplemap.plan(
            columns,
            rows,
            {"key": "injection_id"},
            ["a.D", "b.D", "c.D"],
            {},
            None,
            ["IAA"],
        )
        self.assertEqual(
            {k: v["peak_concentrations"] for k, v in updates.items()},
            {"a.D": {"IAA": 2.5}, "b.D": {"IAA": None}, "c.D": {}},
        )
        self.assertEqual(report["peak_columns"], {"IAA": "concentration:IAA"})
        self.assertEqual(report["unknown_peak_columns"], ["concentration:Other"])

    def test_a_bad_peak_level_names_the_cell(self) -> None:
        columns, rows = samplemap.read_table("injection_id,concentration:IAA\na.D,x\n")
        with self.assertRaisesRegex(samplemap.MapError, "concentration:IAA"):
            samplemap.plan(
                columns, rows, {"key": "injection_id"}, ["a.D"], {}, None, ["IAA"]
            )


if __name__ == "__main__":
    unittest.main()
