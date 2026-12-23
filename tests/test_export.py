import csv
import os
import tempfile
import unittest

import numpy as np

from chromafig import export, peaks
from chromafig.models import (
    NO_PEAK_IN_WINDOW,
    Injection,
    Peak,
    PeakDefinition,
    PeakHit,
)


def _inj(injection_id, condition, peaks_=None, sample_name="s"):
    return Injection(
        injection_id=injection_id,
        vial="1",
        sample_name=sample_name,
        condition=condition,
        injected_at="",
        detector="DAD",
        wavelength_nm=280.0,
        time=np.array([]),
        signal=np.array([]),
        peaks=peaks_ or [],
    )


def _peak(rt=4.8, area=100.0):
    return Peak(
        index=0,
        rt=rt,
        start=4.7,
        end=4.9,
        width=0.1,
        area=area,
        height=10.0,
        symmetry=0.9,
    )


class ExportTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name

    def _read(self, path):
        with open(path, encoding="utf-8-sig", newline="") as fh:
            return list(csv.reader(fh))

    def _write_peaks(self, injections, definitions, include=None, name="peaks.csv"):
        hits = peaks.select(injections, definitions)
        if include is None:
            include = [i.injection_id for i in injections]
        path = os.path.join(self.dir, "out", name)
        return export.write_peaks_csv(
            path, injections, hits, include, 280.0, definitions=definitions
        )

    def test_bom_and_return_path(self):
        defs = [PeakDefinition("PeakA", 4.7, 5.0)]
        out = self._write_peaks([_inj("a.D", "c", [_peak()])], defs)
        self.assertTrue(os.path.isabs(out))
        with open(out, "rb") as fh:
            raw = fh.read()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\r", raw)

    def test_column_order(self):
        defs = [PeakDefinition("PeakA", 4.7, 5.0)]
        out = self._write_peaks([_inj("a.D", "c", [_peak()])], defs)
        self.assertEqual(
            self._read(out)[0],
            [
                "injection_id",
                "vial",
                "sample_name",
                "condition",
                "role",
                "include",
                "replicate",
                "wavelength",
                "peak_name",
                "detected",
                "rt_min",
                "area",
                "height",
                "width_min",
                "symmetry",
                "window_lo_min",
                "window_hi_min",
                "n_candidates",
                "missing_reason",
            ],
        )
        summary = os.path.join(self.dir, "s.csv")
        export.write_summary_csv(summary, [])
        self.assertEqual(
            self._read(summary)[0],
            [
                "condition",
                "peak_name",
                "n_total",
                "n_detected",
                "n_missing",
                "n_not_detected",
                "n_excluded",
                "mean_area",
                "sd_area",
                "sem_area",
                "cv_percent",
                "suggestion",
                "not_detected_as",
            ],
        )

    def test_korean_round_trip(self):
        defs = [PeakDefinition("PeakA", 4.7, 5.0)]
        out = self._write_peaks(
            [_inj("a.D", "트립토판, 5 mM", [_peak()], sample_name='시료"1"')],
            defs,
        )
        row = dict(zip(*self._read(out)))
        self.assertEqual(row["condition"], "트립토판, 5 mM")
        self.assertEqual(row["sample_name"], '시료"1"')

    def test_undetected_writes_empty_strings(self):
        defs = [PeakDefinition("PeakA", 4.7, 5.0)]
        out = self._write_peaks([_inj("a.D", "c", [_peak(rt=9.0)])], defs)
        row = dict(zip(*self._read(out)))
        self.assertEqual(row["detected"], "false")
        for col in ("rt_min", "area", "height", "width_min", "symmetry"):
            self.assertEqual(row[col], "", col)
        self.assertEqual(row["missing_reason"], NO_PEAK_IN_WINDOW)
        self.assertEqual(row["window_lo_min"], "4.7")
        self.assertEqual(row["n_candidates"], "0")

    def test_detected_row_values(self):
        defs = [PeakDefinition("PeakA", 4.7, 5.0)]
        out = self._write_peaks([_inj("a.D", "c", [_peak()])], defs)
        row = dict(zip(*self._read(out)))
        self.assertEqual(row["detected"], "true")
        self.assertEqual(row["include"], "true")
        self.assertEqual(row["role"], "sample")
        self.assertEqual(row["area"], "100.0")
        self.assertEqual(row["wavelength"], "280.0")
        self.assertEqual(row["missing_reason"], "")

    def test_replicate_restarts_per_condition_and_ignores_include(self):
        defs = [PeakDefinition("PeakA", 4.7, 5.0)]
        injections = [
            _inj("1.D", "A"),
            _inj("2.D", "B"),
            _inj("3.D", "A"),
            _inj("4.D", "B"),
            _inj("5.D", "A"),
        ]
        out = self._write_peaks(injections, defs, include=["1.D", "5.D"])
        table = self._read(out)
        header, body = table[0], table[1:]
        got = [
            (
                r[header.index("injection_id")],
                r[header.index("replicate")],
                r[header.index("include")],
            )
            for r in body
        ]
        self.assertEqual(
            got,
            [
                ("1.D", "1", "true"),
                ("2.D", "1", "false"),
                ("3.D", "2", "false"),
                ("4.D", "2", "false"),
                ("5.D", "3", "true"),
            ],
        )

    def test_one_row_per_injection_and_definition(self):
        defs = [PeakDefinition("A", 1.0, 2.0), PeakDefinition("B", 4.7, 5.0)]
        out = self._write_peaks([_inj("1.D", "c"), _inj("2.D", "c")], defs)
        self.assertEqual(len(self._read(out)), 1 + 4)

    def test_summary_none_is_empty_and_creates_parent(self):
        rows = [
            {
                "condition": "c",
                "peak_name": "PeakA",
                "n_total": 1,
                "n_detected": 1,
                "n_missing": 0,
                "n_not_detected": 0,
                "n_excluded": 0,
                "mean_area": 5.0,
                "sd_area": None,
                "sem_area": None,
                "cv_percent": None,
                "suggestion": "",
            }
        ]
        path = os.path.join(self.dir, "deep", "er", "summary.csv")
        out = export.write_summary_csv(path, rows)
        self.assertEqual(out, os.path.abspath(path))
        with open(out, "rb") as fh:
            self.assertTrue(fh.read().startswith(b"\xef\xbb\xbf"))
        row = dict(zip(*self._read(out)))
        self.assertEqual(row["mean_area"], "5.0")
        self.assertEqual(row["sd_area"], "")
        self.assertEqual(row["cv_percent"], "")


