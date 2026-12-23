"""Condition display names, colours and order (CF-14), fixed journal widths (CF-16) and
the concentration figure with its per-condition summary (CF-15)."""

import os
import re
import tempfile
import unittest

import matplotlib

matplotlib.use("Agg")

import numpy as np
from matplotlib.collections import PathCollection
from matplotlib.colors import to_hex
from matplotlib.markers import MarkerStyle

from chromafig import calibration, figure, peaks
from tests.test_figure import (
    _LONG_CONDITIONS,
    FigureCase,
    _draw,
    _injection,
    _overlap_px,
    _row,
)

_MM_PER_PT = 25.4 / 72


def _sample(condition, concentration, flag="", area: float | None = 1.0):
    return {
        "injection_id": f"{condition}-{concentration}-{flag}",
        "sample_name": "",
        "condition": condition,
        "area": area,
        "concentration": concentration,
        "flag": flag,
    }


class ConditionOptionsTest(FigureCase):
    def test_quant_uses_display_names_colours_and_can_drop_the_n_line(self):
        rows = [_row("0", 3, 0, 100.0, 5.0), _row("5", 3, 2, 80.0, 4.0)]
        options = {"labels": {"0": "Control"}, "colors": {"5": "#123456"}}
        ax = figure.quant_bar(rows, "PeakA", options=options).axes[0]
        ticks = [t.get_text() for t in ax.get_xticklabels()]
        self.assertEqual(ticks, ["Control\nn=3", "5\nn=3 +2 n.d."])
        bars = ax.containers[0]
        self.assertEqual(to_hex(bars[1].get_facecolor()), "#123456")

        ax = figure.quant_bar(rows, "PeakA", options={"show_n": False}).axes[0]
        self.assertEqual([t.get_text() for t in ax.get_xticklabels()], ["0", "5"])

    def test_overlay_legend_uses_display_names_and_colours(self):
        injections = [_injection("a.D", "0"), _injection("b.D", "5")]
        fig = figure.chromatogram_overlay(
            injections,
            self.definition,
            {"a.D", "b.D"},
            {"labels": {"5": "Trp 5 mM"}, "colors": {"0": "#abcdef"}},
        )
        ax = fig.axes[0]
        legend = ax.get_legend()
        assert legend is not None
        self.assertEqual([t.get_text() for t in legend.get_texts()], ["0", "Trp 5 mM"])
        self.assertEqual(to_hex(ax.lines[0].get_color()), "#abcdef")


_PAPER_CONDITIONS = ["Medium blank", "Trp0", "Trp0.2", "Trp2.5"]


def _all_pairs_figure(width_mm):
    """Quant figure of four conditions with a bracket over each of the six pairs."""
    rows = [
        _row(c, 3, 0, mean, 4.0)
        for c, mean in zip(_PAPER_CONDITIONS, (100.0, 97.0, 103.0, 101.0))
    ]
    brackets = [
        {"a": a, "b": b, "text": "ns"}
        for i, a in enumerate(_PAPER_CONDITIONS)
        for b in _PAPER_CONDITIONS[i + 1 :]
    ]
    return figure.quant_bar(
        rows, "PeakA", options={"width_mm": width_mm, "brackets": brackets}
    )


class SignificanceBracketTest(FigureCase):
    def test_labels_clear_the_brackets_above_and_the_error_bar_note(self):
        for width in (180.0, 85.0, 40.0, None):
            with self.subTest(width_mm=width):
                fig = _all_pairs_figure(width)
                renderer = _draw(fig)
                ax = fig.axes[0]
                lines = [line for line in ax.lines if line.get_zorder() == 4]
                labels = [t for t in ax.texts if t.get_text() == "ns"]
                note = next(t for t in ax.texts if t.get_text().startswith("Mean"))
                self.assertEqual((len(lines), len(labels)), (6, 6))
                frame = ax.get_window_extent(renderer)
                clashes = []
                for i, label in enumerate(labels):
                    box = label.get_window_extent(renderer)
                    self.assertLessEqual(box.y1, frame.y1 + 0.5)
                    others = [(f"bracket {j}", lines[j]) for j in range(6) if j != i]
                    for name, artist in [*others, ("note", note)]:
                        dx, dy = _overlap_px(box, artist.get_window_extent(renderer))
                        if dx > 1 and dy > 0:
                            clashes.append((i, name, round(dx, 1), round(dy, 1)))
                self.assertEqual(clashes, [])

    def test_too_many_brackets_keep_the_bars_readable_and_say_so(self):
        # One high point and six levels of brackets in a 40 mm panel: the labels cannot
        # all fit, and the bars must not be squashed to make room.
        names = [*_PAPER_CONDITIONS, "Trp5"]
        rows = [_row(c, 3, 0, 100.0, 4.0) for c in names]
        brackets = [
            {"a": a, "b": b, "text": "ns"}
            for i, a in enumerate(names)
            for b in names[i + 1 :]
        ]
        fig = figure.quant_bar(
            rows, "PeakA", options={"width_mm": 40.0, "brackets": brackets}
        )
        ax = fig.axes[0]
        self.assertLessEqual(1 - 104.0 / ax.get_ylim()[1], 0.8 + 1e-6)
        self.assertIn("10 significance brackets do not fit", figure.fit_note(fig))
        self.assertEqual(figure.fit_note(_all_pairs_figure(85.0)), "")


