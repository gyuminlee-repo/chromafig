"""chromafig.reader 시험. 합성 netCDF3 픽스처와 선택적 기준 시퀀스를 쓴다."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest

import numpy as np
from scipy.io import netcdf_file

from chromafig.reader import acquisition_summary, read_sequence
from tests.conftest_paths import reference_counts, reference_sequence

_SOURCE_ROOT = "C:\\TEST_DATA\\SEQUENCE"

_ACQ_TEMPLATE = (
    "Flow:                                           1.000 mL/min\r\n"
    "Temperature:                                         35.0 \xb0C\r\n"
    "Injection Volume:                                   20.00 \xb5L\r\n"
    "Stoptime:                                          10.00 min\r\n"
    "Signal table\r\n"
    "   Acquire   Signal   Wavelength   Bandwidth   Use Ref.\r\n"
    "       Yes Signal A          {wl}           4         No\r\n"
    "        No Signal B                                    \r\n"
)


def _write_d(
    seq_dir: str, d_name: str, sample: str, desc: str, wavelength: int = 280
) -> None:
    d = os.path.join(seq_dir, d_name)
    os.makedirs(d)
    xml = (
        '<?xml version="1.0"?>\r\n<Sample>\r\n'
        f"  <Name>{sample}</Name>\r\n  <Description>{desc}</Description>\r\n"
        "</Sample>"
    )
    with open(os.path.join(d, "SAMPLE.XML"), "wb") as fh:
        fh.write(b"\xff\xfe" + xml.encode("utf-16-le") + b"\x00" * 7)
    acq = _ACQ_TEMPLATE.format(wl=wavelength).encode("latin-1")
    with open(os.path.join(d, "acq.txt"), "wb") as fh:
        fh.write(b"".join(bytes([c]) + b"\x00" for c in acq))


def _write_cdf(
    path: str,
    d_name: str | None,
    peaks_sec: list[tuple[float, float, float, float, float, float, float]],
    n_points: int = 120,
    interval_sec: float = 0.4,
    baselines_sec: list[tuple[float, float, float, float]] | None = None,
    codes: list[tuple[str, str]] | None = None,
) -> None:
    f = netcdf_file(path, "w")
    if d_name is not None:
        f.source_file_reference = f"{_SOURCE_ROOT}\\{d_name}".encode()
    f.detector_name = b"DAD1 A, Sig=280,4 Ref=off"
    f.HP_injection_time = b"22-Dec-26, 20:04:12"
    f.createDimension("point_number", n_points)
    f.createVariable("actual_sampling_interval", "f", ())[...] = interval_sec
    f.createVariable("actual_delay_time", "f", ())[...] = 0.0
    ov = f.createVariable("ordinate_values", "f", ("point_number",))
    ov[:] = np.linspace(0.0, 1.0, n_points)
    if not peaks_sec:
        f.close()
        return
    f.createDimension("peak_number", len(peaks_sec))
    names = (
        "peak_retention_time",
        "peak_start_time",
        "peak_end_time",
        "peak_width",
        "peak_area",
        "peak_height",
        "peak_asymmetry",
    )
    cols = np.array(peaks_sec, dtype=float).reshape(len(peaks_sec), len(names))
    for j, name in enumerate(names):
        var = f.createVariable(name, "f", ("peak_number",))
        var[:] = cols[:, j]
    if baselines_sec is not None:
        base_names = (
            "baseline_start_time",
            "baseline_start_value",
            "baseline_stop_time",
            "baseline_stop_value",
        )
        base = np.array(baselines_sec, dtype=float).reshape(len(peaks_sec), 4)
        for j, name in enumerate(base_names):
            var = f.createVariable(name, "f", ("peak_number",))
            var[:] = base[:, j]
    if codes is not None:
        f.createDimension("_2_byte_string", 2)
        for j, name in enumerate(
            ("peak_start_detection_code", "peak_stop_detection_code")
        ):
            var = f.createVariable(name, "c", ("peak_number", "_2_byte_string"))
            var[:] = np.array(
                [list(c[j].encode().ljust(2, b"\x00")) for c in codes], dtype="u1"
            ).view("S1")
    f.close()


class SyntheticSequence(unittest.TestCase):
    def setUp(self) -> None:
        self.seq = tempfile.mkdtemp(prefix="chromafig_seq_")
        self.addCleanup(shutil.rmtree, self.seq)
        self.aia = os.path.join(self.seq, "SEQ.aia")
        os.makedirs(self.aia)

    def _standard(self) -> None:
        _write_d(self.seq, "002-P1-A2-S2.D", "Sample 2", "Condition 0")
        _write_d(self.seq, "010-P1-B4-R4.D", "Sample 4", "Condition 5")
        _write_d(self.seq, "001-P1-A1-S1.D", "Sample 1", "Condition 2")
        # 파일명 순서를 주입 순서와 일부러 어긋나게 한다
        _write_cdf(
            os.path.join(self.aia, "SIGNAL01.cdf"),
            "010-P1-B4-R4.D",
            [(300.0, 294.0, 306.0, 6.0, 50.0, 5.0, 1.1)],
        )
        _write_cdf(
            os.path.join(self.aia, "SIGNAL02.cdf"),
            "001-P1-A1-S1.D",
            [
                (120.0, 114.0, 126.0, 3.0, 1234.5, 98.0, 1.05),
                (180.0, 175.0, 185.0, 4.5, 0.0, 0.0, 0.0),
                (240.0, 236.0, 244.0, 2.4, -3.0, 1.0, 0.9),
                (282.0, 279.0, 288.0, 3.6, 10.0, 2.0, 1.2),
            ],
        )

    def test_mapping_conversion_and_order(self) -> None:
        self._standard()
        injections = read_sequence(self.seq)

        self.assertEqual(
            [i.injection_id for i in injections],
            ["001-P1-A1-S1.D", "002-P1-A2-S2.D", "010-P1-B4-R4.D"],
        )
        first, no_cdf, last = injections
        self.assertEqual(first.vial, "P1-A1")
        self.assertEqual(first.sample_name, "Sample 1")
        self.assertEqual(first.description, "Condition 2")
        self.assertEqual(first.condition, "")
        self.assertEqual(first.wavelength_nm, 280.0)
        self.assertEqual(first.detector, "DAD1 A, Sig=280,4 Ref=off")

        self.assertEqual([p.index for p in first.peaks], [1, 4])
        p = first.peaks[0]
        self.assertAlmostEqual(p.rt, 2.0, places=6)
        self.assertAlmostEqual(p.start, 1.9, places=6)
        self.assertAlmostEqual(p.end, 2.1, places=6)
        self.assertAlmostEqual(p.width, 0.05, places=6)
        self.assertAlmostEqual(p.area, 1234.5, places=3)
        self.assertAlmostEqual(p.height, 98.0, places=4)
        self.assertAlmostEqual(p.symmetry, 1.05, places=5)
        self.assertAlmostEqual(first.peaks[1].rt, 4.7, places=6)

        self.assertEqual(first.time.size, 120)
        self.assertAlmostEqual(float(first.time[1]), 0.4 / 60.0, places=7)
        self.assertAlmostEqual(float(first.time[-1]), 119 * 0.4 / 60.0, places=6)

        self.assertEqual(no_cdf.vial, "P1-A2")
        self.assertEqual(no_cdf.time.size, 0)
        self.assertEqual(no_cdf.signal.size, 0)
        self.assertEqual(no_cdf.peaks, [])

        self.assertEqual(last.vial, "P1-B4")
        self.assertAlmostEqual(last.peaks[0].rt, 5.0, places=6)

    def test_korean_sample_name_survives(self) -> None:
        _write_d(self.seq, "001-P1-A1-S1.D", "합성 시료", "조건 가")
        _write_cdf(os.path.join(self.aia, "SIGNAL01.cdf"), "001-P1-A1-S1.D", [])
        (inj,) = read_sequence(self.seq)
        self.assertEqual(inj.sample_name, "합성 시료")
        self.assertEqual(inj.description, "조건 가")
        self.assertEqual(inj.condition, "")

    def test_cdf_pointing_to_absent_d_is_skipped_with_warning(self) -> None:
        self._standard()
        _write_cdf(os.path.join(self.aia, "SIGNAL09.cdf"), "099-P9-Z9-X.D", [])
        with self.assertWarnsRegex(UserWarning, "099-P9-Z9-X.D"):
            injections = read_sequence(self.seq)
        self.assertEqual(len(injections), 3)

    def test_duplicate_source_reference_raises(self) -> None:
        self._standard()
        _write_cdf(
            os.path.join(self.aia, "SIGNAL03.cdf"),
            "001-P1-A1-S1.D",
            [(120.0, 114.0, 126.0, 3.0, 1.0, 1.0, 1.0)],
        )
        with self.assertRaises(ValueError) as ctx:
            read_sequence(self.seq)
        self.assertIn("SIGNAL02.cdf", str(ctx.exception))
        self.assertIn("SIGNAL03.cdf", str(ctx.exception))

    def test_missing_source_reference_raises(self) -> None:
        self._standard()
        _write_cdf(os.path.join(self.aia, "SIGNAL07.cdf"), None, [])
        with self.assertRaisesRegex(ValueError, "SIGNAL07.cdf"):
            read_sequence(self.seq)

    def test_missing_aia_raises(self) -> None:
        _write_d(self.seq, "001-P1-A1-S1.D", "S1", "c")
        shutil.rmtree(self.aia)
        with self.assertRaises(FileNotFoundError) as ctx:
            read_sequence(self.seq)
        msg = str(ctx.exception)
        self.assertIn("AIA export is missing", msg)
        self.assertIn(os.path.abspath(self.seq), msg)

    def test_conflicting_wavelengths_raise(self) -> None:
        _write_d(self.seq, "001-P1-A1-S1.D", "S1", "c", wavelength=280)
        _write_d(self.seq, "002-P1-A2-S2.D", "S2", "c", wavelength=254)
        _write_cdf(os.path.join(self.aia, "SIGNAL01.cdf"), "001-P1-A1-S1.D", [])
        _write_cdf(os.path.join(self.aia, "SIGNAL02.cdf"), "002-P1-A2-S2.D", [])
        with self.assertRaises(ValueError) as ctx:
            read_sequence(self.seq)
        self.assertIn("254 nm", str(ctx.exception))
        self.assertIn("280 nm", str(ctx.exception))

    def test_acquisition_summary(self) -> None:
        self._standard()
        summary = acquisition_summary(self.seq)
        self.assertEqual(summary["flow"], "1.000 mL/min")
        self.assertEqual(summary["column_temperature"], "35.0 \xb0C")
        self.assertEqual(summary["injection_volume"], "20.00 \xb5L")
        self.assertEqual(summary["stoptime"], "10.00 min")
        self.assertEqual(summary["wavelength"], "280 nm")
        self.assertEqual(summary["warnings"], [])

    def test_baselines_round_trip_and_absent_is_none(self) -> None:
        _write_d(self.seq, "001-P1-A1-S1.D", "S1", "a")
        _write_d(self.seq, "002-P1-A2-S2.D", "S2", "b")
        peak = [(120.0, 114.0, 126.0, 3.0, 10.0, 2.0, 1.0)]
        _write_cdf(
            os.path.join(self.aia, "SIGNAL01.cdf"),
            "001-P1-A1-S1.D",
            peak,
            baselines_sec=[(112.8, 0.5, 127.2, 0.25)],
        )
        _write_cdf(os.path.join(self.aia, "SIGNAL02.cdf"), "002-P1-A2-S2.D", peak)
        with_base, without_base = read_sequence(self.seq)

        p = with_base.peaks[0]
        got = (
            p.baseline_start_time,
            p.baseline_start_value,
            p.baseline_stop_time,
            p.baseline_stop_value,
        )
        self.assertNotIn(None, got)
        np.testing.assert_allclose(
            np.array(got, dtype=float), [1.88, 0.5, 2.12, 0.25], rtol=0, atol=1e-5
        )
        q = without_base.peaks[0]
        self.assertIsNone(q.baseline_start_time)
        self.assertIsNone(q.baseline_stop_value)

    def test_peak_type_from_detection_codes(self) -> None:
        _write_d(self.seq, "001-P1-A1-S1.D", "S1", "a")
        _write_d(self.seq, "002-P1-A2-S2.D", "S2", "b")
        peaks = [
            (60.0, 54.0, 66.0, 3.0, 10.0, 2.0, 1.0),
            (72.0, 66.0, 78.0, 3.0, 10.0, 2.0, 1.0),
        ]
        _write_cdf(
            os.path.join(self.aia, "SIGNAL01.cdf"),
            "001-P1-A1-S1.D",
            peaks,
            codes=[("B", "V"), ("V", "B")],
        )
        _write_cdf(os.path.join(self.aia, "SIGNAL02.cdf"), "002-P1-A2-S2.D", peaks)
        coded, plain = read_sequence(self.seq)
        self.assertEqual([p.peak_type for p in coded.peaks], ["BV", "VB"])
        self.assertEqual([p.peak_type for p in plain.peaks], [None, None])


class ReferenceSequence(unittest.TestCase):
    def test_reference_counts(self) -> None:
        path = reference_sequence()
        if path is None:
            raise unittest.SkipTest("CHROMAFIG_REF_SEQUENCE is not set")
        injections = read_sequence(path)
        self.assertTrue(injections)
        self.assertTrue(all(i.time.size > 0 for i in injections))
        self.assertEqual(len({i.wavelength_nm for i in injections}), 1)
        counts = reference_counts()
        if counts is not None:
            self.assertEqual(
                (len(injections), sum(len(i.peaks) for i in injections)), counts
            )

    def test_reference_peak_types_match_chemstation_table(self) -> None:
        path = reference_sequence()
        if path is None:
            raise unittest.SkipTest("CHROMAFIG_REF_SEQUENCE is not set")
        inj = read_sequence(path)[0]
        self.assertTrue(inj.peaks)
        for peak in inj.peaks:
            self.assertRegex(peak.peak_type or "", r"^[BV]{2}$")

    def test_reference_baseline_brackets_peak(self) -> None:
        path = reference_sequence()
        if path is None:
            raise unittest.SkipTest("CHROMAFIG_REF_SEQUENCE is not set")
        inj = next(
            i
            for i in read_sequence(path)
            if any(p.baseline_start_time is not None for p in i.peaks)
        )
        p = next(p for p in inj.peaks if p.baseline_start_time is not None)
        start, stop = p.baseline_start_time, p.baseline_stop_time
        assert start is not None and stop is not None
        self.assertLessEqual(start, p.rt)
        self.assertLessEqual(p.rt, stop)


if __name__ == "__main__":
    unittest.main()
