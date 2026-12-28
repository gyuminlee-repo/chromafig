"""Figure condition list (CF-14), figure width (CF-16) and the concentration figure with its
per-condition summary (CF-15) through the HTTP API."""

from __future__ import annotations

import csv
import json
import os
import re

from tests.test_webui import IDS
from tests.test_webui_options import _OptionsCase, _query, assign_conditions

_MM_PER_PT = 25.4 / 72


class _FigureCase(_OptionsCase):
    def setUp(self) -> None:
        super().setUp()
        self.call(
            "POST",
            "/api/peaks",
            {"definitions": [{"name": "Peak A", "lo": 1.9, "hi": 2.1}]},
        )

    def options(self, expect: int = 200, **body) -> dict:
        return self.call("POST", "/api/figure-options", body, expect=expect)

    def svg(self, kind: str = "quant", expect: int = 200) -> str:
        status, _, raw = self.request(
            "GET", f"/api/figure?{_query(kind=kind, peak='Peak A')}"
        )
        self.assertEqual(status, expect, raw[:300])
        return raw.decode("utf-8")

    def save(self) -> str:
        out = os.path.join(self.tmp, "out")
        self.call("POST", "/api/save", {"output_dir": out, "overwrite": True})
        return out


def _width_mm(svg: str) -> float:
    match = re.search(r'<svg[^>]* width="([\d.]+)pt"', svg)
    assert match is not None
    return float(match.group(1)) * _MM_PER_PT


