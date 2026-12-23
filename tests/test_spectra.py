"""chromafig.spectra 시험. 합성 큐브와 선택적 기준 시퀀스를 쓴다."""

from __future__ import annotations

import os
import unittest

import numpy as np

from chromafig.reader import read_sequence
from chromafig.spectra import DadCube, extract, load_cube, purity, spectrum_at
from tests.conftest_paths import reference_sequence

_REF_D = "005-P2-A10-S5.D"


def _gauss(t: np.ndarray, rt: float, sigma: float) -> np.ndarray:
    return np.exp(-0.5 * ((t - rt) / sigma) ** 2)


def _shape(wl: np.ndarray, center: float, width: float) -> np.ndarray:
    return np.exp(-0.5 * ((wl - center) / width) ** 2)


def _cube(absorbance: np.ndarray, time: np.ndarray, wl: np.ndarray) -> DadCube:
    return DadCube("x.D", time, wl, absorbance)


class SyntheticTest(unittest.TestCase):
    def setUp(self) -> None:
        self.time = np.linspace(0.0, 10.0, 1001)
        self.wl = np.arange(190.0, 402.0, 2.0)

    def test_band_mean(self) -> None:
        absorb = np.tile(self.wl, (len(self.time), 1))
        cube = _cube(absorb, self.time, self.wl)
        out = extract(cube, 280.0, 4.0)
        self.assertEqual(out.shape, self.time.shape)
        np.testing.assert_allclose(out, 280.0)

    def test_band_edges_inclusive(self) -> None:
        absorb = np.tile(self.wl, (len(self.time), 1))
        cube = _cube(absorb, self.time, self.wl)
        np.testing.assert_allclose(extract(cube, 281.0, 2.0), 281.0)
        np.testing.assert_allclose(extract(cube, 280.0, 4.0), 280.0)
        np.testing.assert_allclose(extract(cube, 283.0, 2.0), 283.0)

    def test_reference_subtraction(self) -> None:
        absorb = np.tile(self.wl, (len(self.time), 1))
        cube = _cube(absorb, self.time, self.wl)
        out = extract(cube, 280.0, 4.0, reference=(360.0, 10.0))
        np.testing.assert_allclose(out, 280.0 - 360.0)

    def test_empty_band_raises(self) -> None:
        cube = _cube(np.zeros((len(self.time), len(self.wl))), self.time, self.wl)
        with self.assertRaises(ValueError):
            extract(cube, 500.0, 4.0)
        with self.assertRaises(ValueError):
            extract(cube, 280.0, 4.0, reference=(500.0, 4.0))

    def test_spectrum_at_nearest_row(self) -> None:
        absorb = np.tile(self.time[:, None], (1, len(self.wl)))
        cube = _cube(absorb, self.time, self.wl)
        t, spec = spectrum_at(cube, 3.504)
        self.assertAlmostEqual(t, 3.5)
        np.testing.assert_allclose(spec, 3.5)

    def _purity_cube(self, second: bool) -> DadCube:
        main = (
            _gauss(self.time, 5.0, 0.15)[:, None]
            * _shape(self.wl, 280.0, 20.0)[None, :]
        )
        absorb = 100.0 * main
        if second:
            other = (
                _gauss(self.time, 5.1, 0.15)[:, None]
                * _shape(self.wl, 230.0, 15.0)[None, :]
            )
            absorb = absorb + 100.0 * other
        return _cube(absorb, self.time, self.wl)

    def test_purity_single_component(self) -> None:
        res = purity(self._purity_cube(False), 4.5, 5.0, 5.5)
        self.assertGreaterEqual(res["up_match"], 999.0)
        self.assertGreaterEqual(res["down_match"], 999.0)
        half_offset = 0.15 * np.sqrt(2.0 * np.log(2.0))
        self.assertAlmostEqual(res["up_time"], 5.0 - half_offset, delta=0.03)
        self.assertAlmostEqual(res["down_time"], 5.0 + half_offset, delta=0.03)
        self.assertEqual(res["wl_range"], (210.0, 400.0))

    def test_purity_uses_half_height_on_fronting_peak(self) -> None:
        rng = np.random.default_rng(0)
        sigma = 0.15
        absorb = 100.0 * _gauss(self.time, 5.0, sigma)[:, None] * _shape(
            self.wl, 280.0, 20.0
        )[None, :] + rng.normal(0.0, 0.05, (len(self.time), len(self.wl)))
        res = purity(_cube(absorb, self.time, self.wl), 2.0, 5.0, 5.6)
        half_offset = sigma * np.sqrt(2.0 * np.log(2.0))
        self.assertAlmostEqual(res["up_time"], 5.0 - half_offset, delta=0.03)
        self.assertAlmostEqual(res["down_time"], 5.0 + half_offset, delta=0.03)
        self.assertGreaterEqual(res["up_match"], 990.0)
        self.assertGreaterEqual(res["down_match"], 990.0)

    def test_purity_reports_reason_instead_of_a_number(self) -> None:
        pure = self._purity_cube(False)
        inverted = _cube(-pure.absorbance, self.time, self.wl)
        rng = np.random.default_rng(1)
        noise_only = _cube(
            rng.normal(0.0, 0.05, pure.absorbance.shape), self.time, self.wl
        )
        inside = (self.time > 4.505) & (self.time < 5.495)
        plateau = _cube(
            inside[:, None] * _shape(self.wl, 280.0, 20.0)[None, :], self.time, self.wl
        )
        full = (210.0, 400.0)
        window = (self.time >= 4.5) & (self.time <= 5.5)
        summed = noise_only.absorbance[:, (self.wl >= 210.0) & (self.wl <= 400.0)].sum(
            axis=1
        )
        noise_apex = float(self.time[window][np.argmax(summed[window])])
        cases = {
            "apex on last scan": (noise_only, 4.5, 5.5, 5.5, full, "not positive"),
            "apex on first scan": (noise_only, 4.5, 4.5, 5.5, full, "not positive"),
            "noise only": (noise_only, 4.5, noise_apex, 5.5, full, "times the noise"),
            "half only at window edge": (
                plateau,
                4.5,
                5.0,
                5.5,
                full,
                "only at the edge",
            ),
            "start after end": (pure, 5.5, 5.0, 4.5, full, "not after its start"),
            "apex outside": (pure, 4.5, 6.0, 5.5, full, "outside the peak"),
            "empty band": (pure, 4.5, 5.0, 5.5, (500.0, 600.0), "no DAD wavelength"),
            "inverted peak": (inverted, 4.5, 5.0, 5.5, full, "not positive"),
            "too few scans": (pure, 4.99, 5.0, 5.01, full, "fewer than five"),
        }
        for label, (cube, start, apex, end, wl_range, needle) in cases.items():
            with self.subTest(label):
                res = purity(cube, start, apex, end, wl_range)
                self.assertIsNone(res["up_match"])
                self.assertIsNone(res["down_match"])
                self.assertIn(needle, res["reason"])
        self.assertIsNone(purity(pure, 4.5, 5.0, 5.5)["reason"])

    def test_purity_noise_comes_from_the_whole_run(self) -> None:
        sigma = 0.03
        rng = np.random.default_rng(2)
        absorb = 100.0 * _gauss(self.time, 5.0, sigma)[:, None] * _shape(
            self.wl, 280.0, 20.0
        )[None, :] + rng.normal(0.0, 0.01, (len(self.time), len(self.wl)))
        res = purity(
            _cube(absorb, self.time, self.wl), 5.0 - 3 * sigma, 5.0, 5.0 + 3 * sigma
        )
        self.assertIsNone(res["reason"])
        self.assertGreaterEqual(res["up_match"], 990.0)
        self.assertGreaterEqual(res["down_match"], 990.0)

    def test_purity_drops_noisy_channels(self) -> None:
        rng = np.random.default_rng(3)
        absorb = 100.0 * _gauss(self.time, 5.0, 0.1)[:, None] * _shape(
            self.wl, 280.0, 20.0
        )[None, :] + rng.normal(0.0, 0.01, (len(self.time), len(self.wl)))
        low = self.wl < 230.0
        # 기준 시퀀스처럼 저파장 채널은 잡음이 크고 피크 시점에 음의 띠가 있다. 합에 넣으면 정점이 음수가 된다.
        absorb[:, low] += rng.normal(0.0, 5.0, (len(self.time), int(low.sum())))
        absorb[:, low] -= 500.0 * _gauss(self.time, 5.0, 0.1)[:, None]
        res = purity(_cube(absorb, self.time, self.wl), 4.5, 5.0, 5.5)
        self.assertIsNone(res["reason"])
        self.assertGreaterEqual(res["wl_used"][0], 230.0)
        self.assertGreaterEqual(min(res["up_match"], res["down_match"]), 990.0)

    def test_purity_coeluting_component(self) -> None:
        res = purity(self._purity_cube(True), 4.5, 5.0, 5.7)
        self.assertLess(min(res["up_match"], res["down_match"]), 990.0)