class TraceRowsTest(unittest.TestCase):
    def test_shared_axis_gives_one_axis_column(self) -> None:
        t = np.array([1.0, 1.5, 2.0])
        columns, rows = export.build_trace_rows(
            "time_min",
            "mAU",
            [("WT", t, np.array([0.1, np.nan, 0.3])), ("WT", t, t * 2)],
        )
        self.assertEqual(columns, ["time_min", "WT (mAU)", "WT 2 (mAU)"])
        self.assertEqual(rows[1], [1.5, None, 3.0])
        self.assertEqual(len(rows), 3)

    def test_different_axes_get_an_axis_column_each(self) -> None:
        columns, rows = export.build_trace_rows(
            "wavelength_nm",
            "mAU",
            [
                ("a", np.array([200.0, 202.0]), np.array([1.0, 2.0])),
                ("b", np.array([200.0]), np.array([5.0])),
            ],
        )
        self.assertEqual(
            columns, ["wavelength_nm (a)", "a (mAU)", "wavelength_nm (b)", "b (mAU)"]
        )
        self.assertEqual(rows, [[200.0, 1.0, 200.0, 5.0], [202.0, 2.0, None, None]])

    def test_sources_name_the_injection_of_each_column(self) -> None:
        # R3-05: five injections may share the label Trp2.5; the .D name tells them apart.
        t = np.array([1.0, 2.0])
        columns, _ = export.build_trace_rows(
            "time_min",
            "mAU",
            [("Trp2.5", t, t), ("Trp2.5", t, t)],
            ["015-P2-B9-#9.D", "016-P2-B10-#10.D"],
        )
        self.assertEqual(
            columns,
            [
                "time_min",
                "Trp2.5 [015-P2-B9-#9.D] (mAU)",
                "Trp2.5 [016-P2-B10-#10.D] (mAU)",
            ],
        )


if __name__ == "__main__":
    unittest.main()
