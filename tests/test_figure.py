import os
import tempfile
import unittest

import matplotlib

matplotlib.use("Agg")

import numpy as np
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.collections import PathCollection
from matplotlib.colors import to_hex
from matplotlib.container import BarContainer, ErrorbarContainer
from matplotlib.text import Text

from chromafig import figure, peaks
from chromafig.models import NO_SIGNAL_FILE, Injection, Peak, PeakDefinition, PeakHit


def _injection(injection_id, condition, signal=True):
    time = np.linspace(0.0, 10.0, 1001) if signal else np.array([])
    trace = 50.0 * np.exp(-((time - 4.85) ** 2) / (2 * 0.03**2))
    return Injection(
        injection_id=injection_id,
        vial="P1-A1",
        sample_name=injection_id,
        condition=condition,
        injected_at="",
        detector="DAD1",
        wavelength_nm=280.0,
        time=time,
        signal=trace,
        peaks=[],
    )


def _row(condition, n_detected, n_missing, mean, sd, peak_name="PeakA"):
    return {
        "condition": condition,
        "peak_name": peak_name,
        "n_total": n_detected + n_missing,
        "n_detected": n_detected,
        "n_missing": n_missing,
        "n_not_detected": n_missing,
        "mean_area": mean,
        "sd_area": sd,
        "sem_area": sd / np.sqrt(n_detected) if sd is not None else None,
        "cv_percent": None,
    }


_LONG_CONDITIONS = [
    f"Cnd{c} {d} mol" for c in ("0", "2.5", "5") for d in ("0", "50", "100")
]


def _draw(fig):
    """Draw fig on an Agg canvas, running its layout engine, and return the renderer."""
    canvas = FigureCanvasAgg(fig)
    canvas.draw()
    return canvas.get_renderer()


def _drawn_text_boxes(fig, renderer):
    """Return (text, window extent) for every non-empty drawn Text of fig.

    Tick labels whose tick lies outside the view limits are not drawn, so they
    are left out.
    """
    hidden = set()
    for ax in fig.axes:
        for axis, limits in ((ax.xaxis, ax.get_xlim()), (ax.yaxis, ax.get_ylim())):
            lo, hi = sorted(limits)
            eps = (hi - lo) * 1e-9
            for tick in axis.get_major_ticks() + axis.get_minor_ticks():
                if not lo - eps <= tick.get_loc() <= hi + eps:
                    hidden.update((id(tick.label1), id(tick.label2)))
    return [
        (t.get_text(), t.get_window_extent(renderer))
        for t in fig.findobj(Text)
        if t.get_visible() and t.get_text().strip() and id(t) not in hidden
    ]


def _overlap_px(a, b):
    return min(a.x1, b.x1) - max(a.x0, b.x0), min(a.y1, b.y1) - max(a.y0, b.y0)


class FigureCase(unittest.TestCase):
    """Style, a peak window and the overlap check; holds no tests of its own."""

    def assert_no_text_overlap(self, fig):
        boxes = _drawn_text_boxes(fig, _draw(fig))
        clashes = []
        for i, (text_a, box_a) in enumerate(boxes):
            for text_b, box_b in boxes[i + 1 :]:
                dx, dy = _overlap_px(box_a, box_b)
                if dx > 1 and dy > 1:
                    clashes.append((text_a, text_b, round(dx, 1), round(dy, 1)))
        self.assertEqual(clashes, [])
        frame = fig.bbox
        clipped = [
            text
            for text, box in boxes
            if box.x0 < frame.x0 - 1
            or box.y0 < frame.y0 - 1
            or box.x1 > frame.x1 + 1
            or box.y1 > frame.y1 + 1
        ]
        self.assertEqual(clipped, [])

    def setUp(self):
        self._rc = matplotlib.rc_context()
        self._rc.__enter__()
        figure.apply_style()
        self.definition = PeakDefinition(name="PeakA", lo=4.7, hi=5.0)

    def tearDown(self):
        self._rc.__exit__(None, None, None)