@unittest.skipUnless(reference_sequence(), "CHROMAFIG_REF_SEQUENCE is unset")
class ReferenceTest(unittest.TestCase):
    def _seq(self) -> str:
        seq = reference_sequence()
        assert seq is not None
        return seq

    def _ref_cube(self) -> DadCube:
        cube = load_cube(os.path.join(self._seq(), _REF_D))
        assert cube is not None, f"no .UV in {_REF_D}"
        return cube

    def test_cube_shape_and_wavelengths(self) -> None:
        cube = self._ref_cube()
        self.assertEqual(cube.injection_id, _REF_D)
        self.assertEqual(cube.absorbance.shape, (1500, 106))
        np.testing.assert_allclose(cube.wavelengths, np.arange(190.0, 401.0, 2.0))

    def test_extract_matches_aia(self) -> None:
        cube = self._ref_cube()
        inj = next(i for i in read_sequence(self._seq()) if i.injection_id == _REF_D)
        band = extract(cube, 280.0, 4.0)
        interp = np.interp(inj.time, cube.time, band)
        mask = inj.time > 0.5
        rms = float(np.sqrt(np.mean((interp[mask] - inj.signal[mask]) ** 2)))
        self.assertLess(rms, 1.0)
        self.assertAlmostEqual(
            interp.max(), inj.signal.max(), delta=0.01 * inj.signal.max()
        )

    def test_folder_without_uv_returns_none(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            d = os.path.join(tmp, "x.D")
            os.mkdir(d)
            self.assertIsNone(load_cube(d))


if __name__ == "__main__":
    unittest.main()
