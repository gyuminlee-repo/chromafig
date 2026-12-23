import unittest

from chromafig.calibration import (
    NEGATIVE_FLAG,
    CalibrationError,
    assess,
    back_calculated,
    fit,
)
from chromafig.figure import calibration_curve

CONC = [1.0, 3.0, 10.0, 30.0, 100.0]


class Fits(unittest.TestCase):
    def test_exact_models_recover_their_parameters(self) -> None:
        linear = fit([(c, 4.0 * c + 2.0) for c in CONC], "linear")
        self.assertAlmostEqual(linear.params["slope"], 4.0)
        self.assertAlmostEqual(linear.params["intercept"], 2.0)
        self.assertAlmostEqual(linear.r2, 1.0)
        origin = fit([(c, 4.0 * c) for c in CONC], "origin")
        self.assertAlmostEqual(origin.params["slope"], 4.0)
        power = fit([(c, 3.0 * c**1.4) for c in CONC], "power")
        self.assertAlmostEqual(power.params["a"], 3.0)
        self.assertAlmostEqual(power.params["b"], 1.4)
        for result, area in ((linear, 42.0), (origin, 40.0), (power, 3.0 * 10.0**1.4)):
            conc = result.invert(area)
            assert conc is not None
            self.assertAlmostEqual(conc, 10.0)
        for row in back_calculated(power, [(c, 3.0 * c**1.4) for c in CONC]):
            self.assertAlmostEqual(row["error_pct"], 0.0, places=6)

    def test_weighting_protects_the_low_end(self) -> None:
        # The top standard reads 10 % high; unweighted, it pulls the low end far off.
        points = [(c, 4.0 * c * (1.1 if c == 100.0 else 1.0)) for c in CONC]
        low_error = {
            w: abs(back_calculated(fit(points, "linear", w), points)[0]["error_pct"])
            for w in ("none", "1/x2")
        }
        self.assertGreater(low_error["none"], 10 * low_error["1/x2"])

    def test_lod_loq_only_for_unweighted_lines(self) -> None:
        points = [(1.0, 4.1), (3.0, 11.8), (10.0, 40.3), (30.0, 119.5)]
        plain = fit(points, "linear")
        assert plain.lod is not None and plain.loq is not None
        self.assertAlmostEqual(plain.loq / plain.lod, 10.0 / 3.3)
        self.assertIsNone(fit(points, "linear", "1/x").lod)
        self.assertIsNone(fit(points, "power").lod)
        self.assertEqual(fit(points, "power", "1/x2").weight, "none")

    def test_flags_and_unreachable_areas(self) -> None:
        power = fit([(c, 3.0 * c**1.4) for c in CONC], "power")
        self.assertIsNone(power.invert(0.0))
        self.assertEqual(power.flag(None), "no value")
        self.assertEqual(power.flag(0.5), "below range")
        self.assertEqual(power.flag(150.0), "above range")
        self.assertEqual(power.flag(50.0), "")

    def test_assess_passes_a_good_line_and_names_each_failed_limit(self) -> None:
        points = [(c, 4.0 * c + 2.0) for c in CONC]
        good = fit(points, "linear")
        self.assertEqual(assess(good, back_calculated(good, points)), [])
        # Residual SD 12.2 on a slope of 10 puts LOD 4.0 and LOQ 12.2 above the top standard 3.
        points = [(1.0, 10.0), (2.0, 5.0), (3.0, 30.0)]
        poor = fit(points, "linear")
        warnings = assess(poor, back_calculated(poor, points))
        self.assertEqual(len(warnings), 3, warnings)
        self.assertEqual(warnings[0], "R² 0.571 is below 0.99.")
        self.assertTrue(warnings[1].startswith("3 of 3 standards back-calculate"))
        self.assertEqual(warnings[2], "LOD and LOQ are above the top standard 3.")
        self.assertEqual(poor.flag(-0.1), NEGATIVE_FLAG)

    def test_lowest_standard_gets_the_wider_limit(self) -> None:
        points = [(1.0, 1.18), (2.0, 2.0), (3.0, 3.0), (4.0, 4.0)]
        result = fit(points, "origin")
        back = back_calculated(result, points)
        self.assertGreater(back[0]["error_pct"], 15.0)
        self.assertLess(back[0]["error_pct"], 20.0)
        self.assertFalse(any("back-calculate" in w for w in assess(result, back)), back)

    def test_refusals(self) -> None:
        for points, model, weight, needle in (
            ([(1.0, 1.0), (2.0, 2.0)], "linear", "none", "at least 3"),
            ([(5.0, 1.0), (5.0, 2.0), (5.0, 3.0)], "linear", "none", "two different"),
            ([(0.0, 1.0), (2.0, 2.0), (3.0, 3.0)], "power", "none", "above 0"),
            ([(0.0, 1.0), (2.0, 2.0), (3.0, 3.0)], "linear", "1/x", "above 0"),
            ([(1.0, 3.0), (2.0, 2.0), (3.0, 1.0)], "linear", "none", "not positive"),
            ([(1.0, 3.0), (2.0, 1.5), (3.0, 1.0)], "power", "none", "not positive"),
            # Four equal areas give a slope of about 1e-15 instead of 0 in floating point.
            ([(c, 100.0) for c in (1.0, 2.0, 3.0, 4.0)], "linear", "none", "same area"),
            ([(c, 100.0) for c in (1.0, 2.0, 3.0, 4.0)], "power", "none", "same area"),
            ([(1.0, 1.0), (2.0, 2.0), (3.0, 3.0)], "cubic", "none", "model must be"),
            ([(1.0, 1.0), (2.0, 2.0), (3.0, 3.0)], "linear", "1/y", "weight must be"),
        ):
            with (
                self.subTest(needle=needle),
                self.assertRaisesRegex(CalibrationError, needle),
            ):
                fit(points, model, weight)

    def test_power_inversion_overflow_is_no_value(self) -> None:
        nearly_flat = fit([(1.0, 1.0), (10.0, 1.0001), (100.0, 1.0002)], "power")
        self.assertIsNone(nearly_flat.invert(1e300))


class Figure(unittest.TestCase):
    def _payload(self, r2: float, curve_y: list[float]) -> dict:
        return {
            "peak": "PeakA",
            "unit": "uM",
            "fit": {
                "model": "linear",
                "weight": "none",
                "r2": r2,
                "n": 3,
                "lo": 1.0,
                "hi": 3.0,
            },
            "curve": {"x": [1.0, 2.0, 3.0], "y": curve_y},
            "standards": [
                {"used": True, "concentration": c, "area": a}
                for c, a in ((1.0, 1.0), (2.0, 2.0), (3.0, 3.0))
            ],
        }

    def test_log_axes_only_when_the_whole_curve_is_positive(self) -> None:
        ax = calibration_curve(self._payload(0.99, [1.0, 2.0, 3.0])).axes[0]
        self.assertEqual((ax.get_xscale(), ax.get_yscale()), ("log", "log"))
        ax = calibration_curve(self._payload(0.99, [-0.5, 2.0, 3.0])).axes[0]
        self.assertEqual((ax.get_xscale(), ax.get_yscale()), ("linear", "linear"))


if __name__ == "__main__":
    unittest.main()
