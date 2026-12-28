"""README stays in step with the app it documents."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")
INDEX = (ROOT / "chromafig" / "webui" / "static" / "index.html").read_text(
    encoding="utf-8"
)


def _section(title: str) -> str:
    match = re.search(rf"^## {re.escape(title)}\n(.*?)(?=^## |\Z)", README, re.S | re.M)
    assert match, title
    return match.group(1)


class ReadmeMatchesAppTests(unittest.TestCase):
    def test_condition_guidance_matches_the_sample_map(self):
        source = _section("Supported ChemStation input")
        self.assertIn("read-only instrument Description", source)
        self.assertNotIn("default condition", source)
        steps = " ".join(_section("Six steps on screen").split())
        for phrase in (
            "optional for overlays",
            "Condition from",
            "+ Add another column",
        ):
            self.assertIn(phrase, steps)
            self.assertIn(phrase, INDEX)

    def test_step_list_matches_screen_step_count(self):
        screen = re.findall(r'class="step__index"[^>]*>(\d+)<', INDEX)
        listed = re.findall(r"^(\d+)\. ", _section("Six steps on screen"), re.M)
        self.assertEqual([int(n) for n in listed], [int(n) for n in screen])

    def test_limitations_do_not_list_shipped_calibration(self):
        self.assertIn('id="calib-peak"', INDEX)
        self.assertNotIn("calibration", _section("Limitations").lower())

    def test_limitations_do_not_list_shipped_significance_tests(self):
        self.assertIn('id="stat-enabled"', INDEX)
        self.assertNotIn("significance", _section("Limitations").lower())
        self.assertIn("<peak>_stats.csv", _section("Output files"))


if __name__ == "__main__":
    unittest.main()
