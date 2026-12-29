"""편집 내용을 chromafig.json 세션 파일로 저장하고 복원한다.

원본 .D 와 .cdf 는 읽기만 한다. 다시 열 때 입력의 크기나 수정 시각이 바뀌었으면
stale_inputs 에 그 경로를 담아 돌려주고 계속할지는 호출한 쪽이 정한다.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from chromafig import __version__, reader

SCHEMA_VERSION = 1


def fingerprint(path: str | os.PathLike) -> dict:
    """입력 1 개의 path, size, mtime(ns 정수).

    .D 는 폴더라 폴더 자체의 mtime 은 안쪽 파일이 바뀌어도 변하지 않는다.
    그래서 폴더는 안쪽 파일 크기의 합과 가장 최근 mtime 을 쓴다.
    """
    p = Path(path)
    if p.is_dir():
        size = 0
        mtime = p.stat().st_mtime_ns
        for child in p.rglob("*"):
            if child.is_file():
                st = child.stat()
                size += st.st_size
                mtime = max(mtime, st.st_mtime_ns)
    else:
        st = p.stat()
        size, mtime = st.st_size, st.st_mtime_ns
    return {"path": str(p), "size": size, "mtime": mtime}


def scan_inputs(source_path: str | os.PathLike) -> list[dict]:
    """리더와 같은 주입 및 AIA 파일을 기록한다. AIA가 없으면 루트의 CDF를 쓴다."""
    root = Path(source_path).expanduser()
    if not root.is_dir():
        return []
    folders = reader._aia_dirs(str(root)) or [root]
    found = [*reader._d_dirs(str(root)).values(), *reader._cdf_files(folders)]
    return [fingerprint(p) for p in sorted(found)]


def save(path: str | os.PathLike, payload: dict) -> None:
    """payload 를 path 에 쓴다. schema_version, tool_version, saved_at(UTC) 은 여기서 찍는다."""
    data = {k: v for k, v in payload.items() if k != "stale_inputs"}
    data["schema_version"] = SCHEMA_VERSION
    data["tool_version"] = __version__
    data["saved_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    target = Path(path)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)


def load(path: str | os.PathLike) -> dict:
    """세션을 읽고 stale_inputs 를 붙여 돌려준다.

    schema_version 이 지원 버전보다 높으면 ValueError 를 낸다. saved_at 이 없는 옛 파일은
    파일 수정 시각을 saved_at 으로 채운다.
    """
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("session file is not a JSON object")
    if not isinstance(data.get("saved_at"), str):
        mtime = Path(path).stat().st_mtime
        data["saved_at"] = datetime.fromtimestamp(mtime, timezone.utc).isoformat(
            timespec="seconds"
        )
    version = data.get("schema_version")
    if not isinstance(version, int):
        raise ValueError(f"session file has no integer schema_version: {version!r}")
    if version > SCHEMA_VERSION:
        raise ValueError(
            f"session schema_version {version} is newer than supported {SCHEMA_VERSION}"
        )
    stale: list[str] = []
    for entry in data.get("inputs", []):
        p = Path(entry["path"])
        if not p.exists():
            stale.append(entry["path"])
            continue
        now = fingerprint(p)
        if now["size"] != entry["size"] or now["mtime"] != entry["mtime"]:
            stale.append(entry["path"])
    data["stale_inputs"] = stale
    return data
