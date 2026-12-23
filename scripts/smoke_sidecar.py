"""Smoke-test the built chromafig sidecar without a sequence folder."""

from __future__ import annotations

import glob
import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path
from typing import BinaryIO
from urllib.error import URLError
from urllib.request import urlopen


HANDSHAKE_PREFIX = "CHROMAFIG_URL "
START_TIMEOUT = 120.0
EXIT_TIMEOUT = 20.0


def fail(message: str) -> int:
    sys.stderr.write(f"smoke_sidecar: {message}\n")
    return 1


def find_binary() -> Path:
    root = Path(__file__).resolve().parent.parent
    matches = sorted(
        Path(path)
        for path in glob.glob(
            str(root / "src-tauri" / "binaries" / "chromafig-sidecar-*")
        )
        if Path(path).is_file()
    )
    if not matches:
        raise FileNotFoundError(
            "no chromafig-sidecar-* binary found in src-tauri/binaries"
        )
    if len(matches) > 1:
        names = ", ".join(path.name for path in matches)
        raise RuntimeError(f"multiple sidecar binaries found: {names}")
    return matches[0]


def read_first_line(
    stream: BinaryIO, output: queue.Queue[bytes | BaseException]
) -> None:
    try:
        line = stream.readline()
    except BaseException as exc:  # pass the reader failure to the main thread
        output.put(exc)
    else:
        output.put(line)


def stop_process(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def main() -> int:
    process: subprocess.Popen[bytes] | None = None
    try:
        binary = find_binary()
        process = subprocess.Popen(
            [os.fspath(binary), "--sidecar"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert process.stdout is not None
        line_queue: queue.Queue[bytes | BaseException] = queue.Queue()
        reader = threading.Thread(
            target=read_first_line,
            args=(process.stdout, line_queue),
            name="sidecar-handshake-reader",
            daemon=True,
        )
        reader.start()
        try:
            result = line_queue.get(timeout=START_TIMEOUT)
        except queue.Empty:
            return fail("sidecar did not print its URL within 120 seconds")
        if isinstance(result, BaseException):
            return fail(f"could not read sidecar output: {result}")
        if not result:
            assert process.stderr is not None
            details = process.stderr.read().decode(errors="replace").strip()
            suffix = f": {details}" if details else ""
            return fail(f"sidecar exited before printing its URL{suffix}")
        line = result.decode(errors="replace").rstrip("\r\n")
        if not line.startswith(HANDSHAKE_PREFIX):
            return fail(f"unexpected sidecar handshake: {line!r}")
        url = line[len(HANDSHAKE_PREFIX) :].strip()
        if not url.startswith("http://127.0.0.1:") or not url.endswith("/"):
            return fail(f"invalid sidecar URL: {url!r}")

        try:
            with urlopen(f"{url}api/injections", timeout=20) as response:
                payload = json.load(response)
        except (OSError, URLError, json.JSONDecodeError) as exc:
            return fail(f"GET {url}api/injections failed: {exc}")
        if not isinstance(payload, dict) or payload.get("open") is not False:
            return fail(
                f"GET {url}api/injections returned unexpected JSON: {payload!r}"
            )

        assert process.stdin is not None
        process.stdin.close()
        try:
            exit_code = process.wait(timeout=EXIT_TIMEOUT)
        except subprocess.TimeoutExpired:
            return fail("sidecar did not exit within 20 seconds after stdin closed")
        if exit_code != 0:
            return fail(f"sidecar exited with code {exit_code}")
        sys.stdout.write(f"smoke_sidecar: passed ({binary.name})\n")
        return 0
    except (FileNotFoundError, RuntimeError, OSError) as exc:
        return fail(str(exc))
    finally:
        if process is not None:
            stop_process(process)


if __name__ == "__main__":
    raise SystemExit(main())
