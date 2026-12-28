"""End to end run on a real ChemStation sequence: reader, peaks, export, figure.

Runs only when CHROMAFIG_REF_SEQUENCE points at a sequence folder. Expected
values are not pinned to one dataset: an independent oracle reads the *.D
folders and the AIA peak tables directly with scipy, without chromafig.reader,
and every pipeline output is checked against it.
"""

from __future__ import annotations

import csv
import glob
import math
import os
import tempfile
import unittest
from dataclasses import replace

import matplotlib
from scipy.io import netcdf_file

from chromafig import export, figure, peaks, reader
from chromafig.models import NO_PEAK_IN_WINDOW, PeakDefinition
from tests.conftest_paths import reference_sequence, reference_window

_WINDOW = reference_window()
DEFINITION = (
    PeakDefinition("PeakA", *_WINDOW) if _WINDOW else PeakDefinition("PeakA", 0.0, 1.0)
)

_UNITS_PER_MINUTE = {"seconds": 60.0, "minutes": 1.0}


def _text(value) -> str:
    return value.decode("latin-1") if isinstance(value, bytes) else str(value)


def _oracle(seq_dir: str) -> dict:
    d_ids = sorted(os.path.basename(p) for p in glob.glob(os.path.join(seq_dir, "*.D")))
    rts: dict[str, list[float]] = {d: [] for d in d_ids}
    for path in glob.glob(os.path.join(seq_dir, "*.aia", "*.cdf")):
        with netcdf_file(path, "r", mmap=False) as nc:
            ref = _text(nc._attributes["source_file_reference"])
            injection_id = ref.replace("\\", "/").rstrip("/").split("/")[-1]
            unit = _text(nc._attributes.get("retention_unit", b"seconds")).lower()
            per_min = _UNITS_PER_MINUTE[unit]
            if injection_id in rts and "peak_retention_time" in nc.variables:
                rts[injection_id] = [
                    float(t) / per_min for t in nc.variables["peak_retention_time"].data
                ]
    return {
        "injection_ids": d_ids,
        "n_peaks": sum(len(v) for v in rts.values()),
        "undetected": sorted(
            d
            for d, times in rts.items()
            if not any(DEFINITION.lo <= t <= DEFINITION.hi for t in times)
        ),
    }


