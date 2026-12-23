"""Step 02 table edits: refused values name their row, Excel-style Enter and paste, and Undo."""

from __future__ import annotations

import json
import os
import unittest

from tests.test_webui import IDS, ServerCase
from tests.test_webui_page import Chrome, ChromeGone, chrome_path

MAP_TEXT = "Sample_Name,label,group\nS1,first,A\nS2,second,B\n"


class RefusedEditApiTest(ServerCase):
    def rows(self) -> dict:
        return {
            r["injection_id"]: r
            for r in self.call("GET", "/api/injections")["injections"]
        }

    def test_refused_edit_names_the_injection_and_sample(self) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        err = self.call(
            "POST",
            "/api/edit",
            {"injection_id": IDS[1], "field": "concentration", "value": -1},
            expect=400,
        )
        self.assertTrue(err["error"].startswith(f"{IDS[1]} (S2): "), err["error"])
        self.assertIn("0 or more", err["error"])
        self.assertEqual((err["injection_id"], err["field"]), (IDS[1], "concentration"))
        self.assertIsNone(self.rows()[IDS[1]]["concentration"])

        err = self.call(
            "POST",
            "/api/edit",
            {
                "edits": [
                    {"injection_id": IDS[0], "field": "condition", "value": "new"},
                    {"injection_id": IDS[2], "field": "role", "value": "nope"},
                ]
            },
            expect=400,
        )
        self.assertIn("No row was changed", err["error"])
        self.assertIn(f"{IDS[2]} (S3): role must be one of", err["error"])
        self.assertEqual((err["injection_id"], err["field"]), (IDS[2], "role"))
        self.assertEqual(self.rows()[IDS[0]]["condition"], "trp 0")


class UndoApiTest(ServerCase):
    def rows(self, snap: dict) -> dict:
        return {r["injection_id"]: r for r in snap["injections"]}

    def test_undo_steps_back_through_edits_pastes_and_sample_maps(self) -> None:
        snap = self.call("POST", "/api/open", {"path": self.seq})
        self.assertIsNone(snap["undo"])
        self.call("POST", "/api/undo", {}, expect=400)

        snap = self.call(
            "POST",
            "/api/edit",
            {"injection_id": IDS[0], "field": "condition", "value": "trp 9"},
        )
        self.assertEqual(snap["undo"], f"Condition of {IDS[0]} (1 row)")
        # Storing the value a cell already has is not a change to undo.
        snap = self.call(
            "POST",
            "/api/edit",
            {"injection_id": IDS[0], "field": "condition", "value": "trp 9"},
        )
        self.assertEqual(snap["undo"], f"Condition of {IDS[0]} (1 row)")

        pasted = [
            {"injection_id": i, "field": "sample_name", "value": f"P{n}"}
            for n, i in enumerate(IDS[:3])
        ]
        snap = self.call("POST", "/api/edit", {"edits": pasted})
        self.assertEqual(snap["undo"], "Edit of several cells (3 rows)")

        preview = self.call("POST", "/api/map-preview", {"text": MAP_TEXT})
        res = self.call(
            "POST", "/api/map-apply", {"text": MAP_TEXT, "mapping": preview["guess"]}
        )
        self.assertEqual(res["snapshot"]["undo"], "Sample map (2 rows)")
        self.assertEqual(self.rows(res["snapshot"])[IDS[0]]["condition"], "A")

        res = self.call("POST", "/api/undo", {})
        self.assertEqual(res["undone"], "Sample map (2 rows)")
        rows = self.rows(res["snapshot"])
        self.assertEqual([rows[i]["sample_name"] for i in IDS[:3]], ["P0", "P1", "P2"])
        self.assertEqual(rows[IDS[0]]["condition"], "trp 9")

        res = self.call("POST", "/api/undo", {})
        self.assertEqual(res["undone"], "Edit of several cells (3 rows)")
        rows = self.rows(res["snapshot"])
        self.assertEqual([rows[i]["sample_name"] for i in IDS[:3]], ["S1", "S2", "S3"])
        self.assertEqual(rows[IDS[0]]["condition"], "trp 9")

        res = self.call("POST", "/api/undo", {})
        self.assertEqual(self.rows(res["snapshot"])[IDS[0]]["condition"], "trp 0")
        self.assertIsNone(res["snapshot"]["undo"])
        self.assertEqual(res["snapshot"]["edit_count"], 0)

    def test_refused_change_and_reopen_leave_nothing_to_undo(self) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        self.call(
            "POST",
            "/api/edit",
            {"injection_id": IDS[1], "field": "concentration", "value": -1},
            expect=400,
        )
        self.assertIsNone(self.call("GET", "/api/injections")["undo"])
        self.call(
            "POST",
            "/api/edit",
            {"injection_id": IDS[1], "field": "include", "value": False},
        )
        snap = self.call("POST", "/api/open", {"path": self.seq, "discard": True})
        self.assertIsNone(snap["undo"])


