"""RT 구간으로 ChemStation 피크를 고르고 조건별 면적을 요약한다."""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence

from scipy import stats as scistats

from chromafig.calibration import BELOW_LOD, NEGATIVE_FLAG

from chromafig.models import (
    NO_PEAK_IN_WINDOW,
    NO_SIGNAL_FILE,
    Injection,
    PeakDefinition,
    PeakHit,
)


def select(
    injections: Sequence[Injection], definitions: Sequence[PeakDefinition]
) -> list[PeakHit]:
    """(주입, 피크 정의) 쌍마다 PeakHit 1 개를 낸다.

    구간 [lo, hi] 는 양끝을 포함한다. 후보가 여럿이면 면적이 가장 큰 피크를 고른다.
    정의끼리 구간이 겹치면 같은 피크가 두 정의에 함께 선택될 수 있다.
    """
    hits: list[PeakHit] = []
    for inj in injections:
        no_signal = not inj.peaks and len(inj.signal) == 0
        for definition in definitions:
            candidates = [
                p for p in inj.peaks if definition.lo <= p.rt <= definition.hi
            ]
            if not candidates:
                hits.append(
                    PeakHit(
                        injection_id=inj.injection_id,
                        peak_name=definition.name,
                        detected=False,
                        peak=None,
                        n_candidates=0,
                        missing_reason=NO_SIGNAL_FILE
                        if no_signal
                        else NO_PEAK_IN_WINDOW,
                    )
                )
                continue
            hits.append(
                PeakHit(
                    injection_id=inj.injection_id,
                    peak_name=definition.name,
                    detected=True,
                    peak=max(candidates, key=lambda p: p.area),
                    n_candidates=len(candidates),
                    missing_reason=None,
                )
            )
    return hits


# A replicate CV above this is flagged in the summary as a suggestion to look at the points.
HIGH_CV_PERCENT = 20.0
# Two-sided significance level of the Grubbs outlier suggestion.
GRUBBS_ALPHA = 0.05


def summarize(
    hits: Iterable[PeakHit],
    injections: Sequence[Injection],
    include: Iterable[str],
    excluded: Iterable[str] = (),
    fill: float | None = None,
) -> list[dict]:
    """(condition, peak_name) 마다 요약 1 행을 낸다.

    fill 이 None(기본)이면 통계는 검출된 주입만으로 낸다. fill 을 주면 미검출 주입이
    그 값으로 통계에 들어가고 n_filled 로 센다(Not detected counts as).
    include 에 든 injection_id 만 센다. 행 순서는 처음 나온 순서다.
    excluded 는 사용자가 뺀 주입이다. 같은 condition 의 행이 있으면 n_excluded 로 센다.
    suggestion 은 CV 가 HIGH_CV_PERCENT 를 넘거나 Grubbs 검정이 이상치 후보를 찾으면
    그 사실을 적는다. 제안일 뿐이고 어떤 값도 빼지 않는다.
    """
    included = set(include)
    left_out = set(excluded) - included
    condition_of = {inj.injection_id: inj.condition for inj in injections}
    groups: dict[tuple[str, str], list[PeakHit]] = {}
    n_excluded: dict[tuple[str, str], int] = {}
    for hit in hits:
        key = (condition_of[hit.injection_id], hit.peak_name)
        if hit.injection_id in included:
            groups.setdefault(key, []).append(hit)
        elif hit.injection_id in left_out:
            n_excluded[key] = n_excluded.get(key, 0) + 1

    rows: list[dict] = []
    for (condition, peak_name), group in groups.items():
        detected = [
            (h.injection_id, h.peak.area)
            for h in group
            if h.detected and h.peak is not None
        ]
        n_detected = len(detected)
        n_no_signal = sum(1 for h in group if h.missing_reason == NO_SIGNAL_FILE)
        if fill is not None:
            detected += [
                (h.injection_id, fill)
                for h in group
                if not (h.detected and h.peak is not None)
            ]
        areas = [area for _, area in detected]
        mean, sd, sem, cv = _describe(areas)
        notes = []
        if cv is not None and cv > HIGH_CV_PERCENT:
            notes.append(f"CV above {HIGH_CV_PERCENT:g} %")
        outlier = grubbs_outlier(areas)
        if outlier is not None:
            notes.append(
                f"possible outlier {detected[outlier][0]} "
                f"(Grubbs, alpha {GRUBBS_ALPHA:g})"
            )
        rows.append(
            {
                "condition": condition,
                "peak_name": peak_name,
                "n_total": len(group),
                "n_detected": n_detected,
                "n_missing": len(group) - n_detected,
                # Read without the peak: the figures say n.d. Missing also counts the
                # injections without a signal file.
                "n_not_detected": len(group) - n_detected - n_no_signal,
                "n_filled": len(areas) - n_detected,
                "n_excluded": n_excluded.get((condition, peak_name), 0),
                "mean_area": mean,
                "sd_area": sd,
                "sem_area": sem,
                "cv_percent": cv,
                "suggestion": "; ".join(notes),
                "outlier_id": None if outlier is None else detected[outlier][0],
            }
        )
    return rows