class ConditionListTest(_FigureCase):
    def setUp(self) -> None:
        super().setUp()
        assign_conditions(self)

    def test_snapshot_lists_sample_conditions_with_their_figure_colours(self) -> None:
        snap = self.call("GET", "/api/injections")
        self.assertEqual(
            [
                (c["condition"], c["color"], c["hidden"])
                for c in snap["figure_conditions"]
            ],
            [("trp 0", "#1f77b4", False), ("trp 5", "#d62728", False)],
        )
        self.assertEqual(snap["figure_options"]["size"], "180")
        self.assertEqual(snap["figure_options"]["width_mm"], 180.0)

    def test_order_sets_figure_and_summary_order(self) -> None:
        self.assertLess(self.svg().index("trp 0"), self.svg().index("trp 5"))
        snap = self.options(order=["trp 5", "trp 0"])
        self.assertEqual(
            [c["condition"] for c in snap["figure_conditions"]], ["trp 5", "trp 0"]
        )
        self.assertLess(self.svg().index("trp 5"), self.svg().index("trp 0"))
        summary = self.call("GET", "/api/results")["summary"]
        self.assertEqual([row[0] for row in summary["rows"]], ["trp 5", "trp 0"])
        with open(os.path.join(self.save(), "summary.csv"), encoding="utf-8-sig") as fh:
            self.assertEqual(
                [r["condition"] for r in csv.DictReader(fh)], ["trp 5", "trp 0"]
            )

    def test_hiding_a_condition_leaves_the_other_colours_alone(self) -> None:
        before = {
            c["condition"]: c["color"]
            for c in self.call("GET", "/api/injections")["figure_conditions"]
        }
        snap = self.options(hidden=["trp 0"])
        after = {c["condition"]: c["color"] for c in snap["figure_conditions"]}
        self.assertEqual(after, before)
        # trp 5 has no peak in the fixture, so only its trace shows its colour.
        chromatogram = self.svg("chromatogram")
        self.assertIn(before["trp 5"], chromatogram)
        for svg in (self.svg(), chromatogram):
            self.assertNotIn(before["trp 0"], svg)

    def test_narrow_preview_carries_the_fit_note(self) -> None:
        self.assertNotIn("<dc:description>", self.svg())
        # Long display names: "+1 n.d." alone is short enough to lie level at 40 mm.
        self.options(
            size="custom",
            custom_mm=40,
            labels={"trp 0": "Tryptophan 0", "trp 5": "Tryptophan 5"},
        )
        match = re.search(r"<dc:description>([^<]+)</dc:description>", self.svg())
        assert match is not None
        self.assertIn("stand upright", match.group(1))
        self.assertIn(" mm they lie level.", match.group(1))

    def test_hide_name_colour_and_n_line(self) -> None:
        self.assertIn("not detected", self.svg())
        snap = self.options(
            hidden=["trp 5"], labels={"trp 0": "Control"}, colors={"trp 0": "#00AA00"}
        )
        svg = self.svg()
        self.assertNotIn("trp 5", svg)
        self.assertNotIn("not detected", svg)
        self.assertIn("Control", svg)
        self.assertIn("#00aa00", svg)
        self.assertIn("n=2", svg)
        self.assertEqual(snap["figure_conditions"][0]["color"], "#00aa00")
        # A hidden condition keeps its default colour for when it is shown again.
        self.assertEqual(snap["figure_conditions"][1]["color"], "#d62728")
        chromatogram = self.svg("chromatogram")
        self.assertIn("Control", chromatogram)
        self.assertNotIn("trp 5", chromatogram)
        self.options(show_n=False)
        self.assertNotIn("n=2", self.svg())
        # The CSV keeps hidden conditions; hiding is a figure choice.
        with open(os.path.join(self.save(), "summary.csv"), encoding="utf-8-sig") as fh:
            self.assertIn("trp 5", [r["condition"] for r in csv.DictReader(fh)])

    def test_bad_values_change_nothing(self) -> None:
        self.options(labels={"trp 0": "Control"})
        for body, text in (
            ({"colors": {"trp 0": "green"}}, "#rrggbb"),
            ({"order": "trp 0"}, "order must be a list"),
            ({"size": "a4"}, "size must be one of"),
            ({"custom_mm": 500}, "40 to 260 mm"),
            ({"bars": True}, "Unknown figure option"),
            ({"labels": {"trp 0": "x" * 61}}, "longer than 60"),
        ):
            self.assertIn(text, self.options(expect=400, **body)["error"])
        snap = self.call("GET", "/api/injections")
        self.assertEqual(snap["figure_options"]["labels"], {"trp 0": "Control"})
        self.assertEqual(snap["figure_options"]["colors"], {})

    def test_options_count_as_edits_and_come_back_with_the_session(self) -> None:
        before = self.call("GET", "/api/injections")["edit_count"]
        self.options(
            order=["trp 5", "trp 0"],
            hidden=["trp 5"],
            labels={"trp 0": "Control"},
            colors={"trp 0": "#00aa00"},
            show_n=False,
            size="custom",
            custom_mm=100,
        )
        self.assertEqual(self.call("GET", "/api/injections")["edit_count"], before + 6)
        out = self.save()
        with open(os.path.join(out, "chromafig.json"), encoding="utf-8") as fh:
            saved = json.load(fh)["figure"]
        self.assertEqual(saved["labels"], {"trp 0": "Control"})
        self.assertEqual(saved["custom_mm"], 100.0)

        self.call("POST", "/api/open", {"path": self.seq, "discard": True})
        fresh = self.call("GET", "/api/injections")["figure_options"]
        self.assertEqual((fresh["labels"], fresh["size"]), ({}, "180"))
        snap = self.call("POST", "/api/restore", {"path": out})
        restored = snap["figure_options"]
        self.assertEqual(restored["order"], ["trp 5", "trp 0"])
        self.assertEqual(restored["hidden"], ["trp 5"])
        self.assertEqual(restored["colors"], {"trp 0": "#00aa00"})
        self.assertEqual((restored["show_n"], restored["width_mm"]), (False, 100.0))


