"""Independent DAD window measurements; never substitute them for instrument peaks."""

from __future__ import annotations

import math
import statistics
from itertools import pairwise

import numpy as np
from scipy.integrate import trapezoid

from chromafig.models import PeakDefinition


def integrate(time: np.ndarray, signal: np.ndarray, peak: PeakDefinition) -> tuple[float, float, float]:
    lo, hi = peak.lo, peak.hi
    gap, span = 0.06, 0.14
    start, stop = round(lo - gap - span, 12), round(hi + gap + span, 12)
    left = (time >= start) & (time < round(lo - gap, 12))
    right = (time > round(hi + gap, 12)) & (time <= stop)
    inside = (time >= lo) & (time <= hi)
    if (left.sum() < 2 or right.sum() < 2 or inside.sum() < 2
            or time[0] > start or time[-1] < stop
            or not np.isfinite(time).all() or not np.all(np.diff(time) > 0)
            or not np.isfinite(signal[(time >= start) & (time <= stop)]).all()):
        raise ValueError("Need ordered scans, a complete window and finite baseline data on both sides.")
    t = np.concatenate(([lo], time[(time > lo) & (time < hi)], [hi]))
    baseline = np.interp(t, [time[left].mean(), time[right].mean()],
                         [np.median(signal[left]), np.median(signal[right])])
    net = np.interp(t, time, signal) - baseline
    apex = int(net.argmax())
    return float(trapezoid(net, t * 60)), float(t[apex]), float(net[apex])


def quantify(rows: list[dict]) -> None:
    blanks = []
    levels: dict[float, list[float]] = {}
    for row in rows:
        if not row["include"]:
            continue
        if row["role"] == "blank":
            blanks.append(row["area"])
        elif row["role"] == "standard" and row["level"] is not None:
            if row["level"] <= 0 or row["area"] <= 0:
                raise ValueError("Log-log interpolation needs positive standard levels and areas.")
            levels.setdefault(row["level"], []).append(row["area"])
    if len(blanks) < 3 or len(levels) < 2:
        raise ValueError("Need at least three included blanks and two distinct standard levels.")
    points = sorted(levels)
    areas = [statistics.mean(levels[x]) for x in points]
    if any(a >= b for a, b in pairwise(areas)):
        raise ValueError("Standard mean areas must increase strictly with concentration.")
    mean, sd = statistics.mean(blanks), statistics.stdev(blanks)
    lod, loq = mean + 3 * sd, mean + 10 * sd
    usable = [(a, x) for a, x in zip(areas, points, strict=True) if a >= loq]
    if len(usable) < 2:
        raise ValueError("Need two standard levels at or above the blank LOQ.")
    xs, ys = zip(*usable, strict=True)
    for row in rows:
        area = row["area"]
        row.update(lod_area=lod, loq_area=loq, concentration=None, flag="")
        if not row["include"]:
            row["flag"] = "excluded"
        elif area < lod:
            row["flag"] = "< LOD"
        elif area < loq:
            row["flag"] = "< LOQ"
        elif row["role"] == "sample":
            if not xs[0] <= area <= xs[-1]:
                row["flag"] = "outside standards"
            else:
                row["concentration"] = math.exp(float(np.interp(math.log(area), np.log(xs), np.log(ys))))