def grubbs_outlier(values: Sequence[float], alpha: float = GRUBBS_ALPHA) -> int | None:
    """Index of the value farthest from the mean when the two-sided Grubbs test rejects
    it at alpha, else None. Needs at least three values that are not all equal."""
    n = len(values)
    if n < 3:
        return None
    mean = sum(values) / n
    sd = math.sqrt(sum((v - mean) ** 2 for v in values) / (n - 1))
    if not sd:
        return None
    index = max(range(n), key=lambda i: abs(values[i] - mean))
    g = abs(values[index] - mean) / sd
    t = float(scistats.t.ppf(1 - alpha / (2 * n), n - 2))
    critical = (n - 1) / math.sqrt(n) * math.sqrt(t * t / (n - 2 + t * t))
    return index if g > critical else None


def _describe(values: list[float]):
    """평균, SD(n-1), SEM, CV %. 값이 하나면 SD 부터 None 이다."""
    n = len(values)
    mean = sum(values) / n if n else None
    sd = None
    if mean is not None and n >= 2:
        sd = math.sqrt(sum((v - mean) ** 2 for v in values) / (n - 1))
    sem = sd / math.sqrt(n) if sd is not None else None
    cv = sd / mean * 100.0 if sd is not None and mean else None
    return mean, sd, sem, cv


OUT_OF_RANGE_FLAGS = ("below range", "above range")


def unquantified(sample: dict) -> bool:
    """True for a calibrated sample with no value to report: not detected, under the LOD of
    the fit or below 0. A Not detected counts as choice puts its value in place of all three,
    so a substituted value never ranks above a measured one in the same group."""
    return (
        sample.get("area") is None
        or sample.get("flag") == NEGATIVE_FLAG
        or sample.get("limit") == BELOW_LOD
    )


def summarize_concentrations(
    samples: Sequence[dict],
    peak_name: str,
    loq: float | None,
    fill: float | None = None,
) -> list[dict]:
    """검량선 페이로드의 시료 행을 condition 마다 1 행으로 요약한다. 행 순서는 처음 나온 순서다.

    통계는 농도가 있는 행만으로 낸다. 미검출(n_not_detected)과 음의 농도(n_below_zero)는
    n_quantified 에서 빠지고 따로 센다. fill 을 주면 unquantified 행(미검출, LOD 미만, 음의 농도)이
    모두 그 값으로 통계에 들어가고 n_filled 로 센다. 그때 LOD 미만의 측정값은 n_quantified 에서 빠진다.
    표준 범위 밖에서 외삽한 값은 평균에 들어가고 n_out_of_range 로 따로 센다.
    condition 이 빈 행은 들어가지 않는다.
    """
    groups: dict[str, list[dict]] = {}
    for s in samples:
        if s["condition"]:
            groups.setdefault(s["condition"], []).append(s)
    rows: list[dict] = []
    for condition, group in groups.items():
        values = [
            s["concentration"]
            for s in group
            if s.get("concentration") is not None
            and not (fill is not None and unquantified(s))
        ]
        n_quantified = len(values)
        n_not_detected = sum(1 for s in group if s.get("area") is None)
        if fill is not None:
            values += [fill] * sum(1 for s in group if unquantified(s))
        mean, sd, sem, cv = _describe(values)
        rows.append(
            {
                "condition": condition,
                "peak_name": peak_name,
                "n_total": len(group),
                "n_quantified": n_quantified,
                "n_not_detected": n_not_detected,
                "n_below_zero": sum(1 for s in group if s.get("flag") == NEGATIVE_FLAG),
                "n_filled": len(values) - n_quantified,
                "n_out_of_range": sum(
                    1
                    for s in group
                    if s.get("concentration") is not None
                    and s.get("flag") in OUT_OF_RANGE_FLAGS
                ),
                "n_below_loq": sum(
                    1
                    for s in group
                    if s.get("concentration") is not None
                    and loq is not None
                    and s["concentration"] < loq
                ),
                "mean_concentration": mean,
                "sd_concentration": sd,
                "sem_concentration": sem,
                "cv_percent": cv,
            }
        )
    return rows
