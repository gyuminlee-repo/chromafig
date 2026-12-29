"""Figures for one peak definition: overlaid chromatogram and per-condition quant bars.

Figures are built on matplotlib.figure.Figure directly, without pyplot, so they
do not depend on the global backend. Both use constrained layout and size
themselves to their content. Unassigned injections appear as individual traces,
never as a condition in a mean or bar chart.
"""

from __future__ import annotations

import functools
import io
import logging
import math
import os
import textwrap
import weakref
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Literal

import matplotlib
import matplotlib.style
from matplotlib import font_manager
from matplotlib.font_manager import FontProperties
import matplotlib.transforms as mtransforms
import numpy as np
from matplotlib.axes import Axes
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.colors import to_hex
from matplotlib.figure import Figure
from matplotlib.textpath import TextPath
from PIL import Image
from scipy import stats

from chromafig.models import Injection, Peak, PeakDefinition, PeakHit
from chromafig.peaks import OUT_OF_RANGE_FLAGS, fillable, unquantified

# Point style of a concentration under the LOD or LOQ: a hollow down triangle.
BELOW_LIMIT = "below limit"
# Point style of a value put in by Not detected counts as (0 or LOD/2): a grey x, so a
# substituted value never looks measured.
FILLED = "filled in"
# The concentration axis runs up to the LOQ line only while the LOQ lies within this factor
# of the data top; further up it would press every bar and point onto the x axis.
LOQ_AXIS_FACTOR = 1.5

DEFAULT_STYLE = Path(__file__).resolve().parent / "styles" / "default.mplstyle"

_DEFAULT_MARGIN_MIN = 0.25
_FIG_HEIGHT_IN = 4.2
_OVERLAY_BASE_WIDTH_IN = 7.0
_OVERLAY_WIDTH_PER_LABEL_CHAR_IN = 0.08
_QUANT_MIN_WIDTH_IN = 5.0
_QUANT_WIDTH_PER_CONDITION_IN = 0.95
_QUANT_EXTRA_WIDTH_IN = 2.0
_QUANT_TICK_ROTATION_DEG = 30
_ERROR_KINDS = {"sd": "sd_area", "sem": "sem_area", "ci95": "sem_area"}
ERROR_BARS = tuple(_ERROR_KINDS)
_ERROR_TEXT = {"sd": "Mean ± SD", "sem": "Mean ± SEM", "ci95": "Mean ± 95 % CI"}
# Standards and blanks shown next to samples are drawn in this grey so they never read
# as one more sample condition.
_REFERENCE_COLOR = "0.6"
AREA_LABEL = "Peak area (mAU·s)"
TIME_LABEL = "Time (min)"
ABSORBANCE_LABEL = "Absorbance (mAU)"
# Figures whose axis labels the user can replace, in the order of the figure kind switch.
AXIS_KINDS = ("chromatogram", "quant", "calibration", "concentration")
# Saved file formats in the order they are written; raster formats use their dpi.
FORMATS = ("svg", "pdf", "png", "tiff")
_RASTER_DPI = {"png": 300, "tiff": 600}
# How a chromatogram overlay draws its traces: one colour per condition, each injection
# in its own (step 03) colour, or the mean of each condition with its range shaded.
OVERLAY_MODES = ("condition", "injection", "mean")
# Legend of a saved signal view: right of the axes, inside them, or none.
LEGEND_POSITIONS = ("outside", "inside", "none")
_MEAN_RANGE_ALPHA = 0.25
# A saved view leaves this share of the y span above the data for RT labels, as on screen.
_RT_LABEL_HEADROOM = 0.25
# Room kept between two drawn RT labels, in points; a label closer to one already placed is left out.
_RT_LABEL_GAP_PT = 1.0
_MARK_WIDTH = 0.6
# One legend row takes about this many legend font sizes (text plus spacing); a legend
# with more rows than fit in 90 % of the figure height is split into columns.
_LEGEND_ROW_EM = 1.75
_LEGEND_COLUMN_GAP_IN = 0.5

# A fixed final width (journal column) keeps the style's font size in points, because the
# saved file is printed at that width and never scaled. Widths are in millimetres.
MIN_WIDTH_MM = 40.0
MAX_WIDTH_MM = 260.0
_MM_PER_IN = 25.4
_FIXED_HEIGHT_RATIO = 0.72
_FIXED_MIN_HEIGHT_IN = 2.2
# Room the y axis label and tick labels take, before the bars or the legend.
_FIXED_AXIS_ROOM_IN = 0.9
# Average glyph width of the sans style as a share of the font size.
_GLYPH_WIDTH_EM = 0.6
_MIN_WRAP_CHARS = 4
# Significance labels: line box height in em, gap to the bracket above in points, and the
# rounds that look for the level step that fits them.
_BRACKET_LINE_EM = 1.25
_BRACKET_GAP_PT = 1.5
_BRACKET_ITERATIONS = 50
_BRACKET_LAYOUT_PASSES = 4
# Share of the y range the brackets may take, so the bars stay readable.
_BRACKET_MAX_SHARE = 0.8
# Share of the figure height an upright condition label may take.
_UPRIGHT_SHARE = 0.45
# Line height of a tick label in em, for deciding whether upright labels fit side by side.
_TICK_LINE_EM = 1.2
# Space kept between neighbouring condition labels.
_TICK_GAP_PT = 3.0
# Notes of fixed-width figures whose labels had to stand upright (see fit_note).
_FIT_NOTES: "weakref.WeakKeyDictionary[Figure, str]" = weakref.WeakKeyDictionary()
# A figure built at a fixed width carries this label, so save writes it uncropped.
_FIXED_LABEL = "chromafig:fixed-width"
# Normalised stack lanes are one unit high; the pitch adds a quarter lane of gap, as on screen.
_LANE_PITCH = 1.25
# Lane labels and scale bar text sit this far from the baseline and the bar, in points.
_LANE_TEXT_PAD_PT = 2.0
# The scale bar stands this share of the time window inside the right edge.
_SCALE_BAR_INSET = 0.01
# The one scale bar of a stack in mAU belongs to no trace, so it is drawn in ink grey.
_STACK_BAR_COLOR = "#333333"
# Signal lines draw at matplotlib's line z-order; the focused trace goes above them and
# below the peak marks (z-order 3).
_LINE_ZORDER = 2.0
_ON_TOP_ZORDER = 2.5
_LANE_LABEL_BACKDROP_ALPHA = 0.85


def apply_style(path: str | os.PathLike | None = None, font: str = "") -> None:
    """Apply the built-in neutral style, then the style file at path if given.

    font puts that family first in the sans-serif list. A font that is not installed is
    still named in SVG and PDF text, and drawing falls back to the style font."""
    matplotlib.style.use(str(DEFAULT_STYLE))
    if path is not None:
        matplotlib.style.use(str(path))
    if font:
        rest = [f for f in matplotlib.rcParams["font.sans-serif"] if f != font]
        matplotlib.rcParams["font.family"] = "sans-serif"
        matplotlib.rcParams["font.sans-serif"] = [font, *rest]
        # The fallback is the point of the list; one warning per glyph run is noise.
        if not font_available(font):
            logging.getLogger("matplotlib.font_manager").setLevel(logging.ERROR)


@functools.cache
def font_available(family: str) -> bool:
    """True when matplotlib finds an installed font of that family."""
    try:
        font_manager.findfont(FontProperties(family=family), fallback_to_default=False)
    except ValueError:
        return False
    return True


def default_axis_labels(kind: str, peak: str, unit: str) -> tuple[str, str]:
    """x and y label a figure kind draws when the user has typed none."""
    unit = unit or "concentration units"
    return {
        "chromatogram": (TIME_LABEL, ABSORBANCE_LABEL),
        "quant": ("", AREA_LABEL),
        "calibration": (f"Standard concentration ({unit})", AREA_LABEL),
        "concentration": ("", f"{peak} ({unit})"),
    }[kind]


def _hsl_hex(hue: float, saturation: float, lightness: float) -> str:
    a = saturation * min(lightness, 1 - lightness)

    def channel(n: int) -> str:
        k = (n + hue / 30) % 12
        v = lightness - a * max(-1.0, min(k - 3, 9 - k, 1.0))
        return f"{int(np.floor(v * 255 + 0.5)):02x}"

    return f"#{channel(0)}{channel(8)}{channel(4)}"