class NarrowWidthTest(FigureCase):
    def rows(self):
        return [_row(c, 3, 1, 100.0 + i, 4.0) for i, c in enumerate(_PAPER_CONDITIONS)]

    def test_narrow_labels_keep_words_whole_stand_upright_and_say_from_which_width(
        self,
    ):
        words = {w for c in _PAPER_CONDITIONS for w in c.split()}
        words |= {"n=3", "+1", "n.d.", "(n=3", "n.d.)"}
        fig = figure.quant_bar(self.rows(), "PeakA", options={"width_mm": 40.0})
        ticks = fig.axes[0].get_xticklabels()
        self.assertEqual({t.get_rotation() for t in ticks}, {90.0})
        self.assertLessEqual({w for t in ticks for w in t.get_text().split()}, words)
        self.assert_no_text_overlap(fig)
        note = figure.fit_note(fig)
        # Two upright lines do not fit in a 40 mm slot, so the note says the n line is out.
        self.assertIn("the n line is left out", note)
        match = re.search(r"from (\d+) mm they lie level", note)
        assert match is not None, note
        level = float(match.group(1))
        self.assertGreater(level, 40.0)

        wide = figure.quant_bar(self.rows(), "PeakA", options={"width_mm": level})
        self.assertEqual(figure.fit_note(wide), "")
        self.assertTrue(
            all(t.get_rotation() == 0 for t in wide.axes[0].get_xticklabels())
        )
        self.assert_no_text_overlap(wide)
        self.assertEqual(figure.fit_note(figure.quant_bar(self.rows(), "PeakA")), "")

    def test_labels_that_cannot_fit_upright_say_so(self):
        rows = [_row(f"Condition {i}", 3, 0, 100.0, 4.0) for i in range(12)]
        fig = figure.quant_bar(rows, "PeakA", options={"width_mm": 40.0})
        self.assertIn("do not fit even standing upright", figure.fit_note(fig))

    def test_long_y_label_wraps_instead_of_being_clipped(self):
        fig = figure.quant_bar(
            self.rows(),
            "PeakA",
            options={
                "width_mm": 40.0,
                "y_label": "Indole-3-acetic acid peak area (mAU s)",
            },
        )
        self.assertIn("\n", fig.axes[0].get_ylabel())
        self.assert_no_text_overlap(fig)


