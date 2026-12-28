"""모든 모듈이 공유하는 데이터 모델. 시간 단위는 분(min)이다."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

# PeakHit.missing_reason 에 들어가는 값
NO_PEAK_IN_WINDOW = "no_peak_in_window"
NO_SIGNAL_FILE = "no_signal_file"
CORRUPT_SIGNAL_FILE = "corrupt_signal_file"


@dataclass
class Peak:
    """ChemStation 이 적분한 피크 1 개."""

    index: int
    rt: float
    start: float
    end: float
    width: float
    area: float
    height: float
    symmetry: float
    baseline_start_time: float | None = None
    baseline_start_value: float | None = None
    baseline_stop_time: float | None = None
    baseline_stop_value: float | None = None
    # ChemStation 피크 표의 Type(BB, BV, VV, VB). 시작·끝 검출 코드를 잇는다.
    peak_type: str | None = None


@dataclass
class Injection:
    """시퀀스의 주입 1 개. injection_id 는 .D 폴더 이름이다."""

    injection_id: str
    vial: str
    sample_name: str
    condition: str
    injected_at: str
    detector: str
    wavelength_nm: float | None
    time: np.ndarray
    signal: np.ndarray
    peaks: list[Peak]
    # ChemStation SAMPLE.XML 의 자유 텍스트 Description. 분석 조건과는 별개다.
    description: str = ""


@dataclass
class PeakDefinition:
    """사용자가 지정한 RT 구간. 양끝을 포함한다."""

    name: str
    lo: float
    hi: float

    def __post_init__(self) -> None:
        if self.hi <= self.lo:
            raise ValueError(
                f"peak window must satisfy hi > lo, got lo={self.lo}, hi={self.hi}"
            )


@dataclass
class PeakHit:
    """한 주입에 대한 피크 정의 1 개의 판정 결과."""

    injection_id: str
    peak_name: str
    detected: bool
    peak: Peak | None
    n_candidates: int
    missing_reason: str | None