class FigureTests(FigureCase):
    def test_unassigned_defaults_avoid_picked_group_colours(self):
        injections = [
            _injection("a.D", "G"),
            _injection("b.D", "H"),
            _injection("c.D", ""),
            _injection("d.D", ""),
        ]
        ids = [i.injection_id for i in injections]
        # The two groups take the colours the ungrouped traces would get by default.
        picked = figure.trace_colors(4)[2:]
        given = {"G": picked[0], "H": picked[1].upper()}
        for mode in ("condition", "mean"):
            with self.subTest(mode=mode):
                ax = figure.chromatogram_overlay(
                    injections,
                    self.definition,
                    ids,
                    {"overlay": mode, "colors": given},
                ).axes[0]
                by_label = {
                    str(line.get_label()): str(line.get_color()).lower()
                    for line in ax.lines
                    if not str(line.get_label()).startswith("_")
                }
                ungrouped = [by_label["c.D"], by_label["d.D"]]
                self.assertEqual(len(set(ungrouped)), 2, by_label)
                for color in ungrouped:
                    self.assertNotIn(color, {c.lower() for c in given.values()})

    def test_unassigned_traces_are_individual_even_with_name_collisions(self):
        injections = [
            _injection("a.D", "group"),
            _injection("b.D", "group"),
            _injection("c.D", ""),
            _injection("d.D", ""),
            _injection("e.D", ""),
            _injection("f.D", ""),
        ]
        for index, name in enumerate(("same", "same", "", "group"), 2):
            injections[index].sample_name = name
            injections[index].signal *= index
        ids = [i.injection_id for i in injections]
        hits = peaks.select(injections, [self.definition])
        rows = peaks.summarize(hits, injections, ids, fill=0.0)
        self.assertEqual(
            [(row["condition"], row["n_total"]) for row in rows], [("group", 2)]
        )
        for mode in figure.OVERLAY_MODES:
            with self.subTest(mode=mode):
                ax = figure.chromatogram_overlay(
                    injections, self.definition, ids, {"overlay": mode}
                ).axes[0]
                self.assertEqual(len(ax.lines), 5 if mode == "mean" else 6)
                legend = ax.get_legend()
                assert legend is not None
                labels = [t.get_text() for t in legend.get_texts()]
                self.assertEqual(labels[-4:-1], ["same (c.D)", "same (d.D)", "e.D"])
                self.assertEqual(
                    labels[-1], "group" if mode == "mean" else "group (f.D)"
                )
                for line, inj in zip(ax.lines[-4:], injections[2:]):
                    np.testing.assert_array_equal(line.get_ydata(), inj.signal)

    def test_include_drops_a_trace(self):
        injections = [
            _injection("a.D", "0"),
            _injection("b.D", "0"),
            _injection("c.D", "5"),
        ]
        everything = figure.chromatogram_overlay(
            injections, self.definition, {"a.D", "b.D", "c.D"}
        )
        filtered = figure.chromatogram_overlay(
            injections, self.definition, {"a.D", "c.D"}
        )
        self.assertEqual(len(everything.axes[0].lines), 3)
        self.assertEqual(len(filtered.axes[0].lines), 2)

    def test_reference_traces_are_grey_with_their_own_legend_entry(self):
        injections = [
            _injection("a.D", "0"),
            _injection("s.D", "Std 1"),
            _injection("b.D", "5"),
        ]
        ids = {"a.D", "s.D", "b.D"}
        plain = figure.chromatogram_overlay(injections, self.definition, {"a.D", "b.D"})
        fig = figure.chromatogram_overlay(
            injections, self.definition, ids, {"reference": {"s.D"}}
        )
        colors = {
            line.get_label(): to_hex(line.get_color()) for line in fig.axes[0].lines
        }
        self.assertEqual(colors["Std 1"], to_hex("0.6"))
        # Sample colours do not shift when standards are shown.
        self.assertEqual(
            [to_hex(line.get_color()) for line in plain.axes[0].lines],
            [colors["0"], colors["5"]],
        )
        legend = [t.get_text() for t in fig.axes[0].get_legend().get_texts()]
        self.assertEqual(legend, ["0", "Std 1", "5"])

    def test_several_reference_conditions_get_distinct_greys_and_blanks_dash(self):
        injections = [
            _injection("a.D", "0"),
            _injection("k.D", "blank"),
            _injection("s.D", "Std 1"),
            _injection("t.D", "Std 2"),
        ]
        fig = figure.chromatogram_overlay(
            injections,
            self.definition,
            {"a.D", "k.D", "s.D", "t.D"},
            {"reference": {"k.D": "blank", "s.D": "standard", "t.D": "standard"}},
        )
        lines = {line.get_label(): line for line in fig.axes[0].lines}
        greys = [to_hex(lines[c].get_color()) for c in ("blank", "Std 1", "Std 2")]
        self.assertEqual(len(set(greys)), 3)
        for grey in greys:
            r, g, b = (int(grey[i : i + 2], 16) for i in (1, 3, 5))
            self.assertTrue(r == g == b, grey)
        self.assertEqual(lines["blank"].get_linestyle(), "--")
        self.assertEqual(lines["Std 1"].get_linestyle(), "-")

    def test_empty_signal_is_skipped_and_legend_has_one_entry_per_condition(self):
        injections = [
            _injection("a.D", "0"),
            _injection("b.D", "0"),
            _injection("c.D", "5", signal=False),
        ]
        fig = figure.chromatogram_overlay(
            injections, self.definition, {"a.D", "b.D", "c.D"}
        )
        ax = fig.axes[0]
        self.assertEqual(len(ax.lines), 2)
        self.assertEqual([t.get_text() for t in ax.get_legend().get_texts()], ["0"])
        self.assertEqual(sum(t.get_text() == "PeakA" for t in ax.texts), 1)

    def test_x_limits_follow_definition_plus_margin(self):
        injections = [_injection("a.D", "0")]
        default = figure.chromatogram_overlay(injections, self.definition, {"a.D"})
        np.testing.assert_allclose(default.axes[0].get_xlim(), (4.45, 5.25))
        custom = figure.chromatogram_overlay(
            injections, self.definition, {"a.D"}, {"margin": 0.5}
        )
        np.testing.assert_allclose(custom.axes[0].get_xlim(), (4.2, 5.5))
        self.assertEqual(default.axes[0].get_xlabel(), "Time (min)")
        self.assertEqual(default.axes[0].get_ylabel(), "Absorbance (mAU)")
        self.assertEqual(default.axes[0].get_title(), "")

    def test_none_sd_draws_no_error_bar(self):
        rows = [_row("0", 3, 0, 100.0, 10.0), _row("5", 1, 0, 80.0, None)]
        ax = figure.quant_bar(rows, "PeakA").axes[0]
        errorbars = [c for c in ax.containers if isinstance(c, ErrorbarContainer)]
        self.assertEqual(len(errorbars), 1)
        self.assertEqual(ax.get_ylabel(), "Peak area (mAU·s)")

    def test_error_bar_choice_sets_the_spread_and_the_caption(self):
        rows = [_row("0", 3, 0, 100.0, 10.0)]
        sem = 10.0 / np.sqrt(3)
        # t(0.975, 2) = 4.303: three replicates widen the 95 % CI to 4.3 SEM.
        for error, half, caption in (
            ("sd", 10.0, "Mean ± SD"),
            ("sem", sem, "Mean ± SEM"),
            ("ci95", sem * 4.302653, "Mean ± 95 % CI"),
        ):
            ax = figure.quant_bar(rows, "PeakA", options={"error": error}).axes[0]
            (bars,) = [c for c in ax.containers if isinstance(c, ErrorbarContainer)]
            (segment,) = bars.lines[2][0].get_segments()
            self.assertAlmostEqual(segment[1][1] - 100.0, half, places=4)
            self.assertIn(caption, [t.get_text() for t in ax.texts])
        with self.assertRaises(ValueError):
            figure.quant_bar(rows, "PeakA", options={"error": "se"})

    def test_reference_conditions_are_grey_and_keep_sample_colours(self):
        rows = [_row("0", 3, 0, 100.0, 10.0), _row("Std 1", 1, 0, 50.0, None)]
        plain = figure.quant_bar(rows[:1], "PeakA").axes[0]
        ax = figure.quant_bar(rows, "PeakA", options={"reference": {"Std 1"}}).axes[0]
        bars = [p for c in ax.containers if isinstance(c, BarContainer) for p in c]
        sample_bar = [
            p for c in plain.containers if isinstance(c, BarContainer) for p in c
        ][0]
        self.assertEqual(to_hex(bars[1].get_facecolor()[:3]), to_hex("0.6"))
        self.assertEqual(
            to_hex(bars[0].get_facecolor()[:3]),
            to_hex(sample_bar.get_facecolor()[:3]),
        )

    def test_zero_detected_draws_no_bar_and_is_annotated(self):
        rows = [_row("0", 3, 0, 100.0, 10.0), _row("5", 0, 3, None, None)]
        ax = figure.quant_bar(rows, "PeakA").axes[0]
        bars = [p for c in ax.containers if isinstance(c, BarContainer) for p in c]
        self.assertEqual(len(bars), 1)
        self.assertIn("not detected", [t.get_text() for t in ax.texts])
        labels = [t.get_text() for t in ax.get_xticklabels()]
        self.assertEqual(labels, ["0\nn=3", "5\nn=0 +3 n.d."])

    def test_points_overlay_detected_areas(self):
        injections = [_injection("a.D", "0"), _injection("b.D", "0")]
        peak = Peak(
            index=0,
            rt=4.85,
            start=4.8,
            end=4.9,
            width=0.05,
            area=100.0,
            height=50.0,
            symmetry=1.0,
        )
        hits = [
            PeakHit("a.D", "PeakA", True, peak, 1, None),
            PeakHit("b.D", "PeakA", False, None, 0, "no_peak_in_window"),
        ]
        rows = [_row("0", 1, 1, 100.0, None)]
        ax = figure.quant_bar(rows, "PeakA", hits, injections).axes[0]
        self.assertEqual(sum(len(c.get_offsets()) for c in ax.collections), 1)

    def test_not_detected_reads_nd_and_a_missing_signal_file_no_signal(self):
        # R3-16: the area figure uses n.d. as the concentration figure does.
        injections = [_injection(f"{i}.D", "5") for i in "abc"]
        peak = Peak(
            index=0,
            rt=4.85,
            start=4.8,
            end=4.9,
            width=0.05,
            area=100.0,
            height=50.0,
            symmetry=1.0,
        )
        hits = [
            PeakHit("a.D", "PeakA", True, peak, 1, None),
            PeakHit("b.D", "PeakA", False, None, 0, "no_peak_in_window"),
            PeakHit("c.D", "PeakA", False, None, 0, NO_SIGNAL_FILE),
        ]
        (row,) = peaks.summarize(hits, injections, ["a.D", "b.D", "c.D"])
        self.assertEqual((row["n_missing"], row["n_not_detected"]), (2, 1))
        ax = figure.quant_bar([row], "PeakA").axes[0]
        self.assertEqual(
            [t.get_text() for t in ax.get_xticklabels()],
            ["5\nn=1 +1 n.d. +1 no signal"],
        )

    def test_quant_bar_text_does_not_overlap_with_nine_long_conditions(self):
        rows = [
            _row(c, 5, 0, 100.0 + 10 * i, 8.0) for i, c in enumerate(_LONG_CONDITIONS)
        ]
        rows[2] = _row(_LONG_CONDITIONS[2], 0, 5, None, None)
        rows[6] = _row(_LONG_CONDITIONS[6], 4, 1, 160.0, 9.0)
        fig = figure.quant_bar(rows, "PeakA")
        self.assertIn("not detected", [t.get_text() for t in fig.axes[0].texts])
        self.assertIn(
            f"{_LONG_CONDITIONS[6]}\nn=4 +1 n.d.",
            [t.get_text() for t in fig.axes[0].get_xticklabels()],
        )
        self.assert_no_text_overlap(fig)

    def test_overlay_text_does_not_overlap_and_legend_sits_outside_axes(self):
        injections = [_injection(f"{i}.D", c) for i, c in enumerate(_LONG_CONDITIONS)]
        fig = figure.chromatogram_overlay(
            injections, self.definition, {inj.injection_id for inj in injections}
        )
        self.assert_no_text_overlap(fig)
        ax = fig.axes[0]
        renderer = _draw(fig)
        legend = ax.get_legend()
        assert legend is not None
        legend_box = legend.get_window_extent(renderer)
        dx, dy = _overlap_px(legend_box, ax.get_window_extent(renderer))
        self.assertFalse(dx > 1 and dy > 1, "legend overlaps the axes area")

    def _signal_series(self, labels):
        time = np.linspace(0.0, 10.0, 1001)
        return [
            (label, time, (i + 1.0) * np.exp(-((time - 5.0) ** 2) / 0.1))
            for i, label in enumerate(labels)
        ]

    def _spectrum_series(self, labels):
        wl = np.linspace(200.0, 400.0, 201)
        return [
            (label, wl, 30.0 * (i + 1) * np.exp(-((wl - 280.0) ** 2) / 800.0))
            for i, label in enumerate(labels)
        ]

    def test_view_signals_x_limits_equal_x_range_and_only_visible_data(self):
        fig = figure.view_signals(self._signal_series(["a", "b"]), (4.0, 6.0))
        ax = fig.axes[0]
        self.assertEqual(tuple(ax.get_xlim()), (4.0, 6.0))
        for line in ax.lines:
            x = line.get_xdata()
            self.assertTrue(x.min() >= 4.0 and x.max() <= 6.0)
        self.assertEqual(ax.get_title(), "")
        exact = figure.view_signals(
            self._signal_series(["a"]), (4.0, 6.0), y_range=(-1.0, 3.0)
        )
        self.assertEqual(tuple(exact.axes[0].get_ylim()), (-1.0, 3.0))

    def test_view_signals_stack_offsets_show_in_line_ydata(self):
        series = self._signal_series(["a", "b", "c"])
        stacked = figure.view_signals(series, (0.0, 10.0), mode="stack", offset=5.0)
        overlay = figure.view_signals(series, (0.0, 10.0), offset=5.0)
        for i, (line, flat) in enumerate(
            zip(stacked.axes[0].lines, overlay.axes[0].lines)
        ):
            np.testing.assert_allclose(line.get_ydata(), flat.get_ydata() + i * 5.0)

    def test_view_figures_use_the_given_colours(self):
        colors = ["#123456", "#abcdef"]
        fig = figure.view_signals(
            self._signal_series(["a", "b"]), (0.0, 10.0), colors=colors
        )
        drawn = [to_hex(line.get_color()) for line in fig.axes[0].lines]
        self.assertEqual(drawn, colors)
        spectra = figure.view_spectra(self._spectrum_series(["a", "b"]), colors=colors)
        drawn = [to_hex(line.get_color()) for line in spectra.axes[0].lines]
        self.assertEqual(drawn, colors)

    def test_view_signals_stack_labels_each_lane_at_its_baseline(self):
        colors = ["#123456", "#abcdef", "#00aa00"]
        fig = figure.view_signals(
            self._signal_series(["a", "b", "c"]),
            (2.0, 8.0),
            mode="stack",
            offset=5.0,
            colors=colors,
        )
        ax = fig.axes[0]
        self.assertIsNone(ax.get_legend())
        labels = [t for t in ax.texts if t.get_text() in ("a", "b", "c")]
        self.assertEqual([t.get_text() for t in labels], ["a", "b", "c"])
        self.assertEqual([t.xy for t in labels], [(2.0, 0.0), (2.0, 5.0), (2.0, 10.0)])
        self.assertEqual([to_hex(t.get_color()) for t in labels], colors)
        # RA-15: lifted lanes are not mAU values, so no y ticks and one shared scale bar of
        # a round value near half the offset, standing on the bottom lane.
        self.assertEqual(list(ax.get_yticks()), [])
        bars = [t for t in ax.texts if t.get_text().endswith("mAU")]
        self.assertEqual([t.get_text() for t in bars], ["2 mAU"])
        segments = [seg for c in ax.collections for seg in c.get_segments()]
        self.assertEqual(len(segments), 1)
        np.testing.assert_allclose([segments[0][0][1], segments[0][1][1]], [0.0, 2.0])
        overlay = figure.view_signals(self._signal_series(["a", "b"]), (2.0, 8.0))
        self.assertEqual(len(overlay.axes[0].texts), 0)
        self.assertIsNotNone(overlay.axes[0].get_legend())

    def test_view_signals_normalized_lanes_scale_to_the_window_with_scale_bars(self):
        time = np.linspace(0.0, 10.0, 1001)
        # A tall peak outside the window must not set the lane scale.
        series = [
            (
                label,
                time,
                height * np.exp(-((time - 5.0) ** 2) / 0.1) + 900.0 * (time < 1.0),
            )
            for label, height in (("small", 8.0), ("large", 400.0))
        ]
        fig = figure.view_signals(
            series, (3.0, 7.0), mode="stack", offset=99.0, normalize=True
        )
        ax = fig.axes[0]
        for i, line in enumerate(ax.lines):
            self.assertAlmostEqual(float(np.max(line.get_ydata())) - i * 1.25, 1.0)
        self.assertEqual(list(ax.get_yticks()), [])
        self.assertEqual(ax.get_ylabel(), "Normalized absorbance (each lane)")
        bars = sorted(t.get_text() for t in ax.texts if t.get_text().endswith("mAU"))
        self.assertEqual(bars, ["2 mAU", "200 mAU"])
        segments = [seg for c in ax.collections for seg in c.get_segments()]
        heights = sorted(round(float(seg[1][1] - seg[0][1]), 6) for seg in segments)
        self.assertEqual(heights, [0.25, 0.5])

    def test_nice_below_picks_one_two_or_five_times_a_power_of_ten(self):
        cases = {4.0: 2.0, 0.37: 0.2, 200.0: 200.0, 7.5: 5.0, 1.0: 1.0, 0.0: 0.0}
        for value, expected in cases.items():
            self.assertAlmostEqual(figure._nice_below(value), expected, msg=value)

    def test_view_signals_repeated_labels_are_all_drawn(self):
        fig = figure.view_signals(self._signal_series(["x", "x"]), (0.0, 10.0))
        ax = fig.axes[0]
        self.assertEqual(len(ax.lines), 2)
        self.assertEqual(
            [t.get_text() for t in ax.get_legend().get_texts()], ["x", "x"]
        )

    def test_view_spectra_normalize_scales_max_to_one(self):
        series = self._spectrum_series(["a", "b"])
        fig = figure.view_spectra(series, normalize=True)
        ax = fig.axes[0]
        for line in ax.lines:
            self.assertAlmostEqual(float(np.max(np.abs(line.get_ydata()))), 1.0)
        self.assertEqual(ax.get_ylabel(), "Normalized absorbance")
        raw = figure.view_spectra(series).axes[0]
        self.assertEqual(raw.get_ylabel(), "Absorbance (mAU)")
        self.assertEqual(raw.get_xlabel(), "Wavelength (nm)")

    def test_view_spectra_keeps_styles_ranges_width_and_quiet_normalize(self):
        # RA-07, RA-18, RA-19: line style per spectrum, the shown wavelength and y range,
        # Normalize over the quiet channels and the chosen width and legend.
        wl = np.arange(190.0, 402.0, 2.0)
        noise = np.where(
            wl < 224.0, 40.0 * np.where(np.arange(wl.size) % 2, 1, -1), 0.0
        )
        shape = np.exp(-(((wl - 280.0) / 30.0) ** 2))
        series = [("up", wl, 1.5 * shape + noise), ("apex", wl, 3.0 * shape + noise)]
        fig = figure.view_spectra(
            series,
            styles=["dashed", "solid"],
            x_range=(240.0, 380.0),
            y_range=(0.0, 2.0),
            width_mm=85.0,
            legend="inside",
        )
        ax = fig.axes[0]
        self.assertEqual([line.get_linestyle() for line in ax.lines], ["--", "-"])
        self.assertEqual(ax.get_xlim(), (240.0, 380.0))
        self.assertEqual(ax.get_ylim(), (0.0, 2.0))
        for line in ax.lines:
            xs = line.get_xdata()
            self.assertGreaterEqual(float(np.min(xs)), 240.0)
            self.assertLessEqual(float(np.max(xs)), 380.0)
        self.assertAlmostEqual(fig.get_figwidth() * 25.4, 85.0, places=3)
        legend = ax.get_legend()
        assert legend is not None
        renderer = _draw(fig)
        box, inner = legend.get_window_extent(renderer), ax.get_window_extent(renderer)
        self.assertLessEqual(box.x1, inner.x1 + 1, "an inside legend stays in the axes")
        quiet = figure.view_spectra(
            series, normalize=True, normalize_ranges=[(230.0, 400.0)] * 2
        ).axes[0]
        for line in quiet.lines:
            ys = line.get_ydata()[line.get_xdata() >= 230.0]
            self.assertAlmostEqual(float(np.max(ys)), 1.0)
        lo, hi = quiet.get_ylim()
        self.assertGreater(lo, -0.2)
        self.assertLess(hi, 1.2)
        self.assertIsNone(
            figure.view_spectra(series, legend="none").axes[0].get_legend()
        )
        # At a fixed width long legend entries and the axis label wrap and stay in the file.
        long = [
            (f"Trp0 {role} @ 4.832 min, minus baseline 4.525 to 4.992 min", wl, a)
            for role, (_, _, a) in zip(("up", "apex"), series)
        ]
        fixed = figure.view_spectra(
            long, width_mm=85.0, y_label="Absorbance minus reference (mAU)"
        )
        renderer = _draw(fixed)
        page = fixed.bbox
        legend = fixed.axes[0].get_legend()
        assert legend is not None
        for text in [*legend.get_texts(), fixed.axes[0].yaxis.label]:
            box = text.get_window_extent(renderer)
            self.assertGreaterEqual(box.x0, page.x0 - 1, text.get_text())
            self.assertLessEqual(box.x1, page.x1 + 1, text.get_text())
            self.assertGreaterEqual(box.y0, page.y0 - 1, text.get_text())
            self.assertLessEqual(box.y1, page.y1 + 1, text.get_text())

    def test_view_spectra_start_at_the_quiet_channels_with_the_shared_part_as_title(
        self,
    ):
        # R3-09: without a wavelength zoom the noisy channels below the quiet range are not
        # drawn; R3-10: the shared injection and baseline are said once above the axes.
        wl = np.arange(190.0, 402.0, 2.0)
        noise = np.where(
            wl < 226.0, 40.0 * np.where(np.arange(wl.size) % 2, 1, -1), 0.0
        )
        series = [
            ("up 4.292 min", wl, noise + 1.0),
            ("apex 4.385 min", wl, noise + 2.0),
        ]
        fig = figure.view_spectra(
            series,
            normalize_ranges=[(226.0, 400.0)] * 2,
            width_mm=85.0,
            title="Trp0 (#7), minus baseline 4.078 to 4.519 min",
        )
        ax = fig.axes[0]
        self.assertEqual(ax.get_xlim(), (226.0, 400.0))
        for line in ax.lines:
            self.assertGreaterEqual(float(np.min(line.get_xdata())), 226.0)

        legend = ax.get_legend()
        assert legend is not None
        self.assertEqual(
            [t.get_text() for t in legend.get_texts()],
            ["up 4.292 min", "apex 4.385 min"],
        )
        renderer = _draw(fig)
        titles = [
            t
            for t in fig.get_children()
            if isinstance(t, Text) and t.get_text().startswith("Trp0 (#7)")
        ]
        self.assertEqual(len(titles), 1)
        self.assertLessEqual(titles[0].get_window_extent(renderer).x1, fig.bbox.x1 + 1)
        # A spectrum without a quiet range keeps every channel.
        whole = figure.view_spectra(series, normalize_ranges=[None, (226.0, 400.0)])
        self.assertLessEqual(whole.axes[0].get_xlim()[0], 190.0)

    def test_view_figures_text_does_not_overlap_with_nine_long_labels(self):
        series = self._signal_series(_LONG_CONDITIONS)
        for fig in (
            figure.view_signals(series, (3.0, 7.0), mode="stack", offset=2.0),
            figure.view_signals(series, (3.0, 7.0), mode="stack", normalize=True),
        ):
            self.assert_no_text_overlap(fig)
        for fig in (
            figure.view_signals(series, (3.0, 7.0)),
            figure.view_spectra(self._spectrum_series(_LONG_CONDITIONS)),
        ):
            self.assert_no_text_overlap(fig)
            ax = fig.axes[0]
            renderer = _draw(fig)
            dx, dy = _overlap_px(
                ax.get_legend().get_window_extent(renderer),
                ax.get_window_extent(renderer),
            )
            self.assertFalse(dx > 1 and dy > 1, "legend overlaps the axes area")

    def test_view_figures_save_svg_keeps_text_as_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            for stem, fig in (
                ("sig", figure.view_signals(self._signal_series(["LBL"]), (4.0, 6.0))),
                ("spec", figure.view_spectra(self._spectrum_series(["LBL"]))),
            ):
                svg_path = figure.save(fig, tmp, stem)[0]
                with open(svg_path, encoding="utf-8") as fh:
                    svg = fh.read()
                self.assertIn(">LBL<", svg)
                self.assertIn("DejaVu Sans", svg)

    def test_save_writes_svg_with_literal_text_and_png(self):
        fig = figure.chromatogram_overlay(
            [_injection("a.D", "0")], self.definition, {"a.D"}
        )
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "nested", "out")
            paths = figure.save(fig, out, "PeakA_chromatogram")
            self.assertEqual(
                [os.path.basename(p) for p in paths],
                ["PeakA_chromatogram.svg", "PeakA_chromatogram.png"],
            )
            for path in paths:
                self.assertTrue(os.path.isabs(path))
                self.assertGreater(os.path.getsize(path), 0)
            with open(paths[0], encoding="utf-8") as fh:
                svg = fh.read()
            self.assertIn(">PeakA<", svg)
            self.assertIn("DejaVu Sans", svg)