@unittest.skipUnless(
    hasattr(os, "posix_spawn") and chrome_path(),
    "needs Chrome or Chromium and posix_spawn",
)
class TableEditPageTest(ServerCase):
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

    def test_refused_value_goes_back_and_its_cell_is_marked(self) -> None:
        self.load()
        state = self.js(
            f"""
            const id = {json.dumps(IDS[1])};
            const input = app.rows.get(id).querySelector('[data-field="concentration"]');
            input.focus();
            input.value = "-1";
            const stored = await sendEdit(id, "concentration", -1);
            const after = {{ stored: stored ?? null, shown: input.value,
                             invalid: input.classList.contains("is-invalid"),
                             aria: input.getAttribute("aria-invalid"),
                             error: document.querySelector("#error").textContent }};
            input.value = "2";
            input.dispatchEvent(new Event("input", {{ bubbles: true }}));
            return {{ ...after, cleared: !input.classList.contains("is-invalid") }};
            """
        )
        self.assertIsNone(state["stored"])
        self.assertEqual(state["shown"], "")
        self.assertTrue(state["invalid"])
        self.assertEqual(state["aria"], "true")
        self.assertIn(f"{IDS[1]} (S2)", state["error"])
        self.assertTrue(state["cleared"])

    def test_enter_moves_to_the_same_cell_of_the_next_row(self) -> None:
        self.load()
        state = self.js(
            f"""
            const ids = {json.dumps(list(IDS))};
            const cell = (i) => app.rows.get(ids[i]).querySelector('[data-field="condition"]');
            const press = (shiftKey) => document.activeElement.dispatchEvent(
              new KeyboardEvent("keydown", {{ key: "Enter", shiftKey, bubbles: true, cancelable: true }}));
            cell(0).focus();
            press(false);
            const down = document.activeElement === cell(1);
            press(true);
            const up = document.activeElement === cell(0);
            cell(3).focus();
            const last = press(false);  // not cancelled: no row below, the cursor stays
            return {{ down, up, last, stays: document.activeElement === cell(3) }};
            """
        )
        self.assertEqual(state, {"down": True, "up": True, "last": True, "stays": True})

    def test_pasted_column_fills_the_rows_below_in_one_change(self) -> None:
        self.load()
        state = self.js(
            f"""
            const ids = {json.dumps(list(IDS))};
            const target = app.rows.get(ids[0]).querySelector('[data-field="sample_name"]');
            const paste = (text) => {{
              const data = new DataTransfer();
              data.setData("text/plain", text);
              return target.dispatchEvent(new ClipboardEvent("paste",
                {{ clipboardData: data, bubbles: true, cancelable: true }}));
            }};
            const rendered = new Promise((resolve) => {{
              const original = render;
              render = (snap) => {{ render = original; original(snap); resolve(); }};
            }});
            target.focus();
            const handled = !paste("A\\tc1\\nB\\tc2\\r\\nC\\tc3\\n");
            await rendered;
            const shown = target.value;
            const tooLong = paste("1\\n2\\n3\\n4\\n5");
            const longError = document.querySelector("#error").textContent;
            const badRole = paste("x\\tc\\tnope");
            const roleError = document.querySelector("#error").textContent;
            const roleMarked = app.rows.get(ids[0]).querySelector('[data-field="role"]')
              .classList.contains("is-invalid");
            return {{ handled, shown, tooLong, longError, badRole, roleError, roleMarked,
                      undo: app.snap.undo }};
            """
        )
        self.assertTrue(state["handled"])
        self.assertEqual(state["shown"], "A")
        rows = self.rows()
        self.assertEqual(
            [(rows[i]["sample_name"], rows[i]["condition"]) for i in IDS],
            [("A", "c1"), ("B", "c2"), ("C", "c3"), ("S4", "")],
        )
        self.assertEqual(state["undo"], "Edit of several cells (3 rows)")
        self.assertFalse(state["tooLong"])
        self.assertIn("5 lines pasted", state["longError"])
        self.assertIn("Nothing was changed", state["longError"])
        self.assertFalse(state["badRole"])
        self.assertIn(f"Line 1 of the paste, {IDS[0]} (A)", state["roleError"])
        self.assertIn('"nope" is not a role', state["roleError"])
        self.assertTrue(state["roleMarked"])

    def test_pasted_header_line_is_skipped_or_asked_about(self) -> None:
        self.load()
        state = self.js(
            f"""
            const ids = {json.dumps(list(IDS))};
            const cell = (i, field) => app.rows.get(ids[i]).querySelector(`[data-field="${{field}}"]`);
            const asked = [];
            let answer = true;
            window.confirm = (text) => {{ asked.push(text); return answer; }};
            const report = document.querySelector("#map-report");
            // Resolves on the report line a skipped header writes, or on the render of a paste
            // that skips nothing.
            const paste = async (target, text, reports = true) => {{
              const rendered = new Promise((resolve) => {{
                if (reports) {{
                  new MutationObserver((_, observer) => {{ observer.disconnect(); resolve(); }})
                    .observe(report, {{ childList: true, characterData: true, subtree: true }});
                  return;
                }}
                const original = render;
                render = (snap) => {{ render = original; original(snap); resolve(); }};
              }});
              const data = new DataTransfer();
              data.setData("text/plain", text);
              target.focus();
              target.dispatchEvent(new ClipboardEvent("paste",
                {{ clipboardData: data, bubbles: true, cancelable: true }}));
              await rendered;
              return document.querySelector("#map-report").textContent;
            }};
            // Excel copied the header cell with the column: skipped without a question.
            const exact = await paste(cell(0, "condition"), "Condition\\r\\nc1\\r\\nc2\\r\\n");
            const exactAsked = asked.length;
            // A header of another sheet: asked; OK skips it.
            const concReport = await paste(cell(0, "concentration"), "Conc (uM)\\n1\\n2");
            // Cancel pastes the line as a value.
            answer = false;
            await paste(cell(2, "condition"), "group\\nz", false);
            return {{ exact, exactAsked, concReport, asked }};
            """
        )
        rows = self.rows()
        self.assertEqual(
            [rows[i]["condition"] for i in IDS], ["c1", "c2", "group", "z"]
        )
        self.assertEqual([rows[i]["concentration"] for i in IDS[:3]], [1.0, 2.0, None])
        self.assertEqual(
            state["exact"],
            f'Header line "Condition" skipped; 2 rows pasted from {IDS[0]} down.',
        )
        self.assertEqual(state["exactAsked"], 0)
        self.assertEqual(len(state["asked"]), 2)
        self.assertIn('"Conc (uM)" looks like a column header', state["asked"][0])
        self.assertIn('"group" looks like a column header', state["asked"][1])
        self.assertEqual(
            state["concReport"],
            f'Header line "Conc (uM)" skipped; 2 rows pasted from {IDS[0]} down.',
        )

    def test_data_lines_are_not_taken_for_a_header(self) -> None:
        self.load()
        asked = self.js(
            """
            window.confirm = () => { throw new Error("asked"); };
            return [
              pastedHeader("T1\\nT2", "condition"),
              pastedHeader("-\\nT2", "condition"),
              pastedHeader("2.5\\n5", "concentration"),
              pastedHeader("x\\tT1\\tsample", "sample_name"),
              pastedHeader("Sample name\\tCondition\\nA\\tc", "sample_name"),
            ];
            """
        )
        self.assertEqual(asked[:4], [None, None, None, None])
        self.assertEqual(asked[4], {"line": "Sample name\tCondition", "exact": True})

    def test_undo_button_puts_a_sample_map_back(self) -> None:
        self.load()
        preview = self.call("POST", "/api/map-preview", {"text": MAP_TEXT})
        self.call(
            "POST", "/api/map-apply", {"text": MAP_TEXT, "mapping": preview["guess"]}
        )
        state = self.js(
            """
            render(await api('GET', '/api/injections'));
            const button = document.querySelector("#table-undo");
            const before = { disabled: button.disabled, note: document.querySelector("#undo-note").textContent };
            const rendered = new Promise((resolve) => {
              const original = render;
              render = (snap) => { render = original; original(snap); resolve(); };
            });
            button.click();
            await rendered;
            return { before, disabled: button.disabled,
                     report: document.querySelector("#map-report").textContent };
            """
        )
        self.assertEqual(
            state["before"],
            {"disabled": False, "note": "Last change: Sample map (2 rows)"},
        )
        self.assertTrue(state["disabled"])
        self.assertEqual(state["report"], "Undone: Sample map (2 rows).")
        rows = self.rows()
        self.assertEqual(
            [(rows[i]["sample_name"], rows[i]["condition"]) for i in IDS[:2]],
            [("S1", "trp 0"), ("S2", "trp 0")],
        )


if __name__ == "__main__":
    unittest.main()
