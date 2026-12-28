"""Saved view names and folder (CF-33), figure formats and font (CF-38), axis labels
(CF-39), chromatogram overlay modes (CF-42) and ChemStation marks in a saved view (CF-47)
through the HTTP API."""

from __future__ import annotations

import csv
import json
import os
from unittest import mock

from chromafig import figure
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


class SavedViewLanesTest(_ViewCase):
    """RA-14 and RA-27: Normalize lanes and the focused trace reach the saved view."""

    def drawn_with(self, **change) -> dict:
        with mock.patch.object(
            figure, "view_signals", wraps=figure.view_signals
        ) as spy:
            self.save_view(overwrite=True, **change)
        args, kwargs = spy.call_args
        return {"labels": [label for label, _, _ in args[0]], "args": args, **kwargs}

    def test_normalize_lanes_is_saved_in_a_stack_only(self) -> None:
        lanes = self.drawn_with(mode="stack", offset=0.5, normalize_lanes=True)
        self.assertTrue(lanes["args"][7])
        svg = self.view_svg(mode="stack", offset=0.5, normalize_lanes=True)
        self.assertIn("Normalized absorbance (each lane)", svg)
        plain = self.view_svg(mode="stack", offset=0.5)
        self.assertNotIn("Normalized absorbance", plain)
        # A different drawing is a different file, not an overwrite of the plain stack.
        stems = {
            os.path.basename(
                self.save_view(overwrite=True, mode="stack", offset=0.5, **c)["files"][
                    0
                ]
            )
            for c in ({}, {"normalize_lanes": True})
        }
        self.assertEqual(len(stems), 2)
        overlay = self.drawn_with(normalize_lanes=True)
        self.assertFalse(overlay["args"][7])

    def test_focused_trace_is_drawn_on_top_in_injection_order(self) -> None:
        drawn = self.drawn_with(focus=IDS[1])
        series = self.server.state.signal_series([IDS[0], IDS[1]], "aia", None, None)
        self.assertEqual(drawn["labels"], [s["label"] for s in series])
        self.assertEqual(drawn["on_top"], [False, True])
        self.assertEqual(
            self.drawn_with(focus=IDS[1], mode="stack")["on_top"], [False, False]
        )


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


class IndividualOverlayTest(_ViewCase):
    def test_save_without_conditions_keeps_measurements_and_calibration(self) -> None:
        self.options(formats=["svg"], overlay="mean")
        self.call("POST", "/api/statistics", {"enabled": True})
        out = self.save()
        with open(os.path.join(out, "Peak A_chromatogram.svg"), encoding="utf-8") as fh:
            svg = fh.read()
        for name in ("S1", "S2", "S3", "S4"):
            self.assertIn(f">{name}<", svg)
        self.assertNotIn("Mean;", svg)
        self.assertFalse(any(n.endswith("_prism.csv") for n in os.listdir(out)))
        with open(os.path.join(out, "peaks.csv"), encoding="utf-8-sig") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual([row["injection_id"] for row in rows], list(IDS))
        self.assertTrue(
            all(not row["replicate"] and not row["condition"] for row in rows)
        )
        self.assertEqual(float(rows[0]["area"]), 100.0)
        with open(os.path.join(out, "summary.csv"), encoding="utf-8-sig") as fh:
            self.assertEqual(list(csv.DictReader(fh)), [])
        self.call(
            "POST",
            "/api/peaks",
            {"definitions": [{"name": "Peak A", "lo": 1.9, "hi": 4.1}]},
        )
        for ident, level in ((IDS[3], 9.0), (IDS[0], 10.0), (IDS[1], 12.1)):
            self.edit(ident, "role", "standard")
            self.edit(ident, "concentration", level)
        out = self.save()
        self.assertTrue(os.path.isfile(os.path.join(out, "Peak A_calibration.svg")))
        data = self.call("GET", "/api/results")
        self.assertEqual(data["concentration_summary"]["Peak A"]["rows"], [])
        self.assertEqual(data["concentration_statistics"]["Peak A"]["rows"], [])
        self.assertEqual(data["prism"]["Peak A"]["concentration"]["values"], [])
        path = os.path.join(out, "Peak A_concentrations.csv")
        with open(path, encoding="utf-8-sig") as fh:
            (sample,) = csv.DictReader(fh)
        self.assertEqual(sample["injection_id"], IDS[2])
        self.assertGreater(float(sample["concentration"]), 0)

    def test_duplicates_do_not_join_an_explicit_group(self) -> None:
        for ident in IDS[:2]:
            self.edit(ident, "condition", "shared")
        for ident in IDS[2:]:
            self.edit(ident, "sample_name", "shared")
        self.options(formats=["svg"], overlay="mean")
        self.call("POST", "/api/statistics", {"enabled": True})
        path = os.path.join(self.save(), "Peak A_chromatogram.svg")
        with open(path, encoding="utf-8") as fh:
            svg = fh.read()
        self.assertIn("shared (n=2)", svg)
        for ident in IDS[2:]:
            self.assertIn(f"shared ({ident})", svg)
        data = self.call("GET", "/api/results")
        self.assertEqual(data["prism"]["Peak A"]["area"]["values"], [[100, 120]])
        self.assertEqual(data["statistics"]["Peak A"]["rows"], [])
        self.assertEqual([row[0] for row in data["summary"]["rows"]], ["shared"])
        self.assertEqual([row[6] for row in data["peaks"]["rows"]], [1, 2, None, None])

    def test_unassigned_trace_keeps_an_individual_colour_in_grouped_modes(self) -> None:
        for ident in IDS[1:3]:
            self.edit(ident, "condition", "Group")
        self.options(formats=["svg"], overlay="mean")
        path = os.path.join(self.save(), "Peak A_chromatogram.svg")
        with open(path, encoding="utf-8") as fh:
            svg = fh.read()
        palette = figure.trace_colors(len(IDS))
        self.assertIn(palette[0], svg)
        self.assertIn(palette[1], svg)

        self.edit(IDS[0], "color", "#abcdef")
        path = os.path.join(self.save(), "Peak A_chromatogram.svg")
        with open(path, encoding="utf-8") as fh:
            self.assertIn("#abcdef", fh.read())