def _lab(hexes: Sequence[str]) -> np.ndarray:
    """CIELAB (D65) of '#rrggbb' colours, one row each."""
    rgb = np.array(
        [[int(h[i : i + 2], 16) / 255 for i in (1, 3, 5)] for h in hexes], dtype=float
    )
    lin = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
    xyz = lin @ np.array(
        [[0.4124, 0.2126, 0.0193], [0.3576, 0.7152, 0.1192], [0.1805, 0.0722, 0.9505]]
    )
    xyz /= np.array([0.95047, 1.0, 1.08883])
    f = np.where(xyz > 0.008856, np.cbrt(xyz), 7.787 * xyz + 16 / 116)
    return np.stack(
        [116 * f[:, 1] - 16, 500 * (f[:, 0] - f[:, 1]), 200 * (f[:, 1] - f[:, 2])],
        axis=1,
    )


_EXTRA_COLORS: list[str] = []


def trace_colors(count: int) -> list[str]:
    """Default colour of trace 0 .. count-1, as the signal view draws them. Past the ten
    style colours each new colour is the candidate (dark and mid tones that read on a
    light background) farthest in CIELAB from every colour already used, so the 11th,
    12th ... traces do not look like earlier ones. The list is deterministic."""
    base = list(palette())
    if count > len(base) + len(_EXTRA_COLORS):
        candidates = [
            _hsl_hex(hue, 0.75, light)
            for hue in range(0, 360, 6)
            for light in (0.28, 0.4, 0.52)
        ]
        cand_lab = _lab(candidates)
        used = _lab(base + _EXTRA_COLORS)
        while len(base) + len(_EXTRA_COLORS) < count:
            gaps = np.sqrt(((cand_lab[:, None, :] - used[None, :, :]) ** 2).sum(-1))
            best = int(np.argmax(gaps.min(axis=1)))
            _EXTRA_COLORS.append(candidates[best])
            used = np.vstack([used, cand_lab[best]])
    return (base + _EXTRA_COLORS)[:count]


@functools.cache
def palette() -> tuple[str, ...]:
    """Colours of the built-in style, in cycle order, as '#rrggbb'."""
    params = matplotlib.rc_params_from_file(
        str(DEFAULT_STYLE), use_default_template=False
    )
    return tuple(params["axes.prop_cycle"].by_key()["color"])


def _condition_colors(
    conditions: Sequence[str], given: dict[str, str] | None = None
) -> dict[str, str]:
    """Style cycle colour by position; a colour in given wins for its condition."""
    cycle = matplotlib.rcParams["axes.prop_cycle"].by_key().get("color", ["k"])
    given = given or {}
    return {c: given.get(c) or cycle[i % len(cycle)] for i, c in enumerate(conditions)}


def _new_figure(width_mm: float | None, auto_width_in: float) -> Figure:
    """A constrained-layout figure; width_mm None sizes it to its content."""
    if width_mm is None:
        return Figure(figsize=(auto_width_in, _FIG_HEIGHT_IN), layout="constrained")
    width_in = float(width_mm) / _MM_PER_IN
    height_in = min(
        _FIG_HEIGHT_IN, max(_FIXED_MIN_HEIGHT_IN, width_in * _FIXED_HEIGHT_RATIO)
    )
    fig = Figure(figsize=(width_in, height_in), layout="constrained")
    fig.set_label(_FIXED_LABEL)
    return fig


def _wrap_chars(
    width_in: float, size_key: Literal["xtick.labelsize", "legend.fontsize"]
) -> int:
    """Characters of the style font at size_key that fit in width_in."""
    points = FontProperties(size=matplotlib.rcParams[size_key]).get_size_in_points()
    return max(_MIN_WRAP_CHARS, int(width_in * 72 / (points * _GLYPH_WIDTH_EM)))


