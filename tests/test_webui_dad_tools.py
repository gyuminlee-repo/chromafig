"""DAD tools of the signal viewer on a synthetic cube: several extract wavelengths, refused
wavelengths, background-subtracted spectra, purity as a table column and folder details."""

from __future__ import annotations

import csv
import os
import shutil
import tempfile
import unittest
from unittest import mock

import numpy as np

from chromafig import export, figure, spectra
from chromafig.webui import server as webui_server
from chromafig.webui.server import create_server
from tests.test_webui import IDS, ServerCase, _query, _start, _stop
from tests.test_webui_options import assign_conditions

# Peak of the first injection in build_sequence: start 115 s, apex 120 s, end 125 s.
START, APEX, END = 115.0 / 60, 120.0 / 60, 125.0 / 60
WAVELENGTHS = np.arange(190.0, 402.0, 2.0)


def _peak_shape(wl: np.ndarray) -> np.ndarray:
    return 100.0 * np.exp(-(((wl - 280.0) / 30.0) ** 2)) + 40.0 * np.exp(
        -(((wl - 220.0) / 15.0) ** 2)
    )


def _background(wl: np.ndarray) -> np.ndarray:
    # A solvent-like background that grows strongly below 240 nm.
    return 500.0 * np.exp(-(wl - 190.0) / 20.0)


def synthetic_cube(injection_id: str) -> spectra.DadCube:
    """A peak at APEX on a background that rises linearly with time, so a straight
    baseline between the peak start and end takes the background off exactly."""
    time = np.arange(0.0, 4.0, 0.005)
    rise = 1.0 + 0.5 * time
    elution = np.exp(-0.5 * ((time - APEX) / 0.02) ** 2)
    absorbance = (
        rise[:, None] * _background(WAVELENGTHS)[None, :]
        + elution[:, None] * _peak_shape(WAVELENGTHS)[None, :]
    )
    return spectra.DadCube(injection_id, time, WAVELENGTHS.copy(), absorbance)


class DadToolsCase(ServerCase):
    def setUp(self) -> None:
        super().setUp()
        self.call("POST", "/api/open", {"path": self.seq})
        self.cubes = {}
        for injection_id in IDS[:2]:
            self.give_cube(injection_id)

    def give_cube(self, injection_id: str) -> spectra.DadCube:
        cube = synthetic_cube(injection_id)
        state = self.server.state
        with state.cube_lock:
            state.cubes[injection_id] = cube
        state.has_dad.add(injection_id)
        self.cubes[injection_id] = cube
        return cube


