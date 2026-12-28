"""Trace label source, calibration status, error bar choice and sample map export."""

from __future__ import annotations

import csv
import json
import os
import shutil
import tempfile
import unittest
import urllib.parse
from unittest import mock

from chromafig.webui.server import create_server
from tests.test_webui import IDS, ServerCase, _Client, _start, _stop


def _query(**params) -> str:
    return urllib.parse.urlencode(params)


def assign_conditions(case: ServerCase) -> None:
    """Opt into two explicit groups for S1-S3; leave S4 unassigned."""
    case.call(
        "POST",
        "/api/edit",
        {
            "edits": [
                {"injection_id": ident, "field": "condition", "value": group}
                for ident, group in zip(IDS[:3], ("trp 0", "trp 0", "trp 5"))
            ]
        },
    )


class _OptionsCase(ServerCase):
    def setUp(self) -> None:
        config = tempfile.mkdtemp(prefix="chromafig_config_")
        self.addCleanup(shutil.rmtree, config)
        patcher = mock.patch.dict(os.environ, {"CHROMAFIG_CONFIG_DIR": config})
        patcher.start()
        self.addCleanup(patcher.stop)
        super().setUp()
        self.call("POST", "/api/open", {"path": self.seq})

    def edit(self, injection_id: str, field: str, value) -> dict:
        return self.call(
            "POST",
            "/api/edit",
            {"injection_id": injection_id, "field": field, "value": value},
        )

    def labels(self, ids, label: str | None = None) -> list[str]:
        params = {"ids": ",".join(ids), "source": "aia"}
        if label is not None:
            params["label"] = label
        data = self.call("GET", f"/api/signal?{_query(**params)}")
        return [s["label"] for s in data["series"]]


class TraceLabelTest(_OptionsCase):
    def setUp(self) -> None:
        super().setUp()
        assign_conditions(self)

    def test_label_sources(self) -> None:
        self.assertEqual(self.labels(IDS, "sample"), ["S1", "S2", "S3", "S4"])
        self.assertEqual(
            self.labels(IDS, "both"), ["trp 0 · S1", "trp 0 · S2", "trp 5 · S3", "S4"]
        )
        err = self.call(
            "GET",
            f"/api/signal?{_query(ids=IDS[0], source='aia', label='order')}",
            expect=400,
        )
        self.assertIn("label must be one of", err["error"])

    def test_same_sample_names_fall_back_to_the_replicate_within_the_condition(
        self,
    ) -> None:
        self.edit(IDS[1], "sample_name", "S1")
        self.edit(IDS[2], "condition", "trp 0")
        self.edit(IDS[2], "sample_name", "S1")
        self.assertEqual(
            self.labels(IDS[:3]), ["trp 0 rep 1", "trp 0 rep 2", "trp 0 rep 3"]
        )
        # The replicate number belongs to the injection, whichever traces are shown.
        self.assertEqual(self.labels(IDS[1:3]), ["trp 0 rep 2", "trp 0 rep 3"])
        # Sample names that look like run numbers stay as they are typed.
        self.edit(IDS[0], "sample_name", "#7")
        self.edit(IDS[1], "sample_name", "#13")
        self.assertEqual(self.labels(IDS[:2]), ["trp 0 (#7)", "trp 0 (#13)"])


class CalibrationStatusTest(_OptionsCase):
    def define(self, lo: float, hi: float) -> None:
        self.call(
            "POST",
            "/api/peaks",
            {"definitions": [{"name": "Peak A", "lo": lo, "hi": hi}]},
        )

    def standards(self, pairs) -> None:
        for injection_id, conc in pairs:
            self.edit(injection_id, "role", "standard")
            self.edit(injection_id, "concentration", conc)

    def test_exact_line_is_ok(self) -> None:
        self.define(1.9, 2.1)
        self.standards(((IDS[0], 10.0), (IDS[1], 12.0), (IDS[3], 9.0)))
        fit = self.call("GET", f"/api/calibration?{_query(peak='Peak A')}")["fit"]
        self.assertEqual((fit["status"], fit["warnings"]), ("ok", []))

    def test_poor_fit_warns_and_negative_concentration_is_not_reported(self) -> None:
        # The window holds all four injections; S3 (area 80) is the only sample.
        self.define(1.9, 4.1)
        self.standards(((IDS[3], 0.5), (IDS[0], 1.5), (IDS[1], 2.5)))
        data = self.call("GET", f"/api/calibration?{_query(peak='Peak A')}")
        fit = data["fit"]
        self.assertEqual(fit["status"], "check")
        self.assertTrue(any(w.startswith("R² 0.964 ") for w in fit["warnings"]))
        self.assertTrue(any("standards back-calculate" in w for w in fit["warnings"]))
        # area 80 sits below the intercept 80.8, so the line gives a negative value.
        (sample,) = data["samples"]
        self.assertEqual(sample["flag"], "< 0 (below range)")
        self.assertIsNone(sample["concentration"])

        out = os.path.join(self.tmp, "out")
        self.call("POST", "/api/save", {"output_dir": out})
        with open(
            os.path.join(out, "Peak A_concentrations.csv"), encoding="utf-8-sig"
        ) as fh:
            (row,) = list(csv.DictReader(fh))
        self.assertEqual(row["flag"], "< 0 (below range)")
        self.assertEqual(row["concentration"], "")
        self.assertEqual(row["fit_status"], "check")
        self.assertIn("R² 0.964", row["fit_warnings"])


