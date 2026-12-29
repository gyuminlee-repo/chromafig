from __future__ import annotations

import http.client
import json
import re
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from pathlib import Path

from chromafig import cli
from chromafig.cli import HANDSHAKE_PREFIX
from scripts import smoke_sidecar

ROOT = Path(__file__).resolve().parent.parent

# The child runs the real sidecar entry point with one export replaced by a slow (or
# never-ending) stand-in that writes its file only at the end, like a large export.
CHILD = r"""
import sys, threading, time
from pathlib import Path
import chromafig.cli as cli
from chromafig.webui import server

mode, out = sys.argv[1], Path(sys.argv[2])

def export(self, body):
    print("EXPORT_STARTED", flush=True)
    if mode == "stuck":
        threading.Event().wait()
    time.sleep(1.5)
    path = out / "export.csv"
    path.write_text("complete\n", encoding="utf-8")
    return str(path)

def open_sequence(self, path):
    print("OPENING", flush=True)
    self.error = None

server.AppState.window_export = export
server.AppState.open = open_sequence
if mode == "stuck":
    cli.DRAIN_TIMEOUT = 1.0
raise SystemExit(cli.main(["--sidecar"] + sys.argv[3:]))
"""


class SidecarChild:
    def __init__(self, mode: str, *extra: str) -> None:
        self.dir = tempfile.TemporaryDirectory()
        self.proc = subprocess.Popen(
            [sys.executable, "-c", CHILD, mode, self.dir.name, *extra],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def line(self, timeout: float = 30) -> str:
        stdout = self.proc.stdout
        assert stdout is not None
        box: list[str] = []
        reader = threading.Thread(
            target=lambda: box.append(stdout.readline().strip()), daemon=True
        )
        reader.start()
        reader.join(timeout)
        if not box:
            raise AssertionError(f"no line from the sidecar within {timeout}s")
        return box[0]

    def url(self) -> str:
        prefix, url = self.line().split(" ", 1)
        assert prefix == HANDSHAKE_PREFIX, prefix
        return url

    def quit(self) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write("quit\n")
        self.proc.stdin.flush()

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()
        for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            if stream is not None:
                stream.close()
        self.dir.cleanup()


def post_export(url: str, result: dict) -> None:
    request = urllib.request.Request(
        f"{url}api/window-export",
        data=b"{}",
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            result["status"] = response.status
            result["body"] = json.load(response)
    except (urllib.error.URLError, OSError) as exc:
        result["error"] = exc


class ShutdownDuringExportTests(unittest.TestCase):
    def test_idle_connection_does_not_delay_quit_after_completed_get(self) -> None:
        child = SidecarChild("slow")
        try:
            url = child.url()
            host = urllib.parse.urlsplit(url).netloc
            with closing(http.client.HTTPConnection(host, timeout=5)) as idle:
                idle.connect()
                with urllib.request.urlopen(url, timeout=5) as response:
                    self.assertEqual(response.status, 200)
                    self.assertTrue(response.read())
                child.quit()
                self.assertEqual(child.proc.wait(timeout=5), 0)
        finally:
            child.close()

    def test_preconnected_client_cannot_start_export_after_drain(self) -> None:
        with cli.create_server() as server:
            host = urllib.parse.urlsplit(server.url).netloc
            with closing(http.client.HTTPConnection(host, timeout=5)) as conn:
                conn.connect()
                server.handle_request()  # Accept before drain, dispatch only afterwards.
                revision = server.state.revision
                server.drain(0)
                conn.request(
                    "POST", "/api/window-export", b"{}",
                    {"Content-Type": "application/json"},
                )
                with conn.getresponse() as response:
                    self.assertEqual(response.status, 503)
                self.assertEqual(server.state.revision, revision)

    def test_quit_waits_for_the_running_export_to_finish(self):
        child = SidecarChild("slow")
        try:
            url = child.url()
            result: dict = {}
            request = threading.Thread(target=post_export, args=(url, result))
            request.start()
            self.assertEqual(child.line(), "EXPORT_STARTED")
            child.quit()
            self.assertEqual(child.proc.wait(timeout=20), 0)
            request.join(timeout=20)
            self.assertNotIn("error", result)
            self.assertEqual(result.get("status"), 200)
            written = Path(child.dir.name) / "export.csv"
            self.assertEqual(result["body"]["files"], [str(written)])
            self.assertEqual(written.read_text(encoding="utf-8"), "complete\n")
        finally:
            child.close()

    def test_a_stuck_request_is_given_up_after_the_drain_limit(self):
        child = SidecarChild("stuck")
        try:
            url = child.url()
            idle = http.client.HTTPConnection(urllib.parse.urlsplit(url).netloc, timeout=5)
            self.addCleanup(idle.close)
            idle.connect()
            request = threading.Thread(
                target=post_export, args=(url, {}), daemon=True
            )
            request.start()
            self.assertEqual(child.line(), "EXPORT_STARTED")
            child.quit()
            self.assertEqual(child.proc.wait(timeout=20), 0)
            assert child.proc.stderr is not None
            self.assertIn("1 request(s) still running", child.proc.stderr.read())
        finally:
            child.close()

    def test_idle_sidecar_stops_without_waiting(self):
        child = SidecarChild("slow")
        try:
            child.url()
            child.quit()
            self.assertEqual(child.proc.wait(timeout=5), 0)
        finally:
            child.close()


class StartupOrderTests(unittest.TestCase):
    def test_handshake_comes_before_the_initial_sequence_is_opened(self):
        child = SidecarChild("slow", "some/sequence")
        try:
            child.url()
            self.assertEqual(child.line(), "OPENING")
            child.quit()
            self.assertEqual(child.proc.wait(timeout=10), 0)
        finally:
            child.close()


def _rust_seconds(name: str) -> int:
    source = (ROOT / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
    match = re.search(
        rf"const {name}: Duration = Duration::from_secs\((\d+)\);", source
    )
    assert match, name
    return int(match.group(1))


class HostTimeoutContractTests(unittest.TestCase):
    def test_host_waits_longer_than_the_sidecar_drains(self):
        self.assertGreater(_rust_seconds("SHUTDOWN_TIMEOUT"), cli.DRAIN_TIMEOUT)

    def test_host_and_smoke_test_allow_the_same_start_up_time(self):
        self.assertEqual(_rust_seconds("STARTUP_TIMEOUT"), smoke_sidecar.START_TIMEOUT)


if __name__ == "__main__":
    unittest.main()
