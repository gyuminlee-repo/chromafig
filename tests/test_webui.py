from __future__ import annotations

import csv
import http.client
import json
import os
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from unittest import mock

from chromafig import cli, session
from chromafig.webui import server as server_module
from chromafig.webui.server import STATIC_DIR, ChromafigServer, create_server
from tests.conftest_paths import reference_sequence
from tests.test_reader import _write_cdf, _write_d

SIGNAL_POINTS = 900
IDS = ("001-P1-A1-S1.D", "002-P1-A2-S2.D", "003-P1-A3-S3.D", "004-P1-A4-S4.D")
# Baseline of the first injection's peak, in seconds and mAU as the AIA file stores it.
BASELINE_SEC = (115.0, 0.1, 125.0, 0.3)


def _reference_id(server: ChromafigServer) -> str:
    return server.state.injections[0].injection_id


def _peak(rt_sec, area):
    start, end, width = rt_sec - 5.0, rt_sec + 5.0, 3.0
    return (rt_sec, start, end, width, area, area / 10.0, 1.05)


def build_sequence(root: str) -> str:
    seq = os.path.join(root, "SEQ demo")
    aia = os.path.join(seq, "SEQ.aia")
    os.makedirs(aia)
    _write_d(seq, "001-P1-A1-S1.D", "S1", "trp 0")
    _write_d(seq, "002-P1-A2-S2.D", "S2", "trp 0")
    _write_d(seq, "003-P1-A3-S3.D", "S3", "trp 5")
    _write_d(seq, "004-P1-A4-S4.D", "S4", "")
    for i, (d_name, rt_sec, area) in enumerate(
        (
            ("001-P1-A1-S1.D", 120.0, 100.0),
            ("002-P1-A2-S2.D", 121.0, 120.0),
            ("003-P1-A3-S3.D", 240.0, 80.0),
            ("004-P1-A4-S4.D", 119.0, 90.0),
        ),
        start=1,
    ):
        _write_cdf(
            os.path.join(aia, f"SIGNAL{i:02d}.cdf"),
            d_name,
            [_peak(rt_sec, area)],
            n_points=SIGNAL_POINTS,
            baselines_sec=[BASELINE_SEC] if i == 1 else None,
        )
    return seq


def _start(server) -> threading.Thread:
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return thread


def _stop(server, thread: threading.Thread) -> None:
    server.shutdown()
    server.server_close()
    thread.join(timeout=10)


class _Client(unittest.TestCase):
    """JSON helpers against self.server; holds no tests of its own."""

    server: ChromafigServer

    def request(self, method: str, path: str, body: dict | None = None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            self.server.url.rstrip("/") + path, data=data, method=method
        )
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, resp.headers.get("Content-Type"), resp.read()
        except urllib.error.HTTPError as err:
            with err:
                return err.code, err.headers.get("Content-Type"), err.read()

    def call(self, method: str, path: str, body: dict | None = None, expect: int = 200):
        status, ctype, raw = self.request(method, path, body)
        self.assertEqual(status, expect, raw[:500])
        self.assertTrue((ctype or "").startswith("application/json"), ctype)
        return json.loads(raw.decode("utf-8"))


class ServerCase(_Client):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="chromafig_webui_")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.seq = build_sequence(self.tmp)
        self.server = create_server()
        self.addCleanup(_stop, self.server, _start(self.server))

    def open_and_define(self) -> dict:
        self.call("POST", "/api/open", {"path": self.seq})
        return self.call(
            "POST",
            "/api/peaks",
            {"definitions": [{"name": "Peak A", "lo": 1.9, "hi": 2.1}]},
        )