class CalibrationFigureTest(unittest.TestCase):
    def _payload(self, model, params):
        return {
            "peak": "PeakA",
            "unit": "uM",
            "fit": {
                "model": model,
                "weight": "1/x2",
                "params": params,
                "r2": 0.99876,
                "n": 3,
                "lo": 1.0,
                "hi": 3.0,
            },
            "curve": {"x": [1.0, 2.0, 3.0], "y": [1.0, 2.0, 3.0]},
            "standards": [
                {"used": True, "concentration": c, "area": c} for c in (1.0, 2.0, 3.0)
            ],
        }

    def test_no_title_and_no_annotation_by_default(self):
        ax = figure.calibration_curve(
            self._payload("linear", {"slope": 2.0, "intercept": -0.5})
        ).axes[0]
        self.assertEqual(ax.get_title(), "")
        self.assertEqual(ax.get_title(loc="left"), "")
        self.assertEqual(len(ax.texts), 0)
        self.assertEqual(ax.get_ylabel(), "Peak area (mAU·s)")

    def test_annotation_has_model_equation_r2_and_n(self):
        for model, params, equation in (
            ("linear", {"slope": 2.0, "intercept": -0.5}, "y = 2x − 0.5"),
            ("origin", {"slope": 1.25}, "y = 1.25x"),
            ("power", {"a": 3.0, "b": 0.95}, "y = 3x$^{0.95}$"),
        ):
            with self.subTest(model=model):
                fig = figure.calibration_curve(
                    self._payload(model, params), {"annotate": True}
                )
                ax = fig.axes[0]
                self.assertEqual(ax.get_title(loc="left"), "")
                lines = ax.texts[0].get_text().split("\n")
                self.assertIn("weight 1/x²", lines[0])
                self.assertEqual(lines[1], equation)
                self.assertEqual(lines[2], "R² = 0.9988, n = 3")
                _draw(fig)

    def test_quant_and_calibration_spell_the_area_unit_the_same(self):
        quant = figure.quant_bar([_row("0", 1, 0, 1.0, None)], "PeakA").axes[0]
        calib = figure.calibration_curve(self._payload("origin", {"slope": 1.0}))
        self.assertEqual(quant.get_ylabel(), calib.axes[0].get_ylabel())
        self.assertNotIn("*", quant.get_ylabel())