class MultiWavelengthTest(DadToolsCase):
    def test_one_trace_per_injection_and_wavelength(self) -> None:
        query = _query(ids=",".join(IDS[:2]), source="dad", center="220, 280", bw=4)
        series = self.call("GET", f"/api/signal?{query}")["series"]
        self.assertEqual(
            [(s["id"], s["wl"]) for s in series],
            [(IDS[0], 220.0), (IDS[0], 280.0), (IDS[1], 220.0), (IDS[1], 280.0)],
        )
        self.assertEqual(series[0]["label"], f"{series[0]['name']} 220 nm")
        self.assertEqual(series[1]["label"], f"{series[1]['name']} 280 nm")
        self.assertIn("Sig=280,4", series[1]["header"])
        self.assertEqual(series[0]["wl_range"], [190.0, 400.0])
        expected = spectra.extract(self.cubes[IDS[0]], 280.0, 4.0)
        np.testing.assert_allclose(series[1]["y"], expected)

        one = self.call(
            "GET", f"/api/signal?{_query(ids=IDS[0], source='dad', center=280, bw=4)}"
        )["series"]
        self.assertEqual(len(one), 1)
        self.assertFalse(one[0]["label"].endswith("nm"))

    def test_saved_view_keeps_every_wavelength_in_its_line_style(self) -> None:
        out = os.path.join(self.tmp, "out")
        body = {
            "ids": [IDS[0]],
            "source": "dad",
            "center": [220, 280],
            "bw": 4,
            "x_range": [1.5, 2.5],
            "mode": "overlay",
            "offset": 0,
            "colors": ["#1f77b4", "#1f77b4"],
            "output_dir": out,
        }
        captured = {}
        real = figure.view_signals

        def spy(*args, **kwargs):
            captured.update(kwargs, y_label=args[5])
            return real(*args, **kwargs)

        with mock.patch.object(figure, "view_signals", side_effect=spy):
            files = self.call("POST", "/api/view-figure", body)["files"]
        self.assertEqual(captured["styles"], ["solid", "dashed"])
        self.assertEqual(
            captured["y_label"], "Absorbance at 220, 280 nm, bw 4 nm (mAU)"
        )
        # The name counts traces, one per wavelength, not injections.
        self.assertIn("_overlay_2tr_", os.path.basename(files[0]))
        csv_path = next(p for p in files if p.endswith(".csv"))
        with open(csv_path, encoding="utf-8-sig", newline="") as fh:
            header = next(csv.reader(fh))
        self.assertEqual(len(header), 3)
        self.assertTrue(header[1].endswith(f"220 nm [{IDS[0]}] (mAU)"), header)
        self.assertTrue(header[2].endswith(f"280 nm [{IDS[0]}] (mAU)"), header)

    def test_saved_spectra_say_the_shared_injection_once(self) -> None:
        assign_conditions(self)
        name = self.server.state.labels([IDS[0]])[IDS[0]]
        # R3-10: the injection the three spectra share goes into the title once; the legend
        # keeps the role and time, and the CSV keeps the full label with the injection.
        out = os.path.join(self.tmp, "out")
        items = [
            {
                "id": IDS[0],
                "t": t,
                "label": f"{name} {role} @ {t:.3f} min",
                "name": name,
                "role": role,
            }
            for role, t in (("up", 1.9), ("apex", 2.0), ("down", 2.1))
        ]
        captured = {}
        real = figure.view_spectra

        def spy(*args, **kwargs):
            captured.update(kwargs, labels=[label for label, _, _ in args[0]])
            return real(*args, **kwargs)

        with mock.patch.object(figure, "view_spectra", side_effect=spy):
            files = self.call(
                "POST", "/api/spectra-figure", {"items": items, "output_dir": out}
            )["files"]
        self.assertEqual(captured["title"], "trp 0")
        self.assertEqual(len(captured["labels"]), 3)
        self.assertTrue(captured["labels"][0].startswith("up "), captured["labels"])
        self.assertTrue(captured["labels"][1].startswith("apex "), captured["labels"])
        self.assertNotIn("trp 0", " ".join(captured["labels"]))
        csv_path = next(p for p in files if p.endswith(".csv"))
        with open(csv_path, encoding="utf-8-sig", newline="") as fh:
            header = next(csv.reader(fh))
        self.assertEqual(header[1], f"trp 0 up @ 1.900 min [{IDS[0]}] (mAU)")

    def test_spectra_legend_keeps_what_differs(self) -> None:
        parts = [
            {
                "name": "A",
                "what": "up 1.000 min",
                "ref": "minus baseline 0.9 to 1.2 min",
            },
            {
                "name": "B",
                "what": "apex 1.100 min",
                "ref": "minus baseline 0.9 to 1.2 min",
            },
        ]
        entries, title = webui_server._spectra_legend(parts, ["full a", "full b"])
        self.assertEqual(entries, ["A up 1.000 min", "B apex 1.100 min"])
        self.assertEqual(title, "minus baseline 0.9 to 1.2 min")
        # Without the parts (an older page) the full labels stay and there is no title.
        self.assertEqual(
            webui_server._spectra_legend([None, parts[1]], ["full a", "full b"]),
            (["full a", "full b"], None),
        )

    def test_figure_draws_the_given_line_styles(self) -> None:
        t = np.linspace(0.0, 1.0, 50)
        fig = figure.view_signals(
            [("a 220 nm", t, t), ("a 280 nm", t, 2 * t)],
            (0.0, 1.0),
            styles=["solid", "dotted"],
        )
        styles = [line.get_linestyle() for line in fig.axes[0].lines]
        self.assertEqual(styles[:2], ["-", ":"])


