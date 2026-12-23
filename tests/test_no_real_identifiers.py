from __future__ import annotations

import subprocess
import unittest
from pathlib import Path


FORBIDDEN = (
    "26" + "1222",
    "K" + "HU",
    "pop" + "uli",
    "KR" + "IBB",
    "ME_" + "Trp",
    "LS_" + "Trp",
    "P2" + "-A6",
    "/mnt" + "/d",
    "D:" + r"\_workspace",
    "/home" + "/gml",
)


class TrackedTextSafetyTest(unittest.TestCase):
    def test_tracked_text_has_no_private_identifiers(self) -> None:
        root = Path(__file__).resolve().parents[1]
        listed = subprocess.run(
            ["/usr/bin/git", "-C", str(root), "ls-files", "-z"],
            check=True,
            capture_output=True,
        ).stdout.split(b"\0")
        violations: list[str] = []
        current = Path(__file__).relative_to(root).as_posix()
        for raw in listed:
            if not raw:
                continue
            relative = raw.decode()
            if relative == current:
                continue
            path = root / relative
            data = path.read_bytes()
            if b"\0" in data:
                continue
            text = data.decode("utf-8", errors="replace")
            for pattern in FORBIDDEN:
                if pattern in text:
                    violations.append(f"{relative}: {pattern}")
        self.assertEqual(violations, [])


if __name__ == "__main__":
    unittest.main()
