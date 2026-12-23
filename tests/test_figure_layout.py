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

from chromafig import calibration, figure, peaks
from tests.test_figure import _LONG_CONDITIONS, FigureCase, _injection, _row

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
        self.assertEqual(ticks, ["Control\nn=3", "5\nn=3 +2 missing"])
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
        self.assertEqual((row["n_quantified"], row["n_filled"]), (1, 2))
        self.assertAlmostEqual(row["mean_concentration"], (2.0 + 0.25 + 0.25) / 3)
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
            [t.get_text() for t in ax.get_xticklabels()], ["b\nn=1 +2 n.d.=LOD/2 +1 <0"]
        )
        self.assertIn("Mean ± SD; n.d. = LOD/2", [t.get_text() for t in ax.texts])
        points = [
            float(y)
            for c in ax.collections
            if isinstance(c, PathCollection)
            for _, y in np.asarray(c.get_offsets())
        ]
        self.assertEqual(sorted(points), [0.25, 0.25, 2.0])


if __name__ == "__main__":
    unittest.main()
