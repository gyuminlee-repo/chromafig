"""Behaviour of the page itself: headless Chrome loads the page from a test server and drives
app.js through the DevTools protocol on a pipe (no extra Python package).

Needs a Chrome or Chromium binary: CHROMAFIG_CHROME, chromium or google-chrome on PATH, or the
Playwright browser cache. Without one, or on Windows (no posix_spawn), the tests are skipped.
"""

from __future__ import annotations

import fcntl
import glob
import json
import os
import select
import shutil
import signal
import tempfile
import time
import unittest
from unittest import mock

from chromafig import __version__
from chromafig.webui import server as server_module
from tests.test_webui import IDS, ServerCase, build_sequence
from tests.test_webui_options import assign_conditions

ANSWER_TIMEOUT_S = 30.0


def chrome_path() -> str | None:
    path = os.environ.get("CHROMAFIG_CHROME")
    if path:
        return path
    for name in (
        "chromium",
        "chromium-browser",
        "google-chrome",
        "google-chrome-stable",
    ):
        found = shutil.which(name)
        if found:
            return found
    cached = sorted(
        glob.glob(
            os.path.expanduser(
                "~/.cache/ms-playwright/chromium-*/chrome-linux64/chrome"
            )
        )
    )
    return cached[-1] if cached else None


class ChromeGone(RuntimeError):
    pass