class RefusedWavelengthTest(DadToolsCase):
    def test_outside_the_cube_names_the_range(self) -> None:
        query = _query(ids=IDS[0], source="dad", center=700, bw=4)
        err = self.call("GET", f"/api/signal?{query}", expect=400)
        self.assertIn("700 nm is outside the DAD range", err["error"])
        self.assertEqual(err["wl_range"], [190.0, 400.0])
        err = self.call(
            "GET",
            f"/api/signal?{_query(ids=IDS[0], source='dad', center=280, bw=500)}",
            expect=400,
        )
        self.assertIn("wider than the DAD range", err["error"])
        self.assertEqual(err["wl_range"], [190.0, 400.0])

    def test_bad_bandwidth_and_lists(self) -> None:
        for center, bw, text in (
            (280, 0, "bw must be greater than 0 nm"),
            ("220,240,260,280,300", 4, "at most 4 wavelengths"),
            ("", 4, "at least one wavelength"),
            ("220, x", 4, "center must be a number"),
        ):
            with self.subTest(center=center, bw=bw):
                query = _query(ids=IDS[0], source="dad", center=center, bw=bw)
                err = self.call("GET", f"/api/signal?{query}", expect=400)
                self.assertIn(text, err["error"])


class SubtractedSpectrumTest(DadToolsCase):
    def spectrum(self, **params) -> dict:
        return self.call("GET", f"/api/spectrum?{_query(id=IDS[0], **params)}")

    def test_raw_spectrum_is_unchanged(self) -> None:
        raw = self.spectrum(t=APEX)
        self.assertIsNone(raw["ref"])
        _, expected = spectra.spectrum_at(self.cubes[IDS[0]], APEX)
        np.testing.assert_allclose(raw["a"], expected)

    def test_peak_baseline_leaves_the_peak_spectrum(self) -> None:
        cube = self.cubes[IDS[0]]
        data = self.spectrum(t=APEX, ref="baseline")
        self.assertEqual(data["ref"]["kind"], "baseline")
        self.assertIn("minus baseline", data["ref"]["text"])
        # The background rises linearly in time, so only the peak is left, less the
        # straight line between its tails at the peak start and end.
        t0, _ = spectra.spectrum_at(cube, START)
        t1, _ = spectra.spectrum_at(cube, END)
        frac = (data["t"] - t0) / (t1 - t0)

        def elution(t: float) -> float:
            return float(np.exp(-0.5 * ((t - APEX) / 0.02) ** 2))

        left = elution(data["t"]) - (1 - frac) * elution(t0) - frac * elution(t1)
        np.testing.assert_allclose(
            data["a"], left * _peak_shape(WAVELENGTHS), atol=1e-6, rtol=1e-6
        )
        _, raw = spectra.spectrum_at(cube, APEX)
        self.assertGreater(float(np.max(np.abs(np.asarray(raw) - data["a"]))), 100.0)

    def test_peak_start_and_time_references(self) -> None:
        cube = self.cubes[IDS[0]]
        _, at_apex = spectra.spectrum_at(cube, APEX)
        _, at_start = spectra.spectrum_at(cube, START)
        data = self.spectrum(t=APEX, ref="start")
        self.assertEqual(data["ref"]["kind"], "start")
        np.testing.assert_allclose(data["a"], at_apex - at_start)
        t_ref, at_one = spectra.spectrum_at(cube, 1.0)
        data = self.spectrum(t=APEX, ref="1.0")
        self.assertEqual(data["ref"]["kind"], "time")
        self.assertAlmostEqual(data["ref"]["start"], t_ref)
        np.testing.assert_allclose(data["a"], at_apex - at_one)

    def test_spectrum_outside_every_peak_stays_raw_and_says_so(self) -> None:
        data = self.spectrum(t=3.0, ref="start")
        self.assertIsNone(data["ref"])
        self.assertIn("no ChemStation peak holds", data["ref_note"])
        _, raw = spectra.spectrum_at(self.cubes[IDS[0]], 3.0)
        np.testing.assert_allclose(data["a"], raw)

    def test_saved_spectra_are_subtracted(self) -> None:
        out = os.path.join(self.tmp, "out")
        body = {
            "items": [
                {
                    "id": IDS[0],
                    "t": APEX,
                    "label": "apex",
                    "ref": "baseline",
                    "index": 1,
                },
                {"id": IDS[0], "t": APEX, "label": "raw apex"},
            ],
            "normalize": False,
            "output_dir": out,
        }
        files = self.call("POST", "/api/spectra-figure", body)["files"]
        with open(files[0], encoding="utf-8") as fh:
            self.assertIn("minus reference", fh.read())
        with open(files[-1], encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.reader(fh))[1:]
        subtracted = self.spectrum(t=APEX, ref="baseline", index=1)["a"]
        raw = self.spectrum(t=APEX)["a"]
        self.assertAlmostEqual(float(rows[0][1]), subtracted[0], places=4)
        self.assertAlmostEqual(float(rows[0][2]), raw[0], places=4)

    def test_spectra_quiet_range_and_save_keep_what_is_shown(self) -> None:
        # RA-18: solvent noise below 224 nm is left out of the quiet range that Normalize and
        # the y range use, the same channels purity compares.
        cube = self.cubes[IDS[0]]
        rng = np.random.default_rng(7)
        cube.absorbance += rng.normal(0.0, 0.01, cube.absorbance.shape)
        noisy = cube.wavelengths < 224.0
        cube.absorbance[:, noisy] += rng.normal(
            0.0, 30.0, (cube.time.size, noisy.sum())
        )
        data = self.spectrum(t=APEX)
        self.assertEqual(data["wl_quiet"], [224.0, 400.0])
        purity = self.call("GET", f"/api/purity?{_query(id=IDS[0], index=1)}")
        self.assertEqual(purity["wl_used"], data["wl_quiet"])
        # RA-07, RA-19: line styles, the shown wavelength and y range, width and legend.
        out = os.path.join(self.tmp, "out")
        item = {"id": IDS[0], "t": APEX, "ref": "baseline", "index": 1}
        body = {
            "items": [
                {**item, "label": "up", "style": "dashed", "color": "#1f77b4"},
                {**item, "label": "apex", "style": "solid", "color": "#1f77b4"},
            ],
            "normalize": False,
            "x_range": [240.0, 380.0],
            "y_range": [0.0, 120.0],
            "width_mm": 85,
            "legend": "inside",
            "output_dir": out,
        }
        with mock.patch.object(
            figure, "view_spectra", side_effect=figure.view_spectra
        ) as drawn:
            files = self.call("POST", "/api/spectra-figure", body)["files"]
        kwargs = drawn.call_args.kwargs
        self.assertEqual(kwargs["styles"], ["dashed", "solid"])
        self.assertEqual(kwargs["normalize_ranges"], [[224.0, 400.0]] * 2)
        with open(files[0], encoding="utf-8") as fh:
            svg = fh.read()
        self.assertIn("stroke-dasharray", svg)
        width_pt = float(svg.split('width="', 1)[1].split("pt", 1)[0])
        self.assertAlmostEqual(width_pt, 85.0 / 25.4 * 72.0, delta=1.0)
        with open(files[-1], encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.reader(fh))[1:]
        wavelengths = [float(row[0]) for row in rows if row[0]]
        self.assertEqual((min(wavelengths), max(wavelengths)), (240.0, 380.0))
        with self.assertRaises(AssertionError) as refused:
            self.call(
                "POST",
                "/api/spectra-figure",
                {**body, "items": [{**item, "label": "x", "style": "wavy"}]},
            )
        self.assertIn("style must be one of", str(refused.exception))

    def test_background_at_matches_the_purity_baseline(self) -> None:
        cube = self.cubes[IDS[0]]
        background = spectra.background_at(cube, START, START, END)
        _, at_start = spectra.spectrum_at(cube, START)
        np.testing.assert_allclose(background, at_start)
        background = spectra.background_at(cube, END, START, END)
        _, at_end = spectra.spectrum_at(cube, END)
        np.testing.assert_allclose(background, at_end)


