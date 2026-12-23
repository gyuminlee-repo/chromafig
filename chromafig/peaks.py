"""RT 구간으로 ChemStation 피크를 고르고 조건별 면적을 요약한다."""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence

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


def summarize(
    hits: Iterable[PeakHit],
    injections: Sequence[Injection],
    include: Iterable[str],
) -> list[dict]:
    """(condition, peak_name) 마다 요약 1 행을 낸다.

    통계는 검출된 주입만으로 낸다. 미검출을 0 으로 넣지 않는다.
    include 에 든 injection_id 만 센다. 행 순서는 처음 나온 순서다.
    """
    included = set(include)
    condition_of = {inj.injection_id: inj.condition for inj in injections}
    groups: dict[tuple[str, str], list[PeakHit]] = {}
    for hit in hits:
        if hit.injection_id not in included:
            continue
        key = (condition_of[hit.injection_id], hit.peak_name)
        groups.setdefault(key, []).append(hit)

    rows: list[dict] = []
    for (condition, peak_name), group in groups.items():
        areas = [h.peak.area for h in group if h.detected and h.peak is not None]
        n = len(areas)
        mean = sum(areas) / n if n else None
        sd = None
        if mean is not None and n >= 2:
            sd = math.sqrt(sum((a - mean) ** 2 for a in areas) / (n - 1))
        sem = sd / math.sqrt(n) if sd is not None else None
        cv = sd / mean * 100.0 if sd is not None and mean else None
        rows.append(
            {
                "condition": condition,
                "peak_name": peak_name,
                "n_total": len(group),
                "n_detected": n,
                "n_missing": len(group) - n,
                "mean_area": mean,
                "sd_area": sd,
                "sem_area": sem,
                "cv_percent": cv,
            }
        )
    return rows
