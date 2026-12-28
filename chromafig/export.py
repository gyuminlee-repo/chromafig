from __future__ import annotations

import csv
import math
import os
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence

import numpy as np

from chromafig.models import Injection, PeakDefinition, PeakHit

PEAKS_COLUMNS = [
    "injection_id",
    "vial",
    "sample_name",
    "condition",
    "role",
    "include",
    "replicate",
    "wavelength",
    "peak_name",
    "detected",
    "rt_min",
    "area",
    "height",
    "width_min",
    "symmetry",
    "window_lo_min",
    "window_hi_min",
    "n_candidates",
    "missing_reason",
]
# Appended to PEAKS_COLUMNS once peak purity has been computed for any peak.
PURITY_COLUMNS = ["purity_up", "purity_down", "purity_note"]

# not_detected_as of summary.csv and the concentration summary when nothing is filled in.
NOT_DETECTED_LEFT_OUT = "left out"

SUMMARY_COLUMNS = [
    "condition",
    "peak_name",
    "n_total",
    "n_detected",
    "n_missing",
    "n_not_detected",
    "n_excluded",
    "mean_area",
    "sd_area",
    "sem_area",
    "cv_percent",
    "suggestion",
]


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _write(path: str, columns: list[str], rows: Iterable[list]) -> str:
    out = os.path.abspath(path)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(
            fh, delimiter=",", lineterminator="\n", quoting=csv.QUOTE_MINIMAL
        )
        writer.writerow(columns)
        for row in rows:
            writer.writerow([_cell(v) for v in row])
    return out


def write_peaks_csv(
    path: str,
    injections: Sequence[Injection],
    hits: Iterable[PeakHit],
    include: Iterable[str],
    wavelength_nm: float | None,
    definitions: Sequence[PeakDefinition] | None = None,
    purity: Mapping[tuple[str, str], dict] | None = None,
) -> str:
    columns, rows = build_peaks_rows(
        injections, hits, include, wavelength_nm, definitions, purity
    )
    return _write(path, columns, rows)


def build_peaks_rows(
    injections: Sequence[Injection],
    hits: Iterable[PeakHit],
    include: Iterable[str],
    wavelength_nm: float | None,
    definitions: Sequence[PeakDefinition] | None = None,
    purity: Mapping[tuple[str, str], dict] | None = None,
) -> tuple[list[str], list[list]]:
    """(injection_id, peak_name) 쌍마다 1 행을 쓴다. 행은 주입 순서, 그 안에서 hits 순서다.

    definitions 를 주면 window_lo_min, window_hi_min 을 채운다. 주지 않으면 빈칸이다.
    purity 를 주면 PURITY_COLUMNS 를 덧붙인다. 값은 (injection_id, peak_name) 마다
    {up_match, down_match, reason} 이고, 검출됐는데 항목이 없는 피크는 "not computed" 다.
    """
    included = set(include)
    windows = {d.name: (d.lo, d.hi) for d in definitions or ()}
    hits_by_injection: dict[str, list[PeakHit]] = {}
    for hit in hits:
        hits_by_injection.setdefault(hit.injection_id, []).append(hit)

    seen_per_condition: dict[str, int] = {}
    rows: list[list] = []
    for inj in injections:
        replicate = None
        if inj.condition:
            replicate = seen_per_condition.get(inj.condition, 0) + 1
            seen_per_condition[inj.condition] = replicate
        role = getattr(inj, "role", "sample")
        for hit in hits_by_injection.get(inj.injection_id, []):
            peak = hit.peak if hit.detected else None
            lo, hi = windows.get(hit.peak_name, (None, None))
            rows.append(
                [
                    inj.injection_id,
                    inj.vial,
                    inj.sample_name,
                    inj.condition,
                    role,
                    inj.injection_id in included,
                    replicate,
                    wavelength_nm,
                    hit.peak_name,
                    hit.detected,
                    peak.rt if peak else None,
                    peak.area if peak else None,
                    peak.height if peak else None,
                    peak.width if peak else None,
                    peak.symmetry if peak else None,
                    lo,
                    hi,
                    hit.n_candidates,
                    hit.missing_reason,
                ]
            )
            if purity is not None:
                rows[-1] += _purity_cells(purity, hit)
    columns = PEAKS_COLUMNS + (PURITY_COLUMNS if purity is not None else [])
    return columns, rows


def _purity_cells(purity: Mapping[tuple[str, str], dict], hit: PeakHit) -> list:
    if not hit.detected:
        return [None, None, None]
    result = purity.get((hit.injection_id, hit.peak_name))
    if result is None:
        return [None, None, "not computed"]
    return [result.get("up_match"), result.get("down_match"), result.get("reason")]


def write_calibration_csv(path: str, payload: dict) -> str:
    columns, rows = build_calibration_rows(payload)
    return _write(path, columns, rows)


