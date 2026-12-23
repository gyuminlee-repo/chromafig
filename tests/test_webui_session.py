"""Reopening a sequence (CF-02), restoring a saved session (CF-13) and the output
folder of each sequence (CF-07)."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
from unittest import mock

from chromafig import calibration
from chromafig.webui.server import ChromafigServer, create_server
from tests.test_webui import IDS, _Client, _start, _stop, build_sequence

PEAK = {"name": "Peak A", "lo": 1.9, "hi": 2.1}


class SessionFlowCase(_Client):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="chromafig_session_")
        self.addCleanup(shutil.rmtree, self.tmp)
        config = os.path.join(self.tmp, "config")
        patcher = mock.patch.dict(os.environ, {"CHROMAFIG_CONFIG_DIR": config})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.seq = build_sequence(self.tmp)
        self.thread: threading.Thread | None = None
        self.addCleanup(self._stop_current)
        self.restart()

    def restart(self) -> None:
        self._stop_current()
        self.server: ChromafigServer = create_server()
        self.thread = _start(self.server)

    def _stop_current(self) -> None:
        if self.thread is not None:
            _stop(self.server, self.thread)
            self.thread = None

    def edit_everything(self) -> None:
        first, second = IDS[0], IDS[1]
        for injection_id, field, value in (
            (first, "sample_name", "renamed"),
            (first, "role", "standard"),
            (first, "concentration", 2.5),
            (second, "include", False),
            (second, "color", "#123456"),
        ):
            self.call(
                "POST",
                "/api/edit",
                {"injection_id": injection_id, "field": field, "value": value},
            )
        self.call("POST", "/api/peaks", {"definitions": [PEAK]})
        self.call("POST", "/api/unit", {"unit": "mM"})
        self.call(
            "POST",
            "/api/calibration",
            {
                "peak": PEAK["name"],
                "model": calibration.MODELS[-1],
                "weight": calibration.WEIGHTS[-1],
            },
        )

    def assert_everything_restored(self, snap: dict) -> None:
        rows = {r["injection_id"]: r for r in snap["injections"]}
        self.assertEqual(rows[IDS[0]]["sample_name"], "renamed")
        self.assertEqual(rows[IDS[0]]["role"], "standard")
        self.assertEqual(rows[IDS[0]]["concentration"], 2.5)
        self.assertIs(rows[IDS[1]]["include"], False)
        self.assertEqual(rows[IDS[1]]["color"], "#123456")
        self.assertEqual(
            [(d["name"], d["lo"], d["hi"]) for d in snap["definitions"]],
            [(PEAK["name"], PEAK["lo"], PEAK["hi"])],
        )
        self.assertEqual(snap["concentration_unit"], "mM")
        cal = self.call(
            "GET", f"/api/calibration?peak={PEAK['name'].replace(' ', '%20')}"
        )
        self.assertEqual(
            (cal["model"], cal["weight"]),
            (calibration.MODELS[-1], calibration.WEIGHTS[-1]),
        )


class ReopenTest(SessionFlowCase):
    def test_reopen_without_edits_needs_no_confirmation(self) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        snap = self.call("POST", "/api/open", {"path": self.seq})
        self.assertEqual(snap["edit_count"], 0)

    def test_reopen_with_edits_asks_and_keeps_them_until_confirmed(self) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        snap = self.call(
            "POST",
            "/api/edit",
            {"injection_id": IDS[0], "field": "sample_name", "value": "renamed"},
        )
        self.assertEqual(snap["edit_count"], 1)
        err = self.call("POST", "/api/open", {"path": self.seq}, expect=409)
        self.assertEqual(err["confirm"], "discard")
        self.assertEqual(err["edits"], 1)
        self.assertIn("Reload", err["error"])
        self.assertIn("discard 1 edit?", err["error"])
        kept = self.call("GET", "/api/injections")
        self.assertEqual(kept["injections"][0]["sample_name"], "renamed")

        snap = self.call("POST", "/api/open", {"path": self.seq, "discard": True})
        self.assertEqual(snap["injections"][0]["sample_name"], "S1")
        self.assertEqual(snap["edit_count"], 0)

    def test_opening_another_sequence_with_edits_also_asks(self) -> None:
        other = build_sequence(os.path.join(self.tmp, "other"))
        self.call("POST", "/api/open", {"path": self.seq})
        self.call("POST", "/api/peaks", {"definitions": [PEAK]})
        err = self.call("POST", "/api/open", {"path": other}, expect=409)
        self.assertIn(f"Open {other}", err["error"])
        snap = self.call("POST", "/api/open", {"path": other, "discard": True})
        self.assertEqual(snap["seq_dir"], other)


class OutputFolderTest(SessionFlowCase):
    def test_default_is_a_subfolder_per_sequence(self) -> None:
        parent = os.path.dirname(self.seq)
        other = os.path.join(parent, "SEQ second")
        shutil.copytree(self.seq, other)
        first = self.call("POST", "/api/open", {"path": self.seq})
        second = self.call("POST", "/api/open", {"path": other})
        self.assertEqual(
            first["output_dir"], os.path.join(parent, "chromafig_out", "SEQ demo")
        )
        self.assertEqual(
            second["output_dir"], os.path.join(parent, "chromafig_out", "SEQ second")
        )

    def test_saved_folder_is_remembered_after_a_restart(self) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        self.call("POST", "/api/peaks", {"definitions": [PEAK]})
        chosen = os.path.join(self.tmp, "my figures")
        self.call("POST", "/api/save", {"output_dir": chosen})
        self.assertEqual(self.call("GET", "/api/injections")["output_dir"], chosen)

        self.restart()
        snap = self.call("POST", "/api/open", {"path": self.seq})
        self.assertEqual(snap["output_dir"], chosen)
        self.assertNotEqual(snap["default_output_dir"], chosen)


class RestoreTest(SessionFlowCase):
    def save_edits(self) -> str:
        self.call("POST", "/api/open", {"path": self.seq})
        self.edit_everything()
        out = self.call("GET", "/api/injections")["output_dir"]
        self.call("POST", "/api/save", {"output_dir": out})
        return out

    def test_restart_offers_the_saved_session_and_restores_it(self) -> None:
        out = self.save_edits()
        self.restart()
        snap = self.call("POST", "/api/open", {"path": self.seq})
        offer = snap["session_offer"]
        self.assertEqual(offer["path"], os.path.join(out, "chromafig.json"))
        self.assertEqual(offer["edits"], 8)
        self.assertEqual(offer["stale_inputs"], [])
        self.assertTrue(offer["saved_at"])
        self.assertEqual(snap["edit_count"], 0)

        snap = self.call("POST", "/api/restore", {"path": offer["path"]})
        self.assert_everything_restored(snap)
        self.assertIsNone(snap["session_offer"])
        self.assertEqual(snap["restored"]["edits"], 8)
        self.assertEqual(snap["edit_count"], 8)

    def test_load_on_the_output_folder_opens_the_session(self) -> None:
        out = self.save_edits()
        self.restart()
        snap = self.call("POST", "/api/open", {"path": out})
        self.assertEqual(snap["seq_dir"], self.seq)
        self.assert_everything_restored(snap)
        snap = self.call(
            "POST",
            "/api/open",
            {"path": os.path.join(out, "chromafig.json"), "discard": True},
        )
        self.assert_everything_restored(snap)

    def test_open_session_file_refuses_a_sequence_folder(self) -> None:
        err = self.call(
            "POST", "/api/open", {"path": self.seq, "session": True}, expect=400
        )
        self.assertIn("is not a session file", err["error"])

    def test_changed_inputs_are_named_in_a_warning(self) -> None:
        out = self.save_edits()
        changed = os.path.join(self.seq, IDS[2], "extra.txt")
        with open(changed, "w", encoding="utf-8") as handle:
            handle.write("re-integrated")
        self.restart()
        snap = self.call("POST", "/api/open", {"path": self.seq})
        self.assertEqual(len(snap["session_offer"]["stale_inputs"]), 1)
        snap = self.call(
            "POST", "/api/restore", {"path": os.path.join(out, "chromafig.json")}
        )
        self.assertTrue(
            any(IDS[2] in w and "changed" in w for w in snap["warnings"]),
            snap["warnings"],
        )

    def test_session_of_another_sequence_is_refused(self) -> None:
        out = self.save_edits()
        other = build_sequence(os.path.join(self.tmp, "other"))
        self.call("POST", "/api/open", {"path": other, "discard": True})
        err = self.call(
            "POST",
            "/api/restore",
            {"path": os.path.join(out, "chromafig.json")},
            expect=400,
        )
        self.assertIn("not from the open sequence", err["error"])

    def test_bad_session_value_changes_nothing(self) -> None:
        out = self.save_edits()
        path = os.path.join(out, "chromafig.json")
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        data["injections"][IDS[0]]["role"] = "nonsense"
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        before = self.call("GET", "/api/injections")
        err = self.call("POST", "/api/restore", {"path": path}, expect=400)
        self.assertIn("Cannot restore", err["error"])
        after = self.call("GET", "/api/injections")
        self.assertEqual(before["injections"], after["injections"])
        self.assertEqual(before["definitions"], after["definitions"])

    def test_session_in_the_old_shared_folder_is_offered(self) -> None:
        shared = os.path.join(os.path.dirname(self.seq), "chromafig_out")
        self.call("POST", "/api/open", {"path": self.seq})
        self.edit_everything()
        self.call("POST", "/api/save", {"output_dir": shared})
        os.remove(
            os.path.join(os.environ["CHROMAFIG_CONFIG_DIR"], "output_folders.json")
        )
        self.restart()
        snap = self.call("POST", "/api/open", {"path": self.seq})
        self.assertEqual(
            snap["session_offer"]["path"], os.path.join(shared, "chromafig.json")
        )

    def test_browse_marks_output_folders_that_hold_a_session(self) -> None:
        out = self.save_edits()
        listing = self.call(
            "GET", f"/api/browse?path={os.path.dirname(out).replace(' ', '%20')}"
        )
        entry = next(e for e in listing["entries"] if e["path"] == out)
        self.assertIs(entry["session"], True)
        self.assertIs(entry["sequence"], False)