class ErrorBarTest(_OptionsCase):
    def setUp(self) -> None:
        super().setUp()
        assign_conditions(self)
        self.call(
            "POST",
            "/api/peaks",
            {"definitions": [{"name": "Peak A", "lo": 1.9, "hi": 2.1}]},
        )

    def svg(self, error: str, expect: int = 200) -> tuple[int, str]:
        status, _, raw = self.request(
            "GET", f"/api/figure?{_query(kind='quant', peak='Peak A', error=error)}"
        )
        self.assertEqual(status, expect, raw[:300])
        return status, raw.decode("utf-8")

    def test_figure_draws_the_chosen_error_bar(self) -> None:
        for error, text in (
            ("sd", "Mean ± SD"),
            ("sem", "Mean ± SEM"),
            ("ci95", "Mean ± 95 % CI"),
        ):
            self.assertIn(text, self.svg(error)[1])
        self.assertIn("error_bar must be one of", self.svg("se", expect=400)[1])

    def test_choice_is_a_figure_option_the_server_keeps(self) -> None:
        snap = self.call("POST", "/api/figure-options", {"error_bar": "ci95"})
        self.assertEqual(snap["error_bar"], "ci95")
        # A reload reads the snapshot again, and a figure without error= draws the choice.
        self.assertEqual(self.call("GET", "/api/injections")["error_bar"], "ci95")
        self.assertIn("Mean ± 95 % CI", self.svg("")[1])
        out = os.path.join(self.tmp, "out")
        self.call("POST", "/api/save", {"output_dir": out})
        with open(os.path.join(out, "chromafig.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["figure"]["error_bar"], "ci95")
        bad = self.call(
            "POST",
            "/api/figure-options",
            {"error_bar": "se", "show_n": False},
            expect=400,
        )
        self.assertIn("error_bar must be one of", bad["error"])
        snap = self.call("GET", "/api/injections")
        self.assertEqual(snap["error_bar"], "ci95")
        self.assertTrue(snap["figure_options"]["show_n"])

    def test_save_writes_the_choice_and_restore_brings_it_back(self) -> None:
        self.assertEqual(self.call("GET", "/api/injections")["error_bar"], "sd")
        out = os.path.join(self.tmp, "out")
        self.call("POST", "/api/save", {"output_dir": out, "error_bar": "ci95"})
        with open(os.path.join(out, "chromafig.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["figure"]["error_bar"], "ci95")
        with open(os.path.join(out, "Peak A_quant.svg"), encoding="utf-8") as fh:
            self.assertIn("95 % CI", fh.read())
        self.assertEqual(self.call("GET", "/api/injections")["error_bar"], "ci95")

        fresh = _Client()
        fresh.server = create_server()
        self.addCleanup(_stop, fresh.server, _start(fresh.server))
        self.server = fresh.server
        snap = self.call("POST", "/api/open", {"path": self.seq})
        self.assertEqual(snap["error_bar"], "sd")
        snap = self.call(
            "POST", "/api/restore", {"path": os.path.join(out, "chromafig.json")}
        )
        self.assertEqual(snap["error_bar"], "ci95")


class SampleMapExportTest(_OptionsCase):
    def test_export_writes_a_map_that_imports_back_to_the_same_table(self) -> None:
        self.edit(IDS[0], "sample_name", "Trp 0 µM, A")
        self.edit(IDS[0], "condition", "트립토판 0")
        self.edit(IDS[1], "role", "standard")
        self.edit(IDS[1], "concentration", 2.5)
        snap = self.edit(IDS[3], "include", False)
        before = [
            {
                k: r[k]
                for k in (
                    "sample_name",
                    "condition",
                    "role",
                    "concentration",
                    "include",
                )
            }
            for r in snap["injections"]
        ]
        out = os.path.join(self.tmp, "out")
        (path,) = self.call("POST", "/api/map-export", {"output_dir": out})["files"]
        self.assertEqual(path, os.path.join(out, "sample_map.csv"))
        with open(path, "rb") as fh:
            raw = fh.read()
        # The BOM makes Excel read the file as UTF-8.
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        text = raw.decode("utf-8")
        self.assertEqual(
            text.lstrip("\ufeff").splitlines()[0],
            "seq,injection_id,vial,sample_name,condition,role,concentration,include",
        )
        again = self.call("POST", "/api/map-export", {"output_dir": out}, expect=409)
        self.assertIn("sample_map.csv", json.dumps(again))

        self.call("POST", "/api/open", {"path": self.seq, "discard": True})
        preview = self.call("POST", "/api/map-preview", {"text": text})
        self.assertEqual(preview["guess"]["key"], "injection_id")
        # The reload offers the 5 changes again; applying the map over them is confirmed.
        res = self.call(
            "POST",
            "/api/map-apply",
            {"text": text, "mapping": preview["guess"], "discard": True},
        )
        after = [{k: r[k] for k in before[0]} for r in res["snapshot"]["injections"]]
        self.assertEqual(after, before)


if __name__ == "__main__":
    unittest.main()