def build_calibration_rows(payload: dict) -> tuple[list[str], list[list]]:
    """표준점마다 1 행(row_type standard), 그 뒤에 농도 수준마다 1 행(row_type level).
    수준 행은 area 에 평균 면적, error_percent 에 맞춤에 쓴 표준의 평균 역산 오차, level_n 과
    level_rsd_percent 에 반복 수와 면적 %RSD 를 넣는다. used 는 맞춤에 쓴 반복 수다.
    맞춤 모델과 계수, R², LOD, LOQ 는 모든 행에 같은 값으로 넣는다."""
    fit = payload["fit"]
    params = fit["params"]
    columns = [
        "peak_name",
        "injection_id",
        "sample_name",
        "concentration",
        "unit",
        "area",
        "used",
        "reason",
        "back_calculated",
        "error_percent",
        "model",
        "weight",
        "slope",
        "intercept",
        "a",
        "b",
        "r2",
        "n",
        "lod",
        "loq",
        "row_type",
        "level_n",
        "level_rsd_percent",
    ]
    fit_cells = [
        fit["model"],
        fit["weight"],
        params.get("slope"),
        params.get("intercept"),
        params.get("a"),
        params.get("b"),
        fit["r2"],
        fit["n"],
        fit["lod"],
        fit["loq"],
    ]
    levels = [
        [
            payload["peak"],
            "",
            "",
            level["concentration"],
            payload["unit"],
            level["mean_area"],
            level["n_used"],
            "",
            None,
            level["mean_error_pct"],
            *fit_cells,
            "level",
            level["n"],
            level["rsd_pct"],
        ]
        for level in payload.get("levels", ())
    ]
    rows = [
        [
            payload["peak"],
            s["injection_id"],
            s["sample_name"],
            s["concentration"],
            payload["unit"],
            s["area"],
            s["used"],
            s["reason"],
            s.get("back"),
            s.get("error_pct"),
            *fit_cells,
            "standard",
            None,
            None,
        ]
        for s in payload["standards"]
    ]
    return columns, rows + levels


def write_concentrations_csv(
    path: str, payload: dict, limit_as_text: bool = False
) -> str:
    columns, rows = build_concentrations_rows(payload, limit_as_text)
    return _write(path, columns, rows)


def sample_flag(sample: dict) -> str:
    """Flag text of a calibrated sample: range, < 0 or not detected, and < LOD or < LOQ."""
    return "; ".join(f for f in (sample.get("flag"), sample.get("limit")) if f)


def build_concentrations_rows(
    payload: dict, limit_as_text: bool = False
) -> tuple[list[str], list[list]]:
    """포함된 시료 주입마다 1 행. flag 는 표준 범위 밖(below range, above range, < 0)이나 미검출이고
    LOD 나 LOQ 아래면 < LOD, < LOQ 가 덧붙는다. limit_as_text 면 그 시료의 concentration 칸에 값 대신
    < LOD, < LOQ 를 쓴다.
    fit_status 와 fit_warnings 는 검량선 판정을 행마다 되풀이해 파일만 본 사람도 보게 한다."""
    columns = [
        "peak_name",
        "injection_id",
        "sample_name",
        "condition",
        "area",
        "concentration",
        "unit",
        "flag",
        "model",
        "weight",
        "fit_status",
        "fit_warnings",
    ]
    fit = payload["fit"]
    warnings = " ".join(fit.get("warnings", ()))
    rows = [
        [
            payload["peak"],
            s["injection_id"],
            s["sample_name"],
            s["condition"],
            s["area"],
            s["limit"] if limit_as_text and s.get("limit") else s.get("concentration"),
            payload["unit"],
            sample_flag(s),
            fit["model"],
            fit["weight"],
            fit.get("status", ""),
            warnings,
        ]
        for s in payload["samples"]
    ]
    return columns, rows


CONCENTRATION_SUMMARY_COLUMNS = [
    "condition",
    "peak_name",
    "n_total",
    "n_quantified",
    "n_not_detected",
    "n_below_zero",
    "n_out_of_range",
    "n_below_loq",
    "n_filled",
    "mean_concentration",
    "sd_concentration",
    "sem_concentration",
    "cv_percent",
]


def write_concentration_summary_csv(
    path: str,
    summary_rows: Iterable[dict],
    payload: dict,
    not_detected_as: str = NOT_DETECTED_LEFT_OUT,
) -> str:
    columns, rows = build_concentration_summary_rows(
        summary_rows, payload, not_detected_as
    )
    return _write(path, columns, rows)