class WebUiApiTest(ServerCase):
    def test_binds_to_loopback_only(self) -> None:
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        self.assertNotEqual(self.server.server_address[1], 0)

    def test_cross_site_requests_are_refused(self) -> None:
        port = self.server.server_address[1]

        def raw(method: str, path: str, headers: dict, body: dict | None = None) -> int:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
            try:
                data = json.dumps(body).encode("utf-8") if body is not None else None
                conn.request(method, path, body=data, headers=headers)
                resp = conn.getresponse()
                resp.read()
                return resp.status
            finally:
                conn.close()

        as_json = {"Content-Type": "application/json"}
        opened = {"path": self.seq}
        self.assertEqual(
            raw(
                "POST",
                "/api/open",
                {**as_json, "Origin": "http://evil.example"},
                opened,
            ),
            403,
        )
        self.assertEqual(
            raw("POST", "/api/open", {"Content-Type": "text/plain"}, opened), 415
        )
        self.assertEqual(
            raw(
                "POST", "/api/open", {**as_json, "Host": f"evil.example:{port}"}, opened
            ),
            403,
        )
        self.assertEqual(
            raw("GET", "/api/injections", {"Host": f"evil.example:{port}"}), 403
        )
        self.assertEqual(
            raw(
                "POST",
                "/api/open",
                {**as_json, "Origin": f"http://127.0.0.1:{port}"},
                opened,
            ),
            200,
        )

    def test_page_and_assets_are_served(self) -> None:
        for path, kind in (
            ("/", "text/html"),
            ("/app.js", "text/javascript"),
            ("/style.css", "text/css"),
            ("/vendor/uplot/uPlot.iife.min.js", "text/javascript"),
            ("/vendor/uplot/uPlot.min.css", "text/css"),
        ):
            status, ctype, body = self.request("GET", path)
            self.assertEqual(status, 200, path)
            self.assertTrue((ctype or "").startswith(kind), ctype)
            self.assertGreater(len(body), 0)

    def test_vendored_uplot_matches_version_file(self) -> None:
        vendor = STATIC_DIR / "vendor" / "uplot"
        version = (vendor / "VERSION").read_text(encoding="utf-8").strip()
        banner = (vendor / "uPlot.iife.min.js").read_text(encoding="utf-8")[:200]
        self.assertIn(f"(v{version})", banner)
        self.assertIn("MIT", (vendor / "LICENSE").read_text(encoding="utf-8"))
        page = self.request("GET", "/")[2].decode("utf-8")
        self.assertIn('src="/vendor/uplot/uPlot.iife.min.js"', page)
        self.assertIn('href="/vendor/uplot/uPlot.min.css"', page)

    def test_every_plot_is_made_by_make_plot(self) -> None:
        # makePlot turns the uPlot legend off; a plot made with new uPlot elsewhere would draw
        # its legend under the plot and list the trace names a second time.
        source = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
        self.assertEqual(source.count("new uPlot("), 1)
        self.assertIn(
            "function makePlot(opts, data, holder) {\n"
            "  return new uPlot({ ...opts, legend: { show: false } }, data, holder);",
            source,
        )

    def test_open_then_injections_returns_rows(self) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        snap = self.call("GET", "/api/injections")
        rows = snap["injections"]
        self.assertEqual(
            [r["injection_id"] for r in rows],
            ["001-P1-A1-S1.D", "002-P1-A2-S2.D", "003-P1-A3-S3.D", "004-P1-A4-S4.D"],
        )
        self.assertEqual([r["order"] for r in rows], [1, 2, 3, 4])
        first = rows[0]
        self.assertEqual(first["vial"], "P1-A1")
        self.assertEqual(first["sample_name"], "S1")
        self.assertEqual(first["description"], "trp 0")
        self.assertEqual(first["condition"], "")
        self.assertEqual(first["role"], "sample")
        self.assertIs(first["include"], True)
        self.assertEqual(snap["unassigned"], 4)
        self.assertEqual(snap["acquisition"]["wavelength"], "280 nm")
        self.assertEqual(
            snap["default_output_dir"],
            os.path.join(os.path.dirname(self.seq), "chromafig_out", "SEQ demo"),
        )

    def test_edit_changes_returned_fields(self) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        self.call(
            "POST",
            "/api/edit",
            {
                "injection_id": "002-P1-A2-S2.D",
                "field": "sample_name",
                "value": "트립토판 0 mM",
            },
        )
        self.call(
            "POST",
            "/api/edit",
            {"injection_id": "003-P1-A3-S3.D", "field": "include", "value": False},
        )
        rows = {
            r["injection_id"]: r
            for r in self.call("GET", "/api/injections")["injections"]
        }
        self.assertEqual(rows["002-P1-A2-S2.D"]["sample_name"], "트립토판 0 mM")
        self.assertIs(rows["003-P1-A3-S3.D"]["include"], False)

        err = self.call(
            "POST",
            "/api/edit",
            {"injection_id": "002-P1-A2-S2.D", "field": "injection_id", "value": "x"},
            expect=400,
        )
        self.assertIn("not editable", err["error"])

    def test_peak_definition_counts_and_figures(self) -> None:
        snap = self.open_and_define()
        (report,) = snap["definitions"]
        self.assertEqual(
            (report["included"], report["detected"], report["not_detected"]), (4, 3, 1)
        )

        for kind in ("chromatogram", "quant"):
            query = urllib.parse.urlencode({"kind": kind, "peak": "Peak A"})
            status, ctype, body = self.request("GET", f"/api/figure?{query}")
            self.assertEqual(status, 200, body[:500])
            self.assertEqual(ctype, "image/svg+xml")
            self.assertIn(b"<svg", body)

        err = self.call("GET", "/api/figure?kind=chromatogram&peak=nope", expect=404)
        self.assertIn("nope", err["error"])

    def test_invalid_peak_definitions_are_rejected(self) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        for definitions, needle in (
            ([{"name": "Peak A", "lo": 2.1, "hi": 1.9}], "hi > lo"),
            (
                [{"name": "A", "lo": 1, "hi": 2}, {"name": "A", "lo": 3, "hi": 4}],
                "used twice",
            ),
            ([{"name": "a/b", "lo": 1, "hi": 2}], "file name"),
        ):
            err = self.call(
                "POST", "/api/peaks", {"definitions": definitions}, expect=400
            )
            self.assertIn(needle, err["error"])

    def test_save_writes_expected_files(self) -> None:
        self.open_and_define()
        self.call(
            "POST",
            "/api/edit",
            {
                "injection_id": "001-P1-A1-S1.D",
                "field": "condition",
                "value": "trp 0 edited",
            },
        )
        out = os.path.join(self.tmp, "out")
        files = self.call("POST", "/api/save", {"output_dir": out})["files"]

        expected = {
            "Peak A_chromatogram.svg",
            "Peak A_chromatogram.png",
            "Peak A_quant.svg",
            "Peak A_quant.png",
            "Peak A_prism.csv",
            "peaks.csv",
            "summary.csv",
            "chromafig.json",
        }
        self.assertEqual({os.path.basename(p) for p in files}, expected)
        self.assertEqual(set(os.listdir(out)), expected)
        for path in files:
            self.assertTrue(os.path.isabs(path))
            self.assertGreater(os.path.getsize(path), 0)

        with open(
            os.path.join(out, "peaks.csv"), encoding="utf-8-sig", newline=""
        ) as fh:
            peak_rows = list(csv.DictReader(fh))
        self.assertEqual(len(peak_rows), 4)
        with open(
            os.path.join(out, "summary.csv"), encoding="utf-8-sig", newline=""
        ) as fh:
            summary = {r["condition"] for r in csv.DictReader(fh)}
        self.assertEqual(summary, {"trp 0 edited"})

        saved = session.load(os.path.join(out, "chromafig.json"))
        self.assertEqual(saved["source_path"], self.seq)
        self.assertEqual(
            saved["peak_definitions"], [{"name": "Peak A", "lo": 1.9, "hi": 2.1}]
        )
        first = saved["injections"]["001-P1-A1-S1.D"]
        self.assertEqual(first["condition"], "trp 0 edited")
        self.assertEqual(first["chosen_peak"]["Peak A"]["ordinal"], 0)
        self.assertEqual(saved["stale_inputs"], [])

    def test_save_asks_before_overwriting(self) -> None:
        self.open_and_define()
        self.call(
            "POST",
            "/api/edit",
            {"injection_id": IDS[0], "field": "condition", "value": "Group A"},
        )
        out = os.path.join(self.tmp, "out")
        self.call("POST", "/api/save", {"output_dir": out})
        err = self.call("POST", "/api/save", {"output_dir": out}, expect=409)
        self.assertEqual(len(err["existing"]), 8)
        self.assertIn(
            "Peak A_prism.csv", {os.path.basename(p) for p in err["existing"]}
        )
        self.call(
            "POST",
            "/api/save",
            {"output_dir": out, "overwrite": "false"},
            expect=409,
        )
        files = self.call("POST", "/api/save", {"output_dir": out, "overwrite": True})[
            "files"
        ]
        self.assertEqual(len(files), 8)
        self.assertIn("Peak A_prism.csv", {os.path.basename(p) for p in files})

    def test_map_export_requires_literal_true_to_overwrite(self) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        out = os.path.join(self.tmp, "map_out")
        self.call("POST", "/api/map-export", {"output_dir": out})
        self.call(
            "POST",
            "/api/map-export",
            {"output_dir": out, "overwrite": "false"},
            expect=409,
        )
        self.call(
            "POST",
            "/api/map-export",
            {"output_dir": out, "overwrite": True},
        )

    def test_save_without_conditions_excludes_prism_from_overwrite(self) -> None:
        self.open_and_define()
        out = os.path.join(self.tmp, "out")
        saved = self.call("POST", "/api/save", {"output_dir": out})["files"]
        err = self.call("POST", "/api/save", {"output_dir": out}, expect=409)
        overwritten = self.call(
            "POST", "/api/save", {"output_dir": out, "overwrite": True}
        )["files"]
        for paths in (saved, err["existing"], overwritten, os.listdir(out)):
            self.assertEqual(len(paths), 7)
            self.assertNotIn("Peak A_prism.csv", {os.path.basename(p) for p in paths})

    def test_reader_errors_come_back_as_text(self) -> None:
        shutil.rmtree(os.path.join(self.seq, "SEQ.aia"))
        err = self.call("POST", "/api/open", {"path": self.seq}, expect=400)
        self.assertIn("AIA export is missing", err["error"])

        other = os.path.join(self.tmp, "mixed")
        os.makedirs(os.path.join(other, "X.aia"))
        _write_d(other, "001-P1-A1-S1.D", "S1", "c", wavelength=280)
        _write_d(other, "002-P1-A2-S2.D", "S2", "c", wavelength=254)
        err = self.call("POST", "/api/open", {"path": other}, expect=400)
        self.assertIn("254 nm", err["error"])
        self.assertIn("280 nm", err["error"])

        err = self.call(
            "GET",
            f"/api/figure?{_query(kind='chromatogram', peak='Peak A')}",
            expect=400,
        )
        self.assertIn("No sequence is open", err["error"])


