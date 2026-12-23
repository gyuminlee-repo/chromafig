"""Figures for one peak definition: overlaid chromatogram and per-condition quant bars.

Figures are built on matplotlib.figure.Figure directly, without pyplot, so they
do not depend on the global backend. Both use constrained layout and size
themselves to their content, so labels and the legend are never clipped. Injections or summary rows whose condition
is empty belong to the unassigned group and are left out of every figure.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Sequence
from pathlib import Path

import matplotlib
import matplotlib.style
import matplotlib.transforms as mtransforms
import numpy as np
from matplotlib.axes import Axes
from matplotlib.figure import Figure
from scipy import stats

from chromafig.models import Injection, PeakDefinition, PeakHit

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


def apply_style(path: str | os.PathLike | None = None) -> None:
    """Apply the built-in neutral style, then the style file at path if given."""
    matplotlib.style.use(str(DEFAULT_STYLE))
    if path is not None:
        matplotlib.style.use(str(path))


def _condition_colors(conditions: Sequence[str]) -> dict[str, str]:
    cycle = matplotlib.rcParams["axes.prop_cycle"].by_key().get("color", ["k"])
    return {c: cycle[i % len(cycle)] for i, c in enumerate(conditions)}


def _reference_greys(conditions: Sequence[str]) -> dict[str, str]:
    """One grey per standard or blank condition, dark to light, so the legend tells them
    apart; a single condition gets the plain reference grey."""
    if len(conditions) == 1:
        return {conditions[0]: _REFERENCE_COLOR}
    shades = np.linspace(0.2, 0.7, len(conditions))
    return {c: f"{g:.2f}" for c, g in zip(conditions, shades)}


def chromatogram_overlay(
    injections: Sequence[Injection],
    definition: PeakDefinition,
    include: Iterable[str],
    options: dict | None = None,
) -> Figure:
    """Overlay the signal of every included injection around one peak window.

    options['margin'] (min, default 0.25) widens the x range on both sides.
    options['reference'] maps injection ids of standards and blanks to their role (a set
    means standards). They are drawn in grey, one shade per condition and dashed for
    blanks, and take no colour from the sample palette.
    """
    options = options or {}
    margin = float(options.get("margin", _DEFAULT_MARGIN_MIN))
    given = options.get("reference", ())
    reference = (
        dict(given) if isinstance(given, dict) else dict.fromkeys(given, "standard")
    )
    included = set(include)
    x_lo, x_hi = definition.lo - margin, definition.hi + margin

    traces = [
        inj
        for inj in injections
        if inj.injection_id in included and inj.condition and len(inj.signal) > 0
    ]
    conditions = list(dict.fromkeys(inj.condition for inj in traces))
    colors = _condition_colors(
        list(
            dict.fromkeys(
                inj.condition for inj in traces if inj.injection_id not in reference
            )
        )
    )

    longest = max((len(c) for c in conditions), default=0)
    width = _OVERLAY_BASE_WIDTH_IN + _OVERLAY_WIDTH_PER_LABEL_CHAR_IN * longest
    fig = Figure(figsize=(width, _FIG_HEIGHT_IN), layout="constrained")
    ax = fig.add_subplot()
    greys = _reference_greys(
        list(
            dict.fromkeys(
                inj.condition for inj in traces if inj.injection_id in reference
            )
        )
    )
    labelled: set[tuple[str, bool]] = set()
    y_in_view: list[np.ndarray] = []
    for inj in traces:
        time = np.asarray(inj.time, dtype=float)
        signal = np.asarray(inj.signal, dtype=float)
        is_reference = inj.injection_id in reference
        key = (inj.condition, is_reference)
        label = inj.condition if key not in labelled else "_nolegend_"
        labelled.add(key)
        ax.plot(
            time,
            signal,
            color=greys[inj.condition] if is_reference else colors[inj.condition],
            linestyle="--" if reference.get(inj.injection_id) == "blank" else "-",
            label=label,
            zorder=1 if is_reference else 2,
        )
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
    ax.set_xlabel("Time (min)")
    ax.set_ylabel("Absorbance (mAU)")
    if conditions:
        ax.legend(loc="upper left", bbox_to_anchor=(1.02, 1.0), frameon=False)
    return fig


def _series_figure(labels: Sequence[str]) -> tuple[Figure, Axes]:
    longest = max((len(label) for label in labels), default=0)
    width = _OVERLAY_BASE_WIDTH_IN + _OVERLAY_WIDTH_PER_LABEL_CHAR_IN * longest
    fig = Figure(figsize=(width, _FIG_HEIGHT_IN), layout="constrained")
    return fig, fig.add_subplot()


def view_signals(
    series: Sequence[tuple[str, np.ndarray, np.ndarray]],
    x_range: tuple[float, float],
    y_range: tuple[float, float] | None = None,
    mode: str = "overlay",
    offset: float = 0.0,
    y_label: str = "Absorbance (mAU)",
    colors: Sequence[str] | None = None,
) -> Figure:
    """Zoomed view of signals; only data inside x_range is drawn.

    mode 'stack' adds i*offset to series i in list order. y_range None
    autoscales on the visible (offset) data. Repeated labels are drawn as given.
    colors, one per series, match the on-screen traces; None uses the style cycle.
    """
    if mode not in ("overlay", "stack"):
        raise ValueError(f"mode must be 'overlay' or 'stack', got {mode!r}")
    x_lo, x_hi = x_range
    fig, ax = _series_figure([label for label, _, _ in series])
    y_in_view: list[np.ndarray] = []
    for i, (label, time, values) in enumerate(series):
        time = np.asarray(time, dtype=float)
        values = np.asarray(values, dtype=float)
        if mode == "stack":
            values = values + i * offset
        mask = (time >= x_lo) & (time <= x_hi)
        ax.plot(
            time[mask], values[mask], label=label, color=colors[i] if colors else None
        )
        if mask.any():
            y_in_view.append(values[mask])

    ax.set_xlim(x_lo, x_hi)
    if y_range is not None:
        ax.set_ylim(*y_range)
    elif y_in_view:
        data = np.concatenate(y_in_view)
        y_min, y_max = float(data.min()), float(data.max())
        pad = (y_max - y_min) * 0.05 or 1.0
        ax.set_ylim(y_min - pad, y_max + pad)
    ax.set_xlabel("Time (min)")
    ax.set_ylabel(y_label)
    if series:
        ax.legend(loc="upper left", bbox_to_anchor=(1.02, 1.0), frameon=False)
    return fig


def view_spectra(
    series: Sequence[tuple[str, np.ndarray, np.ndarray]],
    normalize: bool = False,
    colors: Sequence[str] | None = None,
) -> Figure:
    """Overlay of spectra; normalize scales each series to max |value| = 1."""
    fig, ax = _series_figure([label for label, _, _ in series])
    for i, (label, wavelengths, absorbance) in enumerate(series):
        absorbance = np.asarray(absorbance, dtype=float)
        if normalize:
            peak = float(np.max(np.abs(absorbance))) if absorbance.size else 0.0
            if peak > 0:
                absorbance = absorbance / peak
        ax.plot(
            np.asarray(wavelengths, dtype=float),
            absorbance,
            label=label,
            color=colors[i] if colors else None,
        )
    ax.set_xlabel("Wavelength (nm)")
    ax.set_ylabel("Normalized absorbance" if normalize else "Absorbance (mAU)")
    if series:
        ax.legend(loc="upper left", bbox_to_anchor=(1.02, 1.0), frameon=False)
    return fig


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
    conditions of standards or blanks; their bars are grey.
    """
    options = options or {}
    error = options.get("error", "sd")
    if error not in _ERROR_KINDS:
        raise ValueError(
            f"options['error'] must be one of {', '.join(ERROR_BARS)}, got {error!r}"
        )
    error_key = _ERROR_KINDS[error]

    reference = set(options.get("reference", ()))
    rows = [r for r in summary_rows if r["peak_name"] == peak_name and r["condition"]]
    colors = _condition_colors(
        [r["condition"] for r in rows if r["condition"] not in reference]
    )
    colors |= {c: _REFERENCE_COLOR for c in reference}
    position = {r["condition"]: i for i, r in enumerate(rows)}

    width = max(
        _QUANT_MIN_WIDTH_IN,
        _QUANT_WIDTH_PER_CONDITION_IN * len(rows) + _QUANT_EXTRA_WIDTH_IN,
    )
    fig = Figure(figsize=(width, _FIG_HEIGHT_IN), layout="constrained")
    ax = fig.add_subplot()

    drawn = [(i, r) for i, r in enumerate(rows) if r["n_detected"] > 0]
    if drawn:
        ax.bar(
            [i for i, _ in drawn],
            [r["mean_area"] for _, r in drawn],
            width=0.6,
            color=[colors[r["condition"]] for _, r in drawn],
            alpha=0.6,
            zorder=1,
        )
    for i, r in drawn:
        spread = r.get(error_key)
        if spread is not None and error == "ci95":
            spread *= float(stats.t.ppf(0.975, r["n_detected"] - 1))
        if spread is not None:
            ax.errorbar(
                i,
                r["mean_area"],
                yerr=spread,
                fmt="none",
                ecolor="k",
                elinewidth=0.8,
                capsize=3,
                zorder=2,
            )

    if hits is not None and injections is not None:
        condition_of = {inj.injection_id: inj.condition for inj in injections}
        points: dict[str, list[float]] = {}
        for hit in hits:
            condition = condition_of.get(hit.injection_id, "")
            if (
                hit.peak_name == peak_name
                and hit.detected
                and hit.peak is not None
                and condition in position
            ):
                points.setdefault(condition, []).append(hit.peak.area)
        for condition, areas in points.items():
            offsets = np.linspace(-0.12, 0.12, len(areas)) if len(areas) > 1 else [0.0]
            ax.scatter(
                position[condition] + np.asarray(offsets),
                areas,
                s=10,
                color="k",
                zorder=3,
                linewidths=0,
            )

    for i, r in enumerate(rows):
        if r["n_detected"] == 0:
            ax.text(
                i,
                0.02,
                "not detected",
                transform=mtransforms.blended_transform_factory(
                    ax.transData, ax.transAxes
                ),
                ha="center",
                va="bottom",
                rotation=90,
                fontsize="small",
            )

    labels = []
    for r in rows:
        count = f"n={r['n_detected']}"
        if r["n_missing"] > 0:
            count += f" +{r['n_missing']} missing"
        labels.append(f"{r['condition']}\n{count}")
    ax.set_xticks(range(len(rows)))
    ax.set_xticklabels(
        labels,
        rotation=_QUANT_TICK_ROTATION_DEG,
        ha="right",
        rotation_mode="anchor",
    )
    ax.set_xlim(-0.6, max(len(rows) - 0.4, 0.6))
    ax.set_ylim(bottom=0)
    ax.set_ylabel(AREA_LABEL)
    # A paper figure has to say what its error bars are.
    ax.text(
        1.0,
        1.01,
        _ERROR_TEXT[error],
        transform=ax.transAxes,
        ha="right",
        va="bottom",
        fontsize="small",
    )
    return fig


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
    True writes the model, the equation, R² and n inside the plot."""
    options = options or {}
    fit = payload["fit"]
    unit = payload["unit"] or "concentration units"
    used = [s for s in payload["standards"] if s["used"]]
    fig = Figure(figsize=(_QUANT_MIN_WIDTH_IN, _FIG_HEIGHT_IN), layout="constrained")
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
    if fit["lo"] > 0 and min(payload["curve"]["y"]) > 0:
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
    ax.set_xlabel(f"Standard concentration ({unit})")
    ax.set_ylabel(AREA_LABEL)
    return fig


def save(fig: Figure, out_dir: str | os.PathLike, stem: str) -> list[str]:
    """Write <stem>.svg then <stem>.png (300 dpi) into out_dir; return absolute paths."""
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    svg_path = out / f"{stem}.svg"
    png_path = out / f"{stem}.png"
    with matplotlib.rc_context({"svg.fonttype": "none"}):
        fig.savefig(svg_path, format="svg")
        fig.savefig(png_path, format="png", dpi=300)
    return [str(svg_path), str(png_path)]
