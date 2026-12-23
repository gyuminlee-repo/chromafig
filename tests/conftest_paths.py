"""기준 시퀀스 경로 helper. 값이 없으면 호출한 시험이 건너뛴다."""

import os


def reference_sequence():
    return os.environ.get("CHROMAFIG_REF_SEQUENCE")


def _numbers(name, kind):
    raw = os.environ.get(name)
    if not raw:
        return None
    return tuple(kind(v) for v in raw.split(","))


def reference_window():
    """CHROMAFIG_REF_WINDOW="lo,hi" (분). 통합 시험이 고를 피크 구간."""
    return _numbers("CHROMAFIG_REF_WINDOW", float)


def reference_counts():
    """CHROMAFIG_REF_COUNTS="주입 수,피크 수". 주면 그 값과 정확히 비교한다."""
    return _numbers("CHROMAFIG_REF_COUNTS", int)
