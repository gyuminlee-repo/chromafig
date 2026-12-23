import math
import unittest

import numpy as np

from chromafig.models import (
    NO_PEAK_IN_WINDOW,
    NO_SIGNAL_FILE,
    Injection,
    Peak,
    PeakDefinition,
)
from chromafig.peaks import select, summarize


def make_peak(index, rt, area):
    return Peak(
        index=index,
        rt=rt,
        start=rt - 0.1,
        end=rt + 0.1,
        width=0.1,
        area=area,
        height=area / 10,
        symmetry=1.0,
    )


def make_injection(injection_id, peaks, condition="A", signal=None):
    if signal is None:
        signal = np.ones(10)
    return Injection(
        injection_id=injection_id,
        vial="1",
        sample_name=injection_id,
        condition=condition,
        injected_at="",
        detector="DAD1A",
        wavelength_nm=280.0,
        time=np.arange(len(signal), dtype=float),
        signal=signal,
        peaks=peaks,
    )


class SelectTest(unittest.TestCase):
    def test_bounds_are_inclusive(self):
        lo_peak = make_peak(1, 5.0, 100.0)
        hi_peak = make_peak(2, 6.0, 200.0)
        inj = make_injection("S1.D", [lo_peak, hi_peak])
        hits = select(
            [inj],
            [PeakDefinition("lo", 5.0, 5.5), PeakDefinition("hi", 5.5, 6.0)],
        )
        self.assertEqual(len(hits), 2)
        self.assertTrue(hits[0].detected)
        self.assertIs(hits[0].peak, lo_peak)
        self.assertTrue(hits[1].detected)
        self.assertIs(hits[1].peak, hi_peak)

    def test_just_outside_bounds_is_not_candidate(self):
        inj = make_injection(
            "S1.D", [make_peak(1, 4.999, 100.0), make_peak(2, 6.001, 50.0)]
        )
        hit = select([inj], [PeakDefinition("x", 5.0, 6.0)])[0]
        self.assertFalse(hit.detected)
        self.assertEqual(hit.missing_reason, NO_PEAK_IN_WINDOW)

    def test_largest_area_wins_and_candidates_counted(self):
        small = make_peak(1, 5.1, 10.0)
        big = make_peak(2, 5.3, 300.0)
        mid = make_peak(3, 5.5, 120.0)
        inj = make_injection("S1.D", [small, big, mid])
        hit = select([inj], [PeakDefinition("x", 5.0, 6.0)])[0]
        self.assertTrue(hit.detected)
        self.assertIs(hit.peak, big)
        self.assertEqual(hit.n_candidates, 3)
        self.assertIsNone(hit.missing_reason)

    def test_single_candidate(self):
        only = make_peak(1, 5.2, 10.0)
        hit = select([make_injection("S1.D", [only])], [PeakDefinition("x", 5.0, 6.0)])[
            0
        ]
        self.assertIs(hit.peak, only)
        self.assertEqual(hit.n_candidates, 1)

    def test_no_peak_in_window(self):
        inj = make_injection("S1.D", [make_peak(1, 9.0, 10.0)])
        hit = select([inj], [PeakDefinition("x", 5.0, 6.0)])[0]
        self.assertFalse(hit.detected)
        self.assertIsNone(hit.peak)
        self.assertEqual(hit.n_candidates, 0)
        self.assertEqual(hit.missing_reason, NO_PEAK_IN_WINDOW)

    def test_no_peaks_but_signal_present_is_no_peak_in_window(self):
        inj = make_injection("S1.D", [], signal=np.ones(5))
        hit = select([inj], [PeakDefinition("x", 5.0, 6.0)])[0]
        self.assertEqual(hit.missing_reason, NO_PEAK_IN_WINDOW)

    def test_no_peaks_and_empty_signal_is_no_signal_file(self):
        inj = make_injection("S1.D", [], signal=np.array([]))
        hit = select([inj], [PeakDefinition("x", 5.0, 6.0)])[0]
        self.assertFalse(hit.detected)
        self.assertEqual(hit.n_candidates, 0)
        self.assertEqual(hit.missing_reason, NO_SIGNAL_FILE)

    def test_overlapping_definitions_share_peak(self):
        shared = make_peak(1, 5.5, 100.0)
        inj = make_injection("S1.D", [shared])
        hits = select(
            [inj],
            [
                PeakDefinition("Peak A", 5.0, 6.0),
                PeakDefinition("Peak A narrow", 5.4, 5.6),
            ],
        )
        self.assertEqual([h.peak_name for h in hits], ["Peak A", "Peak A narrow"])
        self.assertIs(hits[0].peak, shared)
        self.assertIs(hits[1].peak, shared)

    def test_one_hit_per_pair(self):
        injs = [make_injection(f"S{i}.D", [make_peak(1, 5.5, 1.0)]) for i in range(3)]
        defs = [PeakDefinition("a", 5.0, 6.0), PeakDefinition("b", 7.0, 8.0)]
        hits = select(injs, defs)
        self.assertEqual(len(hits), 6)
        self.assertEqual(
            {(h.injection_id, h.peak_name) for h in hits},
            {(f"S{i}.D", n) for i in range(3) for n in ("a", "b")},
        )