def _read_csv(path: str) -> list[dict]:
    with open(path, encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


class SequenceIntegrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        seq_dir = reference_sequence()
        if seq_dir is None or _WINDOW is None:
            raise unittest.SkipTest(
                "CHROMAFIG_REF_SEQUENCE and CHROMAFIG_REF_WINDOW must both be set"
            )

        cls.oracle = _oracle(seq_dir)
        cls._tmp = tempfile.TemporaryDirectory()
        out = cls._tmp.name

        cls.injections = reader.read_sequence(seq_dir)
        include = [inj.injection_id for inj in cls.injections]
        cls.hits = peaks.select(cls.injections, [DEFINITION])
        # A test-only cohort exercises missing values without inferring any real
        # groups from instrument descriptions. Keep the raw reader output separate.
        grouped = [replace(inj, condition="Test cohort") for inj in cls.injections]
        cls.summary = peaks.summarize(cls.hits, grouped, include)

        cls.wavelengths = {
            inj.wavelength_nm for inj in cls.injections if inj.wavelength_nm is not None
        }
        wavelength = next(iter(cls.wavelengths)) if len(cls.wavelengths) == 1 else None

        cls.peaks_csv = export.write_peaks_csv(
            os.path.join(out, "peaks.csv"),
            grouped,
            cls.hits,
            include,
            wavelength,
            definitions=[DEFINITION],
        )
        cls.summary_csv = export.write_summary_csv(
            os.path.join(out, "summary.csv"), cls.summary
        )

        cls.figure_files: list[str] = []
        with matplotlib.rc_context():
            figure.apply_style()
            chrom = figure.chromatogram_overlay(cls.injections, DEFINITION, include)
            cls.figure_files += figure.save(
                chrom, out, f"{DEFINITION.name}_chromatogram"
            )
            quant = figure.quant_bar(cls.summary, DEFINITION.name, cls.hits, grouped)
            cls.figure_files += figure.save(quant, out, f"{DEFINITION.name}_quant")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_injection_and_peak_counts_match_raw_files(self):
        self.assertEqual(
            sorted(inj.injection_id for inj in self.injections),
            self.oracle["injection_ids"],
        )
        self.assertEqual(
            sum(len(inj.peaks) for inj in self.injections), self.oracle["n_peaks"]
        )

    def test_single_wavelength(self):
        self.assertEqual(len(self.wavelengths), 1)

    def test_raw_sequence_has_no_groups(self):
        self.assertTrue(all(not inj.condition for inj in self.injections))
        self.assertEqual(
            peaks.summarize(self.hits, self.injections, self.oracle["injection_ids"]),
            [],
        )

    def test_undetected_injections_match_raw_peak_tables(self):
        undetected = sorted(h.injection_id for h in self.hits if not h.detected)
        self.assertEqual(undetected, self.oracle["undetected"])
        for hit in self.hits:
            if not hit.detected:
                self.assertEqual(
                    hit.missing_reason, NO_PEAK_IN_WINDOW, hit.injection_id
                )

    def test_peaks_csv_rows(self):
        rows = _read_csv(self.peaks_csv)
        self.assertEqual(list(rows[0].keys()), export.PEAKS_COLUMNS)
        self.assertEqual(
            [r["injection_id"] for r in rows],
            [inj.injection_id for inj in self.injections],
        )
        self.assertEqual(len(rows), len(self.oracle["injection_ids"]))
        for row in rows:
            if row["detected"] == "false":
                self.assertEqual(row["area"], "", row["injection_id"])

    def test_figure_files(self):
        names = sorted(os.path.basename(p) for p in self.figure_files)
        self.assertEqual(
            names,
            [
                "PeakA_chromatogram.png",
                "PeakA_chromatogram.svg",
                "PeakA_quant.png",
                "PeakA_quant.svg",
            ],
        )
        for path in self.figure_files:
            self.assertTrue(os.path.isfile(path), path)
            self.assertGreater(os.path.getsize(path), 0, path)

    def _detected_areas(self, condition: str) -> tuple[int, list[float]]:
        rows = [
            r
            for r in _read_csv(self.peaks_csv)
            if r["condition"] == condition and r["peak_name"] == DEFINITION.name
        ]
        areas = [float(r["area"]) for r in rows if r["detected"] == "true"]
        return len(rows), areas

    def test_every_condition_mean_uses_detected_only(self):
        summary_rows = _read_csv(self.summary_csv)
        self.assertEqual([row["condition"] for row in summary_rows], ["Test cohort"])
        # 빠진 주입이 있는 조건이 하나는 있어야 미검출을 0 으로 채우지 않는다는 검사가 힘을 갖는다.
        self.assertTrue(
            any(
                int(r["n_missing"]) > 0 and int(r["n_detected"]) > 0
                for r in summary_rows
            ),
            "choose a window where some injections of a condition have no peak",
        )
        for row in summary_rows:
            with self.subTest(condition=row["condition"]):
                n_total, areas = self._detected_areas(row["condition"])
                self.assertEqual(int(row["n_total"]), n_total)
                self.assertEqual(int(row["n_detected"]), len(areas))
                self.assertEqual(int(row["n_missing"]), n_total - len(areas))
                if not areas:
                    self.assertEqual(row["mean_area"], "")
                    continue
                self.assertTrue(
                    math.isclose(
                        float(row["mean_area"]), sum(areas) / len(areas), rel_tol=1e-9
                    )
                )
                if len(areas) < n_total:
                    self.assertFalse(
                        math.isclose(
                            float(row["mean_area"]), sum(areas) / n_total, rel_tol=1e-9
                        )
                    )


if __name__ == "__main__":
    unittest.main()
