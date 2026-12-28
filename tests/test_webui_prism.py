"""Prism tables that follow the figure condition list (RA-01), <peak>_prism.csv on Save
(RA-28) and the Not detected counts as choice (RA-21) through the HTTP API.

The test sequence: Peak A (1.9 to 2.1 min) is found in S1 (trp 0, area 100), S2 (trp 0,
area 120) and S4 (no condition, area 90); S3 (trp 5) has no peak in the window."""

from __future__ import annotations

import csv
import json
import os
from unittest import mock

from tests.test_reader import _write_d
from tests.test_webui import IDS, build_sequence
from tests.test_webui_figure_options import _FigureCase
from tests.test_webui_options import assign_conditions


def _rows(path: str) -> list[list[str]]:
    with open(path, encoding="utf-8-sig", newline="") as fh:
        return list(csv.reader(fh))


def _dicts(table: dict) -> list[dict]:
    return [dict(zip(table["columns"], row)) for row in table["rows"]]


class PrismTableTest(_FigureCase):
    def setUp(self) -> None:
        super().setUp()
        assign_conditions(self)

    def prism(self, quantity: str = "area") -> dict:
        return self.call("GET", "/api/results")["prism"]["Peak A"][quantity]

    def test_columns_follow_the_condition_list(self) -> None:
        table = self.prism()
        self.assertEqual(table["names"], ["trp 0", "trp 5"])
        self.assertEqual(table["values"], [[100.0, 120.0], []])
        self.assertEqual(table["left"]["not_detected"], 1)
        self.assertEqual(table["left"]["unassigned"], 1)

        self.options(order=["trp 5", "trp 0"], labels={"trp 0": "Control"})
        table = self.prism()
        self.assertEqual(table["conditions"], ["trp 5", "trp 0"])
        self.assertEqual(table["names"], ["trp 5", "Control"])
        self.assertEqual(table["values"], [[], [100.0, 120.0]])

        self.options(hidden=["trp 5"])
        table = self.prism()
        self.assertEqual(table["names"], ["Control"])
        self.assertEqual(table["left"]["hidden"], ["trp 5"])
        # A hidden condition's not detected injection is not counted as left out of a column.
        self.assertEqual(table["left"]["not_detected"], 0)

    def test_an_excluded_condition_keeps_its_column(self) -> None:
        self.options(order=["trp 0", "trp 5"])
        self.edit(IDS[0], "include", False)
        self.edit(IDS[1], "include", False)
        table = self.prism()
        self.assertEqual(table["names"], ["trp 0", "trp 5"])
        self.assertEqual(table["values"], [[], []])
        self.assertEqual(table["left"]["excluded"], 2)

        # Excluding one replicate keeps the column where it was.
        self.edit(IDS[0], "include", True)
        self.assertEqual(self.prism()["values"], [[100.0], []])

    def test_save_writes_the_same_table_as_prism_csv(self) -> None:
        self.options(order=["trp 5", "trp 0"], labels={"trp 0": "Control"})
        out = self.save()
        self.assertEqual(
            _rows(os.path.join(out, "Peak A_prism.csv")),
            [["trp 5", "Control"], ["", "100.0"], ["", "120.0"]],
        )
        self.options(hidden=["trp 5"])
        out = self.save()
        self.assertEqual(
            _rows(os.path.join(out, "Peak A_prism.csv")),
            [["Control"], ["100.0"], ["120.0"]],
        )

    def test_existing_prism_files_are_confirmed_then_cleared_when_hidden(self) -> None:
        self.options(order=["trp 0", "trp 5"])
        for injection_id, conc in ((IDS[3], 9.0), (IDS[0], 10.0), (IDS[1], 12.1)):
            self.edit(injection_id, "role", "standard")
            self.edit(injection_id, "concentration", conc)
        out = self.save()
        area_path = os.path.join(out, "Peak A_prism.csv")
        concentration_path = os.path.join(out, "Peak A_concentration_prism.csv")
        self.assertEqual(_rows(area_path)[0], ["trp 5"])
        self.assertEqual(_rows(concentration_path)[0], ["trp 5"])

        self.options(hidden=["trp 0", "trp 5"])
        err = self.call(
            "POST",
            "/api/save",
            {"output_dir": out},
            expect=409,
        )
        self.assertIn("Peak A_prism.csv", {os.path.basename(p) for p in err["existing"]})
        self.assertIn(
            "Peak A_concentration_prism.csv",
            {os.path.basename(p) for p in err["existing"]},
        )
        self.assertEqual(_rows(area_path)[0], ["trp 5"])
        self.assertEqual(_rows(concentration_path)[0], ["trp 5"])

        self.call("POST", "/api/save", {"output_dir": out, "overwrite": True})
        self.assertEqual(_rows(area_path), [[]])
        self.assertEqual(_rows(concentration_path), [[]])

    def test_existing_prism_file_is_cleared_when_conditions_are_removed(self) -> None:
        out = self.save()
        path = os.path.join(out, "Peak A_prism.csv")
        self.assertEqual(_rows(path), [["trp 0", "trp 5"], ["100.0", ""], ["120.0", ""]])

        for injection_id in IDS[:3]:
            self.edit(injection_id, "condition", "")
        self.call("POST", "/api/save", {"output_dir": out, "overwrite": True})
        self.assertEqual(_rows(path), [[]])

    def test_existing_concentration_prism_file_is_cleared_when_fit_disappears(self) -> None:
        for injection_id, conc in ((IDS[3], 9.0), (IDS[0], 10.0), (IDS[1], 12.1)):
            self.edit(injection_id, "role", "standard")
            self.edit(injection_id, "concentration", conc)
        out = self.save()
        path = os.path.join(out, "Peak A_concentration_prism.csv")
        self.assertEqual(_rows(path)[0], ["trp 5"])

        self.edit(IDS[1], "role", "sample")
        err = self.call("POST", "/api/save", {"output_dir": out}, expect=409)
        self.assertIn("Peak A_concentration_prism.csv", {os.path.basename(p) for p in err["existing"]})
        self.assertEqual(_rows(path)[0], ["trp 5"])

        self.call("POST", "/api/save", {"output_dir": out, "overwrite": True})
        self.assertEqual(_rows(path), [[]])

    def test_active_peak_area_table_wins_a_prism_path_collision(self) -> None:
        self.call(
            "POST",
            "/api/peaks",
            {
                "definitions": [
                    {"name": "Peak A", "lo": 1.9, "hi": 2.1},
                    {"name": "Peak A_concentration", "lo": 3.9, "hi": 4.1},
                ]
            },
        )
        for injection_id, conc in ((IDS[3], 9.0), (IDS[0], 10.0), (IDS[1], 12.1)):
            self.edit(injection_id, "role", "standard")
            self.edit(injection_id, "concentration", conc)
        self.edit(IDS[2], "role", "sample")
        out = self.save()
        self.assertEqual(
            _rows(os.path.join(out, "Peak A_concentration_prism.csv"))[1:],
            [["80.0"]],
        )


