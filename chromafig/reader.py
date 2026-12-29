"""ChemStation 시퀀스 폴더 리더.

입력은 ChemStation 이 남긴 시퀀스 폴더 하나다. 원본은 읽기만 한다.

- ``*.D/SAMPLE.XML`` : 샘플명(Name)과 조건(Description)
- ``*.D/acq.txt``    : 검출 파장과 취득 조건
- ``*.aia/*.cdf``    : 검출기 신호와 ChemStation 이 적분한 피크 표

``.cdf`` 와 ``.D`` 는 파일명 순서가 아니라 ``.cdf`` 의 전역 속성
``source_file_reference`` 로 맞춘다. 피크 값은 ChemStation 이 계산한 것을 그대로 쓴다.
"""

from __future__ import annotations

import os
import re
import warnings
from pathlib import Path

import numpy as np
from scipy.io import netcdf_file

from chromafig.models import Injection, Peak

_SECONDS_PER_MIN = 60.0
_WAVELENGTH_RE = re.compile(r"Yes\s+Signal\s+A\s+(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)")
_ACQ_PATTERNS = {
    "flow": r"^\s*Flow:\s+([\d.]+\s*mL/min)",
    "column_temperature": r"^\s*Temperature:\s+([\d.]+\s*\S*C)",
    "injection_volume": r"^\s*Injection Volume:\s+([\d.]+\s*\S*L)",
    "stoptime": r"^\s*Stoptime:\s+([\d.]+\s*min)",
}


def _read_sample_xml(path: str) -> str:
    """SAMPLE.XML 을 문자열로 읽는다.

    UTF-16 BOM 과 NUL 패딩이 있다. BOM 이 있으면 끝의 NUL 패딩을 걷어 내고 UTF-16 으로
    디코딩한다. NUL 을 먼저 지우고 읽으면 한글 샘플명이 깨지기 때문이다.
    BOM 이 없으면 NUL 바이트를 지우고 UTF-8 로 읽는다.
    """
    with open(path, "rb") as fh:
        raw = fh.read()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        body = raw.rstrip(b"\x00")
        if len(body) % 2:
            body += b"\x00"
        return body.decode("utf-16", errors="replace").replace("\x00", "")
    return raw.replace(b"\x00", b"").decode("utf-8", errors="replace").lstrip("\ufeff")


def _read_acq(path: str) -> str:
    with open(path, "rb") as fh:
        return fh.read().replace(b"\x00", b"").decode("latin-1")


def _tag(blob: str, tag: str) -> str:
    m = re.search(rf"<{tag}>([^<]*)</{tag}>", blob)
    return m.group(1).strip() if m else ""


def _vial(injection_id: str) -> str:
    """``006-P2-A11-S6.D`` 에서 ``P2-A11`` 을 꺼낸다."""
    m = re.match(r"^\d+-([^-]+-[^-]+)", injection_id)
    return m.group(1) if m else ""


def _order_key(injection_id: str) -> tuple[int, int, str]:
    m = re.match(r"^(\d+)", injection_id)
    if m:
        return (0, int(m.group(1)), injection_id)
    return (1, 0, injection_id)