def _marked_peak(rt=5.0):
    return Peak(
        index=1,
        rt=rt,
        start=rt - 0.4,
        end=rt + 0.4,
        width=0.2,
        area=10.0,
        height=1.0,
        symmetry=1.0,
        baseline_start_time=rt - 0.4,
        baseline_start_value=0.0,
        baseline_stop_time=rt + 0.4,
        baseline_stop_value=0.1,
    )


class SavedViewMarksTest(FigureCase):
    """CF-47: a saved view carries the ChemStation marks, legend position and width."""

    def _series(self, labels):
        time = np.linspace(0.0, 10.0, 1001)
        return [
            (label, time, (i + 1.0) * np.exp(-((time - 5.0) ** 2) / 0.1))
            for i, label in enumerate(labels)
        ]

    def test_baselines_drop_lines_and_rt_labels_of_the_labelled_trace(self):
        series = self._series(["a", "b"])
        peaks = [[_marked_peak()], [_marked_peak(5.0)]]
        fig = figure.view_signals(
            series, (4.0, 6.0), peaks=peaks, labelled=[True, False]
        )
        ax = fig.axes[0]
        # Each trace is followed by its peak's baseline and two drop lines.
        self.assertEqual(len(ax.lines), 2 + 2 * 3)
        baseline = ax.lines[1]
        np.testing.assert_allclose(baseline.get_xdata(), [4.6, 5.4])
        np.testing.assert_allclose(baseline.get_ydata(), [0.0, 0.1])
        rt_texts = [t for t in ax.texts if t.get_text() == "5.000"]
        self.assertEqual(len(rt_texts), 1)
        self.assertEqual(
            to_hex(rt_texts[0].get_color()), to_hex(ax.lines[0].get_color())
        )
        # The y axis leaves room above the apex for the label.
        self.assertGreater(ax.get_ylim()[1], 2.0 * 1.2)
        plain = figure.view_signals(series, (4.0, 6.0))
        self.assertEqual(len(plain.axes[0].lines), 2)
        self.assertEqual(len(plain.axes[0].texts), 0)

    def test_marks_follow_the_stack_lane(self):
        fig = figure.view_signals(
            self._series(["a", "b"]),
            (0.0, 10.0),
            mode="stack",
            offset=5.0,
            peaks=[None, [_marked_peak()]],
            labelled=[False, True],
        )
        baseline = fig.axes[0].lines[2]
        np.testing.assert_allclose(baseline.get_ydata(), [5.0, 5.1])

    def test_dense_rt_labels_at_a_journal_width_never_overlap(self):
        # RA-06: six traces with seven close peaks each, every trace labelled, at 85 mm.
        time = np.linspace(0.0, 10.0, 4001)
        rts = [1.23, 1.30, 1.40, 1.48, 1.56, 1.62, 2.086]
        series = []
        for i in range(6):
            values = sum(
                (40.0 + 25.0 * k)
                * (1.0 + 0.2 * i)
                * np.exp(-((time - rt) ** 2) / 0.0004)
                for k, rt in enumerate(rts)
            )
            series.append((f"Trace {i + 1}", time, values))
        peaks = [[_marked_peak(rt) for rt in rts] for _ in series]
        fig = figure.view_signals(
            series,
            (0.0, 10.0),
            peaks=peaks,
            labelled=[True] * len(series),
            width_mm=85,
        )
        self.assert_no_text_overlap(fig)
        written = [t.get_text() for t in fig.axes[0].texts]
        # Some labels are left out, but the first trace keeps a label at each separated peak.
        self.assertLess(len(written), len(series) * len(rts))
        self.assertIn("1.230", written)
        self.assertIn("2.086", written)

    def test_focused_trace_on_top_keeps_the_legend_in_series_order(self):
        # RA-27: the focused (on_top) trace is drawn over the others, not moved in the legend.
        series = self._series(["a", "b", "c"])
        fig = figure.view_signals(series, (0.0, 10.0), on_top=[False, True, False])
        ax = fig.axes[0]
        self.assertEqual(
            [t.get_text() for t in ax.get_legend().get_texts()], ["a", "b", "c"]
        )
        orders = [line.get_zorder() for line in ax.lines]
        self.assertGreater(orders[1], max(orders[0], orders[2]))
        plain = figure.view_signals(series, (0.0, 10.0))
        self.assertEqual(len({line.get_zorder() for line in plain.axes[0].lines}), 1)

    def test_legend_position_and_width(self):
        series = self._series(["a", "b"])
        inside = figure.view_signals(series, (0.0, 10.0), legend="inside")
        renderer = _draw(inside)
        ax = inside.axes[0]
        legend = ax.get_legend()
        assert legend is not None
        box, frame = legend.get_window_extent(renderer), ax.get_window_extent(renderer)
        self.assertTrue(box.x0 >= frame.x0 and box.x1 <= frame.x1 + 1)
        none = figure.view_signals(series, (0.0, 10.0), legend="none")
        self.assertIsNone(none.axes[0].get_legend())
        fixed = figure.view_signals(series, (0.0, 10.0), width_mm=85)
        self.assertAlmostEqual(fixed.get_figwidth(), 85 / 25.4)
        with self.assertRaises(ValueError):
            figure.view_signals(series, (0.0, 10.0), legend="left")