class PurityColumnTest(DadToolsCase):
    def test_purity_all_lists_every_peak_and_is_computed_once(self) -> None:
        real = spectra.purity
        with mock.patch.object(spectra, "purity", side_effect=real) as counted:
            first = self.call("GET", f"/api/purity-all?{_query(id=IDS[0])}")
            again = self.call("GET", f"/api/purity?{_query(id=IDS[0], index=1)}")
        self.assertEqual(counted.call_count, 1)
        (peak,) = first["peaks"]
        self.assertEqual(peak["index"], 1)
        self.assertAlmostEqual(peak["start"], START)
        self.assertAlmostEqual(peak["end"], END)
        # One spectrum shape across the peak: the slopes match the apex.
        self.assertGreater(peak["up_match"], 999.0)
        self.assertGreater(peak["down_match"], 999.0)
        self.assertEqual(again["up_match"], peak["up_match"])

    def test_results_and_peaks_csv_get_purity_columns(self) -> None:
        self.call(
            "POST",
            "/api/peaks",
            {"definitions": [{"name": "Peak A", "lo": 1.9, "hi": 2.1}]},
        )
        before = self.call("GET", "/api/results")["peaks"]
        self.assertEqual(before["columns"], export.PEAKS_COLUMNS)
        done = self.call("POST", "/api/purity-defined", {})
        self.assertEqual(done["computed"], 2)
        self.assertEqual(done["without_dad"], [IDS[3]])
        table = self.call("GET", "/api/results")["peaks"]
        self.assertEqual(table["columns"], export.PEAKS_COLUMNS + export.PURITY_COLUMNS)
        rows = {row[0]: row for row in table["rows"]}
        replicate = table["columns"].index("replicate")
        self.assertTrue(all(row[replicate] is None for row in rows.values()))
        up = table["columns"].index("purity_up")
        note = table["columns"].index("purity_note")
        self.assertGreater(rows[IDS[0]][up], 999.0)
        self.assertGreater(rows[IDS[1]][up], 999.0)
        self.assertEqual(rows[IDS[3]][note], "no DAD .UV file")
        # 003 has no peak inside the window: no purity, no note.
        self.assertIsNone(rows[IDS[2]][up])
        self.assertIsNone(rows[IDS[2]][note])

        path = os.path.join(self.tmp, "peaks.csv")
        state = self.server.state
        views = state.views()
        hits = state.hits(views)
        export.write_peaks_csv(
            path,
            views,
            hits,
            state.included(),
            280.0,
            state.definitions,
            state.purity_of_hits(hits),
        )
        with open(path, encoding="utf-8-sig", newline="") as fh:
            written = list(csv.reader(fh))
        self.assertEqual(written[0][-3:], export.PURITY_COLUMNS)

    def test_a_detected_peak_not_yet_compared_says_so(self) -> None:
        self.call(
            "POST",
            "/api/peaks",
            {"definitions": [{"name": "Peak A", "lo": 1.9, "hi": 2.1}]},
        )
        self.call("GET", f"/api/purity?{_query(id=IDS[0], index=1)}")
        table = self.call("GET", "/api/results")["peaks"]
        rows = {row[0]: row for row in table["rows"]}
        note = table["columns"].index("purity_note")
        self.assertEqual(rows[IDS[1]][note], "not computed")

    def test_purity_defined_needs_a_definition(self) -> None:
        err = self.call("POST", "/api/purity-defined", {}, expect=400)
        self.assertIn("Define a peak", err["error"])

    def test_reopening_forgets_purity(self) -> None:
        self.call("GET", f"/api/purity-all?{_query(id=IDS[0])}")
        self.assertTrue(self.server.state.purities)
        self.call("POST", "/api/open", {"path": self.seq})
        self.assertEqual(self.server.state.purities, {})


class FolderDetailsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="chromafig_browse_")
        self.addCleanup(shutil.rmtree, self.tmp)
        seq = os.path.join(self.tmp, "seq A")
        for name in ("001-A.D", "002-B.D", "SEQ.aia"):
            os.makedirs(os.path.join(seq, name))
        os.makedirs(os.path.join(self.tmp, "seq B", "001-A.D"))
        os.makedirs(os.path.join(self.tmp, "plain"))
        stamp = 1766361600
        for name in ("001-A.D", "002-B.D"):
            os.utime(os.path.join(seq, name), (stamp, stamp + 3600 * int(name[2])))
        self.server = create_server()
        self.addCleanup(_stop, self.server, _start(self.server))

    def test_sequence_entries_carry_count_aia_and_date(self) -> None:
        data = self.server.state.browse(self.tmp)
        entries = {e["name"]: e for e in data["entries"]}
        a = entries["seq A"]["details"]
        self.assertEqual(a["injections"], 2)
        self.assertTrue(a["aia"])
        self.assertRegex(a["date"], r"^\d{4}-\d{2}-\d{2}$")
        self.assertTrue(entries["seq A"]["sequence"])
        self.assertEqual(entries["seq B"]["details"]["injections"], 1)
        self.assertFalse(entries["seq B"]["details"]["aia"])
        self.assertIsNone(entries["plain"]["details"])
        self.assertFalse(entries["plain"]["sequence"])
        inside = self.server.state.browse(os.path.join(self.tmp, "seq A"))
        self.assertEqual(inside["details"]["injections"], 2)


if __name__ == "__main__":
    unittest.main()
