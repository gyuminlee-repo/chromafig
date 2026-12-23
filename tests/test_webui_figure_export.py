"""Saved view names and folder (CF-33), figure formats and font (CF-38), axis labels
(CF-39), chromatogram overlay modes (CF-42) and ChemStation marks in a saved view (CF-47)
through the HTTP API."""

from __future__ import annotations

import json
import os

from tests.test_webui import IDS
from tests.test_webui_figure_options import _FigureCase, _width_mm


class _ViewCase(_FigureCase):
    def setUp(self) -> None:
        super().setUp()
        self.out = os.path.join(self.tmp, "out")
        self.view = {
            "ids": [IDS[0], IDS[1]],
            "source": "aia",
            "x_range": [1.5, 2.5],
            "mode": "overlay",
            "offset": 0,
            "output_dir": self.out,
        }

    def save_view(self, expect: int = 200, **change) -> dict:
        return self.call(
            "POST", "/api/view-figure", {**self.view, **change}, expect=expect
        )

    def view_svg(self, **change) -> str:
        files = self.save_view(overwrite=True, **change)["files"]
        with open(files[0], encoding="utf-8") as fh:
            return fh.read()


class SavedViewNameTest(_ViewCase):
    def test_different_views_get_different_files_in_the_views_folder(self) -> None:
        first = self.save_view()["files"]
        # Same time range, other y range or colour: a new file, not an overwrite prompt.
        second = self.save_view(y_range=[0.0, 2.0])["files"]
        third = self.save_view(colors=["#000000", "#ff0000"])["files"]
        stems = {os.path.basename(f[0]) for f in (first, second, third)}
        self.assertEqual(len(stems), 3)
        for files in (first, second, third):
            self.assertEqual(os.path.dirname(files[0]), os.path.join(self.out, "views"))
        # The same view again is the same file, so it asks before overwriting.
        err = self.save_view(expect=409)
        self.assertEqual(len(err["existing"]), 3)

    def test_a_typed_name_is_used_and_made_portable(self) -> None:
        files = self.save_view(name=" IAA zoom/A: 280 ")["files"]
        self.assertEqual(
            [os.path.basename(p) for p in files],
            ["IAA zoom_A_ 280.svg", "IAA zoom_A_ 280.png", "IAA zoom_A_ 280.csv"],
        )
        err = self.save_view(expect=400, name=" ... ")
        self.assertIn("no usable characters", err["error"])


class FormatAndFontTest(_ViewCase):
    def test_save_writes_the_chosen_formats(self) -> None:
        self.options(formats=["tiff", "svg", "pdf"])
        out = self.save()
        names = set(os.listdir(out))
        for stem in ("Peak A_chromatogram", "Peak A_quant"):
            self.assertTrue({f"{stem}.svg", f"{stem}.pdf", f"{stem}.tiff"} <= names)
            self.assertNotIn(f"{stem}.png", names)
        with open(os.path.join(out, "Peak A_quant.pdf"), "rb") as fh:
            self.assertEqual(fh.read(5), b"%PDF-")
        files = self.save_view()["files"]
        self.assertEqual(
            [os.path.splitext(p)[1] for p in files], [".svg", ".pdf", ".tiff", ".csv"]
        )
        for bad in ([], ["eps"], "svg"):
            err = self.options(expect=400, formats=bad)
            self.assertIn("formats must be", err["error"])

    def test_font_is_named_in_the_figures_and_reported(self) -> None:
        snap = self.call("GET", "/api/injections")
        fonts = {f["name"]: f["installed"] for f in snap["figure_options"]["fonts"]}
        self.assertTrue(fonts[""])
        self.assertIn("Arial", fonts)
        self.assertNotIn("'Arial'", self.svg())
        self.options(font="Arial")
        self.assertIn("font-family: 'Arial', 'DejaVu Sans'", self.svg())
        self.assertIn("'Arial'", self.view_svg())
        err = self.options(expect=400, font="Comic Sans MS")
        self.assertIn("font must be one of", err["error"])

    def test_formats_font_overlay_and_axis_labels_come_back_with_the_session(
        self,
    ) -> None:
        before = self.call("GET", "/api/injections")["edit_count"]
        labels = {"Peak A": {"quant": {"y": "IAA (µM)"}}}
        self.options(
            formats=["svg", "pdf"], font="Arial", overlay="mean", axis_labels=labels
        )
        self.assertEqual(self.call("GET", "/api/injections")["edit_count"], before + 4)
        out = self.save()
        with open(os.path.join(out, "chromafig.json"), encoding="utf-8") as fh:
            saved = json.load(fh)["figure"]
        self.assertEqual(
            (saved["formats"], saved["font"], saved["overlay"], saved["axis_labels"]),
            (["svg", "pdf"], "Arial", "mean", labels),
        )
        self.call("POST", "/api/open", {"path": self.seq, "discard": True})
        restored = self.call("POST", "/api/restore", {"path": out})["figure_options"]
        self.assertEqual(
            (
                restored["formats"],
                restored["font"],
                restored["overlay"],
                restored["axis_labels"],
            ),
            (["svg", "pdf"], "Arial", "mean", labels),
        )