class OverlayModeTest(FigureCase):
    """CF-42: chromatogram overlay per condition, per injection or as a condition mean."""

    def setUp(self):
        super().setUp()
        self.injections = [
            _injection("1.D", "ctrl"),
            _injection("2.D", "ctrl"),
            _injection("3.D", "IAA"),
        ]
        self.injections[1].signal = self.injections[1].signal * 2.0
        self.ids = {inj.injection_id for inj in self.injections}

    def test_per_injection_uses_the_trace_colours_and_labels(self):
        colors = {"1.D": "#112233", "2.D": "#445566", "3.D": "#778899"}
        fig = figure.chromatogram_overlay(
            self.injections,
            self.definition,
            self.ids,
            {
                "overlay": "injection",
                "trace_colors": colors,
                "trace_labels": {"1.D": "ctrl (A)", "2.D": "ctrl (B)"},
            },
        )
        ax = fig.axes[0]
        self.assertEqual(
            [to_hex(line.get_color()) for line in ax.lines], list(colors.values())
        )
        legend = ax.get_legend()
        assert legend is not None
        self.assertEqual(
            [t.get_text() for t in legend.get_texts()], ["ctrl (A)", "ctrl (B)", "IAA"]
        )
        by_condition = figure.chromatogram_overlay(
            self.injections, self.definition, self.ids
        ).axes[0]
        drawn = [to_hex(line.get_color()) for line in by_condition.lines]
        self.assertEqual(drawn[0], drawn[1])

    def test_legend_inside_or_none_gives_the_axes_the_width(self):
        # R3-11: at 85 mm an outside legend takes much of the width; inside or none do not.
        def drawn(legend: str):
            fig = figure.chromatogram_overlay(
                self.injections,
                self.definition,
                self.ids,
                {"width_mm": 85.0, "legend": legend},
            )
            renderer = _draw(fig)
            ax = fig.axes[0]
            return ax.get_window_extent(renderer).width / fig.bbox.width, ax, renderer

        outside, _, _ = drawn("outside")
        inside, ax, renderer = drawn("inside")
        none, bare, _ = drawn("none")
        self.assertGreater(inside, outside + 0.1)
        self.assertGreater(none, outside + 0.1)
        legend = ax.get_legend()
        assert legend is not None
        box, frame = legend.get_window_extent(renderer), ax.get_window_extent(renderer)
        self.assertTrue(box.x0 >= frame.x0 - 1 and box.x1 <= frame.x1 + 1)
        self.assertIsNone(bare.get_legend())
        with self.assertRaises(ValueError):
            figure.chromatogram_overlay(
                self.injections, self.definition, self.ids, {"legend": "left"}
            )

    def test_mean_per_condition_with_the_range_shaded(self):
        fig = figure.chromatogram_overlay(
            self.injections, self.definition, self.ids, {"overlay": "mean"}
        )
        ax = fig.axes[0]
        self.assertEqual(len(ax.lines), 2)
        expected = (self.injections[0].signal + self.injections[1].signal) / 2
        time = np.asarray(self.injections[0].time)
        mask = (time >= 4.45) & (time <= 5.25)
        np.testing.assert_allclose(ax.lines[0].get_ydata(), expected[mask])
        # One band for the two ctrl traces; a single injection has no range.
        self.assertEqual(len(ax.collections), 1)
        legend = ax.get_legend()
        assert legend is not None
        self.assertEqual(
            [t.get_text() for t in legend.get_texts()], ["ctrl (n=2)", "IAA (n=1)"]
        )
        self.assertIn("Mean; shaded: min to max", [t.get_text() for t in ax.texts])
        with self.assertRaises(ValueError):
            figure.chromatogram_overlay(
                self.injections, self.definition, self.ids, {"overlay": "median"}
            )

    def test_a_long_legend_splits_into_columns_instead_of_squashing_the_axes(self):
        many = [_injection(f"{i:03d}-S{i}.D", f"cond {i % 9}") for i in range(42)]
        ids = {inj.injection_id for inj in many}
        series = [(f"trace {i}", inj.time, inj.signal) for i, inj in enumerate(many)]
        for name, fig in (
            (
                "fixed",
                figure.chromatogram_overlay(
                    many,
                    self.definition,
                    ids,
                    {"overlay": "injection", "width_mm": 180},
                ),
            ),
            (
                "auto",
                figure.chromatogram_overlay(
                    many, self.definition, ids, {"overlay": "injection"}
                ),
            ),
            ("view", figure.view_signals(series, (4.0, 6.0))),
        ):
            with self.subTest(name):
                renderer = _draw(fig)
                ax = fig.axes[0]
                legend = ax.get_legend()
                assert legend is not None
                self.assertLessEqual(
                    legend.get_window_extent(renderer).height, fig.bbox.height
                )
                self.assertGreater(
                    ax.get_window_extent(renderer).height, 0.5 * fig.bbox.height
                )

    def test_trace_colours_start_with_the_style_palette_and_stay_apart(self):
        colors = figure.trace_colors(14)
        self.assertEqual(colors[:10], list(figure.palette()))
        self.assertEqual(len(set(colors)), 14)
        self.assertEqual(figure.trace_colors(12), colors[:12])


