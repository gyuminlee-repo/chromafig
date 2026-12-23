"""Agilent DAD1.UV 스펙트럼 레이어.

``rainbow-api`` 로 읽은 DAD 큐브(시간 x 파장)에서 파장 대역 크로마토그램, 시점별
스펙트럼, 피크 순도 지표를 꺼낸다. 시간은 분, 파장은 nm, 흡광도는 mAU 다.

순도 지표는 cosine-squared match factor 다. ChemStation Purify 의 값과 같다고
주장하지 않는다.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

import numpy as np
import rainbow as rb

# ICH Q2 의 정량한계 관례(S/N 10). 이보다 작은 피크는 스펙트럼 모양이 잡음에 좌우돼 순도를 내지 않는다.
MIN_PURITY_SNR = 10.0
# 기준 시퀀스에서 222 nm 이하 채널 잡음은 0.5~2.9 mAU, 230 nm 이상은 0.007~0.027 mAU 다.
NOISY_CHANNEL_FACTOR = 10.0
# 순도가 비교하는 파장 범위. 이 안에서도 잡음 큰 채널은 quiet_channels 가 뺀다.
PURITY_WL_RANGE = (210.0, 400.0)


def _der_snr_noise(values: np.ndarray) -> float:
    """DER_SNR 잡음 추정(Stoehr et al. 2008). 2 차 차분을 써서 피크 기울기에 덜 흔들린다."""
    d = 2.0 * values[2:-2] - values[:-4] - values[4:]
    return float(1.482602 / np.sqrt(6.0) * np.median(np.abs(d)))


@dataclass
class DadCube:
    """DAD 3 차원 데이터. absorbance 는 (n_time, n_wl) 이다."""

    injection_id: str
    time: np.ndarray
    wavelengths: np.ndarray
    absorbance: np.ndarray


def load_cube(d_path: str) -> DadCube | None:
    """``.D`` 폴더의 ``.UV`` 파일을 읽는다. ``.UV`` 가 없으면 None 이다."""
    try:
        datadir = rb.read(d_path)
    except Exception as exc:
        raise ValueError(f"rainbow failed to read {d_path}: {exc}") from exc
    for datafile in datadir.datafiles:
        if datafile.name.lower().endswith(".uv"):
            return DadCube(
                injection_id=os.path.basename(os.path.normpath(d_path)),
                time=np.asarray(datafile.xlabels, dtype=float),
                wavelengths=np.asarray(datafile.ylabels, dtype=float),
                absorbance=np.asarray(datafile.data, dtype=float),
            )
    return None


def _band_mean(cube: DadCube, center_nm: float, bandwidth_nm: float) -> np.ndarray:
    half = bandwidth_nm / 2.0
    mask = (cube.wavelengths >= center_nm - half) & (
        cube.wavelengths <= center_nm + half
    )
    if not mask.any():
        raise ValueError(
            f"no wavelength within {center_nm} +/- {half} nm "
            f"(cube covers {cube.wavelengths.min()} to {cube.wavelengths.max()} nm)"
        )
    return cube.absorbance[:, mask].mean(axis=1)


def extract(
    cube: DadCube,
    center_nm: float,
    bandwidth_nm: float,
    reference: tuple[float, float] | None = None,
) -> np.ndarray:
    """대역 평균 크로마토그램. ``reference=(중심, 폭)`` 이면 그 대역 평균을 뺀다."""
    signal = _band_mean(cube, center_nm, bandwidth_nm)
    if reference is not None:
        signal = signal - _band_mean(cube, reference[0], reference[1])
    return signal


def spectrum_at(cube: DadCube, t_min: float) -> tuple[float, np.ndarray]:
    """t_min 에 가장 가까운 시간 행의 (실제 시간, 스펙트럼)."""
    idx = int(np.argmin(np.abs(cube.time - t_min)))
    return float(cube.time[idx]), cube.absorbance[idx].copy()


def background_at(
    cube: DadCube, t_min: float, start: float, end: float | None = None
) -> np.ndarray:
    """t_min 스펙트럼에서 뺄 배경. end 가 없으면 start 시점 스펙트럼이다.

    end 가 있으면 start 와 end 스펙트럼 사이를 시간으로 선형 보간한다. purity 가 기준선으로
    빼는 것과 같은 식이라서 상승부, 정점, 하강부 스펙트럼을 비교한 그대로 보여 줄 수 있다.
    """
    t0, s0 = spectrum_at(cube, start)
    if end is None:
        return s0
    t1, s1 = spectrum_at(cube, end)
    if not t1 > t0:
        return s0
    actual, _ = spectrum_at(cube, t_min)
    frac = (actual - t0) / (t1 - t0)
    return (1.0 - frac) * s0 + frac * s1


def quiet_channels(
    cube: DadCube, wl_range: tuple[float, float] = PURITY_WL_RANGE
) -> np.ndarray:
    """wl_range 안에서 런 전체 잡음이 채널 잡음 중앙값의 NOISY_CHANNEL_FACTOR 배 이하인 채널의 마스크.

    순도 비교와 스펙트럼 정규화, 스펙트럼 그림의 y 범위가 같은 채널을 쓴다.
    """
    mask = (cube.wavelengths >= wl_range[0]) & (cube.wavelengths <= wl_range[1])
    if not mask.any():
        return mask
    cols = np.flatnonzero(mask)
    ch_noise = np.array([_der_snr_noise(cube.absorbance[:, j]) for j in cols])
    ref_noise = float(np.median(ch_noise))
    if ref_noise > 0:
        mask = np.zeros_like(mask)
        mask[cols[ch_noise <= NOISY_CHANNEL_FACTOR * ref_noise]] = True
    return mask


def quiet_range(
    cube: DadCube, wl_range: tuple[float, float] = PURITY_WL_RANGE
) -> tuple[float, float] | None:
    """quiet_channels 의 최저, 최고 파장. wl_range 안에 채널이 없으면 None."""
    mask = quiet_channels(cube, wl_range)
    if not mask.any():
        return None
    return float(cube.wavelengths[mask].min()), float(cube.wavelengths[mask].max())


def purity(
    cube: DadCube,
    start: float,
    apex: float,
    end: float,
    wl_range: tuple[float, float] = PURITY_WL_RANGE,
) -> dict:
    """상승부, 하강부 스펙트럼을 apex 스펙트럼과 비교한 match factor.

    start 와 end 스펙트럼 사이를 시간으로 선형 보간한 기준선을 빼고 wl_range 로 자른다.
    상승부와 하강부는 그 보정 스펙트럼의 합(총흡광도)이 apex 값의 절반이 되는 시점이다.
    start 와 end 의 중점을 쓰면 앞끌림이 긴 피크에서 비교 지점이 피크 밖 기준선에
    떨어져 잡음끼리 비교하게 된다. match = 1000 * (a.b)^2 / (|a|^2 |b|^2).

    wl_range 안에서도 런 전체 잡음이 채널 잡음 중앙값의 NOISY_CHANNEL_FACTOR 배를 넘는 채널은 뺀다.
    용매가 흡수하는 저파장 채널은 잡음이 수백 배 커서 합에 넣으면 S/N 과 정점 부호를 그 채널이 정한다.
    실제로 쓴 범위는 wl_used 에 적는다.

    비교할 수 없는 피크는 숫자를 만들지 않는다. match 와 시점은 None 이고 reason 에 사유를 적는다.
    그럴듯한 0 이나 1000 을 돌려주면 순도 판정으로 오독된다.
    """

    def unavailable(reason: str) -> dict:
        return {
            "up_time": None,
            "apex_time": None,
            "down_time": None,
            "up_match": None,
            "down_match": None,
            "wl_range": wl_range,
            "wl_used": None,
            "reason": reason,
        }

    if not end > start:
        return unavailable(f"peak end {end:g} min is not after its start {start:g} min")
    if not start <= apex <= end:
        return unavailable(
            f"apex {apex:g} min lies outside the peak {start:g} to {end:g} min"
        )
    mask = quiet_channels(cube, wl_range)
    if not mask.any():
        return unavailable(
            f"no DAD wavelength inside {wl_range[0]:g} to {wl_range[1]:g} nm"
        )
    wl_used = (float(cube.wavelengths[mask].min()), float(cube.wavelengths[mask].max()))
    t_start, s_start = spectrum_at(cube, start)
    t_end, s_end = spectrum_at(cube, end)
    i0 = int(np.argmin(np.abs(cube.time - t_start)))
    i1 = int(np.argmin(np.abs(cube.time - t_end)))
    if i1 - i0 < 4:
        return unavailable("the peak spans fewer than five DAD scans")
    times = cube.time[i0 : i1 + 1]
    frac = (times - t_start) / (t_end - t_start)
    # (1-f)*s + f*e 는 f = 0, 1 에서 s, e 와 비트 단위로 같다. s + f*(e-s) 는 그렇지 않다.
    base = (1.0 - frac)[:, None] * s_start[None, :] + frac[:, None] * s_end[None, :]
    corr = (cube.absorbance[i0 : i1 + 1] - base)[:, mask]
    total = corr.sum(axis=1)
    ia = int(np.argmin(np.abs(times - apex)))
    half = total[ia] / 2.0
    if not half > 0:
        return unavailable("baseline-corrected apex absorbance is not positive")
    # 창 안은 대부분 피크라서 2 차 차분이 피크 곡률을 잰다. 잡음은 같은 채널의 런 전체에서 잰다.
    noise = _der_snr_noise(cube.absorbance[:, mask].sum(axis=1))
    if noise > 0 and total[ia] < MIN_PURITY_SNR * noise:
        return unavailable(
            f"apex is below {MIN_PURITY_SNR:g} times the noise (S/N {total[ia] / noise:.1f})"
        )

    def half_height(step: int) -> int | None:
        i = ia + step
        while 0 < i < total.size - 1 and total[i] > half:
            i += step
        if i in (0, total.size - 1):
            return None
        j = i - step
        if j != ia and abs(total[j] - half) < abs(total[i] - half):
            return j
        return i

    iu, idn = half_height(-1), half_height(1)
    if iu is None or idn is None:
        return unavailable(
            "the signal falls to half of the apex only at the edge of the peak window"
        )
    up_actual, up = float(times[iu]), corr[iu]
    apex_actual, apx = float(times[ia]), corr[ia]
    down_actual, down = float(times[idn]), corr[idn]

    def match(a: np.ndarray, b: np.ndarray) -> float | None:
        denom = float(a @ a) * float(b @ b)
        return 1000.0 * float(a @ b) ** 2 / denom if denom > 0 else None

    up_match, down_match = match(up, apx), match(down, apx)
    if up_match is None or down_match is None:
        return unavailable("a slope spectrum is all zero after baseline correction")
    return {
        "up_time": up_actual,
        "apex_time": apex_actual,
        "down_time": down_actual,
        "up_match": up_match,
        "down_match": down_match,
        "wl_range": wl_range,
        "wl_used": wl_used,
        "reason": None,
    }
