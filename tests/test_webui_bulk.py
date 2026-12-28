"""Bulk edit of selected rows, Conc. filled from the condition, and editable peak definitions."""

from __future__ import annotations

import json
import os
import unittest
import urllib.parse

from chromafig import calibration
from tests.test_webui import IDS, ServerCase
from tests.test_webui_options import assign_conditions
from tests.test_webui_page import Chrome, ChromeGone, chrome_path

PEAK = {"name": "Peak A", "lo": 1.9, "hi": 2.1}


def _query(**params: str) -> str:
    return urllib.parse.urlencode(params)


class BulkEditApiTest(ServerCase):
    def rows(self) -> dict:
        return {
            r["injection_id"]: r
            for r in self.call("GET", "/api/injections")["injections"]
        }

    def test_batch_edit_changes_every_listed_row(self) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        edits = [
            {"injection_id": i, "field": field, "value": value}
            for i in IDS[:3]
            for field, value in (("role", "standard"), ("concentration", 2.5))
        ]
        snap = self.call("POST", "/api/edit", {"edits": edits})
        returned = {r["injection_id"]: r for r in snap["injections"]}
        for i in IDS[:3]:
            self.assertEqual(
                (returned[i]["role"], returned[i]["concentration"]), ("standard", 2.5)
            )
        self.assertEqual(returned[IDS[3]]["role"], "sample")
        self.assertIsNone(returned[IDS[3]]["concentration"])

    def test_batch_with_one_bad_edit_changes_nothing(self) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        err = self.call(
            "POST",
            "/api/edit",
            {
                "edits": [
                    {"injection_id": IDS[0], "field": "condition", "value": "new"},
                    {"injection_id": IDS[1], "field": "concentration", "value": -1},
                ]
            },
            expect=400,
        )
        self.assertIn("No row was changed", err["error"])
        self.assertIn("0 or more", err["error"])
        self.assertEqual(self.rows()[IDS[0]]["condition"], "")

        for body in ({"edits": []}, {"edits": "x"}, {"edits": [1]}):
            self.call("POST", "/api/edit", body, expect=400)


class PeakRenameApiTest(ServerCase):
    def test_rename_keeps_the_calibration_choice(self) -> None:
        self.open_and_define()
        chosen = (calibration.MODELS[-1], calibration.WEIGHTS[-1])
        self.call(
            "POST",
            "/api/calibration",
            {"peak": PEAK["name"], "model": chosen[0], "weight": chosen[1]},
        )
        snap = self.call(
            "POST",
            "/api/peaks",
            {"definitions": [{**PEAK, "name": "IAA", "lo": 1.8, "was": PEAK["name"]}]},
        )
        self.assertEqual(
            [(d["name"], d["lo"], d["hi"]) for d in snap["definitions"]],
            [("IAA", 1.8, 2.1)],
        )
        fit = self.call("GET", f"/api/calibration?{_query(peak='IAA')}")
        self.assertEqual((fit["model"], fit["weight"]), chosen)
        self.assertEqual(set(self.server.state.calibrations), {"IAA"})

        # Without `was` a re-added peak starts from the default choice.
        self.call("POST", "/api/peaks", {"definitions": []})
        self.call("POST", "/api/peaks", {"definitions": [{**PEAK, "name": "Other"}]})
        fresh = self.call("GET", f"/api/calibration?{_query(peak='Other')}")
        self.assertEqual((fresh["model"], fresh["weight"]), ("linear", "none"))

    def test_rename_to_a_taken_name_is_refused(self) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        self.call(
            "POST",
            "/api/peaks",
            {"definitions": [PEAK, {"name": "B", "lo": 3.0, "hi": 4.0}]},
        )
        err = self.call(
            "POST",
            "/api/peaks",
            {
                "definitions": [
                    {**PEAK, "name": "B", "was": PEAK["name"]},
                    {"name": "B", "lo": 3.0, "hi": 4.0},
                ]
            },
            expect=400,
        )
        self.assertIn("used twice", err["error"])
        names = [d["name"] for d in self.call("GET", "/api/injections")["definitions"]]
        self.assertEqual(names, [PEAK["name"], "B"])


