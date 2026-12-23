"""Build the chromafig sidecar binary and place it where the Tauri shell expects it.

Usage: python scripts/build_sidecar.py [--target <target-triple>]
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "packaging" / "chromafig-sidecar.spec"
DIST = ROOT / "dist-sidecar"
WORK = ROOT / "build" / "sidecar"
BINARIES = ROOT / "src-tauri" / "binaries"
NAME = "chromafig-sidecar"


def host_triple() -> str:
    out = subprocess.run(
        ["rustc", "-vV"], check=True, capture_output=True, text=True
    ).stdout
    for line in out.splitlines():
        if line.startswith("host:"):
            return line.split(":", 1)[1].strip()
    raise SystemExit("rustc -vV printed no host line")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", help="target triple (default: rustc host)")
    args = parser.parse_args()
    target = args.target or host_triple()
    suffix = ".exe" if "windows" in target else ""

    subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--distpath",
            str(DIST),
            "--workpath",
            str(WORK),
            str(SPEC),
        ],
        check=True,
        cwd=ROOT,
    )

    built = DIST / f"{NAME}{suffix}"
    BINARIES.mkdir(parents=True, exist_ok=True)
    dest = BINARIES / f"{NAME}-{target}{suffix}"
    shutil.copy2(built, dest)
    print(f"sidecar: {dest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