class AxisLabelAndFormatTest(FigureCase):
    """CF-39 axis label overrides and CF-38 file formats and font."""

    def test_axis_labels_replace_the_defaults(self):
        inj = [_injection("1.D", "ctrl")]
        chrom = figure.chromatogram_overlay(
            inj, self.definition, {"1.D"}, {"y_label": "A$_{280}$ (mAU)"}
        ).axes[0]
        self.assertEqual(chrom.get_ylabel(), "A$_{280}$ (mAU)")
        self.assertEqual(chrom.get_xlabel(), figure.TIME_LABEL)
        quant = figure.quant_bar(
            [_row("0", 1, 0, 1.0, None)],
            "PeakA",
            options={"y_label": "IAA (µM)", "x_label": "Trp (mM)"},
        ).axes[0]
        self.assertEqual(
            (quant.get_xlabel(), quant.get_ylabel()), ("Trp (mM)", "IAA (µM)")
        )
        _draw(chrom.figure)

    def test_save_writes_the_chosen_formats_at_their_dpi(self):
        from PIL import Image

        fig = figure.quant_bar([_row("0", 1, 0, 1.0, None)], "PeakA")
        with tempfile.TemporaryDirectory() as out:
            files = figure.save(fig, out, "q", ["tiff", "pdf", "svg", "png"])
            self.assertEqual(
                [os.path.basename(p) for p in files],
                ["q.svg", "q.pdf", "q.png", "q.tiff"],
            )
            with open(files[1], "rb") as fh:
                self.assertEqual(fh.read(5), b"%PDF-")
            with Image.open(files[3]) as image:
                self.assertAlmostEqual(image.info["dpi"][0], 600, places=0)
                self.assertEqual(image.info["compression"], "tiff_lzw")
                self.assertEqual(image.mode, "RGB")
            with Image.open(files[2]) as image:
                self.assertAlmostEqual(image.info["dpi"][0], 300, places=0)
                self.assertEqual(image.mode, "RGB")
            # A transparent canvas is flattened onto white, not onto black.
            fig.patch.set_alpha(0.0)
            for path in figure.save(fig, out, "clear", ["png", "tiff"]):
                with Image.open(path) as image:
                    self.assertEqual(image.mode, "RGB")
                    self.assertEqual(image.getpixel((0, 0)), (255, 255, 255))
            with self.assertRaises(ValueError):
                figure.save(fig, out, "q", ["eps"])
            with self.assertRaises(ValueError):
                figure.save(fig, out, "q", [])

    def test_font_comes_first_and_falls_back(self):
        figure.apply_style(font="Arial")
        self.assertEqual(
            matplotlib.rcParams["font.sans-serif"][:2], ["Arial", "DejaVu Sans"]
        )
        self.assertTrue(figure.font_available("DejaVu Sans"))
        self.assertFalse(figure.font_available("No Such Font chromafig"))


