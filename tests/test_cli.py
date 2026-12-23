from __future__ import annotations

import json
import subprocess
import sys
import threading
import unittest
import urllib.request

from chromafig.cli import HANDSHAKE_PREFIX, build_parser


class ParseArgsTests(unittest.TestCase):
    def test_defaults(self):
        args = build_parser().parse_args([])
        self.assertEqual(args.port, 0)
        self.assertFalse(args.no_browser)
        self.assertFalse(args.sidecar)
        self.assertIsNone(args.sequence)

    def test_flags(self):
        args = build_parser().parse_args(
            ["--port", "8123", "--no-browser", "--sidecar", "some/folder"]
        )
        self.assertEqual(args.port, 8123)
        self.assertTrue(args.no_browser)
        self.assertTrue(args.sidecar)
        self.assertEqual(args.sequence, "some/folder")


class SidecarProcessTests(unittest.TestCase):
    def test_handshake_serves_and_exits_on_stdin_eof(self):
        proc = subprocess.Popen(
            [sys.executable, "-m", "chromafig.cli", "--sidecar"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        assert proc.stdin is not None and proc.stdout is not None
        try:
            line = _read_line(proc, timeout=30)
            prefix, url = line.split(" ", 1)
            self.assertEqual(prefix, HANDSHAKE_PREFIX)
            with urllib.request.urlopen(f"{url}api/injections", timeout=10) as resp:
                body = json.load(resp)
            self.assertIsInstance(body, dict)
            proc.stdin.close()
            self.assertEqual(proc.wait(timeout=10), 0)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            proc.stdout.close()


class SidecarQuitLineTests(unittest.TestCase):
    def test_quit_line_stops_the_sidecar_while_stdin_stays_open(self):
        proc = subprocess.Popen(
            [sys.executable, "-m", "chromafig.cli", "--sidecar"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        assert proc.stdin is not None and proc.stdout is not None
        try:
            _read_line(proc, timeout=30)
            proc.stdin.write("quit\n")
            proc.stdin.flush()
            self.assertEqual(proc.wait(timeout=10), 0)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            proc.stdin.close()
            proc.stdout.close()


def _read_line(proc: subprocess.Popen, timeout: float) -> str:
    stdout = proc.stdout
    assert stdout is not None
    box: list[str] = []
    reader = threading.Thread(
        target=lambda: box.append(stdout.readline().strip()), daemon=True
    )
    reader.start()
    reader.join(timeout)
    if not box:
        raise AssertionError(f"no handshake line within {timeout}s")
    return box[0]


if __name__ == "__main__":
    unittest.main()