class FixedWidthTest(FigureCase):
    def saved_width_mm(self, fig) -> float:
        with tempfile.TemporaryDirectory() as out:
            svg_path, png_path = figure.save(fig, out, "fig")
            self.assertTrue(os.path.getsize(png_path) > 0)
            with open(svg_path, encoding="utf-8") as fh:
                head = fh.read(2000)
        match = re.search(r'<svg[^>]* width="([\d.]+)pt"', head)
        assert match is not None
        return float(match.group(1)) * _MM_PER_PT

    def test_saved_file_is_the_chosen_width_and_text_stays_at_style_size(self):
        rows = [_row(c, 5, 0, 100.0 + i, 5.0) for i, c in enumerate("ABC")]
        for width in (85.0, 130.0, 180.0):
            fig = figure.quant_bar(rows, "PeakA", options={"width_mm": width})
            self.assertAlmostEqual(self.saved_width_mm(fig), width, places=1)
            ax = fig.axes[0]
            self.assertEqual(ax.get_xticklabels()[0].get_fontsize(), 9.0)
            self.assertEqual(ax.yaxis.label.get_fontsize(), 10.0)
        fig = figure.quant_bar(rows, "PeakA")
        self.assertGreater(self.saved_width_mm(fig), 0)

    def test_long_labels_wrap_instead_of_growing_the_canvas(self):
        rows = [
            _row(c, 5, 0, 100.0 + 10 * i, 8.0) for i, c in enumerate(_LONG_CONDITIONS)
        ]
        rows[6] = _row(_LONG_CONDITIONS[6], 4, 1, 160.0, 9.0)
        fig = figure.quant_bar(rows, "PeakA", options={"width_mm": 180.0})
        self.assertAlmostEqual(fig.get_figwidth() * 25.4, 180.0, places=3)
        ticks = fig.axes[0].get_xticklabels()
        self.assertTrue(all(t.get_rotation() == 0 for t in ticks))
        self.assertTrue(any(t.get_text().count("\n") >= 2 for t in ticks))
        self.assert_no_text_overlap(fig)

        few = [_row(c, 5, 0, 100.0, 8.0) for c in _LONG_CONDITIONS[:4]]
        self.assert_no_text_overlap(
            figure.quant_bar(few, "PeakA", options={"width_mm": 85.0})
        )

    def test_wrapping_keeps_words_whole(self):
        names = [
            "Trp 2.5 mM w/o",
            "Trp 0 mM",
            "Trp 0.2 mM",
            "Trp 2.5 mM",
            "Trp2.5 10 IAA",
            "Blank",
        ]
        rows = [_row(c, 5, 0, 100.0, 5.0) for c in names]
        fig = figure.quant_bar(
            rows, "PeakA", options={"width_mm": 85.0, "show_n": False}
        )
        ticks = [t.get_text() for t in fig.axes[0].get_xticklabels()]
        self.assertEqual(ticks[4].split("\n")[0], "Trp2.5")
        self.assertTrue(all("Trp2.\n" not in t for t in ticks))
        self.assert_no_text_overlap(fig)

    def test_overlay_and_calibration_take_the_width(self):
        injections = [_injection(f"{i}.D", c) for i, c in enumerate(_LONG_CONDITIONS)]
        fig = figure.chromatogram_overlay(
            injections,
            self.definition,
            {inj.injection_id for inj in injections},
            {"width_mm": 130.0},
        )
        self.assertAlmostEqual(self.saved_width_mm(fig), 130.0, places=1)
        self.assert_no_text_overlap(fig)

        payload = {
            "fit": {"model": "linear", "weight": "none", "lo": 1.0, "r2": 1.0, "n": 3},
            "unit": "µM",
            "standards": [
                {"concentration": c, "area": 10.0 * c, "used": True} for c in (1, 2, 4)
            ],
            "curve": {"x": [1.0, 4.0], "y": [10.0, 40.0]},
        }
        fig = figure.calibration_curve(payload, {"width_mm": 85.0})
        self.assertAlmostEqual(self.saved_width_mm(fig), 85.0, places=1)