def _query(**params) -> str:
    return urllib.parse.urlencode(params)


class SignalApiTest(ServerCase):
    def setUp(self) -> None:
        super().setUp()
        self.call("POST", "/api/open", {"path": self.seq})

    def assign_conditions(self) -> None:
        for injection_id, condition in (
            (IDS[0], "trp 0"),
            (IDS[1], "trp 0"),
            (IDS[2], "trp 5"),
        ):
            self.call(
                "POST",
                "/api/edit",
                {"injection_id": injection_id, "field": "condition", "value": condition},
            )

    def test_snapshot_reports_dad_availability_and_defaults(self) -> None:
        snap = self.call("GET", "/api/injections")
        self.assertEqual({r["has_dad"] for r in snap["injections"]}, {False})
        self.assertEqual(snap["dad_default"], {"center": 280.0, "bandwidth": 4.0})

    def test_aia_signal_series_and_labels(self) -> None:
        self.assign_conditions()
        data = self.call(
            "GET", f"/api/signal?{_query(ids=','.join(IDS), source='aia')}"
        )
        series = data["series"]
        self.assertEqual([s["id"] for s in series], list(IDS))
        # A shared condition is told apart by sample name, never by run order; an empty
        # condition falls back to the sample name.
        self.assertEqual(
            [s["label"] for s in series], ["trp 0 (S1)", "trp 0 (S2)", "trp 5", "S4"]
        )
        for s in series:
            # ChemStation 머리줄처럼 시퀀스 폴더와 .D 이름으로 끝난다.
            self.assertTrue(s["header"].endswith(f"\\{s['id']})"), s["header"])
            self.assertEqual(len(s["t"]), SIGNAL_POINTS)
            self.assertEqual(len(s["y"]), SIGNAL_POINTS)
        self.assertAlmostEqual(
            series[0]["t"][1] - series[0]["t"][0], 0.4 / 60, places=6
        )

        alone = self.call("GET", f"/api/signal?{_query(ids=IDS[0], source='aia')}")
        self.assertEqual([s["label"] for s in alone["series"]], ["trp 0"])

        self.call(
            "POST",
            "/api/edit",
            {"injection_id": IDS[1], "field": "condition", "value": ""},
        )
        pair = self.call(
            "GET", f"/api/signal?{_query(ids=','.join(IDS[:2]), source='aia')}"
        )
        self.assertEqual([s["label"] for s in pair["series"]], ["trp 0", "S2"])

    def test_calibration_fit_and_saved_files(self) -> None:
        self.open_and_define()
        empty = self.call("GET", f"/api/calibration?{_query(peak='Peak A')}")
        self.assertIsNone(empty["fit"])
        self.assertIn("at least 3", empty["error"])
        # Three standards fall in the Peak A window and form an exact line.
        for injection_id, conc in ((IDS[0], 10.0), (IDS[1], 12.0), (IDS[3], 9.0)):
            for field, value in (("role", "standard"), ("concentration", conc)):
                self.call(
                    "POST",
                    "/api/edit",
                    {"injection_id": injection_id, "field": field, "value": value},
                )
        self.call("POST", "/api/unit", {"unit": "uM"})
        data = self.call(
            "POST", "/api/calibration", {"peak": "Peak A", "model": "origin"}
        )
        self.assertEqual(
            (data["model"], data["weight"], data["unit"]), ("origin", "none", "uM")
        )
        self.assertAlmostEqual(data["fit"]["params"]["slope"], 10.0, places=4)
        self.assertEqual([s["used"] for s in data["standards"]], [True, True, True])
        self.assertEqual([s["flag"] for s in data["samples"]], ["not detected"])
        self.assertEqual(
            [c["model"] for c in data["compare"]], ["linear", "origin", "power"]
        )
        again = self.call("GET", f"/api/calibration?{_query(peak='Peak A')}")
        self.assertEqual(again["model"], "origin")
        err = self.call(
            "POST", "/api/calibration", {"peak": "Peak A", "model": "cubic"}, expect=400
        )
        self.assertIn("model must be", err["error"])

        out = os.path.join(self.tmp, "out")
        files = self.call("POST", "/api/save", {"output_dir": out})["files"]
        names = {os.path.basename(f) for f in files}
        self.assertTrue(
            {
                "Peak A_calibration.svg",
                "Peak A_calibration.png",
                "Peak A_calibration.csv",
                "Peak A_concentrations.csv",
            }
            <= names
        )
        with open(
            os.path.join(out, "Peak A_calibration.csv"), encoding="utf-8-sig"
        ) as fh:
            rows = [r for r in csv.DictReader(fh) if r["row_type"] == "standard"]
        self.assertEqual([r["back_calculated"] for r in rows], ["10.0", "12.0", "9.0"])

    def test_browse_marks_sequence_folders(self) -> None:
        root = tempfile.mkdtemp(prefix="chromafig_browse_")
        self.addCleanup(shutil.rmtree, root)
        for d in ("seq_b/001-P1-A1-x.D", "plain_a", ".hidden", "loose.D"):
            os.makedirs(os.path.join(root, d))
        data = self.call("GET", f"/api/browse?{_query(path=root)}")
        self.assertEqual(data["path"], root)
        self.assertEqual(data["parent"], os.path.dirname(root))
        self.assertIs(data["sequence"], True)
        self.assertEqual(
            [(e["name"], e["sequence"]) for e in data["entries"]],
            [("plain_a", False), ("seq_b", True)],
        )
        inside = self.call(
            "GET", f"/api/browse?{_query(path=os.path.join(root, 'seq_b'))}"
        )
        self.assertIs(inside["sequence"], True)
        self.assertEqual(inside["entries"], [])
        err = self.call(
            "GET", f"/api/browse?{_query(path=os.path.join(root, 'nope'))}", expect=400
        )
        self.assertIn("No such folder", err["error"])
        # Walking up never leaves a drive, so the payload lists the places to jump to.
        roots = [r["path"] for r in data["roots"]]
        self.assertIn(os.path.expanduser("~"), roots)
        self.assertIn("/", roots)

    def test_browse_roots_are_drives_on_windows(self) -> None:
        with (
            mock.patch.object(server_module.os, "name", "nt"),
            mock.patch.object(
                server_module.os,
                "listdrives",
                create=True,
                return_value=["C:\\", "D:\\"],
            ),
        ):
            roots = server_module._roots()
        self.assertEqual(
            roots, [{"name": "C:", "path": "C:\\"}, {"name": "D:", "path": "D:\\"}]
        )

    def test_browse_mounted_drives(self) -> None:
        """A WSL-style /mnt: drive labels, no WSL internals, Up stops at the drive, system
        folders are hidden and a drive with nothing mounted says it is not connected."""
        base = os.path.join(tempfile.mkdtemp(prefix="chromafig_mnt_"), "mnt")
        self.addCleanup(shutil.rmtree, os.path.dirname(base))
        drive = os.path.join(base, "d")
        for d in (
            "d/$RECYCLE.BIN",
            "d/System Volume Information",
            "d/Config.Msi",
            "d/data/runs",
            "wsl/x",
            "wslg/x",
            "e",
        ):
            os.makedirs(os.path.join(base, d))
        real_ismount = os.path.ismount
        with (
            mock.patch.object(server_module, "_volume_bases", return_value=[base]),
            mock.patch.object(
                server_module.os.path,
                "ismount",
                side_effect=lambda p: p == drive or real_ismount(p),
            ),
        ):
            top = self.call("GET", f"/api/browse?{_query(path=drive)}")
            inside = self.call(
                "GET", f"/api/browse?{_query(path=os.path.join(drive, 'data'))}"
            )
            err = self.call(
                "GET", f"/api/browse?{_query(path=os.path.join(base, 'e'))}", expect=400
            )
        names = {r["path"]: r["name"] for r in top["roots"]}
        self.assertEqual(names[drive], f"D: ({drive})")
        self.assertEqual(
            names[os.path.join(base, "e")], f"E: ({base}/e), not connected"
        )
        self.assertNotIn(os.path.join(base, "wsl"), names)
        self.assertNotIn(os.path.join(base, "wslg"), names)
        self.assertIsNone(top["parent"])
        self.assertEqual([e["name"] for e in top["entries"]], ["data"])
        self.assertEqual(inside["parent"], drive)
        self.assertIn("E: (", err["error"])
        self.assertIn("is not connected", err["error"])

    def test_hidden_and_system_folders_are_not_listed(self) -> None:
        def entry(name: str, attributes: int = 0):
            fake = mock.Mock()
            fake.name = name
            fake.stat.return_value = mock.Mock(st_file_attributes=attributes)
            return fake

        listed = server_module._listed_folder
        self.assertTrue(listed(entry("Data")))
        for name in ("$RECYCLE.BIN", "$WinREAgent", "config.msi", ".git"):
            self.assertFalse(listed(entry(name)), name)
        self.assertFalse(listed(entry("Hidden", 0x2)))
        self.assertFalse(listed(entry("Boot", 0x4)))
        self.assertTrue(listed(entry("Archive", 0x20)))

    def test_concentration_edit(self) -> None:
        snap = self.call(
            "POST",
            "/api/edit",
            {"injection_id": IDS[0], "field": "concentration", "value": 2.5},
        )
        self.assertEqual(snap["injections"][0]["concentration"], 2.5)
        snap = self.call(
            "POST",
            "/api/edit",
            {"injection_id": IDS[0], "field": "concentration", "value": None},
        )
        self.assertIsNone(snap["injections"][0]["concentration"])
        for value in (-1, "abc", True, 10**400):
            err = self.call(
                "POST",
                "/api/edit",
                {"injection_id": IDS[0], "field": "concentration", "value": value},
                expect=400,
            )
            self.assertIn("concentration", err["error"])

    def test_sample_map_preview_and_apply(self) -> None:
        text = "injection_id,label,kind,conc\n" + "".join(
            f"{i},name {n},{'standard' if n == 0 else 'sample'},{n or ''}\n"
            for n, i in enumerate(IDS)
        )
        preview = self.call("POST", "/api/map-preview", {"text": text})
        self.assertEqual(preview["rows"], len(IDS))
        self.assertEqual(preview["guess"]["key"], "injection_id")
        mapping = preview["guess"] | {"concentration": "conc"}
        res = self.call("POST", "/api/map-apply", {"text": text, "mapping": mapping})
        self.assertEqual(res["report"]["matched"], len(IDS))
        rows = {r["injection_id"]: r for r in res["snapshot"]["injections"]}
        self.assertEqual(rows[IDS[0]]["sample_name"], "name 0")
        self.assertEqual(rows[IDS[0]]["role"], "standard")
        self.assertIsNone(rows[IDS[0]]["concentration"])
        self.assertEqual(rows[IDS[1]]["concentration"], 1.0)

        # The first rows of the bad file would rename injections; the duplicate last row
        # must stop the import before any of them is applied.
        bad = (
            "injection_id,label,kind,conc\n"
            + "".join(f"{i},renamed {n},culture,\n" for n, i in enumerate(IDS))
            + f"{IDS[0]},again,culture,\n"
        )
        err = self.call(
            "POST", "/api/map-apply", {"text": bad, "mapping": mapping}, expect=400
        )
        self.assertIn("both point", err["error"])
        after = {
            r["injection_id"]: r
            for r in self.call("GET", "/api/injections")["injections"]
        }
        self.assertEqual(
            [after[i]["sample_name"] for i in IDS],
            [f"name {n}" for n in range(len(IDS))],
        )
        err = self.call("POST", "/api/map-preview", {"text": ""}, expect=400)
        self.assertIn("empty", err["error"])

    def test_signal_rejects_bad_requests(self) -> None:
        for query, status, needle in (
            (_query(ids="nope.D", source="aia"), 400, "Unknown injection_id"),
            (_query(ids=IDS[0], source="xyz"), 400, "source must be one of"),
            (_query(ids=IDS[0], source="dad"), 400, "at least one wavelength"),
            (
                _query(ids=IDS[0], source="dad", center="x", bw=4),
                400,
                "center must be a number",
            ),
            (
                _query(ids=IDS[0], source="dad", center=280, bw=0),
                400,
                "bw must be greater",
            ),
            (
                _query(ids=IDS[0], source="dad", center=280, bw=4),
                400,
                "no DAD .UV file",
            ),
        ):
            err = self.call("GET", f"/api/signal?{query}", expect=status)
            self.assertIn(needle, err["error"])

    def test_peaks_of_lists_peaks_with_baselines(self) -> None:
        self.assign_conditions()
        data = self.call("GET", f"/api/peaks-of?{_query(id=IDS[0])}")
        self.assertEqual(data["id"], IDS[0])
        self.assertEqual(data["label"], "trp 0")
        self.assertIs(data["has_dad"], False)
        (peak,) = data["peaks"]
        self.assertAlmostEqual(peak["rt"], 2.0)
        self.assertAlmostEqual(peak["area"], 100.0)
        self.assertAlmostEqual(peak["area_pct"], 100.0)
        start_t, start_v, stop_t, stop_v = BASELINE_SEC
        self.assertAlmostEqual(peak["baseline_start_time"], start_t / 60, places=5)
        self.assertAlmostEqual(peak["baseline_start_value"], start_v, places=5)
        self.assertAlmostEqual(peak["baseline_stop_time"], stop_t / 60, places=5)
        self.assertAlmostEqual(peak["baseline_stop_value"], stop_v, places=5)
        # 픽스처 AIA 에는 검출 코드가 없다. 없는 Type 은 만들지 않는다.
        self.assertIsNone(peak["peak_type"])

        other = self.call("GET", f"/api/peaks-of?{_query(id=IDS[2])}")
        self.assertIsNone(other["peaks"][0]["baseline_start_time"])
        err = self.call("GET", f"/api/peaks-of?{_query(id='nope.D')}", expect=400)
        self.assertIn("Unknown injection_id", err["error"])

    def test_spectrum_and_purity_need_a_uv_file(self) -> None:
        err = self.call("GET", f"/api/spectrum?{_query(id=IDS[0], t=2.0)}", expect=400)
        self.assertIn("no DAD .UV file", err["error"])
        err = self.call("GET", f"/api/purity?{_query(id=IDS[0], index=1)}", expect=400)
        self.assertIn("no DAD .UV file", err["error"])
        err = self.call("GET", f"/api/purity?{_query(id=IDS[0], index=9)}", expect=404)
        self.assertIn("no peak with index 9", err["error"])
        err = self.call(
            "POST",
            "/api/spectra-figure",
            {
                "items": [{"id": IDS[0], "t": 2.0, "label": "x"}],
                "output_dir": os.path.join(self.tmp, "out"),
            },
            expect=400,
        )
        self.assertIn("no DAD .UV file", err["error"])

    def test_view_figure_writes_and_asks_before_overwriting(self) -> None:
        out = os.path.join(self.tmp, "out")
        body = {
            "ids": [IDS[0], IDS[2]],
            "source": "aia",
            "x_range": [1.5, 2.5],
            "y_range": [0.0, 1.5],
            "mode": "stack",
            "offset": 0.1,
            "output_dir": out,
        }
        files = self.call("POST", "/api/view-figure", body)["files"]
        stem = os.path.splitext(os.path.basename(files[0]))[0]
        # Range, layout, trace count and a key of the rest, in the views subfolder.
        self.assertRegex(stem, r"^view_1\.50-2\.50min_stack_2tr_[0-9a-f]{6}$")
        names = {f"{stem}.svg", f"{stem}.png", f"{stem}.csv"}
        self.assertEqual({os.path.basename(p) for p in files}, names)
        self.assertEqual(os.listdir(out), ["views"])
        self.assertEqual(set(os.listdir(os.path.join(out, "views"))), names)
        for path in files:
            self.assertGreater(os.path.getsize(path), 0)
        # The CSV holds the shown time range, without the stack offset; each column names
        # its injection, so injections sharing a display label stay apart (R3-05).
        series = self.server.state.signal_series([IDS[0], IDS[2]], "aia", None, None)
        with open(files[2], encoding="utf-8-sig", newline="") as fh:
            table = list(csv.reader(fh))
        self.assertEqual(
            table[0],
            ["time_min"] + [f"{s['label']} [{s['id']}] (mAU)" for s in series],
        )
        shown = [
            (t, y0, y2)
            for t, y0, y2 in zip(series[0]["t"], series[0]["y"], series[1]["y"])
            if 1.5 <= t <= 2.5
        ]
        self.assertEqual(len(table) - 1, len(shown))
        for row, values in zip(table[1:], shown):
            for cell, value in zip(row, values):
                self.assertAlmostEqual(float(cell), value)

        err = self.call("POST", "/api/view-figure", body, expect=409)
        self.assertEqual(len(err["existing"]), 3)
        self.call(
            "POST",
            "/api/view-figure",
            {**body, "overwrite": "false"},
            expect=409,
        )
        again = self.call("POST", "/api/view-figure", {**body, "overwrite": True})
        self.assertEqual(len(again["files"]), 3)

        overlay = {**body, "mode": "overlay", "y_range": None, "x_range": [0.0, 5.996]}
        files = self.call("POST", "/api/view-figure", overlay)["files"]
        self.assertRegex(
            os.path.basename(files[0]),
            r"^view_0\.00-6\.00min_overlay_2tr_[0-9a-f]{6}\.svg$",
        )

    def test_trace_color_edit_and_session(self) -> None:
        self.open_and_define()
        snap = self.call(
            "POST",
            "/api/edit",
            {"injection_id": IDS[0], "field": "color", "value": "#A1B2C3"},
        )
        self.assertEqual(snap["injections"][0]["color"], "#a1b2c3")
        for value in ("red", "#12345", "#1234567", 5, True):
            err = self.call(
                "POST",
                "/api/edit",
                {"injection_id": IDS[0], "field": "color", "value": value},
                expect=400,
            )
            self.assertIn("#rrggbb", err["error"])
        out = os.path.join(self.tmp, "out")
        self.call("POST", "/api/save", {"output_dir": out})
        with open(os.path.join(out, "chromafig.json"), encoding="utf-8") as fh:
            saved = json.load(fh)["injections"]
        self.assertEqual(saved[IDS[0]]["color"], "#a1b2c3")
        self.assertIsNone(saved[IDS[1]]["color"])
        snap = self.call(
            "POST",
            "/api/edit",
            {"injection_id": IDS[0], "field": "color", "value": None},
        )
        self.assertIsNone(snap["injections"][0]["color"])

    def test_view_figure_rejects_bad_requests(self) -> None:
        out = os.path.join(self.tmp, "out")
        base = {
            "ids": [IDS[0]],
            "source": "aia",
            "x_range": [1.5, 2.5],
            "mode": "overlay",
            "offset": 0,
            "output_dir": out,
        }
        for change, needle in (
            ({"ids": []}, "at least one injection"),
            ({"mode": "tiles"}, "mode must be one of"),
            ({"x_range": [2.5, 1.5]}, "high > low"),
            ({"x_range": [1.0]}, "x_range must be [low, high]"),
            ({"output_dir": self.seq}, "other than the sequence folder"),
            ({"output_dir": os.path.join(self.seq, "sub")}, "inside it"),
            ({"offset": True}, "offset must be a number"),
            ({"colors": ["#000000", "#ffffff"]}, "list of 1 #rrggbb"),
            ({"colors": ["blue"]}, "#rrggbb"),
        ):
            err = self.call("POST", "/api/view-figure", {**base, **change}, expect=400)
            self.assertIn(needle, err["error"])
        self.assertFalse(os.path.exists(out))


