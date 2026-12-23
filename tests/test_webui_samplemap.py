"""Sample map import: a full before/after preview, an ordered column picker, and no partial
apply without "Apply anyway" (CF-24, CF-44)."""

from __future__ import annotations

import json
import os
import unittest

from tests.test_webui import IDS, ServerCase
from tests.test_webui_page import Chrome, ChromeGone, chrome_path

# Row 3 has a role the app does not know and row 4 names no injection of the sequence.
MAP_TEXT = "seq,treatment,dose,role\n1,IAA,10,std\n2,IAA,30,QC\n99,IAA,5,sample\n"
MAPPING = {"key": "seq", "condition": ["dose", "treatment"], "role": "role"}


class SampleMapApiTest(ServerCase):
    def rows(self) -> dict:
        return {
            r["injection_id"]: r
            for r in self.call("GET", "/api/injections")["injections"]
        }

    def test_check_lists_every_row_with_before_and_after(self) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        check = self.call(
            "POST", "/api/map-check", {"text": MAP_TEXT, "mapping": MAPPING}
        )
        self.assertTrue(check["needs_confirm"])
        self.assertEqual(check["fields"], ["condition", "role"])
        self.assertEqual(
            [(r["row"], r["key"], r["injection_id"]) for r in check["rows"]],
            [(2, "1", IDS[0]), (3, "2", IDS[1]), (4, "99", None)],
        )
        first, second, missing = check["rows"]
        # Joined in pick order (dose, then treatment), not in CSV column order.
        self.assertEqual(
            first["cells"],
            {
                "condition": {"before": "trp 0", "after": "10 IAA"},
                "role": {"before": "sample", "after": "standard"},
            },
        )
        self.assertEqual(second["unknown_role"], "QC")
        self.assertEqual(
            second["cells"]["role"], {"before": "sample", "after": "sample"}
        )
        self.assertEqual(missing["cells"], {})
        self.assertEqual(check["report"]["unmatched_rows"], ["99"])
        self.assertEqual(check["report"]["unknown_roles"], ["QC"])
        self.assertNotIn("row_targets", check["report"])
        # Checking changes nothing.
        self.assertEqual(self.rows()[IDS[0]]["condition"], "trp 0")
        self.assertIsNone(self.call("GET", "/api/injections")["undo"])

    def test_partial_map_needs_apply_anyway_and_keeps_unknown_roles(self) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        err = self.call(
            "POST",
            "/api/map-apply",
            {"text": MAP_TEXT, "mapping": MAPPING},
            expect=400,
        )
        self.assertIn("Nothing was changed", err["error"])
        self.assertIn("no injection for 99", err["error"])
        self.assertIn("unknown role QC", err["error"])
        self.assertIn("Apply anyway", err["error"])
        rows = self.rows()
        self.assertEqual([rows[i]["condition"] for i in IDS[:2]], ["trp 0", "trp 0"])

        res = self.call(
            "POST",
            "/api/map-apply",
            {"text": MAP_TEXT, "mapping": MAPPING, "anyway": True},
        )
        self.assertEqual(res["report"]["matched"], 2)
        self.assertNotIn("row_targets", res["report"])
        rows = self.rows()
        self.assertEqual(
            (rows[IDS[0]]["condition"], rows[IDS[0]]["role"]), ("10 IAA", "standard")
        )
        # QC is not a role: the injection keeps the role it had.
        self.assertEqual(
            (rows[IDS[1]]["condition"], rows[IDS[1]]["role"]), ("30 IAA", "sample")
        )

    def test_clean_map_applies_without_confirmation(self) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        text = "seq,treatment,dose\n1,IAA,10\n2,IAA,30\n"
        mapping = {"key": "seq", "condition": ["treatment", "dose"]}
        check = self.call("POST", "/api/map-check", {"text": text, "mapping": mapping})
        self.assertFalse(check["needs_confirm"])
        self.call("POST", "/api/map-apply", {"text": text, "mapping": mapping})
        self.assertEqual(self.rows()[IDS[1]]["condition"], "IAA 30")

    def test_check_reports_file_problems_as_errors(self) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        err = self.call(
            "POST",
            "/api/map-check",
            {"text": MAP_TEXT, "mapping": {"key": None, "condition": ["dose"]}},
            expect=400,
        )
        self.assertIn("key", err["error"])