def _legend_columns(count: int, height_in: float) -> int:
    """Columns a legend of count entries needs so it is never taller than the figure,
    which would squash the axes to make room."""
    points = FontProperties(
        size=matplotlib.rcParams["legend.fontsize"]
    ).get_size_in_points()
    rows = max(1, int(height_in * 72 * 0.9 / (points * _LEGEND_ROW_EM)))
    return max(1, -(-count // rows))


def _legend_width_in(longest: int, columns: int) -> float:
    """Auto figure width that leaves room for a legend of columns beside the axes."""
    return (
        _OVERLAY_BASE_WIDTH_IN
        + _OVERLAY_WIDTH_PER_LABEL_CHAR_IN * longest * columns
        + _LEGEND_COLUMN_GAP_IN * (columns - 1)
    )


def _wrap(text: str, chars: int) -> str:
    """Wrap at spaces and never inside a word: 'Trp2. / 5' or 'm / issi / ng' misreads,
    while a word a little wider than its line does not."""
    lines = textwrap.wrap(text, chars, break_long_words=False, break_on_hyphens=False)
    return "\n".join(lines) or text


def fit_note(fig: Figure) -> str:
    """What a bar figure had to give up to fit its labels at its width: condition labels
    standing upright, with the width from which they lie level, or significance brackets
    too many for the axes height. Empty when nothing was given up."""
    return _FIT_NOTES.get(fig, "")


def save_rc(fig: Figure) -> dict:
    """rcParams for writing fig: a fixed-width figure is written uncropped, so the file is
    exactly the width it was built at."""
    # Text stays text: SVG names the font, PDF embeds it as TrueType (Type 42).
    rc: dict = {"svg.fonttype": "none", "pdf.fonttype": 42}
    if fig.get_label() == _FIXED_LABEL:
        rc["savefig.bbox"] = "standard"
    return rc


def _reference_greys(conditions: Sequence[str]) -> dict[str, str]:
    """One grey per standard or blank condition, dark to light, so the legend tells them
    apart; a single condition gets the plain reference grey."""
    if len(conditions) == 1:
        return {conditions[0]: _REFERENCE_COLOR}
    shades = np.linspace(0.2, 0.7, len(conditions))
    return {c: f"{g:.2f}" for c, g in zip(conditions, shades)}


def individual_labels(
    names: Mapping[str, str], reserved: Iterable[str]
) -> dict[str, str]:
    """Keep sample names when unique, without inventing replicate numbers."""
    used = set(reserved)
    counts = Counter(names.values())
    labels = {}
    for ident, name in names.items():
        label = name or ident
        if name and counts[name] > 1:
            label = f"{name} ({ident})"
        while label in used:
            label = f"{label} ({ident})"
        labels[ident] = label
        used.add(label)
    return labels


def chromatogram_overlay(
    injections: Sequence[Injection],
    definition: PeakDefinition,
    include: Iterable[str],
    options: dict | None = None,
) -> Figure:
    """Overlay the signal of every included injection around one peak window.

    options['margin'] (min, default 0.25) widens the x range on both sides.
    options['labels'] maps a condition to the name the legend shows, options['colors'] a
    sample condition to its colour. options['width_mm'] fixes the final width; long legend
    entries are then wrapped. Traces are drawn in the order injections arrive.
    options['reference'] maps injection ids of standards and blanks to their role (a set
    means standards). They are drawn in grey, one shade per condition and dashed for
    blanks, and take no colour from the sample palette.
    options['overlay'] is 'condition' (default: one colour per condition), 'injection'
    (each trace in options['trace_colors'][id], labelled options['trace_labels'][id]) or
    'mean' (mean and shaded min-max range over each group's shared time interval).
    Injections without a condition are drawn one by one in every mode; their default
    colours avoid every group colour and options['reserved_colors'], the colours of
    groups not drawn here such as hidden ones.
    options['x_label'] and options['y_label'] replace the axis labels.
    options['legend'] is one of LEGEND_POSITIONS (default 'outside', right of the axes);
    'inside' and 'none' give the axes the whole width.
    """
    options = options or {}
    mode = options.get("overlay", "condition")
    if mode not in OVERLAY_MODES:
        raise ValueError(
            f"options['overlay'] must be one of {', '.join(OVERLAY_MODES)}, got {mode!r}"
        )
    legend = options.get("legend", "outside")
    if legend not in LEGEND_POSITIONS:
        raise ValueError(
            f"options['legend'] must be one of {', '.join(LEGEND_POSITIONS)}, "
            f"got {legend!r}"
        )
    outside = legend == "outside"
    picked_colors = options.get("trace_colors") or {}
    trace_labels = options.get("trace_labels") or {}
    margin = float(options.get("margin", _DEFAULT_MARGIN_MIN))
    given = options.get("reference", ())
    reference = (
        dict(given) if isinstance(given, dict) else dict.fromkeys(given, "standard")
    )
    labels = options.get("labels") or {}
    width_mm = options.get("width_mm")
    included = set(include)
    x_lo, x_hi = definition.lo - margin, definition.hi + margin

    traces = [
        inj
        for inj in injections
        if inj.injection_id in included and len(inj.signal) > 0
    ]
    assigned = [inj for inj in traces if inj.condition]
    singles = {i.injection_id: i.sample_name for i in traces if not i.condition}
    conditions = list(dict.fromkeys(inj.condition for inj in assigned))
    colors = _condition_colors(
        list(
            dict.fromkeys(
                inj.condition for inj in assigned if inj.injection_id not in reference
            )
        ),
        options.get("colors"),
    )

    shown = {c: labels.get(c) or c for c in conditions}
    groups: dict[tuple[str, bool], list[Injection]] = {}
    for inj in assigned:
        key = (inj.condition, inj.injection_id in reference)
        groups.setdefault(key, []).append(inj)
    # Legend text per legend entry: an injection id, or a (condition, reference) group.
    entries: dict[object, str]
    if mode == "injection":
        entries = {
            inj.injection_id: trace_labels.get(inj.injection_id) or shown[inj.condition]
            for inj in assigned
        }
    elif mode == "mean":
        entries = {key: f"{shown[key[0]]} (n={len(g)})" for key, g in groups.items()}
    else:
        entries = {key: shown[key[0]] for key in groups}
    entries.update(individual_labels(singles, entries.values()).items())
    default_trace_colors = dict(
        zip((inj.injection_id for inj in traces), trace_colors(len(traces)))
    )
    # Ungrouped traces take default colours no group uses: drawn groups, picked colours
    # and reserved_colors (groups not drawn, such as hidden ones). The palette is
    # distinct, so leaving out the taken colours still leaves one per trace.
    taken = {
        c.lower()
        for c in [*colors.values(), *(options.get("reserved_colors") or ())]
    }
    spare = [
        c
        for c in (trace_colors(len(taken) + len(singles)) if singles else [])
        if c.lower() not in taken
    ]
    individual_colors = dict(zip(singles, spare))
    # An inner or no legend takes no room beside the axes.
    longest = max((len(s) for s in entries.values()), default=0) if outside else 0
    columns = _legend_columns(len(entries), _FIG_HEIGHT_IN) if outside else 1
    fig = _new_figure(width_mm, _legend_width_in(longest, columns))
    if width_mm is not None and outside:
        columns = _legend_columns(len(entries), fig.get_figheight())
        # The legend may take about a third of a fixed width, shared by its columns.
        chars = _wrap_chars(fig.get_figwidth() * 0.35 / columns, "legend.fontsize")
        entries = {k: _wrap(s, chars) for k, s in entries.items()}
    ax = fig.add_subplot()
    greys = _reference_greys(
        list(
            dict.fromkeys(
                inj.condition for inj in traces if inj.injection_id in reference
            )
        )
    )

    def style_of(inj: Injection) -> dict:
        is_reference = inj.injection_id in reference
        if is_reference:
            color = greys[inj.condition]
        elif inj.condition:
            color = colors[inj.condition]
        else:
            color = individual_colors[inj.injection_id]
        if mode == "injection":
            color = picked_colors.get(inj.injection_id) or default_trace_colors[inj.injection_id]
        elif not inj.condition and inj.injection_id in picked_colors:
            color = picked_colors[inj.injection_id]
        return {
            "color": color,
            "linestyle": "--" if reference.get(inj.injection_id) == "blank" else "-",
            "zorder": 1 if is_reference else 2,
        }

    y_in_view: list[np.ndarray] = []
    if mode == "mean" and groups:
        for key, group in groups.items():
            start = max(x_lo, max(inj.time[0] for inj in group))
            stop = min(x_hi, min(inj.time[-1] for inj in group))
            grid = np.asarray(group[0].time, dtype=float)
            grid = grid[(grid >= start) & (grid <= stop)]
            if grid.size == 0:
                continue
            stacked = np.vstack(
                [
                    np.interp(
                        grid,
                        np.asarray(inj.time, dtype=float),
                        np.asarray(inj.signal, dtype=float),
                    )
                    for inj in group
                ]
            )
            style = style_of(group[0])
            ax.plot(grid, stacked.mean(axis=0), label=entries[key], **style)
            if len(group) > 1:
                lo, hi = stacked.min(axis=0), stacked.max(axis=0)
                ax.fill_between(
                    grid,
                    lo,
                    hi,
                    color=style["color"],
                    alpha=_MEAN_RANGE_ALPHA,
                    lw=0,
                    zorder=style["zorder"] - 0.5,
                )
            y_in_view.append(stacked.ravel())
        # A paper figure has to say what the line and the band are.
        ax.text(
            1.0,
            1.01,
            "Mean; shaded: min to max (groups only)"
            if singles
            else "Mean; shaded: min to max",
            transform=ax.transAxes,
            ha="right",
            va="bottom",
            fontsize="small",
        )
    if mode != "mean" or singles:
        labelled: set = set()
        for inj in traces:
            if mode == "mean" and inj.condition:
                continue
            time = np.asarray(inj.time, dtype=float)
            signal = np.asarray(inj.signal, dtype=float)
            key: object = (
                inj.injection_id
                if mode == "injection" or not inj.condition
                else (inj.condition, inj.injection_id in reference)
            )
            label = entries[key] if key not in labelled else "_nolegend_"
            labelled.add(key)
            ax.plot(time, signal, label=label, **style_of(inj))
            mask = (time >= x_lo) & (time <= x_hi)
            if mask.any():
                y_in_view.append(signal[mask])

    ax.axvspan(definition.lo, definition.hi, color="0.85", alpha=0.6, lw=0, zorder=0)
    ax.text(
        (definition.lo + definition.hi) / 2,
        0.98,
        definition.name,
        transform=mtransforms.blended_transform_factory(ax.transData, ax.transAxes),
        ha="center",
        va="top",
    )
    ax.set_xlim(x_lo, x_hi)
    if y_in_view:
        values = np.concatenate(y_in_view)
        y_min, y_max = float(values.min()), float(values.max())
        pad = (y_max - y_min) * 0.12 or 1.0
        ax.set_ylim(y_min - pad * 0.3, y_max + pad)
    ax.set_xlabel(options.get("x_label") or TIME_LABEL)
    ax.set_ylabel(options.get("y_label") or ABSORBANCE_LABEL)
    if ax.lines and outside:
        ax.legend(
            loc="upper left", bbox_to_anchor=(1.02, 1.0), frameon=False, ncol=columns
        )
    elif ax.lines and legend == "inside":
        ax.legend(loc="best", frameon=False)
    return fig


def _series_figure(
    labels: Sequence[str], width_mm: float | None = None
) -> tuple[Figure, Axes, int, Callable[[str], str]]:
    """Figure, axes, legend columns and the legend text of a label, for a legend of labels
    beside the axes. At a fixed width the legend takes about a third of it, so long
    labels are wrapped (as in the chromatogram overlay) instead of running off the file."""
    longest = max((len(label) for label in labels), default=0)
    columns = _legend_columns(len(labels), _FIG_HEIGHT_IN)
    fig = _new_figure(width_mm, _legend_width_in(longest, columns))
    if width_mm is None:
        return fig, fig.add_subplot(), columns, lambda label: label
    columns = _legend_columns(len(labels), fig.get_figheight())
    chars = _wrap_chars(fig.get_figwidth() * 0.35 / columns, "legend.fontsize")
    return fig, fig.add_subplot(), columns, lambda label: _wrap(label, chars)


def _baseline_at(p: Peak, t: float) -> float | None:
    """ChemStation baseline of p at time t, on the line between its start and stop."""
    t0, v0 = p.baseline_start_time, p.baseline_start_value
    t1, v1 = p.baseline_stop_time, p.baseline_stop_value
    if t0 is None or v0 is None or t1 is None or v1 is None:
        return None
    if t1 == t0:
        return v0
    return v0 + (v1 - v0) * (t - t0) / (t1 - t0)


def _draw_peak_marks(
    ax: Axes,
    time: np.ndarray,
    values: np.ndarray,
    peaks: Sequence[Peak],
    lift: float,
    scale: float,
    color: str,
) -> None:
    """Baseline and the two drop lines of every peak, as ChemStation draws the integration."""
    for p in peaks:
        t0, t1 = p.baseline_start_time, p.baseline_stop_time
        start = None if t0 is None else _baseline_at(p, t0)
        stop = None if t1 is None else _baseline_at(p, t1)
        if t0 is None or t1 is None or start is None or stop is None:
            continue
        segments = [[(t0, start * scale + lift), (t1, stop * scale + lift)]]
        for edge in (p.start, p.end):
            foot = _baseline_at(p, edge)
            if foot is None or time.size == 0:
                continue
            top = float(values[int(np.argmin(np.abs(time - edge)))])
            segments.append([(edge, top * scale + lift), (edge, foot * scale + lift)])
        for segment in segments:
            seg_x, seg_y = zip(*segment)
            ax.plot(seg_x, seg_y, color=color, lw=_MARK_WIDTH, zorder=3)


def _place_rt_labels(
    fig: Figure,
    ax: Axes,
    labels: Sequence[tuple[float, float, str]],
    x_range: tuple[float, float],
) -> None:
    """Write each (rt, apex y, colour) as the RT with 3 decimals above the apex, reading
    upwards; a label that would overlap one already placed is left out, as on screen.

    Overlap is tested on the drawn text boxes at the figure's final size and layout, so a
    narrow journal width leaves labels out instead of printing them on top of each other.
    The limits of ax must be final before this is called."""
    x_lo, x_hi = x_range
    drawn = []
    for rt, apex, color in labels:
        if not x_lo <= rt <= x_hi:
            continue
        text = ax.annotate(
            f"{rt:.3f}",
            xy=(rt, apex),
            xytext=(0, _LANE_TEXT_PAD_PT),
            textcoords="offset points",
            rotation=90,
            ha="center",
            va="bottom",
            color=color,
            fontsize="x-small",
            annotation_clip=True,
        )
        # The labels sit inside the axes; leaving them out of the layout keeps the axes where
        # they are when some are removed below.
        text.set_in_layout(False)
        drawn.append(text)
    if not drawn:
        return
    canvas = FigureCanvasAgg(fig)
    fig.draw_without_rendering()
    renderer = canvas.get_renderer()
    gap = _RT_LABEL_GAP_PT * fig.dpi / 72.0
    placed: list[mtransforms.Bbox] = []
    for text in drawn:
        box = text.get_window_extent(renderer)
        box = mtransforms.Bbox.from_extents(
            box.x0 - gap, box.y0 - gap, box.x1 + gap, box.y1 + gap
        )
        if any(box.overlaps(other) for other in placed):
            text.remove()
            continue
        placed.append(box)


def view_signals(
    series: Sequence[tuple[str, np.ndarray, np.ndarray]],
    x_range: tuple[float, float],
    y_range: tuple[float, float] | None = None,
    mode: str = "overlay",
    offset: float = 0.0,
    y_label: str = "Absorbance (mAU)",
    colors: Sequence[str] | None = None,
    normalize: bool = False,
    *,
    peaks: Sequence[Sequence[Peak] | None] | None = None,
    labelled: Sequence[bool] | None = None,
    legend: str = "outside",
    width_mm: float | None = None,
    styles: Sequence[str] | None = None,
    on_top: Sequence[bool] | None = None,
) -> Figure:
    """Zoomed view of signals; only data inside x_range is drawn.

    peaks, one list (or None) per series, adds the ChemStation baseline and drop lines of
    each peak in the series colour; where labelled[i] is true series i also gets its RT
    labels. legend is one of LEGEND_POSITIONS (overlay only); width_mm fixes the width.

    mode 'stack' adds i*offset to series i in list order and writes each label at the
    left end of its lane baseline instead of a legend. The lifted values are not data, so
    a stack has no y ticks and one scale bar in mAU at the right end of the bottom lane.
    With normalize (stack only) each series is scaled to its largest |value| inside
    x_range and the lanes stand one lane pitch apart, offset unused; a scale bar at the
    right end of each lane reads in that lane's mAU. y_range None autoscales on the visible
    (offset) data. Repeated labels are drawn as given. colors, one per series, match the
    on-screen traces; None uses the style cycle. styles, one matplotlib line style per
    series, tells apart the extract wavelengths of one injection; None draws solid lines.
    on_top, one flag per series, draws the flagged series over the others (the focused
    trace on screen) while the legend keeps the order of series.
    """
    if mode not in ("overlay", "stack"):
        raise ValueError(f"mode must be 'overlay' or 'stack', got {mode!r}")
    if legend not in LEGEND_POSITIONS:
        raise ValueError(
            f"legend must be one of {', '.join(LEGEND_POSITIONS)}, got {legend!r}"
        )
    stack = mode == "stack"
    lanes_scaled = stack and normalize
    x_lo, x_hi = x_range
    # A stack carries its labels on the lanes, and an inner or no legend takes no room.
    outside = not stack and legend == "outside"
    fig, ax, columns, legend_text = _series_figure(
        [label for label, _, _ in series] if outside else [], width_mm
    )
    y_in_view: list[np.ndarray] = []
    lanes: list[tuple[str, float, float, float, str]] = []
    rt_labels: list[tuple[float, float, str]] = []
    for i, (label, time, values) in enumerate(series):
        time = np.asarray(time, dtype=float)
        values = np.asarray(values, dtype=float)
        mask = (time >= x_lo) & (time <= x_hi)
        lift, scale, top = 0.0, 1.0, 0.0
        if lanes_scaled:
            top = float(np.nanmax(np.abs(values[mask]))) if mask.any() else 0.0
            lift, scale = i * _LANE_PITCH, (1.0 / top if top > 0 else 1.0)
        elif stack:
            lift = i * offset
        drawn = values * scale + lift
        (line,) = ax.plot(
            time[mask],
            drawn[mask],
            label=legend_text(label),
            color=colors[i] if colors else None,
            linestyle=styles[i] if styles else "solid",
            zorder=_ON_TOP_ZORDER if on_top and on_top[i] else _LINE_ZORDER,
        )
        if mask.any():
            y_in_view.append(drawn[mask])
        color = to_hex(line.get_color())
        lanes.append((label, lift, scale, top, color))
        marks = peaks[i] if peaks else None
        if marks:
            _draw_peak_marks(ax, time, values, marks, lift, scale, color)
            if labelled and labelled[i] and time.size:
                for p in marks:
                    apex = float(values[int(np.argmin(np.abs(time - p.rt)))])
                    rt_labels.append((p.rt, apex * scale + lift, color))

    ax.set_xlim(x_lo, x_hi)
    if y_range is not None:
        ax.set_ylim(*y_range)
    elif y_in_view:
        data = np.concatenate(y_in_view)
        y_min, y_max = float(data.min()), float(data.max())
        pad = (y_max - y_min) * 0.05 or 1.0
        above = (y_max - y_min) * _RT_LABEL_HEADROOM if rt_labels else 0.0
        ax.set_ylim(y_min - pad, y_max + max(pad, above))
    ax.set_xlabel("Time (min)")
    ax.set_ylabel("Normalized absorbance (each lane)" if lanes_scaled else y_label)
    if stack:
        ax.set_yticks([])
        _label_lanes(ax, lanes, (x_lo, x_hi))
    if stack and not lanes_scaled and y_in_view:
        # One bar for every lane: the lanes share the mAU scale and stand offset apart.
        tallest = max(float(np.max(np.abs(v))) for v in y_in_view)
        bar = _nice_below((offset if offset > 0 else tallest) / 2)
        if bar > 0:
            bar_x = x_hi - (x_hi - x_lo) * _SCALE_BAR_INSET
            _draw_scale_bar(ax, bar_x, 0.0, bar, bar, _STACK_BAR_COLOR)
    elif series and outside:
        ax.legend(
            loc="upper left", bbox_to_anchor=(1.02, 1.0), frameon=False, ncol=columns
        )
    elif series and legend == "inside":
        ax.legend(loc="best", frameon=False)
    _place_rt_labels(fig, ax, rt_labels, (x_lo, x_hi))
    return fig


def _nice_below(value: float) -> float:
    """Largest 1, 2 or 5 times a power of ten that is not above value; 0 when value <= 0."""
    if not value > 0:
        return 0.0
    base = 10.0 ** np.floor(np.log10(value))
    return next(m * base for m in (5.0, 2.0, 1.0) if m * base <= value * (1 + 1e-9))


def _label_lanes(
    ax: Axes,
    lanes: Sequence[tuple[str, float, float, float, str]],
    x_range: tuple[float, float],
) -> None:
    """Write each (label, lift, scale, top, colour) lane's label above the left end of its
    baseline; a lane with a top (normalised) also gets a scale bar of a round mAU value
    near half its top at the right end."""
    x_lo, x_hi = x_range
    bar_x = x_hi - (x_hi - x_lo) * _SCALE_BAR_INSET
    backdrop = _lane_backdrop(ax)
    for label, lift, scale, top, color in lanes:
        ax.annotate(
            label,
            xy=(x_lo, lift),
            xytext=(_LANE_TEXT_PAD_PT, _LANE_TEXT_PAD_PT),
            textcoords="offset points",
            ha="left",
            va="bottom",
            color=color,
            fontsize="small",
            annotation_clip=False,
            clip_on=True,
            bbox=backdrop,
        )
        bar = _nice_below(top / 2)
        if bar > 0:
            _draw_scale_bar(ax, bar_x, lift, lift + bar * scale, bar, color)


def _lane_backdrop(ax: Axes) -> dict:
    """Box in the axes colour behind lane texts: a trace can run through its own label."""
    return {
        "boxstyle": "square,pad=0.1",
        "facecolor": ax.get_facecolor(),
        "edgecolor": "none",
        "alpha": _LANE_LABEL_BACKDROP_ALPHA,
    }


def _draw_scale_bar(
    ax: Axes, x: float, lo: float, hi: float, value: float, color: str
) -> None:
    """Vertical bar at x from lo to hi (drawn y) with its length, value mAU, to its left."""
    ax.vlines(x, lo, hi, colors=color, linewidth=matplotlib.rcParams["lines.linewidth"])
    ax.annotate(
        f"{value:g} mAU",
        xy=(x, (lo + hi) / 2),
        xytext=(-_LANE_TEXT_PAD_PT, 0),
        textcoords="offset points",
        ha="right",
        va="center",
        color=color,
        fontsize="small",
        annotation_clip=False,
        clip_on=True,
        bbox=_lane_backdrop(ax),
    )


def view_spectra(
    series: Sequence[tuple[str, np.ndarray, np.ndarray]],
    normalize: bool = False,
    colors: Sequence[str] | None = None,
    y_label: str = ABSORBANCE_LABEL,
    *,
    styles: Sequence[str] | None = None,
    x_range: tuple[float, float] | None = None,
    y_range: tuple[float, float] | None = None,
    normalize_ranges: Sequence[Sequence[float] | None] | None = None,
    legend: str = "outside",
    width_mm: float | None = None,
    title: str | None = None,
) -> Figure:
    """Overlay of spectra; normalize scales each series to max |value| = 1.

    y_label names the unnormalized axis, for example a background-subtracted absorbance.
    styles, one matplotlib line style per series, tells apart spectra of one injection (they
    share its colour); None draws solid lines. x_range draws only the wavelengths inside it
    and y_range fixes the y axis, as the screen shows them. normalize_ranges, one
    (low, high) nm or None per series, is where normalize takes the maximum and where an
    unset y_range is fitted: the quiet channels, so solvent noise at low wavelengths does
    not set the scale. Without an x_range the axis starts at the lowest quiet channel, so
    the noisy short-wavelength channels are not drawn as a block of lines off the axes.
    legend is one of LEGEND_POSITIONS; width_mm fixes the width. title, what all spectra
    share (their injection, the subtracted baseline), is written once above the axes.
    """
    if legend not in LEGEND_POSITIONS:
        raise ValueError(
            f"legend must be one of {', '.join(LEGEND_POSITIONS)}, got {legend!r}"
        )
    outside = legend == "outside"
    lows = [q[0] for q in normalize_ranges or () if q]
    if x_range is None and lows and normalize_ranges and all(normalize_ranges):
        top = max(float(np.nanmax(np.asarray(wl, dtype=float))) for _, wl, _ in series)
        if top > min(lows):
            x_range = (min(lows), top)
    fig, ax, columns, legend_text = _series_figure(
        [label for label, _, _ in series] if outside else [], width_mm
    )
    fitted: list[np.ndarray] = []
    for i, (label, wavelengths, absorbance) in enumerate(series):
        wavelengths = np.asarray(wavelengths, dtype=float)
        absorbance = np.asarray(absorbance, dtype=float)
        quiet = normalize_ranges[i] if normalize_ranges else None
        in_quiet = (
            np.ones(wavelengths.shape, dtype=bool)
            if quiet is None
            else (wavelengths >= quiet[0]) & (wavelengths <= quiet[1])
        )
        if not in_quiet.any():
            in_quiet[:] = True
        if normalize:
            peak = (
                float(np.nanmax(np.abs(absorbance[in_quiet])))
                if absorbance.size
                else 0.0
            )
            if peak > 0:
                absorbance = absorbance / peak
        shown = (
            np.ones(wavelengths.shape, dtype=bool)
            if x_range is None
            else (wavelengths >= x_range[0]) & (wavelengths <= x_range[1])
        )
        ax.plot(
            wavelengths[shown],
            absorbance[shown],
            label=legend_text(label),
            color=colors[i] if colors else None,
            linestyle=styles[i] if styles else "solid",
        )
        if (shown & in_quiet).any():
            fitted.append(absorbance[shown & in_quiet])
    if x_range is not None:
        ax.set_xlim(*x_range)
    if y_range is not None:
        ax.set_ylim(*y_range)
    elif fitted and normalize_ranges:
        data = np.concatenate(fitted)
        y_min, y_max = float(np.nanmin(data)), float(np.nanmax(data))
        pad = (y_max - y_min) * 0.05 or 1.0
        ax.set_ylim(y_min - pad, y_max + pad)
    ax.set_xlabel("Wavelength (nm)")
    y_text = "Normalized absorbance" if normalize else y_label
    if width_mm is not None:
        # A fixed-width figure is short; a long axis label goes on two lines to fit it.
        y_text = _wrap(
            y_text, _wrap_chars(fig.get_figheight() * 0.8, "xtick.labelsize")
        )
    ax.set_ylabel(y_text)
    if title:
        # Over the whole figure from its left edge, at the legend size, so it wraps to the width.
        if width_mm is not None:
            title = _wrap(
                title, _wrap_chars(fig.get_figwidth() * 0.9, "legend.fontsize")
            )
        fig.suptitle(
            title,
            x=0.01,
            ha="left",
            fontsize=matplotlib.rcParams["legend.fontsize"],
        )
    if series and outside:
        ax.legend(
            loc="upper left", bbox_to_anchor=(1.02, 1.0), frameon=False, ncol=columns
        )
    elif series and legend == "inside":
        ax.legend(loc="best", frameon=False)
    return fig


def _condition_bars(
    entries: Sequence[dict],
    points: Mapping[str, Sequence[tuple[float, bool | str]]],
    y_label: str,
    empty_text: str,
    options: dict,
) -> tuple[Figure, Axes]:
    """Bars of a mean per condition in the order entries arrive, with points and error bars.

    An entry holds condition, n, mean, sd, sem and count (the text under the label). points
    maps a condition to (value, style) pairs: style False is a filled dot, True a hollow
    one, BELOW_LIMIT a hollow down triangle and FILLED a grey x. Shared by the area and
    concentration figures. options['fill_what'] names what the fill stands in for in the
    note (default n.d.).
    """
    error = options.get("error", "sd")
    if error not in _ERROR_KINDS:
        raise ValueError(
            f"options['error'] must be one of {', '.join(ERROR_BARS)}, got {error!r}"
        )
    y_label = options.get("y_label") or y_label
    labels = options.get("labels") or {}
    width_mm = options.get("width_mm")
    show_n = options.get("show_n", True)
    reference = set(options.get("reference", ()))
    colors = _condition_colors(
        [e["condition"] for e in entries if e["condition"] not in reference],
        options.get("colors"),
    )
    colors |= {c: _REFERENCE_COLOR for c in reference}
    position = {e["condition"]: i for i, e in enumerate(entries)}

    fig = _new_figure(
        width_mm,
        max(
            _QUANT_MIN_WIDTH_IN,
            _QUANT_WIDTH_PER_CONDITION_IN * len(entries) + _QUANT_EXTRA_WIDTH_IN,
        ),
    )
    ax = fig.add_subplot()

    drawn = [(i, e) for i, e in enumerate(entries) if e["n"] > 0]
    if drawn:
        ax.bar(
            [i for i, _ in drawn],
            [e["mean"] for _, e in drawn],
            width=0.6,
            color=[colors[e["condition"]] for _, e in drawn],
            alpha=0.6,
            zorder=1,
        )
    tops = [0.0] * len(entries)
    for i, e in drawn:
        spread = e["sd"] if error == "sd" else e["sem"]
        if spread is not None and error == "ci95":
            spread *= float(stats.t.ppf(0.975, e["n"] - 1))
        tops[i] = e["mean"] + (spread or 0.0)
        if spread is not None:
            ax.errorbar(
                i,
                e["mean"],
                yerr=spread,
                fmt="none",
                ecolor="k",
                elinewidth=0.8,
                capsize=3,
                zorder=2,
            )

    for condition, values in points.items():
        if condition not in position:
            continue
        offsets = (
            np.linspace(-0.12, 0.12, len(values)) if len(values) > 1 else np.zeros(1)
        )
        xs = position[condition] + offsets
        if values:
            tops[position[condition]] = max(
                tops[position[condition]], *(v for v, _ in values)
            )
        for style in (False, True, BELOW_LIMIT, FILLED):
            pick = [j for j, (_, h) in enumerate(values) if h is style]
            if not pick:
                continue
            if style is FILLED:
                ax.scatter(
                    xs[pick],
                    [values[j][0] for j in pick],
                    s=18,
                    marker="x",
                    color="0.4",
                    linewidths=0.9,
                    zorder=3,
                )
                continue
            ax.scatter(
                xs[pick],
                [values[j][0] for j in pick],
                s=10 if style is False else 16 if style is BELOW_LIMIT else 14,
                marker="v" if style is BELOW_LIMIT else "o",
                facecolors="k" if style is False else "none",
                edgecolors="k",
                linewidths=0 if style is False else 0.8,
                zorder=3,
            )

    for i, e in enumerate(entries):
        if e["n"] == 0:
            ax.text(
                i,
                0.02,
                empty_text,
                transform=mtransforms.blended_transform_factory(
                    ax.transData, ax.transAxes
                ),
                ha="center",
                va="bottom",
                rotation=90,
                fontsize="small",
            )

    names = [labels.get(e["condition"]) or e["condition"] for e in entries]
    if width_mm is None:
        ticks = [f"{n}\n{e['count']}" if show_n else n for n, e in zip(names, entries)]
        ax.set_xticks(range(len(entries)))
        ax.set_xticklabels(
            ticks, rotation=_QUANT_TICK_ROTATION_DEG, ha="right", rotation_mode="anchor"
        )
    ax.set_xlim(-0.6, max(len(entries) - 0.4, 0.6))
    ax.set_ylim(bottom=0)
    ax.set_ylabel(y_label)
    if options.get("x_label"):
        ax.set_xlabel(options["x_label"])
    if width_mm is not None:
        # After the axis labels, so the measured layout is the one the figure keeps.
        _fixed_ticks(ax, names, [e["count"] for e in entries] if show_n else None)
    # A paper figure has to say what its error bars are, and what a not detected
    # replicate counts as when it enters the mean.
    note = _ERROR_TEXT[error]
    if options.get("fill") is not None:
        what = options.get("fill_what", "n.d.")
        note += (
            f"; {what} = {options.get('fill_text') or _fill_number(options['fill'])}"
        )
    ax.text(
        1.0,
        1.01,
        note,
        transform=ax.transAxes,
        ha="right",
        va="bottom",
        fontsize="small",
    )
    # Last, so the axes height the brackets are spaced by is the one of the final layout.
    _draw_brackets(ax, position, tops, options.get("brackets") or ())
    return fig, ax


def _text_width_in(text: str, prop: FontProperties) -> float:
    """Drawn width of one line of text in inches, from the glyph outlines of the font."""
    return TextPath((0, 0), text, prop=prop).get_extents().width / 72


def _wrap_to(text: str, width_in: float, prop: FontProperties) -> str:
    """Wrap at spaces so each line is at most width_in wide as drawn; a word wider than
    that keeps a line of its own and is never cut."""
    lines: list[str] = []
    for word in text.split():
        trial = f"{lines[-1]} {word}" if lines else word
        if lines and _text_width_in(trial, prop) <= width_in:
            lines[-1] = trial
        else:
            lines.append(word)
    return "\n".join(lines) or text


def _fixed_ticks(ax: Axes, names: list[str], counts: list[str] | None) -> None:
    """Condition labels and y label of a fixed-width bar figure, measured in the laid-out
    figure. Labels wrap at spaces to the distance between bars and lie level when their
    widest word fits it. Otherwise they stand upright, with the n line only when two
    lines fit side by side, and fit_note says so with the width from which they lie
    level again. The y label wraps to the height of the axes so it is never clipped."""
    fig = ax.get_figure()
    assert isinstance(fig, Figure)
    count = max(len(names), 1)
    prop = FontProperties(size=matplotlib.rcParams["xtick.labelsize"])
    points = prop.get_size_in_points()
    ax.set_xticks(range(len(names)))
    ax.set_xticklabels(names)
    fig.draw_without_rendering()
    axes_in = ax.get_position().width * fig.get_figwidth()
    span = ax.get_xlim()[1] - ax.get_xlim()[0]
    spacing = axes_in / span
    gap_in = _TICK_GAP_PT / 72
    words = [w for text in (*names, *(counts or ())) for w in text.split()]
    widest = max((_text_width_in(w, prop) for w in words), default=0.0)
    if widest <= spacing - gap_in:
        ax.set_xticklabels(
            [
                _wrap_to(n, spacing - gap_in, prop)
                + (f"\n{_wrap_to(c, spacing - gap_in, prop)}" if counts else "")
                for n, c in zip(names, counts or names)
            ]
        )
    else:
        line_in = points * _TICK_LINE_EM / 72
        keep_n = counts is not None and spacing >= 2 * line_in + gap_in
        ticks = [f"{n}\n{c}" for n, c in zip(names, counts or ())] if keep_n else names
        ax.set_xticklabels(
            ticks, rotation=90, ha="center", va="top", rotation_mode="default"
        )
        # Width at which the widest word fits between bars, with the room beside the
        # axes as laid out now; one more mm covers the rounding of the layout.
        room_in = fig.get_figwidth() - axes_in
        level_mm = math.ceil(((widest + gap_in) * span + room_in) * _MM_PER_IN) + 1
        width_mm = fig.get_figwidth() * _MM_PER_IN
        upright_in = max(_text_width_in(n, prop) for n in names)
        if spacing < line_in or upright_in > fig.get_figheight() * _UPRIGHT_SHARE:
            _FIT_NOTES[fig] = (
                f"At {width_mm:.0f} mm the {count} condition labels do not fit even "
                f"standing upright; from {level_mm} mm they lie level, or use fewer or "
                "shorter names."
            )
        elif counts is not None and not keep_n:
            _FIT_NOTES[fig] = (
                f"At {width_mm:.0f} mm the condition labels stand upright and the n "
                f"line is left out, as it does not fit beside them; from {level_mm} mm "
                "they lie level with the n line."
            )
        else:
            _FIT_NOTES[fig] = (
                f"At {width_mm:.0f} mm the condition labels do not fit side by side, "
                f"so they stand upright; from {level_mm} mm they lie level."
            )
    fig.draw_without_rendering()
    height_in = ax.get_position().height * fig.get_figheight()
    label_prop = FontProperties(size=matplotlib.rcParams["axes.labelsize"])
    ax.set_ylabel(_wrap_to(ax.get_ylabel().replace("\n", " "), height_in, label_prop))


def _draw_brackets(
    ax: Axes, position: dict[str, int], tops: list[float], brackets: Sequence[dict]
) -> None:
    """Significance brackets over the bars, the shortest pairs lowest. Each bracket holds a,
    b (conditions) and text; pairs with a condition that is not drawn are skipped.

    The step between levels is the larger of a tenth of the tallest bar and what the
    label needs: a label sits on its line and must end below the end ticks of the
    bracket above it, 1.3 steps higher, at the drawn height of the axes."""
    pairs = []
    for b in brackets:
        if b["a"] in position and b["b"] in position and b["a"] != b["b"]:
            lo, hi = sorted((position[b["a"]], position[b["b"]]))
            pairs.append(((lo, hi), b["text"]))
    if not pairs:
        return
    pairs.sort(key=lambda p: (p[0][1] - p[0][0], p[0][0]))

    # An asterisk is drawn small and high in most fonts; stars get a larger size.
    def size_of(text: str) -> str:
        return "large" if set(text) == {"*"} else "small"

    def levels(step: float) -> list[tuple[int, int, str, float]]:
        level = list(tops)
        placed = []
        for (lo, hi), text in pairs:
            y = max(level[lo : hi + 1]) + step * 0.5
            placed.append((lo, hi, text, y))
            for k in range(lo, hi + 1):
                level[k] = y + step
        return placed

    fig = ax.get_figure()
    assert isinstance(fig, Figure)
    label_pt = max(
        FontProperties(size=size_of(text)).get_size_in_points() for _, text in pairs
    )
    least = 0.09 * (max(tops) or 1.0)

    def top_at(step: float) -> float:
        return max(y for *_, y in levels(step)) + step * 1.3

    def share_at(step: float) -> float:
        return 1 - max(max(tops), 0.0) / top_at(step)

    def step_at(axes_in: float) -> tuple[float, bool]:
        """Step that fits the labels, and whether it had to be held back so the bars
        keep their part of the axes."""
        # Line box of the label plus a gap, as a fraction of the axes height.
        need = (label_pt * _BRACKET_LINE_EM + _BRACKET_GAP_PT) / 72 / max(axes_in, 1e-6)
        step = least
        # The y range grows with the step, so the step that fits is found by iteration;
        # it converges while the levels need less than the whole axes height.
        for _ in range(_BRACKET_ITERATIONS):
            wanted = max(least, need * top_at(step) / 1.3)
            if wanted <= step * (1 + 1e-6) or share_at(wanted) > _BRACKET_MAX_SHARE:
                break
            step = wanted
        else:
            return step, False
        if wanted <= step * (1 + 1e-6):
            return step, False
        # Too many levels for this axes height: the largest step that leaves the bars
        # their share, found by bisection since the share grows with the step.
        lo, hi = step, wanted
        for _ in range(_BRACKET_ITERATIONS):
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if share_at(mid) <= _BRACKET_MAX_SHARE else (lo, mid)
        return lo, True

    # The y range changes the tick labels and so the layout; measure the axes again
    # after setting it, until the height settles.
    step, crowded = least, False
    for _ in range(_BRACKET_LAYOUT_PASSES):
        fig.draw_without_rendering()
        new, crowded = step_at(ax.get_position().height * fig.get_figheight())
        settled = abs(new - step) <= step * 0.01
        step = new if crowded else max(step, new)
        ax.set_ylim(0, top_at(step))
        if settled:
            break
    if crowded:
        note = (
            f"At {fig.get_figwidth() * _MM_PER_IN:.0f} mm the {len(pairs)} significance "
            "brackets do not fit above the bars at the text size, so their labels may "
            "touch; use a wider figure, fewer pairs or Show ns pairs off."
        )
        _FIT_NOTES[fig] = " ".join(filter(None, (_FIT_NOTES.get(fig), note)))
    placed = levels(step)
    for lo, hi, text, y in placed:
        ax.plot(
            [lo, lo, hi, hi],
            [y - step * 0.2, y, y, y - step * 0.2],
            color="k",
            lw=0.8,
            zorder=4,
        )
        ax.text(
            (lo + hi) / 2, y, text, ha="center", va="bottom", fontsize=size_of(text)
        )
    ax.set_ylim(0, max(y for *_, y in placed) + step * 1.3)


def quant_bar(
    summary_rows: Sequence[dict],
    peak_name: str,
    hits: Sequence[PeakHit] | None = None,
    injections: Sequence[Injection] | None = None,
    options: dict | None = None,
) -> Figure:
    """Bar of mean area per condition for one peak, in the order rows arrive.

    options['error'] is 'sd' (default), 'sem' or 'ci95' (half-width SEM · t(0.975, n-1));
    the choice is written above the plot. When hits and injections are
    given, detected areas are drawn as points; pass only hits of included
    injections so the points match the summary. options['reference'] holds the
    conditions of standards or blanks; their bars are grey. options['labels'] and
    options['colors'] give a condition its display name and colour; options['show_n']
    False leaves the n line out of the labels; options['width_mm'] fixes the final width.
    options['brackets'] lists significance brackets as a, b (conditions) and text.
    options['x_label'] and options['y_label'] replace the axis labels.
    options['fill'] is the area a not detected injection counts as (None leaves it out);
    summary_rows must then come from peaks.summarize with the same fill. The note above
    the plot names it, with options['fill_text'] when given.
    """
    options = options or {}
    fill = options.get("fill")
    rows = [r for r in summary_rows if r["peak_name"] == peak_name and r["condition"]]
    entries = []
    for r in rows:
        filled = r.get("n_filled", 0)
        count = f"n={r['n_detected']}"
        # Not detected is n.d., as in the concentration figure; an injection without a
        # signal file has no chromatogram to look in and is never filled in.
        not_detected = r.get("n_not_detected", r["n_missing"])
        if filled:
            count += f" +{filled} {_fill_label(options)}"
        elif not_detected:
            count += f" +{not_detected} n.d."
        if r["n_missing"] > not_detected:
            count += f" +{r['n_missing'] - not_detected} no signal"
        entries.append(
            {
                "condition": r["condition"],
                "n": r["n_detected"] + filled,
                "mean": r["mean_area"],
                "sd": r["sd_area"],
                "sem": r["sem_area"],
                "count": count,
            }
        )
    points: dict[str, list[tuple[float, bool | str]]] = {}
    if hits is not None and injections is not None:
        condition_of = {inj.injection_id: inj.condition for inj in injections}
        for hit in hits:
            if hit.peak_name != peak_name:
                continue
            condition = condition_of.get(hit.injection_id, "")
            if not condition:
                continue
            if hit.detected and hit.peak is not None:
                points.setdefault(condition, []).append((hit.peak.area, False))
            elif fill is not None and fillable(hit):
                points.setdefault(condition, []).append((fill, FILLED))
    _, y_label = default_axis_labels("quant", peak_name, "")
    fig, ax = _condition_bars(entries, points, y_label, "not detected", options)
    if any(h is FILLED for vs in points.values() for _, h in vs):
        _point_key(ax, [f"× n.d. counted as {_fill_text(options)}"])
    return fig


def concentration_bar(
    summary_rows: Sequence[dict],
    samples: Sequence[dict],
    fit: dict,
    peak_name: str,
    unit: str,
    options: dict | None = None,
) -> Figure:
    """Mean calibrated concentration per condition, in the order summary_rows arrive.

    summary_rows come from peaks.summarize_concentrations, samples from a calibration
    payload. Points outside the standard range are hollow and a dashed line marks the LOQ
    while it lies within LOQ_AXIS_FACTOR of the data top; above that the axis keeps to the
    data and the key line gives the LOQ. The n line counts not detected (n.d.) and below
    zero (<0) injections apart. Options are those of quant_bar; options['fill'] is a
    concentration here and stands in for every peaks.unquantified sample (n.d., < LOD and
    < 0), each drawn as a grey x.
    """
    options = options or {}
    fill = options.get("fill")
    has_lod = fit.get("lod") is not None and fit["lod"] > 0
    what = "n.d., < LOD, < 0" if has_lod else "n.d., < 0"
    entries = []
    for r in summary_rows:
        if not r["condition"]:
            continue
        filled = r.get("n_filled", 0)
        not_detected = r.get("n_not_detected", 0)
        below_zero = r.get("n_below_zero", 0)
        count = f"n={r['n_quantified']}"
        if filled:
            count += f" +{filled} {_fill_label(options, '<LOD' if has_lod else 'n.d.')}"
            other = r["n_total"] - r["n_quantified"] - filled
        else:
            if not_detected:
                count += f" +{not_detected} n.d."
            if below_zero:
                count += f" +{below_zero} <0"
            other = r["n_total"] - r["n_quantified"] - not_detected - below_zero
        if other > 0:
            count += f" +{other} no value"
        entries.append(
            {
                "condition": r["condition"],
                "n": r["n_quantified"] + filled,
                "mean": r["mean_concentration"],
                "sd": r["sd_concentration"],
                "sem": r["sem_concentration"],
                "count": count,
            }
        )
    points: dict[str, list[tuple[float, bool | str]]] = {}
    for s in samples:
        if not s["condition"]:
            continue
        if fill is not None and unquantified(s):
            points.setdefault(s["condition"], []).append((fill, FILLED))
        elif s.get("concentration") is not None:
            style: bool | str = (
                BELOW_LIMIT if s.get("limit") else s.get("flag") in OUT_OF_RANGE_FLAGS
            )
            points.setdefault(s["condition"], []).append((s["concentration"], style))
    _, y_label = default_axis_labels("concentration", peak_name, unit)
    fig, ax = _condition_bars(
        entries, points, y_label, "no value", {**options, "fill_what": what}
    )
    styles = {h for vs in points.values() for _, h in vs}
    keys = [
        text
        for style, text in (
            (True, "○ outside the standard range"),
            (BELOW_LIMIT, "▽ below the LOQ"),
        )
        if any(h is style for h in styles)
    ]
    if FILLED in styles:
        keys.append(f"× {what} counted as {_fill_text(options)}")
    loq = fit.get("loq")
    if loq is not None and loq > 0:
        # The autoscaled top already holds the points, error bars and brackets.
        data_top = ax.get_ylim()[1]
        if not styles or loq <= LOQ_AXIS_FACTOR * data_top:
            ax.axhline(loq, color="0.4", lw=0.8, ls="--", zorder=0)
            ax.text(
                1.0,
                loq,
                " LOQ",
                transform=mtransforms.blended_transform_factory(
                    ax.transAxes, ax.transData
                ),
                ha="left",
                va="center",
                fontsize="small",
            )
            ax.set_ylim(0, max(loq * 1.12, data_top))
        else:
            unit_text = f" {unit}" if unit else ""
            keys.append(f"LOQ = {loq:.3g}{unit_text} (above the axis)")
    _point_key(ax, keys)
    return fig


def _point_key(ax: Axes, keys: Sequence[str]) -> None:
    """The key of the point markers on the left above the plot, opposite the error bar note."""
    if keys:
        ax.text(
            0.0,
            1.01,
            "   ".join(keys),
            transform=ax.transAxes,
            ha="left",
            va="bottom",
            fontsize="small",
        )


def _fill_number(value: float) -> str:
    return f"{value:.3g}"


def _fill_text(options: dict) -> str:
    return options.get("fill_text") or _fill_number(options["fill"])


def _fill_label(options: dict, what: str = "n.d.") -> str:
    """'n.d.=0' or '<LOD=LOD/2' under a bar: the injections counted in with the fill."""
    return f"{what}={_fill_text(options)}"


_MODEL_TEXT = {"linear": "linear", "origin": "linear through origin", "power": "power"}


def _equation(fit: dict) -> str | None:
    """Fitted equation as area y against concentration x; None when params are absent."""
    p = fit.get("params") or {}
    try:
        if fit["model"] == "linear":
            sign = "−" if p["intercept"] < 0 else "+"
            return f"y = {p['slope']:.4g}x {sign} {abs(p['intercept']):.4g}"
        if fit["model"] == "origin":
            return f"y = {p['slope']:.4g}x"
        if fit["model"] == "power":
            return f"y = {p['a']:.4g}x$^{{{p['b']:.4g}}}$"
    except KeyError:
        return None
    return None


def calibration_curve(payload: dict, options: dict | None = None) -> Figure:
    """Standards and the fitted curve of one peak. Axes are log-log when every standard
    concentration is above 0, because standards usually span two or more decades.

    The figure has no title, because journals put that in the legend. options['annotate']
    True writes the model, the equation, R² and n inside the plot. options['width_mm']
    fixes the final width; options['x_label'] and options['y_label'] replace the axis
    labels."""
    options = options or {}
    fit = payload["fit"]
    x_label, y_label = default_axis_labels(
        "calibration", payload.get("peak", ""), payload["unit"]
    )
    used = [s for s in payload["standards"] if s["used"]]
    fig = _new_figure(options.get("width_mm"), _QUANT_MIN_WIDTH_IN)
    ax = fig.add_subplot()
    ax.plot(
        payload["curve"]["x"], payload["curve"]["y"], color="0.35", lw=1.0, zorder=1
    )
    ax.scatter(
        [s["concentration"] for s in used],
        [s["area"] for s in used],
        s=22,
        color="k",
        zorder=2,
    )
    # A line with a negative intercept goes below 0 near the low end; log axes would drop
    # that part without a word, so such curves stay on linear axes.
    log_axes = fit["lo"] > 0 and min(payload["curve"]["y"]) > 0
    # Standards the user left out of the fit stay visible as open circles, so the plot shows
    # where an outlier sits; a 0 level has no place on log axes.
    left_out = [
        s
        for s in payload["standards"]
        if not s["used"]
        and s["reason"] in ("left out of fit", "not used: zero level")
        and s["area"] is not None
        and not (log_axes and s["concentration"] <= 0)
    ]
    if left_out:
        ax.scatter(
            [s["concentration"] for s in left_out],
            [s["area"] for s in left_out],
            s=22,
            facecolors="none",
            edgecolors="k",
            linewidths=0.8,
            zorder=2,
        )
    if log_axes:
        ax.set_xscale("log")
        ax.set_yscale("log")
    weight = (
        ""
        if fit["weight"] == "none"
        else f", weight {fit['weight'].replace('x2', 'x²')}"
    )
    if options.get("annotate"):
        lines = [f"{_MODEL_TEXT[fit['model']]}{weight}"]
        equation = _equation(fit)
        if equation:
            lines.append(equation)
        lines.append(f"R² = {fit['r2']:.4f}, n = {fit['n']}")
        ax.text(
            0.03,
            0.97,
            "\n".join(lines),
            transform=ax.transAxes,
            ha="left",
            va="top",
            fontsize="small",
        )
    ax.set_xlabel(options.get("x_label") or x_label)
    ax.set_ylabel(options.get("y_label") or y_label)
    return fig


def save(
    fig: Figure,
    out_dir: str | os.PathLike,
    stem: str,
    formats: Iterable[str] = ("svg", "png"),
) -> list[str]:
    """Write <stem>.<format> into out_dir for each of formats, in FORMATS order: SVG, PDF,
    PNG at 300 dpi and TIFF at 600 dpi (LZW). Return absolute paths. A figure built at a
    fixed width is written at exactly that width. PNG and TIFF are RGB on white with no
    alpha channel, which journal production checks (PLOS among them) require."""
    wanted = set(formats)
    unknown = wanted - set(FORMATS)
    if unknown or not wanted:
        raise ValueError(f"formats must be a non-empty subset of {', '.join(FORMATS)}")
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    written = []
    with matplotlib.rc_context(save_rc(fig)):
        for fmt in (f for f in FORMATS if f in wanted):
            path = out / f"{stem}.{fmt}"
            if fmt in _RASTER_DPI:
                _save_raster(fig, path, fmt, _RASTER_DPI[fmt])
            else:
                fig.savefig(path, format=fmt)
            written.append(str(path))
    return written


def _save_raster(fig: Figure, path: Path, fmt: str, dpi: int) -> None:
    """Write fig as an RGB PNG or LZW TIFF at dpi: the RGBA canvas of matplotlib is
    flattened onto white so the file has no alpha channel."""
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=dpi)
    buf.seek(0)
    with Image.open(buf) as rgba:
        rgba = rgba.convert("RGBA")
        flat = Image.new("RGB", rgba.size, "white")
        flat.paste(rgba, mask=rgba.getchannel("A"))
    extra = {"compression": "tiff_lzw"} if fmt == "tiff" else {}
    flat.save(path, format=fmt.upper(), dpi=(dpi, dpi), **extra)