@unittest.skipUnless(reference_sequence(), "CHROMAFIG_REF_SEQUENCE is unset")
class ReferenceDadApiTest(_Client):
    """DAD endpoints on the real sequence. Figures go to a temp folder, never the sequence."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.server = create_server(initial_path=reference_sequence())
        assert cls.server.state.error is None, cls.server.state.error
        cls.thread = _start(cls.server)
        cls.out = tempfile.mkdtemp(prefix="chromafig_webui_ref_")

    @classmethod
    def tearDownClass(cls) -> None:
        _stop(cls.server, cls.thread)
        shutil.rmtree(cls.out)

    def test_snapshot_marks_every_injection_as_dad(self) -> None:
        snap = self.call("GET", "/api/injections")
        self.assertEqual({r["has_dad"] for r in snap["injections"]}, {True})
        self.assertEqual(snap["dad_default"], {"center": 280.0, "bandwidth": 4.0})

    def test_dad_signal_has_one_point_per_cube_row(self) -> None:
        ref_id = _reference_id(self.server)
        query = _query(ids=ref_id, source="dad", center=280, bw=4)
        (series,) = self.call("GET", f"/api/signal?{query}")["series"]
        self.assertEqual(series["id"], ref_id)
        self.assertEqual(len(series["t"]), 1500)
        self.assertEqual(len(series["y"]), 1500)
        err = self.call(
            "GET",
            f"/api/signal?{_query(ids=ref_id, source='dad', center=600, bw=4)}",
            expect=400,
        )
        self.assertIn("600 nm is outside the DAD range", err["error"])
        self.assertEqual(err["wl_range"], [190.0, 400.0])
        both = self.call(
            "GET",
            f"/api/signal?{_query(ids=ref_id, source='dad', center='220,280', bw=4)}",
        )["series"]
        self.assertEqual([s["wl"] for s in both], [220.0, 280.0])

    def test_spectrum_at_time(self) -> None:
        ref_id = _reference_id(self.server)
        data = self.call("GET", f"/api/spectrum?{_query(id=ref_id, t=2.0)}")
        self.assertLess(abs(data["t"] - 2.0), 0.01)
        self.assertEqual(len(data["wl"]), 106)
        self.assertEqual(len(data["a"]), 106)
        self.assertEqual((data["wl"][0], data["wl"][-1]), (190.0, 400.0))

    def test_purity_of_largest_peak(self) -> None:
        ref_id = _reference_id(self.server)
        peaks = self.call("GET", f"/api/peaks-of?{_query(id=ref_id)}")["peaks"]
        biggest = max(peaks, key=lambda p: p["area"])
        data = self.call(
            "GET", f"/api/purity?{_query(id=ref_id, index=biggest['index'])}"
        )
        self.assertEqual(data["index"], biggest["index"])
        self.assertEqual(data["wl_range"], [210.0, 400.0])
        if data["up_match"] is None or data["down_match"] is None:
            self.assertTrue(data["reason"])
            self.assertIsNone(data["up_time"])
            self.assertIsNone(data["apex_time"])
            self.assertIsNone(data["down_time"])
        else:
            for key in ("up_match", "down_match"):
                self.assertGreaterEqual(data[key], 0.0)
                self.assertLessEqual(data[key], 1000.0)
            self.assertLess(data["up_time"], data["apex_time"])
            self.assertLess(data["apex_time"], data["down_time"])

    def test_dad_view_and_spectra_figures(self) -> None:
        view = {
            "ids": [_reference_id(self.server)],
            "source": "dad",
            "center": 280,
            "bw": 4,
            "x_range": [1.0, 3.0],
            "mode": "overlay",
            "offset": 0,
            "output_dir": self.out,
            "overwrite": True,
        }
        files = self.call("POST", "/api/view-figure", view)["files"]
        self.assertEqual(
            [os.path.splitext(p)[1] for p in files], [".svg", ".png", ".csv"]
        )
        self.assertRegex(
            os.path.basename(files[0]), r"^view_1\.00-3\.00min_overlay_1tr_[0-9a-f]{6}"
        )
        spectra = {
            "items": [
                {
                    "id": _reference_id(self.server),
                    "t": 1.25,
                    "label": "Condition A @ 1.250 min",
                },
                {
                    "id": _reference_id(self.server),
                    "t": 2.0,
                    "label": "Condition A @ 2.000 min",
                },
            ],
            "normalize": True,
            "output_dir": self.out,
            "overwrite": True,
        }
        files = self.call("POST", "/api/spectra-figure", spectra)["files"]
        self.assertEqual(
            [os.path.splitext(p)[1] for p in files], [".svg", ".png", ".csv"]
        )
        self.call(
            "POST",
            "/api/spectra-figure",
            {**spectra, "overwrite": "false"},
            expect=409,
        )
        self.call("POST", "/api/spectra-figure", {**spectra, "overwrite": True})
        self.assertRegex(os.path.basename(files[0]), r"^spectra_2_[0-9a-f]{6}\.svg$")
        self.assertEqual(os.path.basename(os.path.dirname(files[0])), "views")
        with open(files[0], encoding="utf-8") as fh:
            self.assertIn("Condition A @ 2.000 min", fh.read())
        # Measured absorbance per wavelength, even though the figure is normalized.
        with open(files[2], encoding="utf-8-sig", newline="") as fh:
            table = list(csv.reader(fh))
        source = _reference_id(self.server)
        self.assertEqual(
            table[0],
            [
                "wavelength_nm",
                f"Condition A @ 1.250 min [{source}] (mAU)",
                f"Condition A @ 2.000 min [{source}] (mAU)",
            ],
        )
        first = self.server.state.spectrum(_reference_id(self.server), 1.25)
        self.assertEqual(len(table) - 1, len(first["wl"]))
        self.assertAlmostEqual(float(table[1][0]), first["wl"][0])
        self.assertAlmostEqual(float(table[1][1]), first["a"][0])


class CliTest(unittest.TestCase):
    def test_ctrl_c_returns_zero_and_opens_browser(self) -> None:
        opened: list[str] = []
        with (
            mock.patch.object(
                cli.webbrowser,
                "open",
                side_effect=lambda url: opened.append(url) or True,
            ),
            mock.patch(
                "chromafig.webui.server.ChromafigServer.serve_forever",
                side_effect=KeyboardInterrupt,
            ),
            mock.patch("builtins.print"),
        ):
            self.assertEqual(cli.main([]), 0)
        self.assertEqual(len(opened), 1)
        self.assertTrue(opened[0].startswith("http://127.0.0.1:"))


class ResultsApiTest(ServerCase):
    def test_results_shape_and_rows_match_saved_csvs(self) -> None:
        self.open_and_define()
        result = self.call("GET", "/api/results")
        self.assertEqual(
            set(result),
            {
                "peaks",
                "summary",
                "concentrations",
                "concentration_summary",
                "unitless_calibrated",
                "calibration_notes",
                "outliers",
                "statistics",
                "concentration_statistics",
                "prism",
            },
        )
        self.assertEqual(set(result["prism"]), {"Peak A"})
        self.assertEqual(result["statistics"], {})
        self.assertEqual(result["concentrations"], {})
        self.assertEqual(result["concentration_summary"], {})
        for table in (result["peaks"], result["summary"]):
            self.assertIsInstance(table["columns"], list)
            self.assertIsInstance(table["rows"], list)
            self.assertTrue(table["columns"])

        out = os.path.join(self.tmp, "out")
        self.call("POST", "/api/save", {"output_dir": out})

        def cells(row):
            return [
                ""
                if value is None
                else "true"
                if value is True
                else "false"
                if value is False
                else str(value)
                for value in row
            ]

        with open(
            os.path.join(out, "peaks.csv"), encoding="utf-8-sig", newline=""
        ) as fh:
            peaks_csv = list(csv.reader(fh))
        with open(
            os.path.join(out, "summary.csv"), encoding="utf-8-sig", newline=""
        ) as fh:
            summary_csv = list(csv.reader(fh))
        self.assertEqual(result["peaks"]["columns"], peaks_csv[0])
        self.assertEqual([cells(row) for row in result["peaks"]["rows"]], peaks_csv[1:])
        self.assertEqual(result["summary"]["columns"], summary_csv[0])
        self.assertEqual(
            [cells(row) for row in result["summary"]["rows"]], summary_csv[1:]
        )

    def test_results_add_a_concentrations_table_for_each_fit(self) -> None:
        self.open_and_define()
        for injection_id, concentration in (
            (IDS[0], 10.0),
            (IDS[1], 12.0),
            (IDS[3], 9.0),
        ):
            self.call(
                "POST",
                "/api/edit",
                {"injection_id": injection_id, "field": "role", "value": "standard"},
            )
            self.call(
                "POST",
                "/api/edit",
                {
                    "injection_id": injection_id,
                    "field": "concentration",
                    "value": concentration,
                },
            )
        result = self.call("GET", "/api/results")
        self.assertEqual(list(result["concentrations"]), ["Peak A"])
        table = result["concentrations"]["Peak A"]
        self.assertEqual(
            table["columns"],
            [
                "peak_name",
                "injection_id",
                "sample_name",
                "condition",
                "area",
                "concentration",
                "unit",
                "flag",
                "model",
                "weight",
                "fit_status",
                "fit_warnings",
            ],
        )
        out = os.path.join(self.tmp, "out")
        self.call("POST", "/api/save", {"output_dir": out})
        with open(
            os.path.join(out, "Peak A_concentrations.csv"),
            encoding="utf-8-sig",
            newline="",
        ) as fh:
            concentrations_csv = list(csv.reader(fh))
        self.assertEqual(table["columns"], concentrations_csv[0])
        self.assertEqual(
            [
                [
                    ""
                    if value is None
                    else "true"
                    if value is True
                    else "false"
                    if value is False
                    else str(value)
                    for value in row
                ]
                for row in table["rows"]
            ],
            concentrations_csv[1:],
        )

    def test_results_convert_non_finite_values_to_null(self) -> None:
        self.open_and_define()
        self.server.state.injections[0].peaks[0].area = float("nan")
        result = self.call("GET", "/api/results")
        area_index = result["peaks"]["columns"].index("area")
        self.assertIsNone(result["peaks"]["rows"][0][area_index])

    def test_results_are_empty_until_a_peak_is_defined(self) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        result = self.call("GET", "/api/results")
        self.assertEqual(result["peaks"]["rows"], [])
        self.assertEqual(result["summary"]["rows"], [])
        self.assertEqual(result["concentrations"], {})


if __name__ == "__main__":
    unittest.main()
