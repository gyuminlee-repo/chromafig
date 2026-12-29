"""Full-save output planning against synthetic sequences."""

from pathlib import Path

from tests.test_webui import IDS
from tests.test_webui_figure_options import _FigureCase
from tests.test_webui_options import assign_conditions


class OutputGuardTest(_FigureCase):
    def setUp(self) -> None:
        super().setUp()
        assign_conditions(self)
        self.options(formats=["svg"])
        self.out = Path(self.tmp, "out")
        self.body = {"output_dir": str(self.out), "overwrite": True}

    def define(self, *names: str) -> None:
        self.call("POST", "/api/peaks", {
            "definitions": [{"name": n, "lo": 1.9, "hi": 2.1} for n in names]
        })

    def calibrate(self) -> None:
        for ident, level in ((IDS[3], 9), (IDS[0], 10), (IDS[1], 12.1)):
            self.edit(ident, "role", "standard")
            self.edit(ident, "concentration", level)

    def test_case_and_statistics_collisions_precede_all_writes(self) -> None:
        self.calibrate()
        self.call("POST", "/api/statistics", {"enabled": True})
        for other, filename in (
            ("a", "a_chromatogram.svg"),
            ("A_concentration", "A_concentration_stats.csv"),
            ("a_CONCENTRATION", "a_CONCENTRATION_stats.csv"),
        ):
            with self.subTest(other=other):
                self.define("A", other)
                error = self.call("POST", "/api/save", self.body, expect=400)
                self.assertIn(filename.casefold(), error["error"].casefold())
                self.assertFalse(self.out.exists())

    def test_lost_fit_lists_and_preserves_obsolete_outputs_on_confirmation(self) -> None:
        self.calibrate()
        self.call("POST", "/api/statistics", {"enabled": True})
        self.save()
        obsolete = {
            path.name: path.read_bytes() for path in self.out.iterdir()
            if path.name.startswith(("Peak A_calibration", "Peak A_concentration"))
            and not path.name.endswith("_prism.csv")
        }
        self.assertIn("Peak A_concentration_stats.csv", obsolete)
        self.edit(IDS[1], "role", "sample")
        conflict = self.call("POST", "/api/save", {"output_dir": str(self.out)}, expect=409)
        self.assertTrue(obsolete.keys() <= {Path(p).name for p in conflict["existing"]})
        self.save()
        for name, data in obsolete.items():
            self.assertFalse((self.out / name).exists())
            (backup,) = self.out.glob(f"previous-*/{name}")
            self.assertEqual(backup.read_bytes(), data)

    def test_stale_or_ambiguous_files_block_blind_overwrite(self) -> None:
        self.call("POST", "/api/statistics", {"enabled": True})
        self.save()
        self.call("POST", "/api/statistics", {"enabled": False})
        for peaks in (("Peak A",), ("New",), ()):
            with self.subTest(peaks=peaks):
                self.define(*peaks)
                before = {p.name: p.read_bytes() for p in self.out.iterdir()}
                error = self.call("POST", "/api/save", self.body, expect=400)
                self.assertIn("new", error["error"].lower())
                self.assertEqual(before, {p.name: p.read_bytes() for p in self.out.iterdir()})

    def test_unowned_files_are_never_cleared_or_moved(self) -> None:
        self.out.mkdir()
        notes = self.out / "notes.csv"
        notes.write_bytes(b"keep")
        self.save()
        self.save()
        self.assertEqual(notes.read_bytes(), b"keep")
        for name in ("Peak A_concentration_prism.csv", "Peak A_quant.pdf"):
            with self.subTest(name=name):
                path = self.out / name
                path.write_bytes(b"keep")
                self.call("POST", "/api/save", self.body, expect=400)
                self.assertEqual(path.read_bytes(), b"keep")
                path.unlink()
        (self.out / "summary.csv").rename(self.out / "SUMMARY.CSV")
        self.call("POST", "/api/save", self.body, expect=400)

    def test_edited_statistics_are_not_archived_after_confirmation(self) -> None:
        self.call("POST", "/api/statistics", {"enabled": True})
        self.save()
        self.call("POST", "/api/statistics", {"enabled": False})
        self.call("POST", "/api/save", {"output_dir": str(self.out)}, expect=409)
        path = self.out / "Peak A_stats.csv"
        path.write_bytes(b"edited")
        error = self.call("POST", "/api/save", self.body, expect=400)
        self.assertIn(path.name, error["error"])
        self.assertEqual(path.read_bytes(), b"edited")
