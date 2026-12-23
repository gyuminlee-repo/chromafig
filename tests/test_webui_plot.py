"""Signal plot gestures, marks, key and colours, driven with real mouse and key input.

Headless Chrome loads the page from a test server (see test_webui_page) and receives input through
the DevTools protocol, so uPlot sees the same events as from a user.
"""

from __future__ import annotations

import json
import os
import unittest

from tests.test_webui import IDS, ServerCase
from tests.test_webui_page import SETTLE, Chrome, ChromeGone, chrome_path

ALT = 1
SHIFT = 8

# Wraps one draw helper, calls drawSignal and resolves with what the helper wrote and moved to
# while drawing the new plot; a late draw of a replaced plot is passed through unrecorded.
CANVAS_SPY = """
const canvasSpy = async (name) => {
  const original = globalThis[name];
  const proto = CanvasRenderingContext2D.prototype;
  const [fill, move] = [proto.fillText, proto.moveTo];
  const texts = [];
  const moves = [];
  let done;
  const drawn = new Promise((resolve) => { done = resolve; });
  globalThis[name] = (u) => {
    if (u !== sig.plot) return original(u);
    proto.fillText = function (text, ...rest) { texts.push(text); return fill.call(this, text, ...rest); };
    proto.moveTo = function (x, y) { moves.push(x); return move.call(this, x, y); };
    try { original(u); } finally { proto.fillText = fill; proto.moveTo = move; done(); }
  };
  try { drawSignal(); await drawn; } finally { globalThis[name] = original; }
  return { texts, moves };
};
"""