def build_concentration_summary_rows(
    summary_rows: Iterable[dict],
    payload: dict,
    not_detected_as: str = NOT_DETECTED_LEFT_OUT,
) -> tuple[list[str], list[list]]:
    """condition 마다 1 행. 단위, 모델, 가중치, LOQ, 검량선 판정과 미검출 처리는 모든 행에 같은
    값으로 넣는다."""
    fit = payload["fit"]
    columns = CONCENTRATION_SUMMARY_COLUMNS + [
        "unit",
        "model",
        "weight",
        "loq",
        "fit_status",
        "not_detected_as",
    ]
    rows = [
        [row[col] for col in CONCENTRATION_SUMMARY_COLUMNS]
        + [
            payload["unit"],
            fit["model"],
            fit["weight"],
            fit["loq"],
            fit.get("status", ""),
            not_detected_as,
        ]
        for row in summary_rows
    ]
    return columns, rows


def write_summary_csv(
    path: str,
    summary_rows: Iterable[dict],
    not_detected_as: str = NOT_DETECTED_LEFT_OUT,
) -> str:
    columns, rows = build_summary_rows(summary_rows, not_detected_as)
    return _write(path, columns, rows)


def build_summary_rows(
    summary_rows: Iterable[dict], not_detected_as: str = NOT_DETECTED_LEFT_OUT
) -> tuple[list[str], list[list]]:
    """not_detected_as says how not detected injections enter the means: left out, or the
    value they count as."""
    rows = [
        [row[col] for col in SUMMARY_COLUMNS] + [not_detected_as]
        for row in summary_rows
    ]
    return SUMMARY_COLUMNS + ["not_detected_as"], rows


def build_prism_rows(prism: dict) -> tuple[list[str], list[list]]:
    """A Prism Column table: one column per condition titled by its display name, one row
    per replicate; shorter columns are padded with blanks. prism is one table of the
    server's Prism tables (names, values)."""
    values = prism["values"]
    depth = max((len(v) for v in values), default=0)
    rows = [
        [column[i] if i < len(column) else None for column in values]
        for i in range(depth)
    ]
    return list(prism["names"]), rows


STATS_COLUMNS = [
    "peak_name",
    "quantity",
    "method",
    "group_a",
    "group_b",
    "n_a",
    "n_b",
    "mean_a",
    "mean_b",
    "statistic",
    "statistic_kind",
    "p_value",
    "mark",
    "anova_f",
    "anova_p",
]


def build_trace_rows(
    axis: str,
    unit: str,
    traces: list[tuple[str, np.ndarray, np.ndarray]],
    sources: Sequence[str] | None = None,
) -> tuple[list[str], list[list]]:
    """The x/y table behind a saved view or spectrum set: one row per x value, the axis
    column first, then one column per trace headed '<label> (<unit>)'.

    sources, one injection (.D) name per trace, goes into the header as
    '<label> [<source>] (<unit>)', so a column can be traced to its injection when
    several share a display label. Traces sampled on different axes get an axis column
    each, rows padded with blanks. Non-finite values are written as blanks. Repeated
    headers get ' 2', ' 3' appended."""
    headers: list[str] = []
    seen: Counter[str] = Counter()
    for n, (label, _, _) in enumerate(traces):
        if sources is not None:
            label = f"{label} [{sources[n]}]"
        seen[label] += 1
        headers.append(label if seen[label] == 1 else f"{label} {seen[label]}")
    shared = all(
        x.shape == traces[0][1].shape and np.array_equal(x, traces[0][1])
        for _, x, _ in traces
    )

    def cell(v: float):
        return float(v) if math.isfinite(v) else None

    if shared:
        columns = [axis] + [f"{h} ({unit})" for h in headers]
        x = traces[0][1]
        rows = [
            [cell(x[i])] + [cell(y[i]) for _, _, y in traces] for i in range(x.size)
        ]
        return columns, rows
    columns = []
    for h in headers:
        columns += [f"{axis} ({h})", f"{h} ({unit})"]
    rows = []
    for i in range(max(x.size for _, x, _ in traces)):
        row: list = []
        for _, x, y in traces:
            row += [cell(x[i]), cell(y[i])] if i < x.size else [None, None]
        rows.append(row)
    return columns, rows


def write_rows_csv(path: str, columns: list[str], rows: Iterable[list]) -> str:
    """Write a table built by one of the build_*_rows functions."""
    return _write(path, columns, rows)


def build_stats_rows(
    peak_name: str, quantity: str, result: dict
) -> tuple[list[str], list[list]]:
    """One row per tested pair of stats.compare. quantity says what was compared (area or
    concentration with its unit); the method and the ANOVA F and p repeat on every row."""
    rows = [
        [
            peak_name,
            quantity,
            result["method"],
            r["group_a"],
            r["group_b"],
            r["n_a"],
            r["n_b"],
            r["mean_a"],
            r["mean_b"],
            r["statistic"],
            r["statistic_kind"],
            r["p_value"],
            r["mark"],
            result["anova_f"],
            result["anova_p"],
        ]
        for r in result["rows"]
    ]
    return STATS_COLUMNS.copy(), rows
