"""Reviewing the data in the page: step 02 conditions, step 05 tables, calibration without
standards, purity spectra, the overwrite question and the page icon.

Headless Chrome loads the page from a test server and runs app.js (see test_webui_page).
"""

from __future__ import annotations

import json
import os
import unittest

from tests.test_webui import IDS, ServerCase
from tests.test_webui_options import assign_conditions
from tests.test_webui_page import Chrome, ChromeGone, chrome_path

# Resolves once the overwrite dialog is open; the page opens it after the first POST is refused.
DIALOG_OPEN = """
const dialogOpen = () => new Promise((resolve) => {
  const dialog = document.querySelector("#overwrite");
  if (dialog.open) return resolve();
  const watch = new MutationObserver(() => {
    if (dialog.open) { watch.disconnect(); resolve(); }
  });
  watch.observe(dialog, { attributes: true, attributeFilter: ["open"] });
});
"""


@unittest.skipUnless(
    hasattr(os, "posix_spawn") and chrome_path(),
    "needs Chrome or Chromium and posix_spawn",
)
class ReviewPageTest(ServerCase):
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

    def load(
        self, definitions: list[dict] | None = None, *, grouped: bool = False
    ) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        if grouped:
            assign_conditions(self)
        self.call(
            "POST",
            "/api/peaks",
            {"definitions": definitions or [{"name": "Peak A", "lo": 1.9, "hi": 2.1}]},
        )
        self.chrome.navigate(self.page, self.server.url)
        self.js("render(await api('GET', '/api/injections'));")

    def js(self, body: str):
        return self.chrome.run(self.page, body)

    def edit(self, injection_id: str, field: str, value) -> None:
        self.call(
            "POST",
            "/api/edit",
            {"injection_id": injection_id, "field": field, "value": value},
        )

    def test_results_filter_by_exact_column_value_and_by_peak(self) -> None:
        # Peak A at 2 min in 001, 002 and 004; Peak B at 4 min in 003.
        self.load(
            [
                {"name": "Peak A", "lo": 1.9, "hi": 2.1},
                {"name": "Peak B", "lo": 3.9, "hi": 4.1},
            ],
            grouped=True,
        )
        state = self.js(
            """
            await loadResults();
            const cells = (column) => {
              const at = [...document.querySelectorAll("#results-table thead th")]
                .findIndex((th) => th.dataset.column === column);
              return [...document.querySelectorAll("#results-table tbody tr")]
                .map((tr) => tr.children[at].textContent);
            };
            const pick = (column, value) => {
              const menu = document.querySelector(`#results-filters [data-filter="${column}"]`);
              menu.value = value;
              menu.dispatchEvent(new Event("change"));
            };
            const all = cells("peak_name").length;
            pick("condition", "trp 0");
            const conditions = cells("condition");
            const options = [...document.querySelector('#results-filters [data-filter="condition"]').options]
              .map((o) => o.textContent);
            const peakButton = () => [...document.querySelectorAll("#results-peaks button")]
              .find((b) => b.textContent === "Peak B");
            peakButton().click();
            const peaksOfB = cells("peak_name");
            const pressed = peakButton().getAttribute("aria-pressed");
            const prism = document.querySelector("#prism-peak").value;
            pick("condition", "");
            const peakB = cells("peak_name");
            const copied = resultsTableText(currentResultTable()).split("\\n").length - 1;
            [...document.querySelectorAll("#results-tabs button")].find((b) => b.textContent === "Summary").click();
            const summaryPeaks = cells("peak_name");
            return { all, conditions, options, peaksOfB, pressed, prism, peakB, copied, summaryPeaks,
                     peakField: !document.querySelector("#results-peaks-field").hidden };
            """
        )
        self.assertEqual(state["all"], 8)
        # "trp 5" contains "trp" but is not "trp 0"; the substring search returned both.
        self.assertEqual(state["conditions"], ["trp 0"] * 4)
        self.assertEqual(state["options"], ["All", "(empty)", "trp 0", "trp 5"])
        self.assertEqual(state["peaksOfB"], ["Peak B", "Peak B"])
        self.assertEqual(state["pressed"], "true")
        self.assertEqual(state["prism"], "Peak B")
        self.assertEqual(state["peakB"], ["Peak B"] * 4)
        self.assertEqual(state["copied"], 4)
        self.assertTrue(state["summaryPeaks"])
        self.assertEqual(set(state["summaryPeaks"]), {"Peak B"})
        self.assertTrue(state["peakField"])

    def test_results_headers_have_units_and_the_table_counts_and_hides_columns(
        self,
    ) -> None:
        self.load(grouped=True)
        state = self.js(
            """
            await loadResults();
            const heads = () => [...document.querySelectorAll("#results-table thead th")];
            const before = heads().map((th) => th.dataset.column);
            const label = document.querySelector("#results-columns-label").textContent;
            const count = document.querySelector("#results-count").textContent;
            const menu = document.querySelector('#results-filters [data-filter="condition"]');
            menu.value = "trp 0";
            menu.dispatchEvent(new Event("change"));
            const filtered = document.querySelector("#results-count").textContent;
            const box = document.querySelector('#results-columns-list [data-column="window_lo_min"]');
            box.checked = true;
            box.dispatchEvent(new Event("change"));
            const after = heads().map((th) => th.dataset.column);
            const area = heads().find((th) => th.dataset.column === "area");
            const wrap = document.querySelector("#results-table-wrap");
            const firstCell = document.querySelector("#results-table tbody td");
            return {
              areaText: area.textContent, areaTitle: area.title, before, label, count, filtered, after,
              rt: heads().find((th) => th.dataset.column === "rt_min").textContent,
              transform: getComputedStyle(area).textTransform,
              sticky: getComputedStyle(firstCell).position,
              areaInside: area.getBoundingClientRect().right <= wrap.getBoundingClientRect().right,
              copiedHead: resultsTableText(currentResultTable()).split("\\n")[0].split("\\t"),
              areaCell: document.querySelector(`#results-table tbody td:nth-child(${heads().indexOf(area) + 1})`).className,
              summary: (() => {
                app.results.tab = "summary";
                renderResults(app.results.data);
                return heads().map((th) => th.textContent);
              })(),
            };
            """
        )
        self.assertEqual(state["areaText"], "Area (mAU·s)")
        self.assertEqual(state["rt"], "RT (min)")
        self.assertEqual(state["areaTitle"], "area in the CSV")
        self.assertEqual(state["transform"], "none")
        for column in (
            "vial",
            "wavelength",
            "window_lo_min",
            "window_hi_min",
            "n_candidates",
        ):
            self.assertNotIn(column, state["before"])
        self.assertEqual(state["label"], "Columns (5 hidden)")
        self.assertEqual(state["count"], "4 rows")
        self.assertEqual(state["filtered"], "4 rows (2 shown)")
        self.assertIn("window_lo_min", state["after"])
        self.assertEqual(state["sticky"], "sticky")
        self.assertEqual(state["areaCell"], "num")
        for label in (
            "n",
            "Mean area (mAU·s)",
            "SD area (mAU·s)",
            "SEM area (mAU·s)",
            "CV (%)",
        ):
            self.assertIn(label, state["summary"])
        self.assertTrue(state["areaInside"])
        # Copy table keeps the CSV names of the shown columns.
        self.assertEqual(state["copiedHead"], state["after"])

    def test_rows_without_a_condition_are_listed_and_marked(self) -> None:
        self.load(grouped=True)
        state = self.js(
            f"""
            const banner = document.querySelector("#unassigned");
            const links = [...banner.querySelectorAll("button")].map((b) => b.textContent);
            const marked = (id) => ({{
              row: app.rows.get(id).classList.contains("is-unassigned"),
              mark: !app.rows.get(id).querySelector(".unassigned-mark").hidden,
            }});
            app.table.condition = "trp 0";
            renderOverview(app.snap);
            applyTableView(app.snap);
            const hiddenBefore = app.rows.get({json.dumps(IDS[3])}).hidden;
            banner.querySelector("button").click();
            const input = app.rows.get({json.dumps(IDS[3])}).querySelector('[data-field="condition"]');
            return {{ text: banner.textContent, links, empty: marked({json.dumps(IDS[3])}),
                     filled: marked({json.dumps(IDS[0])}), hiddenBefore,
                     shownAfter: !app.rows.get({json.dumps(IDS[3])}).hidden,
                     focused: document.activeElement === input }};
            """
        )
        self.assertEqual(state["links"], [IDS[3]])
        self.assertIn("Overlays show individual traces", state["text"])
        self.assertIn(
            "Group means, bars, summary.csv, statistics and Prism tables omit this row",
            state["text"],
        )
        self.assertEqual(state["empty"], {"row": True, "mark": True})
        self.assertEqual(state["filled"], {"row": False, "mark": False})
        self.assertTrue(state["hiddenBefore"])
        self.assertTrue(state["shownAfter"])
        self.assertTrue(state["focused"])

    def test_condition_overview_filters_and_headers_sort(self) -> None:
        self.load(grouped=True)
        self.edit(IDS[1], "include", False)
        self.edit(IDS[0], "role", "standard")
        state = self.js(
            """
            render(await api("GET", "/api/injections"));
            const overview = () => [...document.querySelectorAll("#overview-table tbody tr")].map((tr) =>
              [tr.dataset.condition, ...[...tr.children].slice(1).map((td) => td.textContent)]);
            const shown = () => [...document.querySelector("#injections tbody").rows]
              .filter((tr) => !tr.hidden).map((tr) => tr.dataset.id);
            const rows = overview();
            const pick = (condition) =>
              document.querySelector(`#overview-table tr[data-condition="${condition}"] button`).click();
            pick("trp 0");
            const onlyTrp0 = shown();
            const allButton = !document.querySelector("#overview-all").hidden;
            pick("trp 0");
            const everyRow = shown();
            const sortBy = (field) => document.querySelector(`#injections thead [data-sort="${field}"]`).click();
            sortBy("sample_name");
            sortBy("sample_name");
            const descending = shown();
            const ariaSort = document.querySelector('#injections thead [data-sort="sample_name"]')
              .closest("th").getAttribute("aria-sort");
            sig.checked = new Set();
            selectRow(descending[0], { shiftKey: false, ctrlKey: false, metaKey: false });
            selectRow(descending[2], { shiftKey: true, ctrlKey: false, metaKey: false });
            const picked = [...sig.checked].sort();
            sortBy("sample_name");
            return { rows, onlyTrp0, allButton, everyRow, descending, ariaSort, picked, runOrder: shown() };
            """
        )
        self.assertEqual(
            state["rows"],
            [
                ["trp 0", "1", "1", "sample 1, standard 1", "1"],
                ["trp 5", "1", "0", "sample 1", "0"],
                ["", "1", "0", "sample 1", "0"],
            ],
        )
        self.assertEqual(state["onlyTrp0"], [IDS[0], IDS[1]])
        self.assertTrue(state["allButton"])
        self.assertEqual(state["everyRow"], list(IDS))
        self.assertEqual(state["descending"], list(reversed(IDS)))
        self.assertEqual(state["ariaSort"], "descending")
        self.assertEqual(state["picked"], sorted(IDS[1:]))
        self.assertEqual(state["runOrder"], list(IDS))

    def test_peak_form_error_goes_on_the_next_attempt_and_on_input(self) -> None:
        self.load()
        state = self.js(
            """
            const form = document.querySelector("#peak-form");
            const box = document.querySelector("#peak-form-error");
            const banner = document.querySelector("#error");
            const fill = (name, lo, hi) => {
              document.querySelector("#peak-name").value = name;
              document.querySelector("#peak-lo").value = lo;
              document.querySelector("#peak-hi").value = hi;
            };
            // The page is scrolled to step 04; an error there must not move it to the banner.
            document.querySelector("#step-peaks").scrollIntoView({ block: "start" });
            const top = scrollY;
            fill("X", "5", "4");
            form.requestSubmit();
            const reversed = { shown: !box.hidden, text: box.textContent, banner: !banner.hidden };
            fill("", "5", "6");
            form.requestSubmit();
            const afterInvalid = !box.hidden;
            // A window the server refuses (wholly after the run) shows under the form as well.
            const shownPeak = app.view.peak;
            const refused = new Promise((resolve) => {
              new MutationObserver((_, observer) => { observer.disconnect(); resolve(); })
                .observe(box, { childList: true });
            });
            fill("Late", "900", "901");
            form.requestSubmit();
            await refused;
            const server = { shown: !box.hidden, text: box.textContent, banner: !banner.hidden,
                             peak: app.view.peak, shownPeak, below: box.compareDocumentPosition(form) };
            const name = document.querySelector("#peak-name");
            name.value = "Y";
            name.dispatchEvent(new Event("input", { bubbles: true }));
            const afterInput = !box.hidden;
            const moved = scrollY !== top;
            showError("Cannot reach the chromafig server.");
            name.dispatchEvent(new Event("input", { bubbles: true }));
            return { reversed, afterInvalid, server, afterInput, otherKept: !banner.hidden, moved };
            """
        )
        self.assertTrue(state["reversed"]["shown"])
        self.assertIn("To greater than From", state["reversed"]["text"])
        self.assertFalse(state["reversed"]["banner"])
        self.assertFalse(state["afterInvalid"])
        self.assertTrue(state["server"]["shown"])
        self.assertIn("outside the run", state["server"]["text"])
        self.assertFalse(state["server"]["banner"])
        # The box sits after the form (DOCUMENT_POSITION_PRECEDING: the form comes first).
        self.assertEqual(state["server"]["below"], 2)
        # A refused peak leaves the figure on the peak shown before.
        self.assertEqual(state["server"]["peak"], state["server"]["shownPeak"])
        self.assertFalse(state["afterInput"])
        # Typing in the peak form leaves an error from elsewhere alone.
        self.assertTrue(state["otherKept"])
        self.assertFalse(state["moved"])
        self.assertEqual(
            [d["name"] for d in self.call("GET", "/api/injections")["definitions"]],
            ["Peak A"],
        )

    def test_calibration_without_standards_is_one_line(self) -> None:
        self.load()
        none = self.js(
            """
            await loadCalibration();
            const shown = (id) => !document.querySelector(id).hidden;
            return { note: shown("#calib-none"), body: shown("#calib-body"), error: shown("#calib-error"),
                     text: document.querySelector("#calib-none").textContent,
                     compare: document.querySelectorAll("#calib-compare tbody tr").length };
            """
        )
        self.assertEqual(
            none,
            {
                "note": True,
                "body": False,
                "error": False,
                "text": "No standards. Set role to standard and a concentration in step 02 to calibrate.",
                "compare": 0,
            },
        )
        for injection_id, level in ((IDS[0], 1.0), (IDS[1], 2.0)):
            self.edit(injection_id, "role", "standard")
            self.edit(injection_id, "concentration", level)
        two = self.js(
            """
            render(await api("GET", "/api/injections"));
            await loadCalibration();
            const error = document.querySelector("#calib-error").textContent;
            const panel = document.querySelector("#calib").innerText;
            return { note: !document.querySelector("#calib-none").hidden,
                     body: !document.querySelector("#calib-body").hidden,
                     error, times: panel.split(error).length - 1,
                     compareShown: !document.querySelector("#calib-compare").hidden };
            """
        )
        self.assertFalse(two["note"])
        self.assertTrue(two["body"])
        self.assertIn("at least", two["error"])
        self.assertEqual(two["times"], 1)
        self.assertFalse(two["compareShown"])

    def test_purity_spectra_are_named_and_drawn_in_the_trace_colour(self) -> None:
        self.load()
        state = self.js(
            f"""
            sig.checked = new Set({json.dumps([IDS[0], IDS[1]])});
            focusInjection({json.dumps(IDS[0])});
            clearTimeout(sig.timer);
            await loadSignal();
            const real = api;
            api = async (method, url, body) => {{
              if (url.startsWith("/api/purity")) {{
                return {{ up_match: 990, down_match: 985, wl_range: [200, 400], wl_used: [200, 400],
                         up_time: 1.95, apex_time: 2.0, down_time: 2.05 }};
              }}
              if (url.startsWith("/api/spectrum")) {{
                const t = Number(new URLSearchParams(url.split("?")[1]).get("t"));
                return {{ t, wl: [200, 250, 300], a: [3, 2, 1] }};
              }}
              return real(method, url, body);
            }};
            try {{
              sig.spectra = [];
              await runPurity({json.dumps(IDS[0])}, {{ index: 0, rt: 2.0 }});
              addSpectra([await fetchSpectrum({json.dumps(IDS[1])}, 2.0)]);
            }} finally {{
              api = real;
            }}
            const series = sig.specPlot.series.slice(1);
            const stroke = (s, i) => (typeof s.stroke === "function" ? s.stroke(sig.specPlot, i + 1) : s.stroke);
            return {{
              labels: sig.spectra.map((s) => s.label),
              styles: [...document.querySelectorAll("#spec-list li")].map((li) => li.dataset.style),
              strokes: series.map(stroke),
              dashes: series.map((s) => (s.dash || []).length),
              colors: [colorOf({json.dumps(IDS[0])}), colorOf({json.dumps(IDS[1])})],
            }};
            """
        )
        self.assertEqual(len(state["labels"]), 4)
        for label, role in zip(state["labels"], ("up", "apex", "down")):
            self.assertIn(f" {role} @ ", label)
        self.assertNotRegex(state["labels"][3], r" (up|apex|down) @ ")
        self.assertEqual(state["styles"], ["dashed", "solid", "dotted", "solid"])
        trace, other = state["colors"]
        self.assertNotEqual(trace, other)
        self.assertEqual(state["strokes"], [trace, trace, trace, other])
        self.assertEqual(state["dashes"], [2, 0, 2, 0])

    def test_existing_files_ask_to_overwrite_save_to_a_new_folder_or_cancel(
        self,
    ) -> None:
        self.load()
        out = os.path.join(self.tmp, "out")
        self.call("POST", "/api/save", {"output_dir": out, "error_bar": "sd"})
        before = sorted(os.listdir(out))
        answer = lambda button: self.js(  # noqa: E731
            DIALOG_OPEN
            + f"""
            window.confirm = () => {{ throw new Error("native confirm used"); }};
            document.querySelector("#out-dir").value = {json.dumps(out)};
            const saving = postWithOverwrite("/api/save", {{ output_dir: {json.dumps(out)}, error_bar: "sd" }});
            await dialogOpen();
            const dialog = document.querySelector("#overwrite");
            const shown = {{ files: dialog.querySelectorAll("#overwrite-files li").length,
                            next: document.querySelector("#overwrite-new").textContent }};
            document.querySelector({json.dumps(button)}).click();
            const result = await saving;
            return {{ shown, open: dialog.open, files: result ? result.files : null,
                     field: document.querySelector("#out-dir").value }};
            """
        )
        cancelled = answer("#overwrite-cancel")
        self.assertEqual(cancelled["shown"]["files"], len(before))
        self.assertEqual(cancelled["shown"]["next"], "Save to out_2")
        self.assertIsNone(cancelled["files"])
        self.assertFalse(cancelled["open"])
        self.assertFalse(os.path.exists(out + "_2"))

        saved = answer("#overwrite-new")
        self.assertTrue(saved["files"])
        for path in saved["files"]:
            self.assertTrue(path.startswith(out + "_2" + os.sep), path)
        self.assertEqual(saved["field"], out + "_2")
        self.assertEqual(sorted(os.listdir(out)), before)

        overwritten = answer("#overwrite-yes")
        for path in overwritten["files"]:
            self.assertTrue(path.startswith(out + os.sep), path)

    def test_page_declares_an_icon_so_no_favicon_request_fails(self) -> None:
        self.load()
        href = self.js(
            'return document.querySelector(\'link[rel="icon"]\').getAttribute("href");'
        )
        self.assertEqual(href, "data:,")


if __name__ == "__main__":
    unittest.main()
