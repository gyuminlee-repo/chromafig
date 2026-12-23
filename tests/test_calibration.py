import unittest

from chromafig.calibration import (
    BELOW_LOD,
    BELOW_LOQ,
    NEGATIVE_FLAG,
    CalibrationError,
    assess,
    back_calculated,
    fit,
    level_note,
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
        self.assertTrue(
            warnings[1].startswith("3 of 3 non-zero standards back-calculate")
        )
        self.assertEqual(warnings[2], "LOD and LOQ are above the top standard 3.")
        self.assertEqual(poor.flag(-0.1), NEGATIVE_FLAG)

    def test_lowest_standard_gets_the_wider_limit(self) -> None:
        points = [(1.0, 1.18), (2.0, 2.0), (3.0, 3.0), (4.0, 4.0)]
        result = fit(points, "origin")
        back = back_calculated(result, points)
        self.assertGreater(back[0]["error_pct"], 15.0)
        self.assertLess(back[0]["error_pct"], 20.0)
        self.assertFalse(any("back-calculate" in w for w in assess(result, back)), back)

    def test_zero_level_is_held_to_the_lod_not_to_a_relative_error(self) -> None:
        points = [(0.0, 40.0), (10.0, 1000.0), (10.0, 1060.0), (30.0, 2950.0)]
        points += [(60.0, 6100.0), (100.0, 9950.0)]
        good = fit(points, "linear")
        self.assertEqual(assess(good, back_calculated(good, points)), [])
        # The lowest non-zero level, 10, gets the wider ±20 %.
        low = [(0.0, 40.0), (10.0, 1180.0), (30.0, 2950.0), (60.0, 6100.0)]
        low += [(100.0, 9950.0)]
        result = fit(low, "linear")
        warnings = assess(result, back_calculated(result, low))
        self.assertFalse(any("non-zero" in w for w in warnings), warnings)
        # A blank that reads at or above the LOD is named apart from the non-zero levels.
        assert good.lod is not None
        back = back_calculated(good, points)
        back[0] = {**back[0], "back": good.lod * 2}
        warnings = assess(good, back)
        self.assertIn(
            "1 of 1 zero-level standards back-calculate at or above the LOD",
            warnings[-1],
        )
        self.assertFalse(any("non-zero standards" in w for w in warnings), warnings)

    def test_limit_flags_follow_lod_and_loq(self) -> None:
        points = [(0.0, 40.0), (10.0, 1000.0), (10.0, 1060.0), (30.0, 2950.0)]
        result = fit(points + [(60.0, 6100.0), (100.0, 9950.0)], "linear")
        assert result.lod is not None and result.loq is not None
        self.assertEqual(result.limit(result.lod / 2), BELOW_LOD)
        self.assertEqual(result.limit((result.lod + result.loq) / 2), BELOW_LOQ)
        self.assertEqual(result.limit(result.loq * 2), "")
        self.assertEqual((result.limit(None), result.limit(-1.0)), ("", ""))
        self.assertEqual(fit(points[1:], "linear", "1/x").limit(0.01), "")

    def test_level_note_names_levels_the_fit_has_no_point_at(self) -> None:
        rows = [
            {"concentration": 10.0, "area": 1000.0},
            {"concentration": 10.0, "area": 1040.0},
            {"concentration": 30.0, "area": None},
            {"concentration": 60.0, "area": None},
            {"concentration": 100.0, "area": None},
        ]
        used = [(10.0, 1000.0), (10.0, 1040.0)]
        self.assertEqual(
            level_note(rows, used),
            "Only 1 level has the peak detected (10); 30, 60 and 100 have no detected standard.",
        )
        rows[2]["area"] = 3000.0
        self.assertEqual(
            level_note(rows, used),
            "Only 1 level has a standard in the fit (10); 60 and 100 have no detected "
            "standard and 30 is left out of the fit.",
        )
        self.assertEqual(
            level_note(rows, [(10.0, 1.0), (30.0, 3.0), (60.0, 6.0), (100.0, 9.0)]), ""
        )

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