class FigureWidthTest(_FigureCase):
    def test_saved_figures_take_the_chosen_width(self) -> None:
        assign_conditions(self)
        self.assertAlmostEqual(_width_mm(self.svg()), 180.0, places=1)
        self.options(size="85")
        self.assertAlmostEqual(_width_mm(self.svg()), 85.0, places=1)
        out = self.save()
        for name in ("Peak A_quant.svg", "Peak A_chromatogram.svg"):
            with open(os.path.join(out, name), encoding="utf-8") as fh:
                self.assertAlmostEqual(_width_mm(fh.read()), 85.0, places=1, msg=name)
        self.options(size="custom", custom_mm=120)
        self.assertAlmostEqual(_width_mm(self.svg()), 120.0, places=1)
        self.options(size="auto")
        self.assertGreater(_width_mm(self.svg()), 120.0)

    def test_chromatogram_legend_choice_reaches_the_figure_and_the_session(
        self,
    ) -> None:
        # R3-11: outside (default), inside or none; a change counts and Save keeps it.
        assign_conditions(self)
        self.assertIn("trp 0", self.svg("chromatogram"))
        before = self.call("GET", "/api/injections")["edit_count"]
        self.assertIn(
            "chromatogram_legend must be one of",
            self.options(expect=400, chromatogram_legend="left")["error"],
        )
        snap = self.options(chromatogram_legend="none")
        self.assertEqual(snap["figure_options"]["chromatogram_legend"], "none")
        self.assertEqual(snap["edit_count"], before + 1)
        self.assertNotIn("trp 0", self.svg("chromatogram"))
        out = self.save()
        with open(os.path.join(out, "Peak A_chromatogram.svg"), encoding="utf-8") as fh:
            self.assertNotIn("trp 0", fh.read())
        self.call("POST", "/api/open", {"path": self.seq, "discard": True})
        restored = self.call("POST", "/api/restore", {"path": out})["figure_options"]
        self.assertEqual(restored["chromatogram_legend"], "none")


class ConcentrationFigureTest(_FigureCase):
    def setUp(self) -> None:
        super().setUp()
        self.edit(IDS[2], "condition", "trp 5")
        # One window over all four peaks: S1, S2 and S4 are standards, S3 (area 80) is
        # the only sample and lands just below the lowest standard.
        self.call(
            "POST",
            "/api/peaks",
            {"definitions": [{"name": "Peak A", "lo": 1.9, "hi": 4.1}]},
        )
        for injection_id, conc in ((IDS[3], 9.0), (IDS[0], 10.0), (IDS[1], 12.1)):
            self.edit(injection_id, "role", "standard")
            self.edit(injection_id, "concentration", conc)
        self.call("POST", "/api/unit", {"unit": "µM"})

    def test_figure_shows_unit_out_of_range_point_and_loq(self) -> None:
        svg = self.svg("concentration")
        self.assertIn("Peak A (µM)", svg)
        self.assertIn("LOQ", svg)
        self.assertIn("outside the standard range", svg)
        self.assertIn("trp 5", svg)

    def test_summary_table_and_saved_files(self) -> None:
        table = self.call("GET", "/api/results")["concentration_summary"]["Peak A"]
        (row,) = [dict(zip(table["columns"], r)) for r in table["rows"]]
        self.assertEqual(row["condition"], "trp 5")
        self.assertEqual((row["n_quantified"], row["n_out_of_range"]), (1, 1))
        self.assertEqual(row["unit"], "µM")
        self.assertLess(row["mean_concentration"], 9.0)

        out = self.save()
        self.assertTrue(os.path.isfile(os.path.join(out, "Peak A_concentration.svg")))
        self.assertTrue(os.path.isfile(os.path.join(out, "Peak A_concentration.png")))
        with open(
            os.path.join(out, "Peak A_concentration_summary.csv"), encoding="utf-8-sig"
        ) as fh:
            (saved,) = list(csv.DictReader(fh))
        self.assertEqual(saved["condition"], "trp 5")
        self.assertEqual(saved["n_out_of_range"], "1")

    def test_no_fit_means_no_concentration_figure(self) -> None:
        self.edit(IDS[1], "role", "sample")
        self.edit(IDS[0], "role", "sample")
        self.assertIn("at least", self.svg("concentration", expect=400))
        out = self.save()
        self.assertFalse(os.path.exists(os.path.join(out, "Peak A_concentration.svg")))