@unittest.skipUnless(
    hasattr(os, "posix_spawn") and chrome_path(),
    "needs Chrome or Chromium and posix_spawn",
)
class SampleMapPageTest(ServerCase):
    chrome: Chrome
    page: str

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        path = chrome_path()
        assert path is not None
        cls.chrome = Chrome(path)
        try:
            cls.page = cls.chrome.open_page()
        except ChromeGone as err:
            cls.chrome.close()
            raise unittest.SkipTest(f"Chrome did not start: {err}") from err

    @classmethod
    def tearDownClass(cls) -> None:
        cls.chrome.close()
        super().tearDownClass()

    def js(self, body: str):
        return self.chrome.run(self.page, body)

    def test_ordered_picker_full_preview_and_apply_anyway(self) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        self.chrome.navigate(self.page, self.server.url)
        state = self.js(
            f"""
            render(await api('GET', '/api/injections'));
            const text = {json.dumps(MAP_TEXT)};
            mapState.text = text;
            renderMapPanel("map.csv", await api("POST", "/api/map-preview", {{ text }}));
            await checkMap();
            const add = () => document.querySelector('[data-map-multi="condition"] .chip-pick__add');
            const pick = (column) => {{
              const select = add();
              select.value = column;
              select.dispatchEvent(new Event("change", {{ bubbles: true }}));
            }};
            pick("dose");
            pick("treatment");
            await checkMap();
            const chips = [...document.querySelectorAll('[data-map-multi="condition"] .chip-pick__chip')]
              .map((chip) => chip.textContent);
            const body = document.querySelector("#map-check tbody");
            const cell = (row, field) => body.querySelector(`tr[data-row="${{row}}"] td[data-field="${{field}}"]`);
            const before = {{
              chips,
              joined: document.querySelector('[data-map-multi="condition"] .chip-pick__joined').textContent,
              rows: body.rows.length,
              condition: cell(2, "condition").textContent,
              changed: cell(2, "condition").classList.contains("map__cell--changed"),
              missing: body.querySelector('tr[data-row="4"]').textContent,
              qc: body.querySelector('tr[data-row="3"] .map__cell--warn').textContent,
              confirm: document.querySelector("#map-confirm").hidden ? "" : document.querySelector("#map-confirm").textContent,
              button: document.querySelector("#map-apply").textContent,
            }};
            const rendered = new Promise((resolve) => {{
              const original = render;
              render = (snap) => {{ render = original; original(snap); resolve(); }};
            }});
            document.querySelector("#map-apply").click();
            await rendered;
            return {{ before, report: document.querySelector("#map-report").textContent,
                      error: document.querySelector("#error").hidden }};
            """
        )
        before = state["before"]
        self.assertEqual(before["chips"], ["1dose\u00d7", "2treatment\u00d7"])
        self.assertIn("dose + treatment", before["joined"])
        self.assertIn('Row 2 gives "10 IAA"', before["joined"])
        self.assertEqual(before["rows"], 3)
        self.assertEqual(before["condition"], "trp 0 \u2192 10 IAA")
        self.assertTrue(before["changed"])
        self.assertIn("No injection", before["missing"])
        self.assertEqual(before["qc"], "QC: keeps sample")
        self.assertIn("99", before["confirm"])
        self.assertIn("Unknown role QC", before["confirm"])
        self.assertEqual(before["button"], "Apply anyway")
        self.assertTrue(state["error"])
        self.assertIn("Skipped, no injection for: 99", state["report"])
        self.assertIn("Unknown role QC kept the current role", state["report"])
        rows = {
            r["injection_id"]: r
            for r in self.call("GET", "/api/injections")["injections"]
        }
        self.assertEqual(rows[IDS[1]]["condition"], "30 IAA")
        self.assertEqual(rows[IDS[1]]["role"], "sample")


if __name__ == "__main__":
    unittest.main()