class SummarizeTest(unittest.TestCase):
    def setUp(self):
        self.defn = PeakDefinition("Peak A", 5.0, 6.0)

    def _run(self, injections, include=None):
        hits = select(injections, [self.defn])
        if include is None:
            include = {inj.injection_id for inj in injections}
        return summarize(hits, injections, include)

    def test_missing_excluded_from_mean(self):
        injs = [
            make_injection("A1.D", [make_peak(1, 5.5, 10.0)]),
            make_injection("A2.D", [make_peak(1, 5.5, 20.0)]),
            make_injection("A3.D", [make_peak(1, 9.0, 999.0)]),
        ]
        rows = self._run(injs)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["condition"], "A")
        self.assertEqual(row["peak_name"], "Peak A")
        self.assertEqual(row["n_total"], 3)
        self.assertEqual(row["n_detected"], 2)
        self.assertEqual(row["n_missing"], 1)
        naive_zero_mean = (10.0 + 20.0 + 0.0) / 3
        self.assertAlmostEqual(row["mean_area"], 15.0)
        self.assertNotAlmostEqual(row["mean_area"], naive_zero_mean)
        sd = math.sqrt(((10 - 15) ** 2 + (20 - 15) ** 2) / 1)
        self.assertAlmostEqual(row["sd_area"], sd)
        self.assertAlmostEqual(row["sem_area"], sd / math.sqrt(2))
        self.assertAlmostEqual(row["cv_percent"], sd / 15.0 * 100.0)

    def test_sd_none_when_single_detection(self):
        injs = [
            make_injection("A1.D", [make_peak(1, 5.5, 10.0)]),
            make_injection("A2.D", []),
        ]
        row = self._run(injs)[0]
        self.assertEqual(row["n_detected"], 1)
        self.assertAlmostEqual(row["mean_area"], 10.0)
        self.assertIsNone(row["sd_area"])
        self.assertIsNone(row["sem_area"])
        self.assertIsNone(row["cv_percent"])

    def test_all_missing_gives_none_statistics(self):
        injs = [make_injection("A1.D", []), make_injection("A2.D", [])]
        row = self._run(injs)[0]
        self.assertEqual(row["n_detected"], 0)
        self.assertEqual(row["n_missing"], 2)
        for key in ("mean_area", "sd_area", "sem_area", "cv_percent"):
            self.assertIsNone(row[key])

    def test_include_filters_injections(self):
        injs = [
            make_injection("A1.D", [make_peak(1, 5.5, 10.0)]),
            make_injection("A2.D", [make_peak(1, 5.5, 20.0)]),
            make_injection("A3.D", [make_peak(1, 5.5, 1000.0)]),
        ]
        row = self._run(injs, include={"A1.D", "A2.D"})[0]
        self.assertEqual(row["n_total"], 2)
        self.assertAlmostEqual(row["mean_area"], 15.0)

    def test_rows_per_condition(self):
        injs = [
            make_injection("A1.D", [make_peak(1, 5.5, 10.0)], condition="A"),
            make_injection("B1.D", [make_peak(1, 5.5, 40.0)], condition="B"),
            make_injection("B2.D", [make_peak(1, 5.5, 60.0)], condition="B"),
        ]
        rows = {r["condition"]: r for r in self._run(injs)}
        self.assertEqual(set(rows), {"A", "B"})
        self.assertAlmostEqual(rows["B"]["mean_area"], 50.0)
        self.assertEqual(rows["A"]["n_total"], 1)


class FillTest(unittest.TestCase):
    """Not detected counts as (rv-science findings 1 and 2)."""

    def setUp(self):
        self.defn = PeakDefinition("Peak A", 5.0, 6.0)
        self.measured = [
            make_injection(f"I{i}.D", [make_peak(1, 5.5, area)])
            for i, area in enumerate((100.0, 101.0, 99.0, 100.5))
        ]

    def _row(self, extra):
        injs = self.measured + [extra]
        hits = select(injs, [self.defn])
        (row,) = summarize(
            hits, injs, {inj.injection_id for inj in injs}, fill=0.0
        )
        return row

    def test_fill_leaves_an_injection_without_a_signal_file_out(self):
        row = self._row(make_injection("I4.D", [], signal=np.array([])))
        self.assertEqual((row["n_missing"], row["n_not_detected"]), (1, 0))
        self.assertEqual(row["n_filled"], 0)
        self.assertAlmostEqual(row["mean_area"], 100.125)

    def test_suggestions_judge_the_measured_areas_only(self):
        row = self._row(make_injection("I4.D", [make_peak(1, 9.0, 50.0)]))
        self.assertEqual(row["n_filled"], 1)
        self.assertAlmostEqual(row["mean_area"], 80.1)
        self.assertEqual(row["suggestion"], "")
        self.assertIsNone(row["outlier_id"])


class ConcentrationFillTest(unittest.TestCase):
    def test_a_sample_without_a_signal_file_is_not_filled(self):
        from chromafig.peaks import summarize_concentrations, unquantified

        no_signal = {"condition": "A", "area": None, "concentration": None,
                     "flag": "no signal", "limit": None}
        nd = {"condition": "A", "area": None, "concentration": None,
              "flag": "not detected", "limit": None}
        measured = {"condition": "A", "area": 10.0, "concentration": 2.0,
                    "flag": "", "limit": None}
        self.assertFalse(unquantified(no_signal))
        self.assertTrue(unquantified(nd))
        (row,) = summarize_concentrations(
            [measured, no_signal, nd], "Peak A", None, fill=0.0
        )
        self.assertEqual((row["n_not_detected"], row["n_filled"]), (1, 1))
        self.assertAlmostEqual(row["mean_concentration"], 1.0)


if __name__ == "__main__":
    unittest.main()
