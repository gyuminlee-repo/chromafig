"""표준 주입의 (농도, 피크 면적)으로 검량선을 맞추고 시료 면적을 농도로 바꾼다.

모델은 셋이다. 직선 area = a*c + b, 원점 통과 직선 area = a*c, 거듭제곱 area = a*c^b.
거듭제곱은 log-log 최소제곱으로 맞춘다. 세 모델의 R² 는 모두 면적 공간에서 계산해
서로 비교할 수 있게 한다.

직선 계열은 가중 최소제곱(1/x, 1/x²)을 고를 수 있다. 농도 범위가 넓으면 가중치 없는 맞춤은
가장 높은 표준점이 기울기를 정해 저농도 역산 오차가 커진다. 거듭제곱은 log 공간에서 이미
상대 오차를 맞추므로 가중치를 받지 않는다.

LOD 와 LOQ 는 가중치 없는 직선 계열에서만 낸다(ICH Q2 검량선 방식: 3.3·s/기울기,
10·s/기울기, s 는 잔차 표준편차). 바탕 시료에서 재는 LOD 와는 다른 값이다.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

MODELS = ("linear", "origin", "power")
WEIGHTS = ("none", "1/x", "1/x2")
MIN_POINTS = 3


class CalibrationError(ValueError):
    """검량선을 만들 수 없을 때. 메시지는 사용자에게 그대로 보인다."""


@dataclass
class Fit:
    model: str
    weight: str
    params: dict[str, float]
    r2: float
    n: int
    residual_sd: float | None
    lod: float | None
    loq: float | None
    lo: float
    hi: float

    def predict(self, conc: float) -> float:
        p = self.params
        if self.model == "linear":
            return p["slope"] * conc + p["intercept"]
        if self.model == "origin":
            return p["slope"] * conc
        return p["a"] * conc ** p["b"]

    def invert(self, area: float) -> float | None:
        """면적을 농도로 바꾼다. 모델이 그 면적에 닿지 못하면 None 이다."""
        p = self.params
        if self.model == "linear":
            return (area - p["intercept"]) / p["slope"]
        if self.model == "origin":
            return area / p["slope"]
        if area <= 0:
            return None
        try:
            return (area / p["a"]) ** (1.0 / p["b"])
        except OverflowError:
            return None

    def flag(self, conc: float | None) -> str:
        """표준 범위 밖이면 'below range' 나 'above range', 값이 없으면 'no value', 안이면 빈 문자열."""
        if conc is None:
            return "no value"
        if conc < self.lo:
            return "below range"
        if conc > self.hi:
            return "above range"
        return ""


def fit(points: list[tuple[float, float]], model: str, weight: str = "none") -> Fit:
    """points 는 (농도, 면적) 목록이다. 거듭제곱은 weight 를 무시하고 'none' 으로 적는다."""
    if model not in MODELS:
        raise CalibrationError(f"model must be one of {', '.join(MODELS)}.")
    if weight not in WEIGHTS:
        raise CalibrationError(f"weight must be one of {', '.join(WEIGHTS)}.")
    if model == "power":
        weight = "none"
    if len(points) < MIN_POINTS:
        raise CalibrationError(
            f"A calibration needs at least {MIN_POINTS} detected standards with a "
            f"concentration; {len(points)} found."
        )
    c = np.array([p[0] for p in points], dtype=float)
    y = np.array([p[1] for p in points], dtype=float)
    if np.unique(c).size < 2:
        raise CalibrationError(
            "The standards need at least two different concentrations."
        )
    if np.ptp(y) == 0:
        raise CalibrationError(
            "Every standard has the same area, so area does not follow concentration."
        )
    if weight != "none" and np.any(c <= 0):
        raise CalibrationError("Weighting by 1/x or 1/x² needs every standard above 0.")
    w = (
        np.ones_like(c)
        if weight == "none"
        else 1.0 / c
        if weight == "1/x"
        else 1.0 / c**2
    )

    if model == "linear":
        # polyfit 의 w 는 잔차에 곱하는 값이라 제곱합 가중치의 제곱근을 넘긴다.
        slope, intercept = np.polyfit(c, y, 1, w=np.sqrt(w))
        params = {"slope": float(slope), "intercept": float(intercept)}
        dof = c.size - 2
    elif model == "origin":
        slope = float((w * c) @ y / ((w * c) @ c))
        params = {"slope": slope}
        dof = c.size - 1
    else:
        if np.any(c <= 0) or np.any(y <= 0):
            raise CalibrationError(
                "The power model needs every standard concentration and area above 0."
            )
        b, log_a = np.polyfit(np.log(c), np.log(y), 1)
        params = {"a": float(math.exp(log_a)), "b": float(b)}
        dof = c.size - 2
    if params["slope" if model != "power" else "b"] <= 0:
        raise CalibrationError("The fitted slope is not positive; check the standards.")

    result = Fit(
        model,
        weight,
        params,
        0.0,
        int(c.size),
        None,
        None,
        None,
        float(c.min()),
        float(c.max()),
    )
    predicted = np.array([result.predict(v) for v in c])
    residual = y - predicted
    total = float(((y - y.mean()) ** 2).sum())
    result.r2 = 1.0 - float((residual**2).sum()) / total
    if model != "power" and weight == "none" and dof > 0:
        sd = math.sqrt(float((residual**2).sum()) / dof)
        result.residual_sd = sd
        result.lod = 3.3 * sd / params["slope"]
        result.loq = 10.0 * sd / params["slope"]
    return result


def back_calculated(result: Fit, points: list[tuple[float, float]]) -> list[dict]:
    """표준점마다 역산 농도와 명목 농도 대비 오차(%)."""
    rows = []
    for conc, area in points:
        back = result.invert(area)
        error = 100.0 * (back - conc) / conc if back is not None and conc else None
        rows.append(
            {"concentration": conc, "area": area, "back": back, "error_pct": error}
        )
    return rows
