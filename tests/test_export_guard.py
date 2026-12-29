import csv
import os
import unittest
from unittest.mock import Mock

import numpy as np

from chromafig import window
from chromafig.models import PeakDefinition
from chromafig.webui.server import Handler
from tests.test_webui import IDS, ServerCase
from tests.test_webui_quant_notes import _QuantCase


class WindowTest(unittest.TestCase):
    def test_window_includes_both_edges_between_scans(self):
        for offset in (0, 0.005):
            t = np.arange(201) / 100 + offset
            signal = np.interp(t, [0.86, 0.88, 1.12, 1.14], [0, 1, 1, 0])
            area, _, _ = window.integrate(t, signal, PeakDefinition("A", 0.9, 1.1))
            self.assertAlmostEqual(area, 12)
            for lo, hi in [(0.1, 0.4), (1.6, 1.9)]:
                with self.assertRaises(ValueError):
                    window.integrate(t, signal, PeakDefinition("A", lo, hi))

    def test_triangle_on_sloping_baseline_in_seconds(self):
        t = np.linspace(0, 2, 201)
        y = 2 * t + np.maximum(0, 1 - abs(t - 1) * 10)
        area, rt, height = window.integrate(t, y, PeakDefinition("A", 0.85, 1.15))
        np.testing.assert_allclose([area, rt, height], [6, 1, 1])
        with self.assertRaises(ValueError):
            window.integrate(t, y, PeakDefinition("A", 0.02, 1.15))

    def test_interpolation_and_limits(self):
        rows: list[dict] = [
            {"role": role, "area": area, "level": level, "include": True}
            for role, area, level in [
                ("blank", -0.1, None), ("blank", 0, None), ("blank", 0.1, None),
                ("standard", 1, 1), ("standard", 100, 10),
                ("sample", 25, None), ("sample", 0.2, None),
                ("sample", 0.5, None), ("sample", 101, None),
            ]
        ]
        window.quantify(rows)
        self.assertAlmostEqual(rows[5]["concentration"], 5)
        self.assertEqual([r["flag"] for r in rows[6:]], ["< LOD", "< LOQ", "outside standards"])
        self.assertTrue(all(r["concentration"] is None for r in rows[6:]))
        rows[4]["area"] = 1
        with self.assertRaisesRegex(ValueError, "increase"):
            window.quantify(rows)


class ConnectionTest(unittest.TestCase):
    def test_disconnected_reader_does_not_trigger_another_response(self):
        for target in ("end_headers", "wfile.write"):
            handler = Mock()
            handler.configure_mock(**{target + ".side_effect": BrokenPipeError()})
            Handler._send(handler, 200, b"svg", "image/svg+xml")
            self.assertTrue(handler.close_connection is True)
        handler = Mock()
        handler.wfile.write.side_effect = OSError("other error")
        with self.assertRaisesRegex(OSError, "other error"):
            Handler._send(handler, 200, b"svg", "image/svg+xml")


class MapTest(ServerCase):
    def test_culture_preview_and_apply(self):
        self.call("POST", "/api/open", {"path": self.seq})
        self.call("POST", "/api/edit", {"injection_id": IDS[1], "field": "role", "value": "blank"})
        body = {"text": "seq,kind\n1,std\n2,Culture\n", "mapping": {"key": "seq", "role": "kind"}}
        check = self.call("POST", "/api/map-check", body)
        self.assertFalse(check["needs_confirm"])
        self.assertEqual(check["rows"][1]["cells"]["role"], {"before": "blank", "after": "sample"})
        saved = self.call("POST", "/api/map-apply", body)
        self.assertEqual([r["role"] for r in saved["snapshot"]["injections"][:2]], ["standard", "sample"])


class GuardTest(_QuantCase):
    def test_substitution_still_needs_review(self):
        for policy in ("zero", "lod_half"):
            self.options(not_detected=policy)
            table = self.results()["prism"]["Peak A"]["concentration"]
            self.assertIn("3 substituted", table["review"])

    def test_review_protects_prism_not_raw_measurements(self):
        out = os.path.join(self.tmp, "review")
        body = {"output_dir": out, "protect_prism": True}
        result = self.call("POST", "/api/save", body)
        names = {os.path.basename(f) for f in result["files"]}
        self.assertIn("Peak A_concentrations.csv", names)
        self.assertIn("Peak A_prism.csv", names)
        self.assertNotIn("Peak A_concentration_prism.csv", names)
        self.assertIn("LOD", result["withheld"]["Peak A"])
        path = os.path.join(out, "Peak A_concentration_prism.csv")
        self.call("POST", "/api/save", {**body, "overwrite": True, "protect_prism": False})
        with open(path, encoding="utf-8-sig") as stream:
            self.assertEqual(len(list(csv.reader(stream))), 4)
        self.call("POST", "/api/save", {**body, "overwrite": True})
        with open(path, encoding="utf-8-sig") as stream:
            self.assertFalse(any(row for row in csv.reader(stream)))