class AxisLabelTest(_ViewCase):
    def test_typed_labels_replace_the_default_of_that_figure_only(self) -> None:
        snap = self.call("GET", "/api/injections")
        defaults = snap["figure_options"]["axis_defaults"]["Peak A"]
        self.assertEqual(
            defaults["chromatogram"], {"x": "Time (min)", "y": "Absorbance (mAU)"}
        )
        self.assertEqual(defaults["quant"]["y"], "Peak area (mAU·s)")
        self.options(
            axis_labels={
                "Peak A": {
                    "chromatogram": {"y": "A280 (mAU)"},
                    "quant": {"x": "Trp (mM)", "y": "IAA area"},
                }
            }
        )
        chromatogram = self.svg("chromatogram")
        self.assertIn("A280 (mAU)", chromatogram)
        self.assertNotIn("Absorbance (mAU)", chromatogram)
        self.assertIn("Time (min)", chromatogram)
        quant = self.svg()
        self.assertIn("IAA area", quant)
        self.assertIn("Trp (mM)", quant)
        self.assertNotIn("Peak area", quant)

    def test_bad_labels_change_nothing(self) -> None:
        for labels, text in (
            ({"Peak A": {"stack": {"y": "x"}}}, "kind must be one of"),
            ({"Peak A": {"quant": {"z": "x"}}}, "must hold x and y"),
            ({"Peak A": {"quant": {"y": "x" * 81}}}, "longer than 80"),
            ({"Peak A": {"quant": {"y": "A$_{280$ (mAU)"}}}, "cannot read"),
            ("IAA", "axis_labels must be an object"),
        ):
            self.assertIn(text, self.options(expect=400, axis_labels=labels)["error"])
        self.assertEqual(
            self.call("GET", "/api/injections")["figure_options"]["axis_labels"], {}
        )
        # Math between two $ is allowed, for subscripts.
        self.options(axis_labels={"Peak A": {"quant": {"y": "A$_{280}$ (mAU)"}}})
        self.svg()


class OverlayModeTest(_ViewCase):
    def test_per_injection_uses_the_signal_view_colours(self) -> None:
        self.edit(IDS[1], "color", "#a1b2c3")
        self.options(labels={"trp 0": "Control"})
        by_condition = self.svg("chromatogram")
        self.assertNotIn("#a1b2c3", by_condition)
        snap = self.options(overlay="injection")
        palette = snap["trace_palette"]
        svg = self.svg("chromatogram")
        # Picked colour wins; the others take the palette by run position, as on screen.
        for color in (palette[0], "#a1b2c3", palette[2]):
            self.assertIn(color, svg)
        self.assertIn("Control (S1)", svg)
        self.assertIn("Control (S2)", svg)

    def test_mean_per_condition_names_the_band(self) -> None:
        self.options(overlay="mean")
        svg = self.svg("chromatogram")
        self.assertIn("Mean; shaded: min to max", svg)
        self.assertIn("trp 0 (n=2)", svg)
        self.assertIn("trp 5 (n=1)", svg)
        self.assertIn(
            "overlay must be one of", self.options(expect=400, overlay="x")["error"]
        )


class SavedViewMarksTest(_ViewCase):
    def test_rt_labels_follow_the_choice_and_the_focused_trace(self) -> None:
        # Injection 1 has its apex at 2.000 min, injection 2 at 2.017 min.
        focused = self.view_svg(rt_labels="focused", focus=IDS[0])
        self.assertIn(">2.000<", focused)
        self.assertNotIn(">2.017<", focused)
        every = self.view_svg(rt_labels="all", focus=IDS[0])
        self.assertIn(">2.017<", every)
        none = self.view_svg(rt_labels="none")
        self.assertNotIn(">2.000<", none)
        err = self.save_view(expect=400, rt_labels="some")
        self.assertIn("rt_labels must be one of", err["error"])

    def test_baseline_is_drawn_for_the_injection_that_has_one(self) -> None:
        plain = self.view_svg(rt_labels="none", ids=[IDS[1]], colors=["#445566"])
        marked = self.view_svg(rt_labels="none", ids=[IDS[0]], colors=["#445566"])
        # Baseline and the two drop lines add three strokes of the trace colour.
        self.assertEqual(
            marked.count("stroke: #445566") - plain.count("stroke: #445566"), 3
        )

    def test_legend_position_and_width(self) -> None:
        self.assertIn('id="legend_1"', self.view_svg())
        self.assertNotIn('id="legend_1"', self.view_svg(legend="none"))
        self.assertIn('id="legend_1"', self.view_svg(legend="inside"))
        self.assertAlmostEqual(_width_mm(self.view_svg(width_mm=85)), 85.0, places=1)
        for change, text in (
            ({"legend": "left"}, "legend must be one of"),
            ({"width_mm": 500}, "40 to 260 mm"),
        ):
            self.assertIn(text, self.save_view(expect=400, **change)["error"])