@unittest.skipUnless(
    hasattr(os, "posix_spawn") and chrome_path(),
    "needs Chrome or Chromium and posix_spawn",
)
class BulkPageTest(ServerCase):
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

    def load(self) -> None:
        self.open_and_define()
        self.chrome.navigate(self.page, self.server.url)
        self.js("render(await api('GET', '/api/injections'));")

    def js(self, body: str):
        return self.chrome.run(self.page, body)

    def rows(self) -> dict:
        return {
            r["injection_id"]: r
            for r in self.call("GET", "/api/injections")["injections"]
        }

    def test_ctrl_click_selection_drives_the_action_bar(self) -> None:
        self.load()
        state = self.js(
            f"""
            const before = {{ count: $("#bulk-count").textContent,
                             disabled: $("#bulk-role-set").disabled }};
            selectRow({json.dumps(IDS[0])}, {{}});
            selectRow({json.dumps(IDS[2])}, {{ ctrlKey: true }});
            const after = {{ count: $("#bulk-count").textContent,
                            disabled: $("#bulk-role-set").disabled }};
            $("#bulk-role").value = "standard";
            await bulkSet("role", $("#bulk-role").value);
            $("#bulk-conc").value = "5";
            const button = $("#bulk-conc-set");
            // run() disables the button for the request and enables it again when it is done.
            const done = new Promise((resolve) => {{
              const watch = new MutationObserver(() => {{
                if (!button.disabled) {{ watch.disconnect(); resolve(); }}
              }});
              watch.observe(button, {{ attributes: true, attributeFilter: ["disabled"] }});
            }});
            button.click();
            await done;
            await bulkSet("include", false);
            return {{ before, after }};
            """
        )
        self.assertEqual(
            state["before"], {"count": "No rows selected", "disabled": True}
        )
        self.assertEqual(
            state["after"], {"count": "2 rows selected", "disabled": False}
        )
        rows = self.rows()
        for i in (IDS[0], IDS[2]):
            self.assertEqual(
                (rows[i]["role"], rows[i]["concentration"], rows[i]["include"]),
                ("standard", 5.0, False),
            )
        for i in (IDS[1], IDS[3]):
            self.assertEqual((rows[i]["role"], rows[i]["include"]), ("sample", True))

    def test_fill_concentration_from_condition_with_preview(self) -> None:
        self.load()
        assign_conditions(self)
        self.call(
            "POST",
            "/api/edit",
            {"injection_id": IDS[3], "field": "condition", "value": "Trp2.5 10 IAA"},
        )
        preview = self.js(
            """
            render(await api('GET', '/api/injections'));
            $("#bulk-fill").click();
            const read = () => [...$("#fill-preview").tBodies[0].rows].map((tr) => tr.cells[3].textContent);
            const first = read();
            $("#fill-which").value = "-1";
            $("#fill-which").dispatchEvent(new Event("change"));
            return { first, last: read(), summary: $("#fill-summary").textContent,
                     scope: $("#fill-scope").textContent };
            """
        )
        self.assertEqual(preview["first"], ["0", "0", "5", "2.5"])
        self.assertEqual(preview["last"], ["0", "0", "5", "10"])
        self.assertEqual(preview["scope"], "every row")
        self.assertIn("4 rows will change", preview["summary"])
        # The preview changes nothing on the server.
        self.assertTrue(all(r["concentration"] is None for r in self.rows().values()))

        self.js(
            f"""
            selectCondition("trp 0");
            $("#fill-which").value = "0";
            $("#fill-role").value = "standard";
            await applyFill();
            """
        )
        rows = self.rows()
        for i in IDS[:2]:
            self.assertEqual(
                (rows[i]["concentration"], rows[i]["role"]), (0.0, "standard")
            )
        for i in IDS[2:]:
            self.assertEqual(
                (rows[i]["concentration"], rows[i]["role"]), (None, "sample")
            )
        self.assertTrue(self.js('return $("#fill-panel").hidden;'))

    def test_peak_definition_is_edited_in_place(self) -> None:
        self.load()
        state = self.js(
            """
            app.view.peak = "Peak A";
            const row = () => $("#definitions").querySelector('tr[data-def="Peak A"]')
              || $("#definitions").querySelector("tr");
            const hi = row().querySelector('[data-def-field="hi"]');
            hi.value = "1.5";
            await editDefinition("Peak A", "hi", hi);
            const refused = { error: $("#error").textContent,
                              shown: row().querySelector('[data-def-field="hi"]').value };
            const name = row().querySelector('[data-def-field="name"]');
            name.value = "IAA";
            await editDefinition("Peak A", "name", name);
            return { refused, peak: app.view.peak,
                     names: [...$("#definitions").tBodies[0].rows].map(
                       (tr) => tr.querySelector('[data-def-field="name"]').value) };
            """
        )
        self.assertIn("greater than From", state["refused"]["error"])
        self.assertEqual(state["refused"]["shown"], "2.1")
        self.assertEqual(state["names"], ["IAA"])
        self.assertEqual(state["peak"], "IAA")
        defs = self.call("GET", "/api/injections")["definitions"]
        self.assertEqual(
            [(d["name"], d["lo"], d["hi"]) for d in defs], [("IAA", 1.9, 2.1)]
        )


if __name__ == "__main__":
    unittest.main()