class NotDetectedTest(_FigureCase):
    def summary_row(self, condition: str) -> dict:
        summary = self.call("GET", "/api/results")["summary"]
        return next(r for r in _dicts(summary) if r["condition"] == condition)

    def test_default_leaves_not_detected_out(self) -> None:
        assign_conditions(self)
        snap = self.call("GET", "/api/injections")
        self.assertEqual(snap["figure_options"]["not_detected"], "omit")
        self.assertEqual(
            snap["figure_options"]["not_detected_choices"], ["omit", "zero", "lod_half"]
        )
        row = self.summary_row("trp 5")
        self.assertIsNone(row["mean_area"])
        self.assertEqual(row["not_detected_as"], "left out")
        self.assertNotIn("n.d. =", self.svg())

    def test_zero_enters_bars_points_stats_summary_prism_and_session(self) -> None:
        assign_conditions(self)
        # trp 5 gets S4 (area 90) next to the not detected S3.
        self.edit(IDS[3], "condition", "trp 5")
        self.call("POST", "/api/statistics", {"enabled": True, "show_ns": True})
        result = self.call("GET", "/api/results")
        self.assertEqual(result["statistics"]["Peak A"]["rows"], [])

        self.options(not_detected="zero")
        row = self.summary_row("trp 5")
        self.assertEqual((row["n_detected"], row["n_missing"]), (1, 1))
        self.assertEqual(row["mean_area"], 45.0)
        self.assertEqual(row["not_detected_as"], "0")

        result = self.call("GET", "/api/results")
        (pair,) = _dicts(result["statistics"]["Peak A"])
        self.assertEqual((pair["n_a"], pair["n_b"]), (2, 2))
        self.assertEqual(pair["mean_b"], 45.0)
        table = result["prism"]["Peak A"]["area"]
        self.assertEqual(table["values"], [[100.0, 120.0], [0.0, 90.0]])
        self.assertEqual(table["left"]["filled"], 1)
        self.assertEqual(table["left"]["not_detected"], 0)

        svg = self.svg()
        self.assertIn("Mean ± SD; n.d. = 0", svg)
        self.assertIn("n=1 +1 n.d.=0", svg)

        out = self.save()
        with open(os.path.join(out, "summary.csv"), encoding="utf-8-sig") as fh:
            saved = {r["condition"]: r for r in csv.DictReader(fh)}
        self.assertEqual(saved["trp 5"]["mean_area"], "45.0")
        self.assertEqual(saved["trp 5"]["not_detected_as"], "0")
        self.assertEqual(
            _rows(os.path.join(out, "Peak A_prism.csv"))[1:],
            [["100.0", "0.0"], ["120.0", "90.0"]],
        )
        with open(os.path.join(out, "chromafig.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["figure"]["not_detected"], "zero")

        # Opening the saved session again brings the choice back.
        self.options(not_detected="omit")
        self.call("POST", "/api/restore", {"path": os.path.join(out, "chromafig.json")})
        snap = self.call("GET", "/api/injections")
        self.assertEqual(snap["figure_options"]["not_detected"], "zero")

    def test_bad_choice_changes_nothing(self) -> None:
        err = self.options(expect=400, not_detected="half")
        self.assertIn("not_detected must be one of", err["error"])
        snap = self.call("GET", "/api/injections")
        self.assertEqual(snap["figure_options"]["not_detected"], "omit")

    def test_lod_half_fills_concentrations_and_leaves_areas_out(self) -> None:
        assign_conditions(self)
        # S1, S2 and S4 become standards; S3 (trp 5) is the not detected sample.
        for injection_id, conc in ((IDS[3], 9.0), (IDS[0], 10.0), (IDS[1], 12.1)):
            self.edit(injection_id, "role", "standard")
            self.edit(injection_id, "concentration", conc)
        self.call("POST", "/api/unit", {"unit": "µM"})
        self.options(not_detected="lod_half")
        lod = self.call("GET", "/api/calibration?peak=Peak%20A")["fit"]["lod"]
        self.assertGreater(lod, 0)

        result = self.call("GET", "/api/results")
        (conc,) = _dicts(result["concentration_summary"]["Peak A"])
        self.assertAlmostEqual(conc["mean_concentration"], lod / 2)
        self.assertEqual((conc["n_quantified"], conc["n_not_detected"]), (0, 1))
        self.assertEqual(
            conc["not_detected_as"], f"LOD/2 = {lod / 2:.4g} µM (n.d., < LOD and < 0)"
        )
        self.assertEqual(
            result["prism"]["Peak A"]["concentration"]["values"], [[lod / 2]]
        )
        area = self.summary_row("trp 5")
        self.assertIsNone(area["mean_area"])
        self.assertEqual(
            area["not_detected_as"], "left out (LOD/2 is for concentrations)"
        )
        self.assertIn("n.d., &lt; LOD, &lt; 0 = LOD/2", self.svg("concentration"))

        out = self.save()
        self.assertEqual(
            _rows(os.path.join(out, "Peak A_concentration_prism.csv")),
            [["trp 5"], [str(lod / 2)]],
        )


_NO_SIGNAL_ID = "005-P1-A5-S5.D"


def _with_no_signal_file(root: str) -> str:
    """The test sequence plus S5 (trp 0): a .D folder that no signal file belongs to."""
    seq = build_sequence(root)
    _write_d(seq, _NO_SIGNAL_ID, "S5", "trp 0")
    return seq


class NoSignalFileTest(_FigureCase):
    """rv-science finding 1: a missing signal file is a data gap, not a non-detection."""

    def setUp(self) -> None:
        patcher = mock.patch("tests.test_webui.build_sequence", _with_no_signal_file)
        patcher.start()
        self.addCleanup(patcher.stop)
        super().setUp()
        assign_conditions(self)
        self.edit(_NO_SIGNAL_ID, "condition", "trp 0")

    def test_zero_fill_leaves_it_out_of_areas_stats_and_prism(self) -> None:
        # trp 5 gets S4 (area 90) next to the not detected S3, so both groups are tested.
        self.edit(IDS[3], "condition", "trp 5")
        self.call("POST", "/api/statistics", {"enabled": True, "show_ns": True})
        self.options(not_detected="zero")
        result = self.call("GET", "/api/results")
        row = next(r for r in _dicts(result["summary"]) if r["condition"] == "trp 0")
        self.assertEqual(
            (row["n_detected"], row["n_missing"], row["n_not_detected"]), (2, 1, 0)
        )
        self.assertEqual(row["mean_area"], 110.0)
        (pair,) = _dicts(result["statistics"]["Peak A"])
        self.assertEqual(pair["n_a"], 2)
        table = result["prism"]["Peak A"]["area"]
        self.assertEqual(table["values"], [[100.0, 120.0], [0.0, 90.0]])
        self.assertEqual((table["left"]["filled"], table["left"]["no_signal"]), (1, 1))
        self.assertIn("n=2 +1 no signal", self.svg())

    def test_lod_half_leaves_it_out_of_concentrations(self) -> None:
        for injection_id, conc in ((IDS[3], 9.0), (IDS[0], 10.0), (IDS[1], 12.1)):
            self.edit(injection_id, "role", "standard")
            self.edit(injection_id, "concentration", conc)
        self.options(not_detected="lod_half")
        payload = self.call("GET", "/api/calibration?peak=Peak%20A")
        flags = {s["injection_id"]: s["flag"] for s in payload["samples"]}
        self.assertEqual(flags[_NO_SIGNAL_ID], "no signal")
        self.assertEqual(flags[IDS[2]], "not detected")
        result = self.call("GET", "/api/results")
        rows = {
            r["condition"]: r for r in _dicts(result["concentration_summary"]["Peak A"])
        }
        self.assertEqual(
            (rows["trp 0"]["n_filled"], rows["trp 0"]["n_not_detected"]), (0, 0)
        )
        self.assertIsNone(rows["trp 0"]["mean_concentration"])
        table = result["prism"]["Peak A"]["concentration"]
        self.assertEqual(table["values"][table["conditions"].index("trp 0")], [])
        self.assertEqual(table["left"]["no_signal"], 1)