class FilledPointsTest(unittest.TestCase):
    def test_fill_draws_no_point_for_an_injection_without_a_signal_file(self):
        # rv-science finding 1: only a read chromatogram without the peak is filled in.
        injections = [_injection(f"{i}.D", "5") for i in "abc"]
        peak = Peak(
            index=0,
            rt=4.85,
            start=4.8,
            end=4.9,
            width=0.05,
            area=100.0,
            height=50.0,
            symmetry=1.0,
        )
        hits = [
            PeakHit("a.D", "PeakA", True, peak, 1, None),
            PeakHit("b.D", "PeakA", False, None, 0, "no_peak_in_window"),
            PeakHit("c.D", "PeakA", False, None, 0, NO_SIGNAL_FILE),
        ]
        (row,) = peaks.summarize(hits, injections, ["a.D", "b.D", "c.D"], fill=0.0)
        self.assertEqual(row["n_filled"], 1)
        ax = figure.quant_bar([row], "PeakA", hits, injections, {"fill": 0.0}).axes[0]
        points = [
            tuple(xy)
            for c in ax.collections
            if isinstance(c, PathCollection)
            for xy in np.asarray(c.get_offsets()).tolist()
        ]
        self.assertEqual(len(points), 2)
        self.assertEqual(
            [t.get_text() for t in ax.get_xticklabels()],
            ["5\nn=1 +1 n.d.=0 +1 no signal"],
        )


if __name__ == "__main__":
    unittest.main()