@unittest.skipUnless(
    hasattr(os, "posix_spawn") and chrome_path(),
    "needs Chrome or Chromium and posix_spawn",
)
class PlotPageTest(ServerCase):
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

    def show(self, ids) -> dict:
        """Open the sequence (Peak A, 1.9 to 2.1 min), show ids with the first one focused and
        return the plot area in page pixels with the full x and y ranges."""
        self.open_and_define()
        self.chrome.navigate(self.page, self.server.url)
        self.js("render(await api('GET', '/api/injections'));")
        return self.js(
            f"""
            sig.checked = new Set({json.dumps(list(ids))});
            focusInjection({json.dumps(ids[0])});
            clearTimeout(sig.timer);
            await loadSignal();
            document.querySelector("#sig-plot").scrollIntoView({{ block: "center" }});
            const r = sig.plot.over.getBoundingClientRect();
            return {{ left: r.left, top: r.top, width: r.width, height: r.height,
                     x: [sig.plot.scales.x.min, sig.plot.scales.x.max],
                     y: [sig.plot.scales.y.min, sig.plot.scales.y.max] }};
            """
        )

    def mouse(self, kind: str, x: float, y: float, **extra) -> None:
        self.chrome.send(
            "Input.dispatchMouseEvent",
            {"type": kind, "x": x, "y": y, "button": "none", **extra},
            self.page,
        )

    def drag(self, start, end, modifiers: int = 0, button: str = "left") -> None:
        (x0, y0), (x1, y1) = start, end
        press = {"button": button, "clickCount": 1, "modifiers": modifiers}
        self.mouse("mouseMoved", x0, y0, modifiers=modifiers)
        self.mouse("mousePressed", x0, y0, **press)
        for f in (0.25, 0.5, 0.75, 1.0):
            self.mouse(
                "mouseMoved",
                x0 + (x1 - x0) * f,
                y0 + (y1 - y0) * f,
                modifiers=modifiers,
                buttons=4 if button == "middle" else 1,
            )
        self.mouse("mouseReleased", x1, y1, **press)

    def click(self, x: float, y: float, modifiers: int = 0, count: int = 1) -> None:
        for n in range(1, count + 1):
            press = {"button": "left", "clickCount": n, "modifiers": modifiers}
            self.mouse("mousePressed", x, y, **press)
            self.mouse("mouseReleased", x, y, **press)

    def key(self, name: str, code: int) -> None:
        for kind in ("rawKeyDown", "keyUp"):
            self.chrome.send(
                "Input.dispatchKeyEvent",
                {
                    "type": kind,
                    "key": name,
                    "code": name,
                    "windowsVirtualKeyCode": code,
                },
                self.page,
            )

    def scales(self) -> dict:
        return self.js(
            SETTLE
            + """
            await settle();
            return { x: [sig.plot.scales.x.min, sig.plot.scales.x.max],
                     y: [sig.plot.scales.y.min, sig.plot.scales.y.max],
                     lock: sig.yLock, stack: sig.zoomStack.length,
                     back: document.querySelector("#sig-zoom-back").disabled };
            """
        )

    def test_flat_drag_zooms_time_and_box_zoom_keeps_y_through_wheel_and_redraw(self):
        box = self.show(IDS[:2])
        left, top, w, h = box["left"], box["top"], box["width"], box["height"]

        # A drag 5 px high zooms time only; the y axis keeps following the data.
        self.drag((left + w * 0.1, top + h * 0.5), (left + w * 0.4, top + h * 0.5 + 5))
        flat = self.scales()
        self.assertLess(flat["x"][1] - flat["x"][0], (box["x"][1] - box["x"][0]) * 0.5)
        self.assertIsNone(flat["lock"])
        self.assertGreater(
            flat["y"][1] - flat["y"][0], (box["y"][1] - box["y"][0]) * 0.2
        )

        # A real box sets and locks y.
        self.drag((left + w * 0.3, top + h * 0.3), (left + w * 0.7, top + h * 0.7))
        boxed = self.scales()
        self.assertIsNotNone(boxed["lock"])
        self.assertAlmostEqual(boxed["y"][0], boxed["lock"][0])
        self.assertAlmostEqual(boxed["y"][1], boxed["lock"][1])
        self.assertEqual(boxed["stack"], 2)
        self.assertFalse(boxed["back"])

        # The wheel changes time only, and a redraw (another trace ticked) keeps the view.
        self.mouse("mouseWheel", left + w * 0.5, top + h * 0.5, deltaX=0, deltaY=-100)
        wheeled = self.scales()
        self.assertLess(
            wheeled["x"][1] - wheeled["x"][0], boxed["x"][1] - boxed["x"][0]
        )
        self.assertEqual(wheeled["y"], boxed["y"])
        self.js(
            f"""
            sig.checked.add({json.dumps(IDS[2])});
            clearTimeout(sig.timer);
            await loadSignal();
            """
        )
        redrawn = self.scales()
        self.assertEqual(redrawn["y"], boxed["y"])
        self.assertAlmostEqual(redrawn["x"][0], wheeled["x"][0])

        # The wheel zoom is a step of its own (R3-18): Backspace on the plot goes back to the
        # box zoom, then to the flat zoom with y following the data.
        self.assertEqual(wheeled["stack"], 3)
        self.click(left + w * 0.5, top + h * 0.5)
        self.key("Backspace", 8)
        unwheeled = self.scales()
        self.assertAlmostEqual(unwheeled["x"][0], boxed["x"][0])
        self.assertAlmostEqual(unwheeled["x"][1], boxed["x"][1])
        self.assertEqual(unwheeled["lock"], boxed["lock"])
        self.key("Backspace", 8)
        back = self.scales()
        self.assertAlmostEqual(back["x"][0], flat["x"][0])
        self.assertAlmostEqual(back["x"][1], flat["x"][1])
        self.assertIsNone(back["lock"])
        self.assertEqual(back["stack"], 1)

        # Double-click resets x and y, clears the history and selects no page text.
        self.click(left + w * 0.5, top + h * 0.5, count=2)
        reset = self.scales()
        self.assertEqual(reset["x"], box["x"])
        self.assertIsNone(reset["lock"])
        self.assertEqual(reset["stack"], 0)
        self.assertTrue(reset["back"])
        self.assertEqual(self.js("return window.getSelection().toString();"), "")

    def test_shift_drag_middle_drag_and_arrow_keys_pan_without_zooming(self):
        box = self.show(IDS[:1])
        left, top, w, h = box["left"], box["top"], box["width"], box["height"]
        self.drag((left + w * 0.3, top + h * 0.5), (left + w * 0.6, top + h * 0.5))
        zoomed = self.scales()
        span = zoomed["x"][1] - zoomed["x"][0]

        self.drag(
            (left + w * 0.5, top + h * 0.5), (left + w * 0.6, top + h * 0.5), SHIFT
        )
        shifted = self.scales()
        self.assertAlmostEqual(shifted["x"][1] - shifted["x"][0], span)
        self.assertLess(shifted["x"][0], zoomed["x"][0])
        # One pan drag is one step of Previous zoom (R3-18).
        self.assertEqual(shifted["stack"], zoomed["stack"] + 1)

        self.drag(
            (left + w * 0.6, top + h * 0.5),
            (left + w * 0.5, top + h * 0.5),
            button="middle",
        )
        middle = self.scales()
        self.assertAlmostEqual(middle["x"][0], zoomed["x"][0], places=6)

        self.key("ArrowRight", 39)
        right = self.scales()
        self.assertAlmostEqual(right["x"][0] - middle["x"][0], span * 0.1, places=6)
        self.assertAlmostEqual(right["x"][1] - right["x"][0], span)
        self.assertEqual(right["stack"], middle["stack"] + 1)
        # Backspace steps back over the arrow pan to the view after the middle drag.
        self.key("Backspace", 8)
        back = self.scales()
        self.assertAlmostEqual(back["x"][0], middle["x"][0], places=6)

    def test_one_wheel_gesture_is_one_step_of_previous_zoom(self):
        # R3-18: box A, box B, a wheel zoom of several turns, then Previous zoom goes to B.
        box = self.show(IDS[:1])
        left, top, w, h = box["left"], box["top"], box["width"], box["height"]
        self.drag((left + w * 0.1, top + h * 0.5), (left + w * 0.8, top + h * 0.5 + 5))
        self.drag((left + w * 0.2, top + h * 0.5), (left + w * 0.7, top + h * 0.5 + 5))
        b = self.scales()
        # Three wheel turns dispatched in one task: no timer can end the gesture between them.
        state = self.js(
            SETTLE
            + """
            const over = sig.plot.over;
            const r = over.getBoundingClientRect();
            for (let n = 0; n < 3; n++) {
              over.dispatchEvent(new WheelEvent("wheel", { deltaY: -100, clientX: r.left + r.width / 2,
                clientY: r.top + r.height / 2, bubbles: true, cancelable: true }));
            }
            await settle();
            const wheeled = { x: [sig.plot.scales.x.min, sig.plot.scales.x.max], stack: sig.zoomStack.length };
            previousZoom();
            await settle();
            return { wheeled, x: [sig.plot.scales.x.min, sig.plot.scales.x.max], stack: sig.zoomStack.length };
            """
        )
        self.assertEqual(state["wheeled"]["stack"], b["stack"] + 1)
        self.assertLess(
            state["wheeled"]["x"][1] - state["wheeled"]["x"][0], b["x"][1] - b["x"][0]
        )
        self.assertAlmostEqual(state["x"][0], b["x"][0])
        self.assertAlmostEqual(state["x"][1], b["x"][1])
        self.assertEqual(state["stack"], b["stack"])

    def test_rt_labels_of_two_traces_never_touch_end_to_end(self):
        # R3-13: a label whose box only touches another one end to end (4.3884.387) is left
        # out, while one a few label widths away is drawn.
        self.show(IDS[:1])
        state = self.js(
            SETTLE
            + """
            await settle();
            const u = sig.plot;
            const trace = { t: [4.38, 4.388, 4.396], y: [0, 5, 0] };
            const lane = { scale: 1, lift: 0 };
            u.setScale("x", { min: 4.3, max: 4.5 });
            u.setScale("y", { min: -1, max: 10 });
            await settle();
            const x = u.valToPos(4.388, "x", true);
            const anchorY = u.valToPos(5, "y", true) - remPx("--space-1") * uPlot.pxRatio;
            const thick = remPx("--text-xs") * uPlot.pxRatio;
            const width = u.ctx.measureText("4.388").width;
            // Another trace's label right above this one, its bottom on this label's top.
            const above = { left: x - thick / 2, right: x + thick / 2, top: anchorY - 2 * width, bottom: anchorY - width };
            const touching = [above];
            drawRtLabel(u, { trace, lane, color: "#000" }, { rt: 4.388 }, touching);
            const apart = [{ ...above, left: above.left - 4 * thick, right: above.right - 4 * thick }];
            drawRtLabel(u, { trace, lane, color: "#000" }, { rt: 4.388 }, apart);
            return { touching: touching.length, apart: apart.length };
            """
        )
        self.assertEqual(state["touching"], 1)
        self.assertEqual(state["apart"], 2)

    def test_defined_peak_band_keeps_its_name_when_it_starts_left_of_the_view(self):
        # R3-17: Peak A spans 1.9 to 2.1 min; zoomed to start at 2.0 min its name stays at
        # the left edge of the plot, and a sliver narrower than the name goes unnamed.
        self.show(IDS[:1])
        state = self.js(
            SETTLE
            + """
            const u = sig.plot;
            const names = async (min) => {
              u.setScale("x", { min, max: min + 1 });
              await settle();
              const proto = CanvasRenderingContext2D.prototype;
              const fill = proto.fillText;
              const texts = [];
              proto.fillText = function (text, x, ...rest) { texts.push([text, x]); return fill.call(this, text, x, ...rest); };
              try { drawWindowBands(u); } finally { proto.fillText = fill; }
              return texts.filter(([text]) => text === "Peak A").map(([, x]) => x);
            };
            return { left: u.bbox.left, cut: await names(2.0), sliver: await names(2.095) };
            """
        )
        self.assertEqual(len(state["cut"]), 1)
        self.assertGreaterEqual(state["cut"][0], state["left"])
        self.assertEqual(state["sliver"], [])

    def test_peak_window_tool_fills_from_and_to_and_draws_the_bands(self):
        box = self.show(IDS[:1])
        left, top, w, h = box["left"], box["top"], box["width"], box["height"]
        self.js("document.querySelector('[data-tool=\"window\"]').click();")
        x0, x1 = self.js(
            """
            return [sig.plot.valToPos(1.8, "x"), sig.plot.valToPos(2.2, "x")];
            """
        )
        self.drag((left + x0, top + h * 0.4), (left + x1, top + h * 0.45))
        state = self.js(
            SETTLE
            + CANVAS_SPY
            + """
            await settle();
            const drawn = await canvasSpy("drawWindowBands");
            return { lo: document.querySelector("#peak-lo").value,
                     hi: document.querySelector("#peak-hi").value,
                     active: document.activeElement.id,
                     x: [sig.plot.scales.x.min, sig.plot.scales.x.max],
                     pressed: document.querySelector('[data-tool="window"]').getAttribute("aria-pressed"),
                     texts: drawn.texts };
            """
        )
        self.assertEqual(state["pressed"], "true")
        self.assertAlmostEqual(float(state["lo"]), 1.8, delta=0.02)
        self.assertAlmostEqual(float(state["hi"]), 2.2, delta=0.02)
        self.assertEqual(len(state["lo"].split(".")[1]), 2)
        self.assertEqual(state["active"], "peak-name")
        self.assertEqual(state["x"], box["x"])
        self.assertEqual(sorted(state["texts"]), ["New peak", "Peak A"])

        # Once the window is added, the pending band goes and the new definition shows.
        texts = self.js(
            CANVAS_SPY
            + """
            const form = document.querySelector("#peak-form");
            const added = new Promise((resolve) => form.addEventListener("reset", resolve, { once: true }));
            document.querySelector("#peak-name").value = "Peak B";
            form.requestSubmit();
            await added;
            return (await canvasSpy("drawWindowBands")).texts.sort();
            """
        )
        self.assertEqual(texts, ["Peak A", "Peak B"])

    def test_spectra_come_from_alt_click_or_the_spectrum_tool_and_are_marked(self):
        box = self.show(IDS[:1])
        left, top, w, h = box["left"], box["top"], box["width"], box["height"]
        self.js(
            """
            window.spectrumCalls = [];
            window.spectrumCalled = new Promise((resolve) => { window.spectrumResolve = resolve; });
            addSpectrumAt = (t) => { spectrumCalls.push(t); spectrumResolve(); };
            sig.clickTimer = null;
            """
        )
        self.click(left + w * 0.5, top + h * 0.5)
        self.assertIsNone(self.js("return sig.clickTimer;"))

        self.click(left + w * 0.5, top + h * 0.5, ALT)
        calls = self.js("await spectrumCalled; return spectrumCalls;")
        self.assertEqual(len(calls), 1)

        self.js(
            """
            window.spectrumCalled = new Promise((resolve) => { window.spectrumResolve = resolve; });
            document.querySelector('[data-tool="spectrum"]').click();
            """
        )
        box = self.js(
            "const r = sig.plot.over.getBoundingClientRect(); return { left: r.left, top: r.top };"
        )
        self.click(box["left"] + w * 0.25, box["top"] + h * 0.5)
        calls = self.js("await spectrumCalled; return spectrumCalls;")
        self.assertEqual(len(calls), 2)
        self.assertLess(calls[1], calls[0])

        marks = self.js(
            CANVAS_SPY
            + f"""
            sig.spectra = [{{ key: 1, id: {json.dumps(IDS[0])}, t: 2.0, label: "a", wl: [200, 300], a: [1, 2] }},
                           {{ key: 2, id: {json.dumps(IDS[3])}, t: 3.0, label: "b", wl: [200, 300], a: [1, 2] }}];
            const drawn = await canvasSpy("drawSpectrumMarks");
            return {{ moves: drawn.moves, at: sig.plot.valToPos(2.0, "x", true) }};
            """
        )
        # Only the spectrum of a shown trace is marked.
        self.assertEqual(len(marks["moves"]), 1)
        self.assertAlmostEqual(marks["moves"][0], marks["at"])

    def test_readout_replaces_the_legend_and_the_key_collapses_to_one_line(self):
        box = self.show(IDS)
        self.mouse(
            "mouseMoved",
            box["left"] + box["width"] * 0.5,
            box["top"] + box["height"] * 0.5,
        )
        state = self.js(
            """
            const list = document.querySelector("#sig-headers");
            const toggle = document.querySelector("#sig-key-toggle");
            const readout = document.querySelector("#sig-readout").textContent;
            list.style.maxWidth = "8rem";
            syncKeyToggle();
            const collapsed = { hidden: toggle.hidden, text: toggle.textContent,
                                height: list.getBoundingClientRect().height };
            toggle.click();
            const open = { text: toggle.textContent, height: list.getBoundingClientRect().height,
                           collapsed: list.classList.contains("signal__headers--collapsed") };
            return { legend: document.querySelectorAll("#sig-plot .u-legend").length,
                     readout, collapsed, open, chips: list.children.length };
            """
        )
        self.assertEqual(state["legend"], 0)
        self.assertRegex(
            state["readout"], r"^\d+\.\d{3} min  ·  001 .+: (-?\d+\.\d{2} mAU|--)"
        )
        self.assertFalse(state["collapsed"]["hidden"])
        self.assertEqual(state["collapsed"]["text"], "Show all 4 traces")
        self.assertEqual(state["open"]["text"], "Show one line")
        self.assertFalse(state["open"]["collapsed"])
        self.assertGreater(state["open"]["height"], state["collapsed"]["height"] * 2)

    def test_default_colours_follow_the_shown_set_and_reset_keeps_untouched_traces(
        self,
    ):
        self.show(IDS[2:3])
        colours = self.js(
            f"""
            for (const id of {json.dumps(list(reversed(IDS)))}) {{
              focusInjection(id);
              clearTimeout(sig.timer);
              await loadSignal();
            }}
            sig.checked = new Set({json.dumps(list(IDS[1:3]))});
            focusInjection({json.dumps(IDS[1])});
            clearTimeout(sig.timer);
            await loadSignal();
            return sig.series.map((s) => [s.id, colorOf(s.id)]);
            """
        )
        self.assertEqual(dict(colours), {IDS[1]: "#1f77b4", IDS[2]: "#d62728"})

        for injection_id in IDS[1:3]:
            self.call(
                "POST",
                "/api/edit",
                {"injection_id": injection_id, "field": "color", "value": "#000000"},
            )
        state = self.js(
            f"""
            sig.checked = new Set({json.dumps(list(IDS[:3]))});
            render(await api("GET", "/api/injections"));
            clearTimeout(sig.timer);
            await loadSignal();
            const clashed = [...document.querySelectorAll("#sig-headers .signal__chip--clash")].length;
            const note = document.querySelector("#sig-color-note");
            const noteText = note.textContent;
            const noteShown = !note.hidden;
            const untouched = colorOf({json.dumps(IDS[0])});
            await resetColors();
            clearTimeout(sig.timer);
            await loadSignal();
            return {{ clashed, note: noteText, noteShown, untouched,
                     after: colorOf({json.dumps(IDS[0])}), cleared: colorOf({json.dumps(IDS[1])}),
                     noteAfter: document.querySelector("#sig-color-note").hidden }};
            """
        )
        self.assertEqual(state["clashed"], 2)
        self.assertTrue(state["noteShown"])
        self.assertIn("nearly the same colour", state["note"])
        self.assertEqual(state["untouched"], "#1f77b4")
        self.assertEqual(state["after"], state["untouched"])
        self.assertEqual(state["cleared"], "#d62728")
        self.assertTrue(state["noteAfter"])

    def test_normalized_lanes_scale_to_the_window_with_labels_and_scale_bars(self):
        self.show(IDS)
        state = self.js(
            CANVAS_SPY
            + """
            document.querySelector('[data-layout="stack"]').click();
            clearTimeout(sig.timer);
            await loadSignal();
            const normalize = document.querySelector("#sig-normalize");
            const enabled = !normalize.disabled;
            const plain = await canvasSpy("drawLanes");
            normalize.click();
            const drawn = await canvasSpy("drawLanes");
            const tops = sig.series.map((s, i) => {
              const ys = sig.plot.data[i + 1].filter((v) => v !== null);
              return Math.max(...ys) - i * LANE_PITCH;
            });
            return { enabled, plain: plain.texts, texts: drawn.texts, tops,
                     names: sig.series.map(traceName),
                     offset: document.querySelector("#sig-offset").disabled,
                     save: document.querySelector("#sig-save").disabled };
            """
        )
        self.assertTrue(state["enabled"])
        # A plain stack has one shared scale bar (RA-15) after the lane names.
        self.assertEqual(state["plain"][: len(state["names"])], state["names"])
        self.assertEqual(len(state["plain"]), len(state["names"]) + 1)
        self.assertTrue(state["plain"][-1].endswith(" mAU"))
        for top in state["tops"]:
            self.assertAlmostEqual(top, 1.0, places=6)
        bars = [t for t in state["texts"] if t.endswith(" mAU")]
        self.assertEqual(len(bars), len(state["names"]))
        self.assertEqual([t for t in state["texts"] if t not in bars], state["names"])
        self.assertTrue(state["offset"])
        # RA-14: a view with normalised lanes can be saved, and the request says so.
        self.assertFalse(state["save"])
        body = self.js(
            """
            let sent = null;
            const original = postWithOverwrite;
            postWithOverwrite = async (url, body) => { sent = body; return null; };
            try { await saveView(document.querySelector("#sig-save")); }
            finally { postWithOverwrite = original; }
            return sent;
            """
        )
        self.assertTrue(body["normalize_lanes"])
        self.assertEqual(body["mode"], "stack")

    def test_one_focused_trace_after_ctrl_and_shift_click(self):
        # RA-02: Ctrl/Shift+click only add traces; the focus moves with a plain click or the
        # peak table menu, and the bold trace, table, readout and spectra follow it together.
        self.show(IDS[:1])
        state = self.js(
            f"""
            const ids = {json.dumps(list(IDS))};
            selectRow(ids[0], {{}});
            selectRow(ids[1], {{ ctrlKey: true }});
            selectRow(ids[2], {{ shiftKey: true }});
            clearTimeout(sig.timer);
            await loadSignal();
            const spectra = [];
            // The fixture has no .UV files; the stub below stands in for the spectrum request.
            for (const row of app.snap.injections) row.has_dad = true;
            const original = fetchSpectrum;
            fetchSpectrum = async (id, t) => {{
              spectra.push(id);
              return {{ key: spectra.length, id, t, label: id, wl: [200, 300], a: [1, 2] }};
            }};
            const look = () => {{
              const widths = Object.fromEntries(
                sig.plot.series.slice(1).map((s, k) => [sig.series[drawOrder()[k]].id, s.width]));
              return {{ focus: focusedId(), menu: document.querySelector("#sig-peaks-target").value,
                       bold: Object.keys(widths).filter((id) => widths[id] === Math.max(...Object.values(widths))),
                       row: [...document.querySelectorAll("#injections tbody tr.is-focused")].map((tr) => tr.dataset.id),
                       shown: sig.series.map((s) => s.id) }};
            }};
            try {{
              const before = look();
              await addSpectrumAt(2.0);
              const menu = document.querySelector("#sig-peaks-target");
              menu.value = ids[1];
              menu.dispatchEvent(new Event("change"));
              clearTimeout(sig.timer);
              await loadSignal();
              const after = look();
              await addSpectrumAt(2.0);
              return {{ before, after, spectra }};
            }} finally {{ fetchSpectrum = original; }}
            """
        )
        before, after = state["before"], state["after"]
        self.assertEqual(before["shown"], list(IDS[:3]))
        for look, focus in ((before, IDS[0]), (after, IDS[1])):
            self.assertEqual(look["focus"], focus)
            self.assertEqual(look["menu"], focus)
            self.assertEqual(look["bold"], [focus])
            self.assertEqual(look["row"], [focus])
        self.assertEqual(state["spectra"], [IDS[0], IDS[1]])
        # The injection focused by a plain click stays drawn when the menu focuses another.
        self.assertEqual(after["shown"], list(IDS[:3]))

    def test_overlay_keeps_injection_order_and_draws_the_focus_on_top(self):
        # RA-27: key, saved legend and request follow injection order; only the drawing
        # order puts the focused trace last, on top.
        self.show(IDS[:3])
        state = self.js(
            f"""
            focusInjection({json.dumps(IDS[1])});
            clearTimeout(sig.timer);
            await loadSignal();
            let sent = null;
            const original = postWithOverwrite;
            postWithOverwrite = async (url, body) => {{ sent = body; return null; }};
            try {{ await saveView(document.querySelector("#sig-save")); }}
            finally {{ postWithOverwrite = original; }}
            return {{ series: sig.series.map((s) => s.id),
                     chips: [...document.querySelectorAll("#sig-headers li")].map((li) => li.textContent),
                     names: sig.series.map(traceName),
                     top: sig.plot.series.at(-1).label,
                     focusLabel: sig.series.find((s) => s.id === {json.dumps(IDS[1])}).label,
                     ids: sent.ids, focus: sent.focus }};
            """
        )
        self.assertEqual(state["series"], list(IDS[:3]))
        self.assertEqual(state["chips"], state["names"])
        self.assertEqual(state["ids"], list(IDS[:3]))
        self.assertEqual(state["focus"], IDS[1])
        self.assertEqual(state["top"], state["focusLabel"])

    def test_stack_offset_fits_the_zoomed_window_until_one_is_typed(self):
        # RA-08: a tall solvent peak at 0.5 min must not flatten a zoom on a 10 mAU peak at 2 min.
        # RA-15: the stack y axis has no tick values; one scale bar gives the mAU.
        self.show(IDS[:2])
        state = self.js(
            SETTLE
            + f"""
            const t = Array.from({{ length: 401 }}, (_, k) => k * 0.01);
            const peak = (at, h) => (x) => h * Math.exp(-((x - at) ** 2) / 0.002);
            sig.series = {json.dumps(list(IDS[:2]))}.map((id, i) => ({{
              id, label: `T${{i}}`, t, y: t.map((x) => peak(0.5, 1000)(x) + peak(2, 10 * (i + 1))(x)) }}));
            document.querySelector('[data-layout="stack"]').click();
            clearTimeout(sig.timer);
            setDefaultOffset(null);
            drawSignal();
            const whole = sig.offset;
            const ticks = sig.plot.axes[1].values(sig.plot, [0, 50, 100]);
            sig.plot.setScale("x", {{ min: 1.5, max: 2.5 }});
            await settle();
            const zoomed = {{ offset: sig.offset, input: document.querySelector("#sig-offset").value,
                             lift: sig.lanes[1].lift }};
            const input = document.querySelector("#sig-offset");
            input.value = "7";
            input.dispatchEvent(new Event("input"));
            sig.plot.setScale("x", {{ min: 1.0, max: 3.0 }});
            await settle();
            const typed = sig.offset;
            sig.plot.setScale("x", {{ min: 1.5, max: 2.5 }});
            document.querySelector("#sig-offset-fit").click();
            await settle();
            return {{ whole, ticks, zoomed, typed, fit: sig.offset,
                     fitDisabled: document.querySelector("#sig-offset-fit").disabled }};
            """
        )
        # R3-12: the default offset is the tallest single trace's range in view times 1.1, so
        # lanes never cross: 1000 mAU solvent peak -> 1100; zoomed, the 20 mAU peak -> 22.
        self.assertEqual(state["whole"], 1100)
        self.assertEqual(state["ticks"], ["", "", ""])
        self.assertEqual(state["zoomed"]["offset"], 22)
        self.assertEqual(state["zoomed"]["input"], "22")
        self.assertEqual(state["zoomed"]["lift"], 22)
        self.assertEqual(state["typed"], 7)
        self.assertEqual(state["fit"], 22)
        self.assertFalse(state["fitDisabled"])


if __name__ == "__main__":
    unittest.main()
