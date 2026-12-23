import json
import os
import tempfile
import unittest
from pathlib import Path

import chromafig
from chromafig import session


class SessionTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.seq = self.root / "seq"
        d = self.seq / "S1.D"
        d.mkdir(parents=True)
        (d / "DATA.MS").write_bytes(b"abc")
        (self.seq / "S1.cdf").write_bytes(b"cdfdata")
        (self.seq / "notes.txt").write_text("ignored")
        self.session_path = self.root / "chromafig.json"

    def tearDown(self):
        self._tmp.cleanup()

    def _payload(self):
        return {
            "source_path": str(self.seq),
            "inputs": session.scan_inputs(self.seq),
            "peak_definitions": [{"name": "PeakA", "lo": 5.0, "hi": 6.0}],
            "injections": {
                "S1.D": {
                    "sample_name": "trp 2.5 mM",
                    "condition": "trp_2.5",
                    "role": "sample",
                    "include": True,
                    "chosen_peak": {
                        "PeakA": {"ordinal": 3, "rt": 5.42, "area": 1234.5}
                    },
                }
            },
            "figure": {"error_bar": "sd"},
            "statistics": {"enabled": False},
            "output_dir": str(self.root / "out"),
        }

    def test_scan_inputs_finds_d_and_cdf_only(self):
        paths = sorted(Path(e["path"]).name for e in session.scan_inputs(self.seq))
        self.assertEqual(paths, ["S1.D", "S1.cdf"])

    def test_round_trip(self):
        payload = self._payload()
        session.save(self.session_path, payload)
        loaded = session.load(self.session_path)
        self.assertEqual(loaded["schema_version"], session.SCHEMA_VERSION)
        self.assertEqual(loaded["tool_version"], chromafig.__version__)
        self.assertEqual(loaded["stale_inputs"], [])
        for key, value in payload.items():
            self.assertEqual(loaded[key], value)

    def test_future_schema_version_rejected(self):
        session.save(self.session_path, self._payload())
        data = json.loads(self.session_path.read_text(encoding="utf-8"))
        data["schema_version"] = session.SCHEMA_VERSION + 1
        self.session_path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(ValueError):
            session.load(self.session_path)

    def test_stale_input_after_touch(self):
        session.save(self.session_path, self._payload())
        cdf = self.seq / "S1.cdf"
        st = cdf.stat()
        os.utime(cdf, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
        loaded = session.load(self.session_path)
        self.assertEqual(loaded["stale_inputs"], [str(cdf)])

    def test_stale_input_when_file_inside_d_changes(self):
        session.save(self.session_path, self._payload())
        (self.seq / "S1.D" / "DATA.MS").write_bytes(b"abcdef")
        loaded = session.load(self.session_path)
        self.assertEqual(loaded["stale_inputs"], [str(self.seq / "S1.D")])

    def test_saved_at_is_stamped_and_old_files_fall_back_to_mtime(self):
        session.save(self.session_path, self._payload())
        stamped = session.load(self.session_path)["saved_at"]
        self.assertRegex(stamped, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00$")

        data = json.loads(self.session_path.read_text(encoding="utf-8"))
        del data["saved_at"]
        self.session_path.write_text(json.dumps(data), encoding="utf-8")
        os.utime(self.session_path, (0, 86400))
        self.assertEqual(
            session.load(self.session_path)["saved_at"], "1970-01-02T00:00:00+00:00"
        )

    def test_stale_inputs_not_persisted(self):
        payload = self._payload()
        payload["stale_inputs"] = ["x"]
        session.save(self.session_path, payload)
        data = json.loads(self.session_path.read_text(encoding="utf-8"))
        self.assertNotIn("stale_inputs", data)


if __name__ == "__main__":
    unittest.main()