class OverlayModeTest(_ViewCase):
    def setUp(self) -> None:
        super().setUp()
        for ident, condition in zip(IDS, ("Group A", "Group A", "Group B")):
            self.edit(ident, "condition", condition)

    def test_per_injection_uses_the_signal_view_colours(self) -> None:
        self.edit(IDS[1], "color", "#a1b2c3")
        self.options(labels={"Group A": "Control"})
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

    def test_per_injection_colours_ignore_the_condition_order(self) -> None:
        palette = self.options(order=["Group B", "Group A"], overlay="injection")[
            "trace_palette"
        ]
        state = self.server.state
        fig = state.chromatogram_figure(state.views(), state.definitions[0], False)
        by_label = {
            str(line.get_label()): line.get_color()
            for line in fig.axes[0].lines
            if not str(line.get_label()).startswith("_")
        }
        labels = state.labels(list(IDS))
        # The run position sets the colour, as in the signal view, whatever order the
        # condition list draws the groups in.
        for position, ident in enumerate(IDS):
            self.assertEqual(by_label[labels[ident]], palette[position], ident)

    def test_mean_per_condition_names_the_band(self) -> None:
        self.options(overlay="mean")
        svg = self.svg("chromatogram")
        self.assertIn("Mean; shaded: min to max", svg)
        self.assertIn("Group A (n=2)", svg)
        self.assertIn("Group B (n=1)", svg)
        self.assertIn(
            "overlay must be one of", self.options(expect=400, overlay="x")["error"]
        )


class SavedViewMarksTest(_ViewCase):
    def test_rt_labels_follow_the_choice_and_the_focused_trace(self) -> None:
        # Injection 1 has its apex at 2.000 min, injection 2 at 2.017 min.
        focused = self.view_svg(rt_labels="focused", focus=IDS[0])
        self.assertIn(">2.000<", focused)
        self.assertNotIn(">2.017<", focused)
        # 0.017 min apart, the two labels overlap over 1.5 to 2.5 min, so the later is left
        # out (RA-06); zoomed to 1.9 to 2.1 min both fit, as on screen.
        crowded = self.view_svg(rt_labels="all", focus=IDS[0])
        self.assertIn(">2.000<", crowded)
        self.assertNotIn(">2.017<", crowded)
        every = self.view_svg(rt_labels="all", focus=IDS[0], x_range=[1.9, 2.1])
        self.assertIn(">2.000<", every)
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
