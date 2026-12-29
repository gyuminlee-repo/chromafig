import tempfile
import unittest
from pathlib import Path

import numpy as np

from chromafig import figure, reader, session
from chromafig.models import PeakDefinition
from tests.test_figure import _injection
from tests.test_reader import _write_cdf, _write_d


class SequenceInputs(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_brackets_select_literal_sequence_and_export(self) -> None:
        for name, count in (("Run[1]", 7), ("Run1", 11)):
            seq = self.root / name
            _write_d(str(seq), "X.D", name, "")
            aia = seq / "Export[2].aia"
            aia.mkdir()
            _write_cdf(str(aia / "x.cdf"), "X.D", [], n_points=count)

        inj, = reader.read_sequence(str(self.root / "Run[1]"))
        self.assertEqual((inj.sample_name, inj.signal.size), ("Run[1]", 7))

    def test_mixed_case_preserves_disk_id_and_matches_reference(self) -> None:
        _write_d(str(self.root), "X.d", "sample", "")
        aia = self.root / "Export.AIA"
        aia.mkdir()
        _write_cdf(str(aia / "signal.CDF"), "X.D", [], n_points=9)
        (aia / "folder.cdf").mkdir()

        inj, = reader.read_sequence(str(self.root))
        self.assertEqual((inj.injection_id, inj.signal.size), ("X.d", 9))
        self.assertEqual(reader.acquisition_summary(str(self.root))["warnings"], [])

    def test_case_variants_cannot_bypass_duplicate_reference_check(self) -> None:
        (self.root / "X.D").mkdir()
        aia = self.root / "run.aia"
        aia.mkdir()
        _write_cdf(str(aia / "one.cdf"), "X.D", [])
        _write_cdf(str(aia / "two.CdF"), "x.d", [])
        with self.assertRaisesRegex(ValueError, "same injection_id"):
            reader.read_sequence(str(self.root))

    def test_session_tracks_only_selected_sequence_inputs(self) -> None:
        seq = self.root / "Run[1]"
        d = seq / "X.d"
        cdf = seq / "Run.AiA" / "x.CDF"
        d.mkdir(parents=True)
        cdf.parent.mkdir()
        cdf.touch()
        (seq / "backup" / "old.D").mkdir(parents=True)
        (seq / "backup" / "old.cdf").touch()
        self.assertEqual({Path(e["path"]) for e in session.scan_inputs(seq)}, {d, cdf})


class MeanSupport(unittest.TestCase):
    def setUp(self) -> None:
        figure.apply_style()

    def test_mean_and_band_use_only_shared_times(self) -> None:
        a, b = _injection("a", "group"), _injection("b", "group")
        a.time = np.arange(5.0)
        a.signal = np.array([100, 2, 4, 6, 100])
        b.time = np.array([1.0, 3.0])
        b.signal = np.array([4, 8])
        ax = figure.chromatogram_overlay(
            [a, b], PeakDefinition("peak", 0, 4), ["a", "b"], {"overlay": "mean"}
        ).axes[0]
        np.testing.assert_allclose(np.asarray(ax.lines[0].get_xdata()), [1, 2, 3])
        np.testing.assert_allclose(np.asarray(ax.lines[0].get_ydata()), [3, 5, 7])
        band = np.asarray(ax.collections[0].get_paths()[0].vertices)
        self.assertEqual(
            set(map(tuple, band)), {(1, 2), (1, 4), (2, 4), (2, 6), (3, 6), (3, 8)}
        )

    def test_disjoint_traces_have_no_mean_or_band(self) -> None:
        a, b = _injection("a", "group"), _injection("b", "group")
        b.time = b.time + 11
        ax = figure.chromatogram_overlay(
            [a, b], PeakDefinition("peak", 0, 21), ["a", "b"], {"overlay": "mean"}
        ).axes[0]
        self.assertEqual((len(ax.lines), len(ax.collections)), (0, 0))