class ConcentrationFigureTest(FigureCase):
    samples = [
        _sample("0", 1.0),
        _sample("0", 1.4),
        _sample("5", 12.0, "above range"),
        _sample("5", 10.0),
        _sample("5", None, "not detected", area=None),
        _sample("", 3.0),
    ]

    def test_summary_counts_values_out_of_range_and_below_loq(self):
        rows = peaks.summarize_concentrations(self.samples, "IAA", loq=1.2)
        self.assertEqual([r["condition"] for r in rows], ["0", "5"])
        zero, five = rows
        self.assertEqual(
            (zero["n_total"], zero["n_quantified"], zero["n_below_loq"]), (2, 2, 1)
        )
        self.assertAlmostEqual(zero["mean_concentration"], 1.2)
        self.assertEqual(
            (five["n_total"], five["n_quantified"], five["n_out_of_range"]), (3, 2, 1)
        )
        self.assertAlmostEqual(five["mean_concentration"], 11.0)
        self.assertAlmostEqual(five["sd_concentration"], 2**0.5)

    def test_figure_marks_out_of_range_points_and_the_loq(self):
        rows = peaks.summarize_concentrations(self.samples, "IAA", loq=1.2)
        fig = figure.concentration_bar(
            rows, self.samples, {"loq": 1.2}, "IAA", "µM", {"width_mm": 85.0}
        )
        ax = fig.axes[0]
        self.assertEqual(ax.get_ylabel(), "IAA (µM)")
        texts = [t.get_text() for t in ax.texts]
        self.assertIn(" LOQ", texts)
        self.assertIn("○ outside the standard range", texts)
        loq_lines = [
            line
            for line in ax.lines
            if np.allclose(np.asarray(line.get_ydata(), dtype=float), 1.2)
        ]
        self.assertEqual(len(loq_lines), 1)
        hollow = [
            np.asarray(c.get_offsets())
            for c in ax.collections
            if isinstance(c, PathCollection) and len(c.get_facecolor()) == 0
        ]
        self.assertEqual(sum(len(offsets) for offsets in hollow), 1)
        self.assertEqual(
            [t.get_text() for t in ax.get_xticklabels()],
            ["0\nn=2", "5\nn=2 +1 n.d."],
        )
        self.assert_no_text_overlap(fig)

    def test_not_detected_and_below_zero_are_counted_apart(self):
        samples = [
            _sample("b", 2.0),
            _sample("b", None, "not detected", area=None),
            _sample("b", None, "not detected", area=None),
            _sample("b", None, calibration.NEGATIVE_FLAG, area=0.5),
        ]
        (row,) = peaks.summarize_concentrations(samples, "IAA", loq=1.0)
        self.assertEqual(
            (
                row["n_total"],
                row["n_quantified"],
                row["n_not_detected"],
                row["n_below_zero"],
            ),
            (4, 1, 2, 1),
        )
        fig = figure.concentration_bar([row], samples, {"loq": 1.0}, "IAA", "µM")
        self.assertEqual(
            [t.get_text() for t in fig.axes[0].get_xticklabels()],
            ["b\nn=1 +2 n.d. +1 <0"],
        )

        (row,) = peaks.summarize_concentrations(samples, "IAA", loq=1.0, fill=0.25)
        # The fill stands in for the below-zero sample too (R3-01), not only for n.d.
        self.assertEqual((row["n_quantified"], row["n_filled"]), (1, 3))
        self.assertAlmostEqual(row["mean_concentration"], (2.0 + 3 * 0.25) / 4)
        self.assertEqual(row["n_below_loq"], 0)
        fig = figure.concentration_bar(
            [row],
            samples,
            {"loq": 1.0},
            "IAA",
            "µM",
            {"fill": 0.25, "fill_text": "LOD/2"},
        )
        ax = fig.axes[0]
        self.assertEqual(
            [t.get_text() for t in ax.get_xticklabels()], ["b\nn=1 +3 n.d.=LOD/2"]
        )
        self.assertIn("Mean ± SD; n.d., < 0 = LOD/2", [t.get_text() for t in ax.texts])
        points = [
            float(y)
            for c in ax.collections
            if isinstance(c, PathCollection)
            for _, y in np.asarray(c.get_offsets())
        ]
        self.assertEqual(sorted(points), [0.25, 0.25, 0.25, 2.0])

    def test_substituted_points_are_a_grey_x_under_the_measured_ones(self):
        # R3-01: n.d., < LOD and < 0 all take the fill and get their own marker and key.
        samples = [
            _sample("b", 5.0),
            _sample("b", None, "not detected", area=None),
            {**_sample("b", 0.3), "limit": calibration.BELOW_LOD},
            _sample("b", None, calibration.NEGATIVE_FLAG, area=0.5),
        ]
        (row,) = peaks.summarize_concentrations(samples, "Trp", loq=3.0, fill=0.5)
        self.assertEqual((row["n_quantified"], row["n_filled"]), (1, 3))
        self.assertAlmostEqual(row["mean_concentration"], (5.0 + 3 * 0.5) / 4)
        fig = figure.concentration_bar(
            [row],
            samples,
            {"loq": 3.0, "lod": 1.0},
            "Trp",
            "µM",
            {"fill": 0.5, "fill_text": "LOD/2"},
        )
        ax = fig.axes[0]
        cross = MarkerStyle("x").get_path().vertices.shape
        crosses = [
            np.asarray(c.get_offsets())[:, 1]
            for c in ax.collections
            if isinstance(c, PathCollection)
            and c.get_paths()[0].vertices.shape == cross
            and to_hex(c.get_edgecolor()[0]) == "#666666"
        ]
        self.assertEqual([list(ys) for ys in crosses], [[0.5, 0.5, 0.5]])
        texts = [t.get_text() for t in ax.texts]
        self.assertIn("× n.d., < LOD, < 0 counted as LOD/2", texts)
        self.assertIn("Mean ± SD; n.d., < LOD, < 0 = LOD/2", texts)
        self.assertEqual(
            [t.get_text() for t in ax.get_xticklabels()], ["b\nn=1 +3 <LOD=LOD/2"]
        )
        self.assert_no_text_overlap(fig)

    def test_loq_far_above_the_data_is_named_instead_of_stretching_the_axis(self):
        # R3-15: LOQ 48.78 against values of 0.1 to 0.3.
        samples = [_sample("a", 0.12), _sample("a", 0.31), _sample("b", 0.2)]
        rows = peaks.summarize_concentrations(samples, "Trp", loq=48.78)
        ax = figure.concentration_bar(rows, samples, {"loq": 48.78}, "Trp", "µM").axes[0]
        self.assertLess(ax.get_ylim()[1], 1.0)
        texts = [t.get_text() for t in ax.texts]
        self.assertIn("LOQ = 48.8 µM (above the axis)", texts)
        self.assertNotIn(" LOQ", texts)
        self.assertFalse(
            [l for l in ax.lines if np.allclose(np.asarray(l.get_ydata(), float), 48.78)]
        )
        # Within 1.5x of the data top the axis still runs to the dashed LOQ line.
        ax = figure.concentration_bar(rows, samples, {"loq": 0.4}, "Trp", "µM").axes[0]
        self.assertGreaterEqual(ax.get_ylim()[1], 0.4)
        self.assertIn(" LOQ", [t.get_text() for t in ax.texts])


if __name__ == "__main__":
    unittest.main()