def _attr_text(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return "" if value is None else str(value)


def _wavelength(acq_text: str) -> float | None:
    m = _WAVELENGTH_RE.search(acq_text)
    return float(m.group(1)) if m else None


def acq_signal(path: str) -> tuple[float, float] | None:
    """``acq.txt`` 의 Signal A (파장 nm, 밴드폭 nm). 적혀 있지 않으면 None 이다."""
    m = _WAVELENGTH_RE.search(_read_acq(path))
    return (float(m.group(1)), float(m.group(2))) if m else None


def _aia_dirs(seq_dir: str) -> list[Path]:
    return sorted(
        p for p in Path(seq_dir).iterdir() if p.suffix.lower() == ".aia" and p.is_dir()
    )


def _d_dirs(seq_dir: str) -> dict[str, str]:
    return {
        p.name: str(p)
        for p in Path(seq_dir).iterdir()
        if p.suffix.lower() == ".d" and p.is_dir()
    }


def _cdf_files(folders: list[Path]) -> list[str]:
    return sorted(
        str(p) for folder in folders for p in folder.iterdir()
        if p.suffix.lower() == ".cdf" and p.is_file()
    )


def _map_cdfs(seq_dir: str, d_ids: set[str]) -> tuple[dict[str, str], list[str]]:
    """``injection_id -> .cdf 경로`` 사전과 경고 목록을 돌려준다.

    대응은 ``source_file_reference`` 의 마지막 역슬래시 조각으로만 정한다.
    속성이 없거나 같은 주입을 가리키는 파일이 둘 이상이면 ValueError 로 멈춘다.
    """
    cdfs = _cdf_files(_aia_dirs(seq_dir))
    disk_ids: dict[str, str] = {}
    for name in sorted(d_ids):
        key = name.casefold()
        if key in disk_ids:
            raise ValueError(f"ambiguous injection_id: {disk_ids[key]}, {name}")
        disk_ids[key] = name
    by_id: dict[str, list[str]] = {}
    missing_attr: list[str] = []
    for path in cdfs:
        with netcdf_file(path, "r", mmap=False) as f:
            ref = _attr_text(f._attributes.get("source_file_reference"))
        ref = ref.strip().rstrip("\\/")
        if not ref:
            missing_attr.append(path)
            continue
        name = ref.split("\\")[-1].split("/")[-1]
        by_id.setdefault(disk_ids.get(name.casefold(), name), []).append(path)

    if missing_attr:
        raise ValueError(
            "source_file_reference attribute is missing in: " + ", ".join(missing_attr)
        )
    dups = {k: v for k, v in by_id.items() if len(v) > 1}
    if dups:
        detail = "; ".join(f"{k}: {', '.join(v)}" for k, v in sorted(dups.items()))
        raise ValueError(f"several .cdf files map to the same injection_id: {detail}")

    mapping: dict[str, str] = {}
    notes: list[str] = []
    for inj_id, paths in sorted(by_id.items()):
        if inj_id not in d_ids:
            notes.append(
                f"{paths[0]} points to {inj_id}, which does not exist in {seq_dir}; skipped"
            )
            continue
        mapping[inj_id] = paths[0]
    return mapping, notes


def _require_aia(seq_dir: str) -> None:
    if not _aia_dirs(seq_dir):
        raise FileNotFoundError(
            f"AIA export is missing in {seq_dir}: no *.aia directory found. "
            "Export the sequence from ChemStation as AIA and pass the sequence "
            "folder that contains the *.aia directory."
        )


def _codes(values: np.ndarray) -> list[str]:
    """피크마다 문자 배열로 저장된 검출 코드('B', 'V')를 문자열로 바꾼다."""
    rows = np.asarray(values)
    if rows.ndim == 1:
        rows = rows[:, None]
    return [b"".join(row).decode("latin-1").strip("\x00 ") for row in rows]


def _read_cdf(path: str) -> tuple[np.ndarray, np.ndarray, list[Peak], dict[str, str]]:
    """신호와 피크 표를 읽는다. 시간 변수는 초 단위라 분으로 바꾼다."""
    with netcdf_file(path, "r", mmap=False) as f:
        v = f.variables
        attrs = {k: _attr_text(val) for k, val in f._attributes.items()}
        signal = np.array(v["ordinate_values"][:], dtype=float)
        step = float(v["actual_sampling_interval"].getValue())
        delay = (
            float(v["actual_delay_time"].getValue())
            if "actual_delay_time" in v
            else 0.0
        )
        time = (delay + np.arange(signal.size) * step) / _SECONDS_PER_MIN

        peaks: list[Peak] = []
        if "peak_area" in v:
            area = np.array(v["peak_area"][:], dtype=float)
            cols = {
                name: np.array(v[name][:], dtype=float)
                for name in (
                    "peak_retention_time",
                    "peak_start_time",
                    "peak_end_time",
                    "peak_width",
                    "peak_height",
                    "peak_asymmetry",
                )
            }
            baseline = {
                name: np.array(v[name][:], dtype=float)
                for name in (
                    "baseline_start_time",
                    "baseline_start_value",
                    "baseline_stop_time",
                    "baseline_stop_value",
                )
                if name in v
            }

            codes = [
                _codes(v[name][:])
                for name in ("peak_start_detection_code", "peak_stop_detection_code")
                if name in v
            ]

            def _peak_type(i: int) -> str | None:
                if len(codes) != 2 or not codes[0][i] or not codes[1][i]:
                    return None
                return codes[0][i] + codes[1][i]

            def _baseline(name: str, i: int, scale: float = 1.0) -> float | None:
                col = baseline.get(name)
                return None if col is None else float(col[i]) / scale

            for i in range(area.size):
                if not area[i] > 0:
                    continue
                peaks.append(
                    Peak(
                        index=i + 1,
                        rt=float(cols["peak_retention_time"][i]) / _SECONDS_PER_MIN,
                        start=float(cols["peak_start_time"][i]) / _SECONDS_PER_MIN,
                        end=float(cols["peak_end_time"][i]) / _SECONDS_PER_MIN,
                        width=float(cols["peak_width"][i]) / _SECONDS_PER_MIN,
                        area=float(area[i]),
                        height=float(cols["peak_height"][i]),
                        symmetry=float(cols["peak_asymmetry"][i]),
                        baseline_start_time=_baseline(
                            "baseline_start_time", i, _SECONDS_PER_MIN
                        ),
                        baseline_start_value=_baseline("baseline_start_value", i),
                        baseline_stop_time=_baseline(
                            "baseline_stop_time", i, _SECONDS_PER_MIN
                        ),
                        baseline_stop_value=_baseline("baseline_stop_value", i),
                        peak_type=_peak_type(i),
                    )
                )
    return time, signal, peaks, attrs


def read_sequence(seq_dir: str) -> list[Injection]:
    """시퀀스 폴더를 읽어 주입 번호 순서로 돌려준다.

    대응 ``.cdf`` 가 없는 ``.D`` 도 빈 신호와 빈 피크 목록으로 남긴다.
    없는 ``.D`` 를 가리키는 ``.cdf`` 는 건너뛰고 ``warnings.warn`` 으로 알린다.
    """
    seq_dir = os.path.abspath(os.path.expanduser(seq_dir))
    if not os.path.isdir(seq_dir):
        raise FileNotFoundError(f"sequence folder does not exist: {seq_dir}")
    _require_aia(seq_dir)

    d_dirs = _d_dirs(seq_dir)
    mapping, notes = _map_cdfs(seq_dir, set(d_dirs))
    for note in notes:
        warnings.warn(note, stacklevel=2)

    injections: list[Injection] = []
    for inj_id, d_path in d_dirs.items():
        sample_name = description = ""
        sx = os.path.join(d_path, "SAMPLE.XML")
        if os.path.isfile(sx):
            blob = _read_sample_xml(sx)
            sample_name = _tag(blob, "Name")
            description = _tag(blob, "Description")

        acq = os.path.join(d_path, "acq.txt")
        wavelength = _wavelength(_read_acq(acq)) if os.path.isfile(acq) else None

        time = np.empty(0, dtype=float)
        signal = np.empty(0, dtype=float)
        peaks: list[Peak] = []
        attrs: dict[str, str] = {}
        cdf = mapping.get(inj_id)
        if cdf is not None:
            time, signal, peaks, attrs = _read_cdf(cdf)

        injections.append(
            Injection(
                injection_id=inj_id,
                vial=_vial(inj_id),
                sample_name=sample_name,
                condition="",
                injected_at=attrs.get("HP_injection_time", ""),
                detector=attrs.get("detector_name", ""),
                wavelength_nm=wavelength,
                time=time,
                signal=signal,
                peaks=peaks,
                description=description,
            )
        )

    distinct = sorted(
        {i.wavelength_nm for i in injections if i.wavelength_nm is not None}
    )
    if len(distinct) > 1:
        raise ValueError(
            "injections disagree on detection wavelength "
            f"({', '.join(f'{w:g} nm' for w in distinct)}); "
            "only a single wavelength per sequence is supported"
        )

    injections.sort(key=lambda inj: _order_key(inj.injection_id))
    return injections


def acquisition_summary(seq_dir: str) -> dict[str, str | list[str]]:
    """``acq.txt`` 에서 사람이 읽을 취득 조건을 뽑는다.

    키는 flow, column_temperature, injection_volume, stoptime, wavelength, warnings 다.
    값을 못 찾으면 빈 문자열이다. 주입마다 값이 다르면 첫 주입 값을 쓰고 warnings 에 적는다.
    """
    seq_dir = os.path.abspath(os.path.expanduser(seq_dir))
    keys = [*_ACQ_PATTERNS, "wavelength"]
    out: dict[str, str | list[str]] = {k: "" for k in keys}
    notes: list[str] = []

    d_dirs = _d_dirs(seq_dir)
    seen: dict[str, list[str]] = {k: [] for k in keys}
    for inj_id in sorted(d_dirs, key=_order_key):
        acq = os.path.join(d_dirs[inj_id], "acq.txt")
        if not os.path.isfile(acq):
            notes.append(f"acq.txt is missing in {inj_id}")
            continue
        text = _read_acq(acq)
        values: dict[str, str] = {}
        for key, pat in _ACQ_PATTERNS.items():
            m = re.search(pat, text, re.MULTILINE)
            values[key] = re.sub(r"\s+", " ", m.group(1).strip()) if m else ""
        wl = _wavelength(text)
        values["wavelength"] = f"{wl:g} nm" if wl is not None else ""
        for key, val in values.items():
            if val and val not in seen[key]:
                seen[key].append(val)

    for key in keys:
        if seen[key]:
            out[key] = seen[key][0]
        if len(seen[key]) > 1:
            notes.append(f"{key} differs between injections: {', '.join(seen[key])}")

    if _aia_dirs(seq_dir):
        _, map_notes = _map_cdfs(seq_dir, set(d_dirs))
        notes.extend(map_notes)
    else:
        notes.append(f"AIA export is missing in {seq_dir}")

    out["warnings"] = notes
    return out
