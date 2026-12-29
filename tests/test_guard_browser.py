"""Session boundaries and conflicting writes in the real browser, using synthetic rows."""

import json
import os
import unittest

from tests.test_webui import ServerCase
from tests.test_webui_page import Chrome, chrome_path


@unittest.skipUnless(os.name == "posix" and chrome_path(), "needs Chromium")
class GuardBrowserTest(ServerCase):
    def setUp(self):
        super().setUp()
        self.open_and_define()
        path = chrome_path()
        assert path is not None
        chrome = Chrome(path)
        self.addCleanup(chrome.close)
        page = chrome.open_page()
        chrome.navigate(page, self.server.url)
        self.js = lambda body: chrome.run(page, body)
        self.js("""
            render(await api("GET", "/api/injections"));
            window.id = app.snap.injections[0].injection_id;
            window.calls = [];
            const real = fetchApi;
            window.gate = new Promise(resolve => window.release = resolve);
            fetchApi = async (method, path, body) => {
              if (method === "POST") calls.push(path);
              if (path === "/api/edit" && calls.length === 1) await gate;
              return real(method, path, body);
            };
        """)

    def delay_first_definition(self):
        self.js("""
            const send = fetchApi;
            window.started = new Promise(resolve => window.sent = resolve);
            fetchApi = async (...args) => {
              const result = await send(...args);
              if (args[1] === "/api/peaks" && calls.length === 1) {
                sent();
                await gate;
              }
              return result;
            };
            window.field = key => document.querySelector(`#definitions [data-def-field="${key}"]`);
            window.typeField = (key, value) => {
              const input = field(key);
              input.focus();
              input.select();
              document.execCommand("insertText", false, value);
            };
        """)

    def test_shortcut_saves_both_bounds_before_first_response(self):
        self.delay_first_definition()
        out = os.path.join(self.tmp, "saved")
        self.js(f'$("#out-dir").value = {json.dumps(out)};')
        state = self.js("""
            typeField("lo", "1.8");
            field("hi").focus();
            await started;
            typeField("hi", "2.2");
            field("hi").dispatchEvent(new KeyboardEvent("keydown", {key:"s", ctrlKey:true, bubbles:true}));
            const before = [...calls];
            release();
            while (app.sessionBusy) await new Promise(resolve => setTimeout(resolve, 10));
            return [before, calls];
        """)
        self.assertEqual(state, [["/api/peaks"], ["/api/peaks", "/api/peaks", "/api/save"]])
        with open(os.path.join(out, "chromafig.json"), encoding="utf-8") as saved:
            self.assertEqual(json.load(saved)["peak_definitions"],
                             [{"name": "Peak A", "lo": 1.8, "hi": 2.2}])

    def test_response_preserves_focused_bound_until_blur(self):
        self.delay_first_definition()
        state = self.js("""
            typeField("lo", "1.8");
            field("hi").focus();
            await started;
            typeField("hi", "1.85");
            release();
            await changesSettled();
            document.activeElement.blur();
            await changesSettled();
            return currentDefinitions();
        """)
        self.assertEqual(state, [{"name": "Peak A", "lo": 1.8, "hi": 1.85}])

    def test_invalid_queued_bound_cancels_save_but_not_next_edit(self):
        self.delay_first_definition()
        state = self.js("""
            typeField("lo", "2");
            field("hi").focus();
            await started;
            typeField("hi", "1.95");
            saveFromMenu();
            release();
            while (app.sessionBusy) await new Promise(resolve => setTimeout(resolve, 10));
            const error = $("#error").textContent;
            typeField("hi", "2.2");
            field("hi").blur();
            await changesSettled();
            return [error, calls, currentDefinitions()];
        """)
        self.assertIn("greater than From", state[0])
        self.assertEqual(state[1], ["/api/peaks", "/api/peaks"])
        self.assertEqual(state[2], [{"name": "Peak A", "lo": 2, "hi": 2.2}])

    def test_rename_then_edit_add_and_remove_use_latest_definitions(self):
        self.delay_first_definition()
        state = self.js("""
            typeField("name", "Renamed");
            field("lo").focus();
            await started;
            typeField("lo", "1.8");
            field("lo").blur();
            $("#peak-name").value = "B";
            $("#peak-lo").value = "2";
            $("#peak-hi").value = "2.3";
            $("#peak-form").requestSubmit();
            $("#definitions tbody button").click();
            const posted = [];
            const send = fetchApi;
            fetchApi = (...args) => {
              if (args[1] === "/api/peaks") posted.push(args[2].definitions.map(d => [d.name, d.lo]));
              return send(...args);
            };
            release();
            await changesSettled();
            return posted;
        """)
        self.assertEqual(state, [[["Renamed", 1.8]], [["Renamed", 1.8], ["B", 2]], [["B", 2]]])

    def test_shortcut_commits_focused_cell_before_save(self):
        state = self.js("""
            const cell = app.rows.get(id).querySelector('[data-field="condition"]');
            cell.focus();
            document.execCommand("insertText", false, "typed");
            let saved;
            const done = new Promise(resolve => saved = resolve);
            postSave = async () => { calls.push("save"); saved(rowOf(id).condition); };
            cell.dispatchEvent(new KeyboardEvent("keydown", {key:"s", ctrlKey:true, bubbles:true}));
            await new Promise(resolve => setTimeout(resolve, 0));
            const before = [...calls];
            release();
            return [before, await done, calls];
        """)
        self.assertEqual(state, [["/api/edit"], "typed", ["/api/edit", "save"]])

    def test_conflicting_changes_and_open_wait_in_order(self):
        state = self.js("""
            const first = sendEdit(id, "condition", "first");
            const last = sendEdit(id, "condition", "last");
            let atOpen;
            window.confirm = () => { atOpen = rowOf(id).condition; return false; };
            const opening = openPath({path: app.snap.seq_dir});
            await new Promise(resolve => setTimeout(resolve, 0));
            const before = [...calls];
            release();
            await Promise.all([first, last, opening]);
            return [before, atOpen, rowOf(id).condition, calls];
        """)
        self.assertEqual(state, [["/api/edit"], "last", "last",
                                 ["/api/edit", "/api/edit", "/api/open"]])

    def test_restore_confirms_after_edit(self):
        state = self.js("""
            let seen;
            window.confirm = () => { seen = rowOf(id).condition; return false; };
            const edit = sendEdit(id, "condition", "pending");
            const restore = restoreSession("unused");
            release();
            await Promise.all([edit, restore]);
            return [seen, calls];
        """)
        self.assertEqual(state, ["pending", ["/api/edit"]])

    def test_failed_edit_cancels_save_without_blocking_next_edit(self):
        state = self.js("""
            postSave = async () => { calls.push("save"); };
            const bad = sendEdit(id, "concentration", -1);
            saveFromMenu();
            release();
            await bad;
            await new Promise(resolve => setTimeout(resolve, 0));
            await sendEdit(id, "concentration", 2);
            return [calls, rowOf(id).concentration, document.body.inert];
        """)
        self.assertEqual(state, [["/api/edit", "/api/edit"], 2, False])

    def test_invalid_focused_concentration_stops_shortcut(self):
        state = self.js("""
            const cell = app.rows.get(id).querySelector('[data-field="concentration"]');
            cell.focus();
            document.execCommand("insertText", false, "2,5");
            postSave = async () => { calls.push("save"); };
            saveFromMenu();
            await new Promise(resolve => setTimeout(resolve, 0));
            return [calls, cell.getAttribute("aria-invalid"), $("#error").hidden];
        """)
        self.assertEqual(state, [[], "true", False])

    def test_calibration_after_save_warns_on_exit(self):
        self.call("POST", "/api/save", {"output_dir": os.path.join(self.tmp, "saved")})
        state = self.js("""
            render(await api("GET", "/api/injections"));
            const before = app.snap.unsaved_changes;
            await loadCalibration({model:"origin"});
            const leave = new Event("beforeunload", {cancelable:true});
            window.dispatchEvent(leave);
            return [before, app.snap.unsaved_changes, leave.defaultPrevented,
                    $("#table-unsaved").textContent.startsWith("1 change")];
        """)
        self.assertEqual(state, [0, 1, True, True])