class Chrome:
    """One headless Chrome; commands go to fd 3 and replies come from fd 4, NUL-terminated JSON."""

    def __init__(self, path: str) -> None:
        self.profile = tempfile.mkdtemp(prefix="chromafig_chrome_")
        self._id = 0
        self._buffer = b""
        self._events: list[dict] = []
        child_in, self._to_chrome = os.pipe()
        self._from_chrome, child_out = os.pipe()
        devnull = os.open(os.devnull, os.O_RDWR)
        # Lift the child's ends above 3 and 4 so the dup2 below never overwrites one with the other.
        high = [
            fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 10)
            for fd in (child_in, child_out, devnull)
        ]
        for fd in (child_in, child_out, devnull):
            os.close(fd)
        args = [
            path,
            "--headless=new",
            "--remote-debugging-pipe",
            "--no-sandbox",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-gpu",
            "--window-size=1280,900",
            f"--user-data-dir={self.profile}",
            "about:blank",
        ]
        try:
            self.pid = os.posix_spawn(
                path,
                args,
                os.environ,
                file_actions=[
                    (os.POSIX_SPAWN_DUP2, high[0], 3),
                    (os.POSIX_SPAWN_DUP2, high[1], 4),
                    (os.POSIX_SPAWN_DUP2, high[2], 1),
                    (os.POSIX_SPAWN_DUP2, high[2], 2),
                ],
            )
        finally:
            for fd in high:
                os.close(fd)

    def _read(self) -> dict:
        deadline = time.monotonic() + ANSWER_TIMEOUT_S
        while b"\0" not in self._buffer:
            left = deadline - time.monotonic()
            ready, _, _ = select.select([self._from_chrome], [], [], max(0.0, left))
            if not ready:
                raise AssertionError(
                    f"Chrome did not answer within {ANSWER_TIMEOUT_S} s"
                )
            chunk = os.read(self._from_chrome, 1 << 16)
            if not chunk:
                raise ChromeGone("Chrome closed the DevTools pipe")
            self._buffer += chunk
        raw, _, self._buffer = self._buffer.partition(b"\0")
        message = json.loads(raw)
        if (
            message.get("method") == "Page.javascriptDialogOpening"
            and message["params"].get("type") == "beforeunload"
        ):
            # The page asks before it goes while changes are not saved; a test that loads the
            # page again leaves. The reply to this command is read like any other message.
            self._post(
                "Page.handleJavaScriptDialog",
                {"accept": True},
                message.get("sessionId"),
            )
        return message

    def _post(self, method: str, params: dict, session: str | None) -> int:
        self._id += 1
        message = {"id": self._id, "method": method, "params": params}
        if session:
            message["sessionId"] = session
        data = json.dumps(message).encode("utf-8") + b"\0"
        while data:
            data = data[os.write(self._to_chrome, data) :]
        return self._id

    def send(
        self, method: str, params: dict | None = None, session: str | None = None
    ) -> dict:
        sent = self._post(method, params or {}, session)
        while True:
            reply = self._read()
            if reply.get("id") == sent:
                if "error" in reply:
                    raise AssertionError(f"{method}: {reply['error']}")
                return reply["result"]
            self._events.append(reply)

    def wait_event(self, method: str, session: str) -> dict:
        while True:
            for i, event in enumerate(self._events):
                if event.get("method") == method and event.get("sessionId") == session:
                    return self._events.pop(i)
            self._events.append(self._read())

    def open_page(self) -> str:
        target = self.send("Target.createTarget", {"url": "about:blank"})["targetId"]
        session = self.send(
            "Target.attachToTarget", {"targetId": target, "flatten": True}
        )["sessionId"]
        self.send("Page.enable", session=session)
        return session

    def navigate(self, session: str, url: str) -> None:
        self._events.clear()
        self.send("Page.navigate", {"url": url}, session)
        self.wait_event("Page.loadEventFired", session)

    def run(self, session: str, body: str):
        """Run body inside an async function on the page and return its JSON value."""
        result = self.send(
            "Runtime.evaluate",
            {
                "expression": f"(async () => {{\n{body}\n}})()",
                "awaitPromise": True,
                "returnByValue": True,
            },
            session,
        )
        if "exceptionDetails" in result:
            details = result["exceptionDetails"]
            raise AssertionError(
                details.get("exception", {}).get("description") or details.get("text")
            )
        return result["result"].get("value")

    def close(self) -> None:
        try:
            self.send("Browser.close")
            while True:
                self._read()
        except (ChromeGone, AssertionError, OSError):
            pass
        try:
            os.kill(self.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        os.waitpid(self.pid, 0)
        os.close(self._to_chrome)
        os.close(self._from_chrome)
        shutil.rmtree(self.profile, ignore_errors=True)


# Calls the page's draw hook with a spy on fillText and resolves with the texts it wrote, sorted.
LABELS_IN = """
const labelsIn = async (mode) => {
  sig.rtLabels = mode;
  const texts = [];
  const fill = CanvasRenderingContext2D.prototype.fillText;
  const marks = drawPeakMarks;
  let done;
  const drawn = new Promise((resolve) => { done = resolve; });
  drawPeakMarks = (u) => {
    CanvasRenderingContext2D.prototype.fillText = function (text, ...rest) {
      texts.push(text);
      return fill.call(this, text, ...rest);
    };
    try { marks(u); } finally { CanvasRenderingContext2D.prototype.fillText = fill; done(); }
  };
  try { drawSignal(); await drawn; } finally { drawPeakMarks = marks; }
  return texts.sort();
};
"""

# uPlot applies setScale in a microtask; this resolves after it.
SETTLE = "const settle = () => new Promise((resolve) => queueMicrotask(resolve));"


# Resolves after the next render(), which every change to the page's data goes through.
NEXT_RENDER = """
const nextRender = () => new Promise((resolve) => {
  const original = render;
  render = (snap) => { render = original; original(snap); resolve(); };
});
"""

# Resolves after the folder panel shows its next folder.
NEXT_FOLDER = """
const nextFolder = () => new Promise((resolve) => {
  const original = showFolder;
  showFolder = (data) => { showFolder = original; original(data); resolve(); };
});
"""


@unittest.skipUnless(
    hasattr(os, "posix_spawn") and chrome_path(),
    "needs Chrome or Chromium and posix_spawn",
)
class PageTest(ServerCase):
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

    def load(self, *, grouped: bool = False) -> None:
        """Open the sequence with one peak (Peak A, 1.9 to 2.1 min) and show it in the page."""
        self.open_and_define()
        if grouped:
            assign_conditions(self)
        self.chrome.navigate(self.page, self.server.url)
        # The same call the page makes at start-up, awaited so the table exists before the test acts.
        self.js("render(await api('GET', '/api/injections'));")

    def js(self, body: str):
        return self.chrome.run(self.page, body)

    def injection(self, injection_id: str) -> dict:
        rows = self.call("GET", "/api/injections")["injections"]
        return next(row for row in rows if row["injection_id"] == injection_id)

    def test_menu_bar_actions_and_shortcuts(self) -> None:
        self.chrome.navigate(self.page, self.server.url)
        closed = self.js(
            """
            render(await api('GET', '/api/injections'));
            return { version: document.querySelector("#app-version").textContent,
                     save: document.querySelector('[data-menu="save"]').disabled };
            """
        )
        self.assertEqual(closed, {"version": f"chromafig {__version__}", "save": True})

        self.load()
        out = os.path.join(self.tmp, "menu-out")
        with mock.patch.object(server_module, "_open_url", return_value=True) as opener:
            state = self.js(
                NEXT_RENDER
                + SETTLE
                + f"""
                const bar = document.querySelector("#menubar");
                const [file, view, help] = bar.querySelectorAll("details");
                const key = (k, init = {{}}) => document.body.dispatchEvent(new KeyboardEvent("keydown",
                  {{ key: k, ctrlKey: true, bubbles: true, cancelable: true, ...init }}));
                const toggled = (menu) => new Promise((resolve) =>
                  menu.addEventListener("toggle", resolve, {{ once: true }}));
                let toggle = toggled(file);
                file.open = true;
                await toggle;
                toggle = toggled(view);
                view.open = true;
                await toggle;
                const oneOpen = !file.open && view.open;
                document.querySelector('[data-step="step-save"]').click();
                const afterJump = !view.open;
                document.querySelector("#step-save").scrollIntoView({{ block: "start" }});
                const covered = document.querySelector("#step-save").getBoundingClientRect().top
                  < bar.getBoundingClientRect().bottom - 1;

                await sendEdit(app.snap.injections[0].injection_id, "sample_name", "Renamed");
                // In a text field Ctrl+Z is the field's own undo: not taken, nothing undone.
                const field = document.querySelector("#seq-path");
                field.focus();
                const fieldKept = field.dispatchEvent(new KeyboardEvent("keydown",
                  {{ key: "z", ctrlKey: true, bubbles: true, cancelable: true }}));
                await settle();
                const notUndone = app.snap.injections[0].sample_name;
                field.blur();
                document.body.focus();
                let rendered = nextRender();
                key("z");
                await rendered;
                const undone = app.snap.injections[0].sample_name;

                document.querySelector("#out-dir").value = {json.dumps(out)};
                rendered = nextRender();
                const saveKey = !key("s");
                await rendered;
                const saved = !document.querySelector("#saved").hidden;

                const openKey = !key("o");
                const focused = document.activeElement.id;
                const panel = !document.querySelector("#browser").hidden;

                const status = document.querySelector("#menu-status");
                const announced = new Promise((resolve) => new MutationObserver((_, observer) => {{
                  observer.disconnect();
                  resolve();
                }}).observe(status, {{ childList: true, characterData: true, subtree: true }}));
                help.open = true;
                document.querySelector('[data-link="guide"]').click();
                await announced;
                return {{ oneOpen, afterJump, covered, fieldKept, notUndone, undone, saveKey, saved, openKey, focused, panel,
                         status: document.querySelector("#menu-status").textContent,
                         error: document.querySelector("#error").hidden ? "" : document.querySelector("#error").textContent }};
                """
            )
        self.assertEqual(state["error"], "")
        self.assertTrue(state["oneOpen"])
        self.assertTrue(state["afterJump"])
        self.assertFalse(state["covered"])
        self.assertTrue(state["fieldKept"])
        self.assertEqual(state["notUndone"], "Renamed")
        self.assertEqual(state["undone"], "S1")
        self.assertTrue(state["saveKey"])
        self.assertTrue(state["saved"])
        self.assertTrue(os.path.isfile(os.path.join(out, "chromafig.json")))
        self.assertTrue(state["openKey"])
        self.assertEqual(state["focused"], "seq-path")
        self.assertTrue(state["panel"])
        opener.assert_called_once_with(server_module.HELP_LINKS["guide"])
        self.assertIn("in the browser", state["status"])

        # At a phone width the message stays on the bar's one line.
        metrics = {"width": 390, "height": 800, "deviceScaleFactor": 1, "mobile": True}
        self.chrome.send("Emulation.setDeviceMetricsOverride", metrics, self.page)
        try:
            heights = self.js(
                """
                await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
                return { bar: document.querySelector("#menubar").getBoundingClientRect().height,
                         status: document.querySelector("#menu-status").getBoundingClientRect().height };
                """
            )
        finally:
            self.chrome.send("Emulation.clearDeviceMetricsOverride", {}, self.page)
        self.assertLessEqual(heights["status"], heights["bar"])

    def test_description_is_metadata_and_overlays_need_no_condition(self) -> None:
        self.load()
        source = self.injection(IDS[0])
        self.assertTrue(source["description"])
        state = self.js(
            """
            clearTimeout(app.figureTimer);
            await loadFigure();
            const first = document.querySelector("#injections tbody tr");
            const description = first.querySelector(".cell-description");
            const legend = [...document.querySelectorAll("#figure svg text")].map(t => t.textContent);
            const fresh = {
              description: description.innerText,
              visible: description.getClientRects().length > 0,
              editable: Boolean(first.querySelector('[data-field="description"]')),
              condition: first.querySelector('[data-field="condition"]').value,
              groups: document.querySelectorAll("#cond-list .cond").length,
              traces: app.snap.injections.map(row => legend.includes(row.sample_name)),
              table: document.querySelector("#step-table").innerText,
            };
            await sendEdit(first.dataset.id, "condition", "Group A");
            return { fresh, after: first.querySelector(".cell-description").innerText,
                     group: document.querySelector("#cond-list .cond").dataset.condition };
            """
        )
        fresh = state["fresh"]
        self.assertTrue(fresh["visible"])
        self.assertEqual(fresh["description"], f"Description: {source['description']}")
        self.assertFalse(fresh["editable"])
        self.assertEqual((fresh["condition"], fresh["groups"]), ("", 0))
        self.assertEqual(fresh["traces"], [True] * len(IDS))
        self.assertIn("optional for overlays", fresh["table"])
        self.assertNotIn("not in figures", fresh["table"])
        self.assertEqual(state["after"], fresh["description"])
        self.assertEqual(state["group"], "Group A")

    def test_layout_buttons_leave_the_figure_kind_alone(self) -> None:
        self.load()
        state = self.js(
            """
            const pressed = () => Object.fromEntries(
              [...document.querySelectorAll("[data-layout], [data-kind]")]
                .map((b) => [b.dataset.layout ?? b.dataset.kind, b.getAttribute("aria-pressed")]));
            document.querySelector('[data-layout="stack"]').click();
            const afterStack = { kind: app.view.kind, pressed: pressed() };
            document.querySelector('[data-kind="quant"]').click();
            const afterQuant = { kind: app.view.kind, pressed: pressed(), layout: sig.layout };
            clearTimeout(app.figureTimer);
            await loadFigure();
            return { afterStack, afterQuant,
                     svg: Boolean(document.querySelector("#figure svg")),
                     message: document.querySelector("#figure .viewer__empty")?.textContent ?? null };
            """
        )
        self.assertEqual(state["afterStack"]["kind"], "chromatogram")
        self.assertEqual(
            state["afterStack"]["pressed"],
            {
                "overlay": "false",
                "stack": "true",
                "chromatogram": "true",
                "quant": "false",
                "calibration": "false",
                "concentration": "false",
            },
        )
        self.assertEqual(state["afterQuant"]["kind"], "quant")
        self.assertEqual(state["afterQuant"]["layout"], "stack")
        self.assertEqual(
            state["afterQuant"]["pressed"],
            {
                "overlay": "false",
                "stack": "true",
                "chromatogram": "false",
                "quant": "true",
                "calibration": "false",
                "concentration": "false",
            },
        )
        self.assertTrue(state["svg"], state["message"])

    def test_concentration_text_is_parsed_without_guessing(self) -> None:
        self.load()
        parsed = self.js(
            """
            const texts = ["2.5", " 0.5 ", ".5", "1e-3", "", "0,5", "2,5", "1,000", "0,2.5",
                           "abc", "-3", "1e999"];
            return Object.fromEntries(texts.map((t) => [t, parseConcentration(t)]));
            """
        )
        self.assertEqual(parsed["2.5"], {"value": 2.5})
        self.assertEqual(parsed[" 0.5 "], {"value": 0.5})
        self.assertEqual(parsed[".5"], {"value": 0.5})
        self.assertEqual(parsed["1e-3"], {"value": 0.001})
        self.assertEqual(parsed[""], {"value": None})
        for text in ("0,5", "2,5", "1,000", "0,2.5", "abc", "-3", "1e999"):
            self.assertNotIn("value", parsed[text], text)
            self.assertIn(text, parsed[text]["error"])
        self.assertIn("Type 2.5 ", parsed["2,5"]["error"])
        self.assertIn("1.000", parsed["1,000"]["error"])
        self.assertIn("1000", parsed["1,000"]["error"])
        self.assertIn("0 or more", parsed["-3"]["error"])

    def test_bad_concentration_text_keeps_the_stored_value(self) -> None:
        self.load()
        self.call(
            "POST",
            "/api/edit",
            {"injection_id": IDS[0], "field": "concentration", "value": 2.5},
        )
        self.js("render(await api('GET', '/api/injections'));")
        state = self.js(
            f"""
            const id = {json.dumps(IDS[0])};
            const input = app.rows.get(id).querySelector('[data-field="concentration"]');
            const typeIn = (text) => {{
              input.value = text;
              input.dispatchEvent(new Event("change"));
              return {{ shown: input.value, error: document.querySelector("#error").textContent }};
            }};
            const letters = typeIn("abc");
            const comma = typeIn("0,5");
            return {{ type: input.type, inputMode: input.inputMode, letters, comma }};
            """
        )
        self.assertEqual(state["type"], "text")
        self.assertEqual(state["inputMode"], "decimal")
        for case in ("letters", "comma"):
            self.assertEqual(state[case]["shown"], "2.5")
            self.assertIn(IDS[0], state[case]["error"])
            self.assertIn("2.5 is kept", state[case]["error"])
        self.assertEqual(self.injection(IDS[0])["concentration"], 2.5)

        self.js(
            f"""
            const id = {json.dumps(IDS[0])};
            const input = app.rows.get(id).querySelector('[data-field="concentration"]');
            input.value = "0.5";
            await editConcentration(id, input);
            """
        )
        self.assertEqual(self.injection(IDS[0])["concentration"], 0.5)

    def test_rt_labels_follow_the_menu_and_never_overlap(self) -> None:
        # Peaks at 2.000 (001), 2.017 (002) and 1.983 (004) min sit on top of each other;
        # 003 has its peak at 4.000 min.
        self.load()
        labels = self.js(
            LABELS_IN
            + f"""
            sig.checked = new Set({json.dumps(list(IDS))});
            focusInjection({json.dumps(IDS[0])});
            clearTimeout(sig.timer);
            await loadSignal();
            return {{ menu: document.querySelector("#sig-rt-labels").value,
                     focused: await labelsIn("focused"),
                     all: await labelsIn("all"),
                     none: await labelsIn("none") }};
            """
        )
        self.assertEqual(labels["menu"], "focused")
        self.assertEqual(labels["focused"], ["2.000"])
        self.assertEqual(labels["all"], ["2.000", "4.000"])
        self.assertEqual(labels["none"], [])

    def test_each_plot_lists_its_traces_once_and_reads_values_on_one_line(self) -> None:
        # The page key above a plot (signal chips, spectra list) is the only list of names:
        # no plot may also draw the uPlot legend under it, and each plot has one readout line.
        self.load()
        state = self.js(
            SETTLE
            + """
            const id = "%s";
            focusInjection(id);
            clearTimeout(sig.timer);
            await loadSignal();
            const real = api;
            api = async (method, path, body) => {
              if (path.startsWith("/api/purity")) {
                return { index: 1, rt: 2.0, start: 1.9, end: 2.1, up_match: 999, down_match: 998,
                         up_time: 1.95, apex_time: 2.0, down_time: 2.05, wl_range: [200, 400], wl_used: null };
              }
              if (path.startsWith("/api/spectrum")) {
                const q = new URLSearchParams(path.split("?")[1]);
                return { id, t: Number(q.get("t")), wl: [200, 300, 400], a: [1, 2, 1], wl_quiet: null,
                         ref: { kind: "baseline", start: 1.9, end: 2.1, text: "minus baseline 1.900 to 2.100 min" },
                         ref_note: null };
              }
              return real(method, path, body);
            };
            try {
              sig.spectra = [];
              await runPurity(id, { index: 1, rt: 2.0 }, null);
            } finally { api = real; }
            await settle();
            const middle = () => { const u = sig.specPlot; u.setCursor({ left: u.over.clientWidth / 2, top: u.over.clientHeight / 2 }); };
            const readout = () => document.querySelector("#spec-readout");
            middle();
            const raw = readout().textContent;
            sig.normalize = true;
            renderSpectra();
            await settle();  // uPlot sets the size of a new plot after the call returns
            middle();
            const normalized = readout().textContent;
            sig.specPlot.setCursor({ left: -10, top: -10 });
            const idle = readout().textContent === SPEC_READOUT_IDLE;
            sig.normalize = false;
            renderSpectra();
            await settle();
            return {
              raw, normalized, idle,
              plots: document.querySelectorAll(".uplot").length,
              legends: document.querySelectorAll(".u-legend").length,
              chips: document.querySelectorAll("#sig-headers li").length,
              listed: document.querySelectorAll("#spec-list li").length,
              signalReadout: !document.querySelector("#sig-readout").hidden,
              emptiedHidden: (() => { sig.spectra = []; renderSpectra(); return readout().hidden; })(),
            };
            """
            % IDS[0]
        )
        self.assertEqual(state["plots"], 2)
        self.assertEqual(state["legends"], 0)
        self.assertEqual((state["chips"], state["listed"]), (1, 3))
        self.assertTrue(state["signalReadout"])
        # Each mock spectrum is 1, 2, 1 at 200, 300, 400 nm, so 300 nm reads 2 (1 normalized).
        self.assertRegex(state["raw"], r"^300 nm  ·  .+: 2\.00 mAU$")
        self.assertRegex(state["normalized"], r"^300 nm  ·  .+: 1\.000$")
        self.assertTrue(state["idle"])
        self.assertTrue(state["emptiedHidden"])

    def test_peak_row_zooms_marks_and_fills_the_window(self) -> None:
        self.load()
        state = self.js(
            SETTLE
            + f"""
            const id = {json.dumps(IDS[0])};
            focusInjection(id);
            clearTimeout(sig.timer);
            await loadSignal();
            const full = [sig.plot.scales.x.min, sig.plot.scales.x.max];
            document.querySelector("#sig-peaks tbody tr td:nth-child(2)").click();
            await settle();
            const peak = sig.peakCache.get(id).peaks[0];
            const row = document.querySelector("#sig-peaks tbody tr");
            [...row.querySelectorAll("button")].find((b) => b.textContent === "Use as peak").click();
            return {{ full, zoom: [sig.plot.scales.x.min, sig.plot.scales.x.max],
                     start: peak.start, end: peak.end, rt: peak.rt, width: peak.width,
                     index: peak.index, picked: sig.picked,
                     marked: row.classList.contains("is-focused"),
                     definition: row.querySelector(".peak-defs").textContent,
                     lo: document.querySelector("#peak-lo").value,
                     hi: document.querySelector("#peak-hi").value,
                     active: document.activeElement.id }};
            """
        )
        # The fixture peak: RT 2.000 min, start and end 1.917 and 2.083 min, width 0.050 min, so
        # the peak span is RT ± width = 1.95 to 2.05 min.
        lo = max(state["start"], state["rt"] - state["width"])
        hi = min(state["end"], state["rt"] + state["width"])
        self.assertLess(state["zoom"][0], lo)
        self.assertGreater(state["zoom"][1], hi)
        self.assertLess(
            state["zoom"][1] - state["zoom"][0],
            (state["full"][1] - state["full"][0]) / 4,
        )
        self.assertEqual(state["picked"], {"id": IDS[0], "index": state["index"]})
        self.assertTrue(state["marked"])
        self.assertEqual(state["definition"], "Peak A")
        self.assertEqual((state["lo"], state["hi"]), ("1.95", "2.05"))
        self.assertEqual(state["active"], "peak-name")

    def test_peak_span_stays_on_the_peak_when_the_baseline_spans_a_cluster(
        self,
    ) -> None:
        # ChemStation start and end follow a valley-to-valley baseline across several peaks.
        self.load()
        bounds = self.js(
            """
            return [
              peakBounds({ rt: 4.829, width: 0.181, start: 2.605, end: 5.302 }),
              peakBounds({ rt: 2.0, width: 0.2, start: 1.95, end: 2.1 }),
              peakBounds({ rt: 2.0, width: null, start: 1.9, end: 2.1 }),
              peakBounds({ rt: 2.0, width: null, start: null, end: null }),
            ];
            """
        )
        self.assertAlmostEqual(bounds[0][0], 4.648)
        self.assertAlmostEqual(bounds[0][1], 5.010)
        self.assertEqual(bounds[1], [1.95, 2.1])
        self.assertEqual(bounds[2], [1.9, 2.1])
        self.assertIsNone(bounds[3])

    def test_peak_table_shows_every_row_without_an_inner_scroll(self) -> None:
        self.load()
        size = self.js(
            f"""
            const id = {json.dumps(IDS[0])};
            focusInjection(id);
            clearTimeout(sig.timer);
            await loadSignal();
            const data = sig.peakCache.get(id);
            const many = Array.from({{ length: 20 }}, (_, i) =>
              ({{ ...data.peaks[0], index: 100 + i, rt: 0.2 + i * 0.25 }}));
            sig.peakCache.set(id, {{ ...data, peaks: many }});
            renderPeaks();
            const wrap = document.querySelector("#sig-peaks").closest(".table-wrap");
            return {{ rows: document.querySelectorAll("#sig-peaks tbody tr").length,
                     scroll: wrap.scrollHeight, client: wrap.clientHeight,
                     scrollWidth: wrap.scrollWidth, clientWidth: wrap.clientWidth }};
            """
        )
        self.assertEqual(size["rows"], 20)
        self.assertLessEqual(size["scroll"], size["client"])
        self.assertLessEqual(size["scrollWidth"], size["clientWidth"])

    def test_copy_table_uses_the_displayed_precision(self) -> None:
        self.load()
        self.server.state.injections[0].peaks[0].area = 1500.0335693359375
        text = self.js(
            """
            await loadResults();
            app.results.tab = "peaks";
            renderResults(app.results.data);
            return resultsTableText(currentResultTable());
            """
        )
        rows = [line.split("\t") for line in text.split("\n")]
        area = rows[0].index("area")
        self.assertEqual(rows[1][area], "1500")
        self.assertNotIn("1500.03", text)

    def test_copy_for_prism_puts_one_condition_per_column(self) -> None:
        # Peak A: 001 and 002 (trp 0) areas 100 and 120; 003 (trp 5) not detected; 004 no condition.
        self.load(grouped=True)
        state = self.js(
            """
            let copied = null;
            writeClipboard = async (text) => { copied = text; };
            await loadResults();
            const button = document.querySelector("#prism-copy");
            await copyForPrism(button);
            const replicates = copied;
            document.querySelector("#prism-layout").value = "mean";
            await copyForPrism(button);
            return { peak: document.querySelector("#prism-peak").value, replicates, mean: copied,
                     note: document.querySelector("#prism-note").textContent,
                     button: button.textContent };
            """
        )
        self.assertEqual(state["peak"], "Peak A")
        self.assertEqual(state["replicates"], "trp 0\ttrp 5\n100.0\t\n120.0\t")
        self.assertEqual(
            state["mean"], "\ttrp 0\ttrp 5\nMean\t110.0\t\nSD\t14.14\t\nN\t2\t0"
        )
        self.assertEqual(state["button"], "Copied")
        self.assertIn(
            "2 conditions in the figure order, 2 replicates each.", state["note"]
        )
        self.assertIn("1 condition has no value", state["note"])
        self.assertIn("1 not detected", state["note"])
        self.assertIn("1 without a condition", state["note"])

        summary = self.call("GET", "/api/results")["summary"]
        at = {name: i for i, name in enumerate(summary["columns"])}
        trp0 = next(row for row in summary["rows"] if row[at["condition"]] == "trp 0")
        self.assertAlmostEqual(trp0[at["mean_area"]], 110.0, places=3)
        self.assertAlmostEqual(trp0[at["sd_area"]], 14.142, places=3)

        self.call(
            "POST",
            "/api/edit",
            {"injection_id": IDS[1], "field": "include", "value": False},
        )
        state = self.js(
            """
            let copied = null;
            writeClipboard = async (text) => { copied = text; };
            render(await api("GET", "/api/injections"));
            await loadResults();
            document.querySelector("#prism-layout").value = "replicates";
            await copyForPrism(document.querySelector("#prism-copy"));
            return { copied, note: document.querySelector("#prism-note").textContent };
            """
        )
        self.assertEqual(state["copied"], "trp 0\ttrp 5\n100.0\t")
        self.assertIn("1 excluded", state["note"])

    def test_copy_for_prism_follows_the_condition_list(self) -> None:
        self.load(grouped=True)
        self.call(
            "POST",
            "/api/figure-options",
            {"order": ["trp 5", "trp 0"], "labels": {"trp 0": "Control"}},
        )
        state = self.js(
            """
            let copied = null;
            writeClipboard = async (text) => { copied = text; };
            render(await api("GET", "/api/injections"));
            await loadResults();
            const button = document.querySelector("#prism-copy");
            await copyForPrism(button);
            const ordered = copied;
            for (const id of ["001-P1-A1-S1.D", "002-P1-A2-S2.D"]) {
              await api("POST", "/api/edit", { injection_id: id, field: "include", value: false });
            }
            await api("POST", "/api/figure-options", { hidden: [] });
            render(await api("GET", "/api/injections"));
            await loadResults();
            await copyForPrism(button);
            const excluded = copied;
            await api("POST", "/api/figure-options", { hidden: ["trp 5"] });
            render(await api("GET", "/api/injections"));
            await loadResults();
            await copyForPrism(button);
            return { ordered, excluded, hidden: copied,
                     note: document.querySelector("#prism-note").textContent,
                     quantityShown: !document.querySelector("#prism-quantity-field").hidden };
            """
        )
        self.assertEqual(state["ordered"], "trp 5\tControl\n\t100.0\n\t120.0")
        self.assertEqual(state["excluded"], "trp 5\tControl")
        self.assertEqual(state["hidden"], "Control")
        self.assertIn("hidden trp 5", state["note"])
        self.assertIn("2 excluded", state["note"])
        self.assertFalse(state["quantityShown"])

    def test_not_detected_choice_goes_to_the_server_and_the_prism_copy(self) -> None:
        self.load(grouped=True)
        state = self.js(
            """
            let copied = null;
            writeClipboard = async (text) => { copied = text; };
            let done = null;
            const original = postFigureOptions;
            postFigureOptions = (body) => (done = original(body));
            const select = document.querySelector("#view-nd");
            const before = select.value;
            select.value = "zero";
            select.dispatchEvent(new Event("change"));
            await done;
            await loadResults();
            await copyForPrism(document.querySelector("#prism-copy"));
            return { before, after: app.snap.figure_options.not_detected, shown: select.value, copied,
                     note: document.querySelector("#prism-note").textContent };
            """
        )
        self.assertEqual(state["before"], "omit")
        self.assertEqual((state["after"], state["shown"]), ("zero", "zero"))
        self.assertEqual(state["copied"], "trp 0\ttrp 5\n100.0\t0.000\n120.0\t")
        self.assertIn("1 not detected counted as 0.", state["note"])

    def test_error_bar_choice_survives_a_reload(self) -> None:
        self.load()
        self.js(
            """
            let done = null;
            const original = postFigureOptions;
            postFigureOptions = (body) => (done = original(body));
            const select = document.querySelector("#view-error");
            select.disabled = false;
            select.value = "ci95";
            select.dispatchEvent(new Event("change"));
            await done;
            """
        )
        self.assertEqual(self.call("GET", "/api/injections")["error_bar"], "ci95")
        self.chrome.navigate(self.page, self.server.url)
        state = self.js(
            """
            render(await api('GET', '/api/injections'));
            return { shown: document.querySelector("#view-error").value, view: app.view.error };
            """
        )
        self.assertEqual(state, {"shown": "ci95", "view": "ci95"})

    def test_condition_list_reorders_hides_and_sets_the_width(self) -> None:
        self.load(grouped=True)
        state = self.js(
            """
            let done = null;
            const original = postFigureOptions;
            postFigureOptions = (body) => (done = original(body));
            const names = () => [...document.querySelectorAll("#cond-list .cond")].map((li) => li.dataset.condition);
            const before = names();
            document.querySelector('[aria-label="Move trp 0 down"]').click();
            await done;
            const afterMove = names();
            const hide = document.querySelector('[aria-label="Hide trp 5"]');
            hide.checked = true;
            hide.dispatchEvent(new Event("change"));
            await done;
            const size = document.querySelector("#fig-size");
            size.value = "85";
            size.dispatchEvent(new Event("change"));
            await done;
            return {
              before,
              afterMove,
              hidden: document.querySelector('#cond-list [data-condition="trp 5"]').classList.contains("is-hidden"),
              note: document.querySelector("#fig-size-note").textContent,
              concentration: document.querySelector('[data-kind="concentration"]').disabled,
            };
            """
        )
        self.assertEqual(state["before"], ["trp 0", "trp 5"])
        self.assertEqual(state["afterMove"], ["trp 5", "trp 0"])
        self.assertTrue(state["hidden"])
        self.assertIn("85 mm", state["note"])
        self.assertTrue(state["concentration"])
        options = self.call("GET", "/api/injections")["figure_options"]
        self.assertEqual(
            (options["order"], options["hidden"], options["size"]),
            (["trp 5", "trp 0"], ["trp 5"], "85"),
        )

    def test_concentration_kind_opens_once_the_peak_has_a_fit(self) -> None:
        self.load()
        for injection_id, conc in ((IDS[0], 10.0), (IDS[1], 12.0), (IDS[3], 9.0)):
            for field, value in (("role", "standard"), ("concentration", conc)):
                self.call(
                    "POST",
                    "/api/edit",
                    {"injection_id": injection_id, "field": field, "value": value},
                )
        state = self.js(
            """
            render(await api("GET", "/api/injections"));
            await loadCalibration();
            const button = document.querySelector('[data-kind="concentration"]');
            const enabled = !button.disabled;
            button.click();
            clearTimeout(app.figureTimer);
            await loadFigure();
            return { enabled, kind: app.view.kind, error: document.querySelector("#view-error").disabled,
                     svg: document.querySelector("#figure svg")?.getAttribute("aria-label") ?? null };
            """
        )
        self.assertEqual(
            state,
            {
                "enabled": True,
                "kind": "concentration",
                "error": False,
                "svg": "concentration for Peak A",
            },
        )

    def test_calibration_kind_level_rows_and_use_in_fit(self) -> None:
        self.load()
        before = self.js(
            """
            await loadCalibration();
            return document.querySelector('[data-kind="calibration"]').disabled;
            """
        )
        self.assertTrue(before)
        for injection_id, conc in ((IDS[0], 10.0), (IDS[1], 12.0), (IDS[3], 9.0)):
            for field, value in (("role", "standard"), ("concentration", conc)):
                self.call(
                    "POST",
                    "/api/edit",
                    {"injection_id": injection_id, "field": field, "value": value},
                )
        state = self.js(
            """
            render(await api("GET", "/api/injections"));
            await loadCalibration();
            const button = document.querySelector('[data-kind="calibration"]');
            const enabled = !button.disabled;
            button.click();
            clearTimeout(app.figureTimer);
            await loadFigure();
            const shown = { kind: app.view.kind, error: document.querySelector("#view-error").disabled,
                            svg: document.querySelector("#figure svg")?.getAttribute("aria-label") ?? null };
            const levels = [...document.querySelectorAll("#calib-standards tr.calib__level")].map((tr) => tr.cells[0].textContent);
            const ticks = document.querySelectorAll('#calib-standards input[type="checkbox"]').length;
            await loadCalibration({ use_in_fit: { injection_id: "%s", use: false } });
            const row = [...document.querySelectorAll("#calib-standards tbody tr")].find((tr) => tr.textContent.includes("left out of fit"));
            return { enabled, ...shown, levels, ticks, leftOut: row?.classList.contains("is-excluded") ?? false,
                     ticked: row?.querySelector('input[type="checkbox"]').checked ?? null,
                     // Two standards left cannot be fitted, so the preview goes back to Quantification.
                     after: app.view.kind };
            """
            % IDS[0]
        )
        self.assertEqual(
            state,
            {
                "enabled": True,
                "kind": "calibration",
                "error": True,
                "svg": "calibration for Peak A",
                "levels": ["Level 9: n 1", "Level 10: n 1", "Level 12: n 1"],
                "ticks": 3,
                "leftOut": True,
                "ticked": False,
                "after": "quant",
            },
        )

    def test_disabled_calibration_kinds_say_why(self) -> None:
        self.load()
        for injection_id, conc in ((IDS[0], 10.0), (IDS[1], 10.0)):
            for field, value in (("role", "standard"), ("concentration", conc)):
                self.call(
                    "POST",
                    "/api/edit",
                    {"injection_id": injection_id, "field": field, "value": value},
                )
        state = self.js(
            """
            render(await api("GET", "/api/injections"));
            await loadCalibration();
            const button = document.querySelector('[data-kind="calibration"]');
            return { disabled: button.disabled, title: button.title,
                     placeholder: document.querySelector("#calib-unit").placeholder };
            """
        )
        self.assertTrue(state["disabled"])
        self.assertTrue(
            state["title"].startswith(
                "Needs a calibration of this peak: at least three included standards with "
                "the peak detected, at two or more concentrations. A calibration needs"
            ),
            state["title"],
        )
        self.assertEqual(state["placeholder"], "e.g. µM")

    def test_equation_box_and_missing_unit_note_on_the_calibration_kind(self) -> None:
        self.load()
        for injection_id, conc in ((IDS[0], 10.0), (IDS[1], 12.0), (IDS[3], 9.0)):
            for field, value in (("role", "standard"), ("concentration", conc)):
                self.call(
                    "POST",
                    "/api/edit",
                    {"injection_id": injection_id, "field": field, "value": value},
                )
        state = self.js(
            """
            render(await api("GET", "/api/injections"));
            await loadCalibration();
            await loadResults();
            const field = document.querySelector("#fig-annotate-field");
            const onQuant = { box: field.hidden, note: document.querySelector("#fig-unit-note").hidden };
            document.querySelector('[data-kind="calibration"]').click();
            const onCalibration = { box: field.hidden, note: document.querySelector("#fig-unit-note").textContent };
            const save = document.querySelector("#save-unit-note").hidden;
            const original = postFigureOptions;
            const sent = new Promise((resolve) => {
              postFigureOptions = async (body) => { await original(body); resolve(body); };
            });
            document.querySelector("#fig-annotate").click();
            const body = await sent;
            postFigureOptions = original;
            clearTimeout(app.figureTimer);
            await loadFigure();
            const svg = document.querySelector("#figure svg")?.textContent ?? "";
            return { onQuant, onCalibration, save, body, kept: app.snap.figure_options.annotate,
                     equation: svg.includes("R² = ") };
            """
        )
        self.assertEqual(state["onQuant"], {"box": True, "note": True})
        self.assertFalse(state["onCalibration"]["box"])
        self.assertTrue(
            state["onCalibration"]["note"].startswith(
                "Peak A has a calibration but no unit"
            ),
            state["onCalibration"],
        )
        self.assertFalse(state["save"])
        self.assertEqual(state["body"], {"annotate": True})
        self.assertTrue(state["kept"])
        self.assertTrue(state["equation"])

    def test_calibration_reload_waits_for_a_change_in_flight(self) -> None:
        self.load()
        for injection_id, conc in ((IDS[0], 10.0), (IDS[1], 12.0), (IDS[3], 9.0)):
            for field, value in (("role", "standard"), ("concentration", conc)):
                self.call(
                    "POST",
                    "/api/edit",
                    {"injection_id": injection_id, "field": field, "value": value},
                )
        state = self.js(
            """
            render(await api("GET", "/api/injections"));
            await loadCalibration();
            const real = api;
            const realSchedule = scheduleCalibration;
            const log = [];
            let posting = false;
            // Reloads scheduled from here on: the deferred one is the only one (calib.timer
            // holds an id from the load above whether or not a reload was deferred).
            let scheduled = 0;
            scheduleCalibration = () => { scheduled += 1; realSchedule(); };
            api = async (method, path, body) => {
              if (path.startsWith("/api/calibration")) log.push(`${method}${posting ? " during POST" : ""}`);
              if (method === "POST" && path === "/api/calibration") posting = true;
              try { return await real(method, path, body); } finally { if (method === "POST") posting = false; }
            };
            try {
              const change = loadCalibration({ use_in_fit: { injection_id: "%s", use: false } });
              await loadCalibration();
              await change;
            } finally {
              api = real;
              scheduleCalibration = realSchedule;
            }
            const row = [...document.querySelectorAll("#calib-standards tbody tr")].find((tr) => tr.textContent.includes("left out of fit"));
            return { log, leftOut: Boolean(row), deferredReloads: scheduled };
            """
            % IDS[0]
        )
        self.assertEqual(state["log"], ["POST"])
        self.assertTrue(state["leftOut"])
        self.assertEqual(state["deferredReloads"], 1)

    def test_overlapping_change_replies_keep_the_newest_snapshot(self) -> None:
        # Two cell edits overlap and the first reply arrives last: the table keeps the
        # second edit, which the server holds, instead of showing it as not made.
        self.load()
        state = self.js(
            f"""
            const first = {json.dumps(IDS[0])}, second = {json.dumps(IDS[1])};
            const real = fetchApi;
            let release, firstAnswered;
            const gate = new Promise((resolve) => {{ release = resolve; }});
            const answered = new Promise((resolve) => {{ firstAnswered = resolve; }});
            let calls = 0;
            fetchApi = async (method, path, body) => {{
              if (path !== "/api/edit") return real(method, path, body);
              const n = ++calls;
              const res = await real(method, path, body);
              if (n === 1) {{ firstAnswered(); await gate; }}
              return res;
            }};
            try {{
              const one = sendEdit(first, "condition", "first");
              await answered;
              await sendEdit(second, "condition", "second");
              release();
              await one;
            }} finally {{
              fetchApi = real;
            }}
            const row = (id) => app.snap.injections.find((r) => r.injection_id === id);
            return {{ first: row(first).condition, second: row(second).condition, undo: app.snap.undo }};
            """
        )
        self.assertEqual(state["first"], "first")
        self.assertEqual(state["second"], "second")
        self.assertEqual(state["undo"], f"Condition of {IDS[1]} (1 row)")

    def test_undo_waits_for_the_edit_sent_by_leaving_the_cell(self) -> None:
        # Typing in a cell and clicking Undo sends the edit (change on blur) and then the
        # undo: the undo goes after the edit has an answer, so it undoes that edit.
        self.load()
        before = self.injection(IDS[0])["condition"]
        self.call(
            "POST",
            "/api/edit",
            {"injection_id": IDS[1], "field": "condition", "value": "earlier"},
        )
        state = self.js(
            f"""
            render(await api("GET", "/api/injections"));
            const real = fetchApi;
            const realRender = render;
            const sent = [];
            let release, undoRendered, undoReplied = false;
            const gate = new Promise((resolve) => {{ release = resolve; }});
            const rendered = new Promise((resolve) => {{ undoRendered = resolve; }});
            fetchApi = async (method, path, body) => {{
              if (path === "/api/edit") {{ await gate; sent.push("edit"); }}
              if (path !== "/api/undo") return real(method, path, body);
              sent.push("undo");
              const res = await real(method, path, body);
              undoReplied = true;
              return res;
            }};
            render = (snap) => {{ realRender(snap); if (undoReplied) undoRendered(); }};
            try {{
              const edit = sendEdit({json.dumps(IDS[0])}, "condition", "typed");
              document.querySelector("#table-undo").click();
              release();
              await edit;
              await rendered;
            }} finally {{
              fetchApi = real;
              render = realRender;
            }}
            return {{ sent, report: document.querySelector("#map-report").textContent }};
            """
        )
        self.assertEqual(state["sent"], ["edit", "undo"])
        self.assertEqual(state["report"], f"Undone: Condition of {IDS[0]} (1 row).")
        self.assertEqual(self.injection(IDS[0])["condition"], before)
        self.assertEqual(self.injection(IDS[1])["condition"], "earlier")

    def test_overlapping_windows_are_listed_under_the_peak_table(self) -> None:
        self.load()
        items = self.js(
            """
            await postDefinitions([...currentDefinitions(), { name: "Peak B", lo: 2.0, hi: 2.2 }]);
            return [...document.querySelectorAll("#definitions-warnings li")].map((li) => li.textContent);
            """
        )
        self.assertEqual(len(items), 2, items)
        self.assertTrue(items[0].startswith("Peak A: Overlaps Peak B"), items)
        self.assertIn("counted for both", items[0])

    def test_spectra_scale_on_quiet_channels_and_save_what_is_shown(self) -> None:
        # RA-18, RA-07, RA-19: two purity spectra of a 3 mAU peak with +-40 mAU solvent noise
        # below 224 nm; the server marks 230 to 400 nm as the quiet channels.
        self.load()
        state = self.js(
            SETTLE
            + """
            const id = "%s";
            const wl = [];
            for (let w = 190; w <= 400; w += 2) wl.push(w);
            const spectrum = (role, height, key) => ({
              key, id, t: 4.8, role, index: 1, ref: "baseline", subtracted: true,
              label: `${id} ${role}`, wl, quiet: [230, 400],
              a: wl.map((w, i) => (w < 224 ? (i %% 2 ? 40 : -40) : height * Math.exp(-(((w - 280) / 30) ** 2)))),
            });
            sig.spectra = [spectrum("up", 1.5, 1), spectrum("apex", 3, 2)];
            sig.normalize = false;
            renderSpectra();
            await settle();
            const u = () => sig.specPlot;
            const raw = [u().scales.y.min, u().scales.y.max];
            // R3-09: the plot starts at the quiet channels and says so; Save sends no x range.
            const start = [u().scales.x.min, u().scales.x.max];
            const note = document.querySelector("#spec-quiet-note");
            const quietNote = note.hidden ? "" : note.textContent;
            const realApi = api;
            let unzoomed = null;
            api = async (method, path, body) => {
              if (path === "/api/spectra-figure") { unzoomed = body; return { files: [] }; }
              return realApi(method, path, body);
            };
            try { await saveSpectra(document.querySelector("#spec-save")); } finally { api = realApi; }
            sig.normalize = true;
            renderSpectra();
            await settle();
            const normalizedTop = Math.max(...u().data[1].filter((v, i) => wl[i] >= 230));
            const normalizedY = [u().scales.y.min, u().scales.y.max];
            sig.normalize = false;
            renderSpectra();
            await settle();
            u().setScale("x", { min: 240, max: 380 });
            u().setScale("y", { min: 0, max: 2 });
            await settle();
            const zoomed = [u().scales.x.min, u().scales.x.max, u().scales.y.min, u().scales.y.max];
            document.querySelector("#sig-view-width").value = "85";
            document.querySelector("#sig-legend").value = "inside";
            const real = api;
            let sent = null;
            api = async (method, path, body) => {
              if (path === "/api/spectra-figure") { sent = body; return { files: [] }; }
              return real(method, path, body);
            };
            try { await saveSpectra(document.querySelector("#spec-save")); } finally { api = real; }
            return { raw, normalizedTop, normalizedY, zoomed, sent, start, quietNote, unzoomed };
            """
            % IDS[0]
        )
        self.assertEqual(state["start"], [230, 400])
        self.assertIn("230 nm", state["quietNote"])
        self.assertIn("CSV keeps every channel", state["quietNote"])
        self.assertIsNone(state["unzoomed"]["x_range"])
        # name and role go with each spectrum, so the saved legend can say the injection once.
        self.assertEqual(
            [item["role"] for item in state["unzoomed"]["items"]], ["up", "apex"]
        )
        # The noise below 224 nm no longer sets the y range or the Normalize divisor.
        lo, hi = state["raw"]
        self.assertGreater(lo, -1.0)
        self.assertLess(hi, 4.0)
        self.assertGreater(hi, 3.0)
        self.assertAlmostEqual(state["normalizedTop"], 1.0)
        self.assertLess(state["normalizedY"][1], 1.2)
        # A box zoom keeps its own range.
        self.assertEqual(state["zoomed"], [240, 380, 0, 2])
        sent = state["sent"]
        self.assertEqual([item["style"] for item in sent["items"]], ["dashed", "solid"])
        self.assertEqual(sent["x_range"], [240, 380])
        self.assertEqual(sent["y_range"], [0, 2])
        self.assertEqual(sent["width_mm"], 85)
        self.assertEqual(sent["legend"], "inside")

    def test_second_purity_click_takes_its_spectra_out_instead_of_adding_them_twice(
        self,
    ) -> None:
        # R3-08: the purity spectra of a peak are added once; a second click removes them and
        # a third shows them again. A spectrum already in the list is not added again.
        self.load()
        state = self.js(
            SETTLE
            + """
            const id = "%s";
            const real = api;
            api = async (method, path, body) => {
              if (path.startsWith("/api/purity")) {
                return { index: 1, rt: 2.0, start: 1.9, end: 2.1, up_match: 999, down_match: 998,
                         up_time: 1.95, apex_time: 2.0, down_time: 2.05, wl_range: [200, 400], wl_used: null };
              }
              if (path.startsWith("/api/spectrum")) {
                const q = new URLSearchParams(path.split("?")[1]);
                return { id, t: Number(q.get("t")), wl: [200, 300, 400], a: [1, 2, 1], wl_quiet: null,
                         ref: { kind: "baseline", start: 1.9, end: 2.1, text: "minus baseline 1.900 to 2.100 min" },
                         ref_note: null };
              }
              return real(method, path, body);
            };
            const counts = [];
            try {
              sig.spectra = [];
              for (let n = 0; n < 3; n++) {
                await runPurity(id, { index: 1, rt: 2.0 }, null);
                counts.push(sig.spectra.length);
              }
              const one = sig.spectra[0];
              addSpectra([{ ...one, key: 99 }]);
              counts.push(sig.spectra.length);
            } finally { api = real; }
            await settle();
            return { counts, roles: sig.spectra.map((s) => s.role),
                     names: sig.spectra.map((s) => s.name), box: document.querySelector("#sig-purity").textContent };
            """
            % IDS[0]
        )
        self.assertEqual(state["counts"], [3, 0, 3, 3])
        self.assertEqual(state["roles"], ["up", "apex", "down"])
        self.assertEqual(len(set(state["names"])), 1)

    def test_spectra_refresh_keeps_the_list_and_the_newest_subtraction(self) -> None:
        # Each spectrum reply waits until the test lets it go, so every order is set here.
        self.load()
        state = self.js(
            """
            const id = "%s";
            const real = api;
            const held = [];
            let hold = false;
            api = async (method, path, body) => {
              if (path.startsWith("/api/spectrum")) {
                const q = new URLSearchParams(path.split("?")[1]);
                const ref = q.get("ref");
                if (hold) await new Promise((resolve) => held.push(resolve));
                return { id, t: Number(q.get("t")), wl: [200, 300, 400], a: [1, 2, 1], wl_quiet: null,
                         ref: ref === "none" ? null : { text: `minus ${ref}` }, ref_note: null };
              }
              if (path.startsWith("/api/purity")) {
                if (hold) await new Promise((resolve) => held.push(resolve));
                return { index: 1, rt: 2.0, start: 1.9, end: 2.1, up_match: 999, down_match: 998,
                         up_time: 1.95, apex_time: 2.0, down_time: 2.05, wl_range: [200, 400], wl_used: null };
              }
              return real(method, path, body);
            };
            const out = {};
            try {
              sig.spectra = [await fetchSpectrum(id, 2.0)];
              hold = true;
              // Two quick changes of the reference time; the first answer comes last.
              $("#spec-ref").value = "time";
              $("#spec-ref-time").value = "1.5";
              const r1 = refreshSpectra();
              $("#spec-ref-time").value = "1.8";
              const r2 = refreshSpectra();
              held[1](); await r2;
              held[0](); await r1;
              out.refs = sig.spectra.map((s) => s.ref);
              // A purity spectrum added while a refresh is on its way stays in the list.
              held.length = 0;
              const r3 = refreshSpectra();
              addSpectra([{ ...sig.spectra[0], key: 500, role: "apex", index: 1, ref: "baseline" }]);
              held[0](); await r3;
              out.roles = sig.spectra.map((s) => s.role);
              // The sequence opens again while a refresh and a purity are on their way.
              held.length = 0;
              const r4 = refreshSpectra();
              const purity = runPurity(id, { index: 1, rt: 2.0 }, null);
              dropSignalCache();
              resetSignal(app.snap);
              hold = false;
              for (const go of held) go();
              await r4;
              await purity;
              out.afterOpen = { spectra: sig.spectra.length, purity: sig.purity.size };
            } finally { api = real; }
            return out;
            """
            % IDS[0]
        )
        self.assertEqual(state["refs"], ["1.8"])
        self.assertEqual(state["roles"], ["", "apex"])
        self.assertEqual(state["afterOpen"], {"spectra": 0, "purity": 0})

    def test_chromatogram_kind_has_a_legend_choice_kept_in_the_options(self) -> None:
        # R3-11: the Legend menu shows for the Chromatogram kind only and goes to the server.
        self.load()
        state = self.js(
            SETTLE
            + """
            const field = document.querySelector("#fig-legend-field");
            document.querySelector('[data-kind="chromatogram"]').click();
            await settle();
            const shown = !field.hidden;
            const menu = document.querySelector("#fig-legend");
            menu.value = "inside";
            // The change handler posts at once; wait for that request, not for a tick.
            const real = api;
            let sent = null;
            api = (method, path, body) => {
              const reply = real(method, path, body);
              if (path === "/api/figure-options") sent = reply;
              return reply;
            };
            try { menu.dispatchEvent(new Event("change")); } finally { api = real; }
            if (!sent) return { shown, kept: "no request", hiddenForQuant: field.hidden };
            await sent;
            await settle();
            const snap = await api("GET", "/api/injections");
            document.querySelector('[data-kind="quant"]').click();
            await settle();
            return { shown, kept: snap.figure_options.chromatogram_legend, hiddenForQuant: field.hidden };
            """
        )
        self.assertTrue(state["shown"])
        self.assertEqual(state["kept"], "inside")
        self.assertTrue(state["hiddenForQuant"])

    def narrow(self) -> None:
        """A window at about half of a 1920 px screen, next to ChemStation."""
        self.chrome.send(
            "Emulation.setDeviceMetricsOverride",
            {"width": 900, "height": 900, "deviceScaleFactor": 1, "mobile": False},
            self.page,
        )
        self.addCleanup(
            self.chrome.send, "Emulation.clearDeviceMetricsOverride", {}, self.page
        )

    def test_key_columns_and_actions_stay_in_view_at_900_px(self) -> None:
        self.load()
        wide = self.js(
            """
            const shown = (s) => getComputedStyle(document.querySelector(s)).display !== "none";
            return { vial: shown("#injections td.col-vial"), word: shown(".overlay-head__text"),
                     minor: shown("#sig-peaks th.col-minor") };
            """
        )
        self.assertEqual(wide, {"vial": True, "word": True, "minor": True})
        self.narrow()
        state = self.js(
            f"""
            const id = {json.dumps(IDS[0])};
            const box = (el) => el.getBoundingClientRect();
            const wrap = document.querySelector("#injections").closest(".table-wrap");
            // Narrower than the test table, so it scrolls sideways as a long sequence does.
            wrap.style.width = "420px";
            const row = app.rows.get(id);
            wrap.scrollLeft = wrap.scrollWidth;
            const w = box(wrap);
            const name = box(row.querySelector(".cell-name"));
            const include = box(row.querySelector('[data-field="include"]'));
            const table = {{
              scrolled: wrap.scrollLeft > 0,
              orderAtEdge: Math.abs(box(row.querySelector(".cell-order")).left - w.left) <= 2,
              nameShown: name.left >= w.left && name.right <= w.right,
              includeShown: include.left >= name.right && include.right <= w.right,
              vial: getComputedStyle(row.querySelector(".col-vial")).display,
              word: getComputedStyle(document.querySelector(".overlay-head__text")).display,
            }};
            wrap.style.width = "";
            focusInjection(id);
            clearTimeout(sig.timer);
            await loadSignal();
            renderPeaks();
            const peaks = document.querySelector("#sig-peaks").closest(".table-wrap");
            const save = document.querySelector(".signal__savebar");
            const signal = {{
              peaksFit: peaks.scrollWidth <= peaks.clientWidth,
              minor: getComputedStyle(document.querySelector("#sig-peaks th.col-minor")).display,
              saveAfterPlot: Boolean(document.querySelector("#sig-plot").compareDocumentPosition(save)
                & Node.DOCUMENT_POSITION_FOLLOWING),
              dadHidden: document.querySelector("#sig-center-field").hidden
                && document.querySelector("#sig-bw-field").hidden,
            }};
            const defs = document.querySelector("#definitions-wrap");
            const remove = [...defs.querySelectorAll("button")].find((b) => b.textContent.trim() === "Remove");
            return {{ table, signal, defsFit: defs.scrollWidth <= defs.clientWidth,
                      removeShown: box(remove).right <= box(defs).right }};
            """
        )
        self.assertEqual(
            state["table"],
            {
                "scrolled": True,
                "orderAtEdge": True,
                "nameShown": True,
                "includeShown": True,
                "vial": "none",
                "word": "none",
            },
        )
        self.assertEqual(
            state["signal"],
            {
                "peaksFit": True,
                "minor": "none",
                "saveAfterPlot": True,
                "dadHidden": True,
            },
        )
        self.assertTrue(state["defsFit"])
        self.assertTrue(state["removeShown"])

    def test_choose_folder_walks_the_folder_panel_and_open_folder_follows_save(
        self,
    ) -> None:
        self.load()
        parent = os.path.dirname(self.seq)
        picked = self.js(
            NEXT_FOLDER
            + """
            // The default output folder is made by the first Save: the panel starts above it.
            await chooseOutputFolder();
            const items = () => [...document.querySelectorAll("#browse-list .browser__item")];
            const start = { path: app.browsePath, bar: !document.querySelector("#browse-pick").hidden,
                            panel: !document.querySelector("#browser").hidden,
                            openItem: items().some((b) => b.textContent.includes("Open this folder")) };
            const seqDir = app.seqDir;
            // A sequence in the list is walked into while picking, never opened.
            let shown = nextFolder();
            items().find((b) => b.textContent.includes("SEQ demo")).click();
            await shown;
            const intoSequence = { path: app.browsePath, open: app.snap.seq_dir === seqDir };
            shown = nextFolder();
            document.querySelector("#browse-up").click();
            await shown;
            document.querySelector("#browse-pick-use").click();
            return { start, intoSequence, out: document.querySelector("#out-dir").value,
                     picking: app.pickOutput, bar: !document.querySelector("#browse-pick").hidden };
            """
        )
        self.assertEqual(
            picked["start"],
            {"path": parent, "bar": True, "panel": True, "openItem": False},
        )
        self.assertEqual(picked["intoSequence"], {"path": self.seq, "open": True})
        self.assertEqual(picked["out"], parent)
        self.assertFalse(picked["picking"])
        self.assertFalse(picked["bar"])

        out = os.path.join(parent, "figures")
        with mock.patch.object(server_module, "_open_in_file_manager") as opener:
            state = self.js(
                NEXT_RENDER
                + f"""
                document.querySelector("#out-dir").value = {json.dumps(out)};
                const rendered = nextRender();
                document.querySelector("#save-form").requestSubmit();
                await rendered;
                const button = document.querySelector("#saved-open");
                const before = {{ shown: !button.hidden, note: !document.querySelector("#saved-open-note").hidden }};
                await button.onclick();
                return {{ before, note: document.querySelector("#saved-open-note").textContent,
                          error: document.querySelector("#error").hidden ? "" : document.querySelector("#error").textContent }};
                """
            )
        opener.assert_called_once_with(out)
        self.assertEqual(state["before"], {"shown": True, "note": False})
        self.assertEqual(state["note"], f"Opened {out} in the file manager.")
        self.assertEqual(state["error"], "")

    def test_changes_not_saved_are_shown_and_the_page_asks_before_it_goes(
        self,
    ) -> None:
        self.load()
        out = os.path.join(os.path.dirname(self.seq), "saved")
        state = self.js(
            NEXT_RENDER
            + f"""
            const asks = () => {{
              const event = new Event("beforeunload", {{ cancelable: true }});
              window.dispatchEvent(event);
              return event.defaultPrevented;
            }};
            const notes = () => [document.querySelector("#unsaved-note").textContent,
                                 document.querySelector("#table-unsaved").textContent];
            const before = {{ notes: notes(), asks: asks() }};
            document.querySelector("#out-dir").value = {json.dumps(out)};
            const rendered = nextRender();
            document.querySelector("#save-form").requestSubmit();
            await rendered;
            return {{ before, after: {{ notes: notes(), asks: asks() }} }};
            """
        )
        # Opening the sequence and adding Peak A is one change.
        text = "1 change not saved to an output folder yet, kept for the next start until you Save."
        self.assertEqual(state["before"], {"notes": [text, text], "asks": True})
        self.assertFalse(state["after"]["asks"])
        for note in state["after"]["notes"]:
            self.assertTrue(note.startswith("Every change is saved ("), note)

    def test_change_in_flight_says_saving_and_counts_as_not_saved(self) -> None:
        # R3-06: until the server has kept a change, the note says so and leaving asks.
        self.load()
        out = os.path.join(os.path.dirname(self.seq), "saved")
        self.call("POST", "/api/save", {"output_dir": out})
        state = self.js(
            f"""
            render(await api("GET", "/api/injections"));
            const asks = () => {{
              const event = new Event("beforeunload", {{ cancelable: true }});
              window.dispatchEvent(event);
              return event.defaultPrevented;
            }};
            const note = () => document.querySelector("#unsaved-note");
            const real = fetchApi;
            let release;
            const held = new Promise((resolve) => {{ release = resolve; }});
            fetchApi = async (...args) => {{ await held; return real(...args); }};
            let during;
            try {{
              const before = {{ text: note().textContent, asks: asks() }};
              const change = api("POST", "/api/edit", {{ injection_id: {json.dumps(IDS[0])}, field: "condition", value: "held" }});
              during = {{ text: note().textContent, table: document.querySelector("#table-unsaved").textContent,
                         busy: note().getAttribute("aria-busy"), asks: asks(), before }};
              release();
              render(await change);
            }} finally {{
              fetchApi = real;
            }}
            return {{ during, after: {{ text: note().textContent, busy: note().getAttribute("aria-busy"), asks: asks() }} }};
            """
        )
        self.assertTrue(
            state["during"]["before"]["text"].startswith("Every change is saved (")
        )
        self.assertFalse(state["during"]["before"]["asks"])
        self.assertEqual(state["during"]["text"], "Saving change ...")
        self.assertEqual(state["during"]["table"], "Saving change ...")
        self.assertEqual(state["during"]["busy"], "true")
        self.assertTrue(state["during"]["asks"])
        self.assertTrue(
            state["after"]["text"].startswith("1 change since the last save (")
        )
        self.assertEqual(state["after"]["busy"], "false")
        self.assertTrue(state["after"]["asks"])

    def test_cancelled_open_keeps_the_path_and_the_offer_counts_changes(self) -> None:
        # R3-07: the question names the autosave, Cancel puts the open sequence back in the
        # path field, and coming back offers the same count of changes.
        self.load()
        other = build_sequence(os.path.join(self.tmp, "other"))
        state = self.js(
            f"""
            const asked = [];
            const original = window.confirm;
            window.confirm = (message) => {{ asked.push(message); return false; }};
            try {{
              document.querySelector("#seq-path").value = {json.dumps(other)};
              await openPath({{ path: {json.dumps(other)} }});
            }} finally {{
              window.confirm = original;
            }}
            return {{ asked, path: document.querySelector("#seq-path").value, open: app.snap.seq_dir }};
            """
        )
        self.assertEqual(
            state["asked"],
            [
                f"Open {other}? Your 1 change not saved stay in the autosave and are "
                "offered when you open SEQ demo again."
            ],
        )
        self.assertEqual(state["path"], self.seq)
        self.assertEqual(state["open"], self.seq)
        self.call("POST", "/api/open", {"path": other, "discard": True})
        self.call("POST", "/api/open", {"path": self.seq})
        text = self.js(
            'render(await api("GET", "/api/injections"));'
            ' return document.querySelector("#session-offer-text").textContent;'
        )
        self.assertTrue(
            text.startswith(
                "Restore 1 change from your last session? They were kept automatically up to "
            ),
            text,
        )

    def test_a_change_over_the_offered_autosave_asks_and_cancel_keeps_it(self) -> None:
        # The reload offers the change kept in the autosave; the first change after it asks
        # before it replaces that autosave. Cancel changes nothing, OK sends it again.
        self.load()
        self.call("POST", "/api/open", {"path": self.seq, "discard": True})
        body = {"injection_id": IDS[0], "field": "condition", "value": "typed now"}
        state = self.js(
            f"""
            render(await api("GET", "/api/injections"));
            const asked = [];
            const original = window.confirm;
            const attempt = async (answer) => {{
              window.confirm = (message) => {{ asked.push(message); return answer; }};
              try {{ await api("POST", "/api/edit", {json.dumps(body)}); return "changed"; }}
              catch (error) {{ return error.message; }}
              finally {{ window.confirm = original; }}
            }};
            const cancelled = await attempt(false);
            const condition = app.snap.injections.find((r) => r.injection_id === {json.dumps(IDS[0])}).condition;
            const confirmed = await attempt(true);
            return {{ asked, cancelled, condition, confirmed }};
            """
        )
        self.assertEqual(len(state["asked"]), 2)
        self.assertTrue(state["asked"][0].startswith("Make this change? It replaces"))
        self.assertTrue(
            state["cancelled"].startswith("Not changed."), state["cancelled"]
        )
        self.assertNotEqual(state["condition"], "typed now")
        self.assertEqual(state["confirmed"], "changed")
        self.assertEqual(self.injection(IDS[0])["condition"], "typed now")

    def test_save_over_the_offered_autosave_asks_and_cancel_keeps_it(self) -> None:
        # Save removes the autosave on offer, so it asks as a change does: Cancel writes
        # nothing, OK sends the save again with discard.
        self.load()
        self.call("POST", "/api/open", {"path": self.seq, "discard": True})
        out = os.path.join(self.tmp, "page_saved")
        state = self.js(
            f"""
            render(await api("GET", "/api/injections"));
            const asked = [];
            const original = window.confirm;
            const attempt = async (answer) => {{
              window.confirm = (message) => {{ asked.push(message); return answer; }};
              try {{ return (await postSave({{ output_dir: {json.dumps(out)} }})).files; }}
              catch (error) {{ return error.message; }}
              finally {{ window.confirm = original; }}
            }};
            const cancelled = await attempt(false);
            const written = await attempt(true);
            return {{ asked, cancelled, written }};
            """
        )
        self.assertEqual(len(state["asked"]), 2)
        self.assertTrue(state["asked"][0].startswith("Save? It removes"))
        self.assertTrue(state["cancelled"].startswith("Not saved."), state["cancelled"])
        self.assertIn(os.path.join(out, "chromafig.json"), state["written"])
        self.assertFalse(server_module.autosave_path(self.seq).exists())

    def test_overlapping_changes_over_the_offered_autosave_ask_once(self) -> None:
        # Two change requests sent before the first answer are both refused. After OK on
        # the first question, the other refusal is resent with discard and not asked again;
        # opening a sequence clears that answer.
        self.load()
        self.call("POST", "/api/open", {"path": self.seq, "discard": True})
        body = {"injection_id": IDS[0], "field": "condition", "value": "typed now"}
        state = self.js(
            f"""
            render(await api("GET", "/api/injections"));
            const asked = [];
            const answers = [true, false];
            const originalConfirm = window.confirm;
            const originalFetch = window.fetch;
            // The first answer is held until the second has arrived, so both requests reach
            // the server before any question is answered and resent.
            let secondArrived;
            const second = new Promise((resolve) => {{ secondArrived = resolve; }});
            let calls = 0;
            window.fetch = (...args) => {{
              const [url, init] = args;
              const asking = CHANGE_URLS.has(String(url)) && !JSON.parse(init?.body || "{{}}").discard;
              if (!asking) return originalFetch(...args);
              calls += 1;
              const answer = originalFetch(...args);
              if (calls === 1) return second.then(() => answer);
              if (calls === 2) answer.then(secondArrived, secondArrived);
              return answer;
            }};
            window.confirm = (message) => {{ asked.push(message); return answers.shift(); }};
            const attempt = async (url, change) => {{
              try {{ await api("POST", url, change); return "changed"; }}
              catch (error) {{ return error.message; }}
            }};
            let results;
            try {{
              results = await Promise.all([
                attempt("/api/edit", {json.dumps(body)}),
                attempt("/api/figure-options", {{ annotate: true }}),
              ]);
            }} finally {{
              window.confirm = originalConfirm;
              window.fetch = originalFetch;
            }}
            const flagged = app.offerDiscarded;
            await openPath({{ path: {json.dumps(self.seq)}, discard: true }});
            return {{ asked, results, flagged, afterOpen: app.offerDiscarded }};
            """
        )
        self.assertEqual(len(state["asked"]), 1, state["asked"])
        self.assertEqual(state["results"], ["changed", "changed"])
        self.assertIs(state["flagged"], True)
        self.assertIs(state["afterOpen"], False)

    def test_save_before_any_peak_says_only_the_session_was_written(self) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        self.call(
            "POST",
            "/api/edit",
            {"injection_id": IDS[0], "field": "condition", "value": "kept"},
        )
        self.chrome.navigate(self.page, self.server.url)
        self.js("render(await api('GET', '/api/injections'));")
        out = os.path.join(os.path.dirname(self.seq), "table only")
        state = self.js(
            NEXT_RENDER
            + f"""
            document.querySelector("#out-dir").value = {json.dumps(out)};
            const rendered = nextRender();
            document.querySelector("#save-form").requestSubmit();
            await rendered;
            return {{ count: document.querySelector("#saved-count").textContent,
                      files: [...document.querySelectorAll("#saved-files li")].map((li) => li.textContent),
                      error: document.querySelector("#error").hidden ? "" : document.querySelector("#error").textContent }};
            """
        )
        self.assertEqual(state["error"], "")
        self.assertEqual(state["files"], [os.path.join(out, "chromafig.json")])
        self.assertTrue(
            state["count"].startswith("Only the session (chromafig.json) was written")
        )

    def test_untick_on_a_peaks_row_names_the_other_peaks_with_undo(self) -> None:
        # R3-04: Include is one switch for every peak; Peak B has no peak in the fixture.
        self.load()
        self.call(
            "POST",
            "/api/peaks",
            {
                "definitions": [
                    {"name": "Peak A", "lo": 1.9, "hi": 2.1},
                    {"name": "Peak B", "lo": 1.0, "hi": 1.2},
                ]
            },
        )
        state = self.js(
            f"""
            render(await api("GET", "/api/injections"));
            await loadResults();
            app.results.tab = "peaks";
            renderResults(app.results.data);
            const id = {json.dumps(IDS[0])};
            const row = [...document.querySelectorAll("#results-table tbody tr")].find(
              (tr) => tr.querySelector(`[aria-label="Include ${{id}}"]`)
                && [...tr.cells].some((td) => td.textContent === "Peak A"));
            const input = row.querySelector("input[type=checkbox]");
            const original = sendEdit;
            let sent = null;
            sendEdit = (...args) => (sent = original(...args));
            input.checked = false;
            input.dispatchEvent(new Event("change"));
            await sent;
            const box = document.querySelector("#results-include-note");
            const note = {{ text: box.textContent, hidden: box.hidden, title: input.title }};
            const include = async () =>
              (await api("GET", "/api/injections")).injections.find((r) => r.injection_id === id).include;
            const unticked = await include();
            document.querySelector("#results-include-undo").click();
            await sent;
            sendEdit = original;
            return {{ note, unticked, undone: await include(), hiddenAfter: box.hidden }};
            """
        )
        self.assertEqual(
            state["note"]["text"],
            f"Include is one switch for every peak: {IDS[0]} is also left out of Peak B "
            "(not detected). Undo",
        )
        self.assertFalse(state["note"]["hidden"])
        self.assertTrue(state["note"]["title"].endswith("of every peak"))
        self.assertFalse(state["unticked"])
        self.assertTrue(state["undone"])
        self.assertTrue(state["hiddenAfter"])

    def test_statistics_box_says_why_no_pair_is_tested(self) -> None:
        # R3-14: trp 5 has no detected value, so only one condition can be tested.
        self.load(grouped=True)
        self.call("POST", "/api/statistics", {"enabled": True})
        state = self.js(
            """
            render(await api("GET", "/api/injections"));
            selectKind("quant");
            await loadResults();
            const box = document.querySelector("#stat-untested");
            const onQuant = { text: box.textContent, hidden: box.hidden };
            selectKind("chromatogram");
            const method = () => document.querySelector("#stat-note").textContent;
            const onlySignificant = method();
            renderStatistics({ ...app.snap, statistics: { ...app.snap.statistics, show_ns: true } });
            return { onQuant, onChromatogram: box.hidden, onlySignificant, every: method() };
            """
        )
        self.assertEqual(
            state["onQuant"],
            {
                "text": "Not tested: trp 5 has no value; a test needs two conditions "
                "with 2 or more values.",
                "hidden": False,
            },
        )
        self.assertTrue(state["onChromatogram"])
        self.assertIn(
            "Only pairs with p < 0.05 get a bracket;", state["onlySignificant"]
        )
        self.assertIn("Every tested pair gets a bracket;", state["every"])

    def test_save_lists_fits_to_check_with_a_way_to_their_panel(self) -> None:
        # R3-03: the server builds calibration_notes; the page lists them above Save.
        self.load()
        state = self.js(
            """
            render(await api("GET", "/api/injections"));
            await loadResults();
            app.results.data.calibration_notes = [{ peak: "Peak A", check: true, r2: -2.369,
              warning: "R² -2.37 is below 0.99.", shared: true, owners: ["IAA"] }];
            renderCalibrationNotes();
            const box = document.querySelector("#save-calib-note");
            const shown = { text: box.textContent, hidden: box.hidden };
            const original = openCalibrationOf;
            let opened = null;
            openCalibrationOf = (peak) => (opened = original(peak));
            box.querySelector("button").click();
            await opened;
            openCalibrationOf = original;
            return { shown, peak: app.view.peak, panel: !document.querySelector("#calib").hidden };
            """
        )
        self.assertEqual(
            state["shown"]["text"],
            "Save also writes the calibration and concentration figures and CSVs of these "
            "peaks; check them first:Peak A: Check fit (R² -2.37): R² -2.37 is below "
            "0.99; every standard level comes from the shared Conc. column, while IAA has "
            "levels of its own. Open calibration",
        )
        self.assertFalse(state["shown"]["hidden"])
        self.assertEqual((state["peak"], state["panel"]), ("Peak A", True))

    def test_prism_note_and_saved_list_carry_the_flag_note(self) -> None:
        # R3-02: the flag note of a concentration table, in the Prism note and the file list.
        self.load(grouped=True)
        flag = "Of the 2 measured values copied, 2 are below the LOD."
        state = self.js(
            f"""
            let copied = null;
            writeClipboard = async (text) => {{ copied = text; }};
            render(await api("GET", "/api/injections"));
            await loadResults();
            const tables = app.results.data.prism["Peak A"];
            tables.concentration = {{ ...tables.area, unit: "µM", flag_note: {json.dumps(flag)} }};
            document.querySelector("#prism-quantity").value = "concentration";
            await copyForPrism(document.querySelector("#prism-copy"));
            const csv = "/out/Peak A_concentration_prism.csv";
            renderSavedFiles({{ files: ["/out/peaks.csv", csv], notes: {{ [csv]: {json.dumps(flag)} }},
                                folder: null }});
            return {{ note: document.querySelector("#prism-note").textContent,
                      items: [...document.querySelectorAll("#saved-files li")].map((li) => li.textContent),
                      spans: document.querySelectorAll("#saved-files .files__note").length }};
            """
        )
        self.assertTrue(
            state["note"].startswith("Copied Peak A concentrations"), state["note"]
        )
        self.assertIn(flag, state["note"])
        self.assertEqual(
            state["items"],
            ["/out/peaks.csv", f"/out/Peak A_concentration_prism.csv{flag}"],
        )
        self.assertEqual(state["spans"], 1)


if __name__ == "__main__":
    unittest.main()
