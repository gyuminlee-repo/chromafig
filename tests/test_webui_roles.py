"""Server behaviour for standards and blanks in figures, sample-name map keys and the
calibration annotation."""

from __future__ import annotations

import os
import unittest

import matplotlib

matplotlib.use("Agg")

from matplotlib.colors import to_hex
from matplotlib.container import BarContainer

from chromafig.webui import server as server_module
from tests.test_webui import IDS, ServerCase, _query
from tests.test_webui_options import assign_conditions

GREY = to_hex("0.6")


class FigureRolesTest(ServerCase):
    def setUp(self) -> None:
        super().setUp()
        self.open_and_define()
        assign_conditions(self)
        self.call(
            "POST",
            "/api/edit",
            {"injection_id": IDS[0], "field": "role", "value": "standard"},
        )
        self.call(
            "POST",
            "/api/edit",
            {"injection_id": IDS[0], "field": "condition", "value": "Std 1"},
        )

    def _figure(self, kind: str, show_standards: bool = False):
        state = self.server.state
        with state.lock, server_module._styled():
            return state.build_figure(kind, "Peak A", show_standards)

    def test_samples_only_by_default(self) -> None:
        ax = self._figure("chromatogram").axes[0]
        self.assertEqual(
            [line.get_label() for line in ax.lines], ["trp 0", "trp 5", "S4"]
        )
        labels = [t.get_text() for t in self._figure("quant").axes[0].get_xticklabels()]
        self.assertEqual([label.split("\n")[0] for label in labels], ["trp 0", "trp 5"])

    def test_show_standards_draws_them_grey(self) -> None:
        ax = self._figure("chromatogram", True).axes[0]
        colors = {line.get_label(): to_hex(line.get_color()) for line in ax.lines}
        self.assertEqual(set(colors), {"Std 1", "trp 0", "trp 5", "S4"})
        self.assertEqual(colors["Std 1"], GREY)
        self.assertNotEqual(colors["trp 0"], GREY)
        quant = self._figure("quant", True).axes[0]
        names = [t.get_text().split("\n")[0] for t in quant.get_xticklabels()]
        bars = [p for c in quant.containers if isinstance(c, BarContainer) for p in c]
        self.assertEqual(names, ["Std 1", "trp 0", "trp 5"])
        # Peak A sits at 2 min, so only the first two conditions have a bar.
        self.assertEqual(to_hex(bars[0].get_facecolor()[:3]), GREY)
        self.assertNotEqual(to_hex(bars[1].get_facecolor()[:3]), GREY)

    def test_figure_endpoint_and_save_take_the_switch(self) -> None:
        def svg(**extra):
            status, ctype, raw = self.request(
                "GET",
                f"/api/figure?{_query(kind='chromatogram', peak='Peak A', **extra)}",
            )
            self.assertEqual(status, 200, raw[:300])
            self.assertEqual(ctype, "image/svg+xml")
            return raw.decode("utf-8")

        self.assertNotIn(">Std 1<", svg())
        self.assertIn(">Std 1<", svg(show_standards="1"))
        out = os.path.join(self.tmp, "out")
        self.call("POST", "/api/save", {"output_dir": out})
        with open(os.path.join(out, "Peak A_chromatogram.svg"), encoding="utf-8") as fh:
            self.assertNotIn(">Std 1<", fh.read())
        self.call(
            "POST",
            "/api/save",
            {"output_dir": out, "overwrite": True, "show_standards": True},
        )
        with open(os.path.join(out, "Peak A_chromatogram.svg"), encoding="utf-8") as fh:
            self.assertIn(">Std 1<", fh.read())


class CalibrationAnnotationTest(ServerCase):
    def test_title_is_gone_and_annotation_is_optional(self) -> None:
        self.open_and_define()
        # Peak areas are 100, 120 and 80, so concentrations follow that order.
        for i, conc in zip(IDS[:3], (2.0, 4.0, 1.0)):
            for field, value in (("role", "standard"), ("concentration", conc)):
                self.call(
                    "POST",
                    "/api/edit",
                    {"injection_id": i, "field": field, "value": value},
                )
        self.call(
            "POST",
            "/api/peaks",
            {"definitions": [{"name": "Peak A", "lo": 1.9, "hi": 4.1}]},
        )

        def svg(**extra):
            status, _, raw = self.request(
                "GET",
                f"/api/figure?{_query(kind='calibration', peak='Peak A', **extra)}",
            )
            self.assertEqual(status, 200, raw[:300])
            return raw.decode("utf-8")

        plain, annotated = svg(), svg(annotate="1")
        self.assertNotIn("R² =", plain)
        self.assertNotIn("Peak A:", plain)
        self.assertIn("R² =", annotated)
        self.assertIn("y = ", annotated)
        self.assertIn("mAU·s", plain)


class SampleNameKeyTest(ServerCase):
    def test_map_keyed_by_sequence_sample_name(self) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        # Rename one injection first: the key still matches the name in the sequence.
        self.call(
            "POST",
            "/api/edit",
            {"injection_id": IDS[1], "field": "sample_name", "value": "edited"},
        )
        text = "Sample_Name,label,group\ns1,first,A\nS2,second,B\n"
        preview = self.call("POST", "/api/map-preview", {"text": text})
        self.assertEqual(preview["guess"]["key"], "Sample_Name")
        self.assertEqual(preview["guess"]["sample_name"], ["label"])
        res = self.call(
            "POST", "/api/map-apply", {"text": text, "mapping": preview["guess"]}
        )
        self.assertEqual(res["report"]["matched"], 2)
        rows = {r["injection_id"]: r for r in res["snapshot"]["injections"]}
        self.assertEqual(
            [(rows[i]["sample_name"], rows[i]["condition"]) for i in IDS[:2]],
            [("first", "A"), ("second", "B")],
        )


if __name__ == "__main__":
    unittest.main()
