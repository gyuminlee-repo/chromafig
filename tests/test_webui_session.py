"""Reopening a sequence (CF-02), restoring a saved session (CF-13), the output folder of
each sequence (CF-07), the autosave of changes not saved yet with a session-only Save before
any peak (RA-09) and Open folder after a save (RA-23)."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
from unittest import mock

from chromafig import __version__, calibration
from chromafig.webui import server as server_module
from chromafig.webui.server import ChromafigServer, autosave_path, create_server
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
        self.assertIn(
            "Your 1 change not saved stay in the autosave and are offered again right "
            "after the reload.",
            err["error"],
        )
        self.assertNotIn("discard", err["error"])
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

    def test_leaving_names_the_change_count_and_the_autosave_that_keeps_it(
        self,
    ) -> None:
        # R3-07: two changes to one cell are one edit; the question counts changes, as
        # the note next to Save does, and the edits are offered again on return.
        other = build_sequence(os.path.join(self.tmp, "other"))
        self.call("POST", "/api/open", {"path": self.seq})
        snap: dict = {}
        for value in ("first", "second"):
            snap = self.call(
                "POST",
                "/api/edit",
                {"injection_id": IDS[0], "field": "sample_name", "value": value},
            )
        self.assertEqual((snap["edit_count"], snap["unsaved_changes"]), (1, 2))
        err = self.call("POST", "/api/open", {"path": other}, expect=409)
        self.assertEqual(err["edits"], 2)
        self.assertEqual(
            err["error"],
            f"Open {other}? Your 2 changes not saved stay in the autosave and are "
            "offered when you open SEQ demo again.",
        )
        self.call("POST", "/api/open", {"path": other, "discard": True})
        back = self.call("POST", "/api/open", {"path": self.seq})
        self.assertIs(back["session_offer"]["autosave"], True)
        self.assertEqual(back["session_offer"]["changes"], 2)
        snap = self.call(
            "POST", "/api/restore", {"path": back["session_offer"]["path"]}
        )
        self.assertEqual(snap["restored"]["changes"], 2)
        self.assertEqual(snap["injections"][0]["sample_name"], "second")

    def test_leaving_after_save_asks_nothing(self) -> None:
        other = build_sequence(os.path.join(self.tmp, "other"))
        self.call("POST", "/api/open", {"path": self.seq})
        self.call("POST", "/api/peaks", {"definitions": [PEAK]})
        out = self.call("GET", "/api/injections")["output_dir"]
        self.call("POST", "/api/save", {"output_dir": out})
        snap = self.call("POST", "/api/open", {"path": other})
        self.assertEqual(snap["seq_dir"], other)
        snap = self.call("POST", "/api/open", {"path": self.seq})
        self.assertEqual(
            snap["session_offer"]["path"], os.path.join(out, "chromafig.json")
        )

    def test_opening_a_save_of_the_open_sequence_says_it_replaces_the_changes(
        self,
    ) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        self.call("POST", "/api/peaks", {"definitions": [PEAK]})
        out = self.call("GET", "/api/injections")["output_dir"]
        self.call("POST", "/api/save", {"output_dir": out})
        self.call(
            "POST",
            "/api/edit",
            {"injection_id": IDS[0], "field": "sample_name", "value": "later"},
        )
        saved = os.path.join(out, "chromafig.json")
        err = self.call("POST", "/api/open", {"path": saved}, expect=409)
        self.assertEqual(
            err["error"],
            f"Open the session {saved}? It replaces your 1 change not saved and "
            "removes their autosave.",
        )
        self.assertTrue(autosave_path(self.seq).exists())


class FirstChangeTest(SessionFlowCase):
    def test_first_change_is_kept_before_the_input_fingerprints_are_in(self) -> None:
        # R3-06: fingerprinting every input takes seconds on a slow disk. It runs when the
        # sequence opens; the first change is answered and autosaved without waiting.
        real_scan = server_module.session.scan_inputs
        started, release = threading.Event(), threading.Event()

        def slow_scan(path):
            started.set()
            self.assertTrue(release.wait(30), "the test never released the scan")
            return real_scan(path)

        self.addCleanup(release.set)
        with mock.patch.object(server_module.session, "scan_inputs", slow_scan):
            self.call("POST", "/api/open", {"path": self.seq})
            self.assertTrue(started.wait(30))
            snap = self.call(
                "POST",
                "/api/edit",
                {"injection_id": IDS[0], "field": "sample_name", "value": "early"},
            )
            self.assertEqual(snap["unsaved_changes"], 1)
            self.assertTrue(snap["undo"].startswith(f"Sample name of {IDS[0]}"))
            kept = json.loads(autosave_path(self.seq).read_text(encoding="utf-8"))
            self.assertEqual(kept["injections"][IDS[0]]["sample_name"], "early")
            self.assertEqual(kept["inputs"], [])
            self.assertFalse(self.server.state.inputs_ready.is_set())
            release.set()
            self.assertTrue(self.server.state.inputs_ready.wait(30))
        kept = json.loads(autosave_path(self.seq).read_text(encoding="utf-8"))
        self.assertEqual(kept["inputs"], real_scan(self.seq))
        self.assertEqual(kept["injections"][IDS[0]]["sample_name"], "early")
        self.assertEqual(kept["unsaved_changes"], 1)

    def test_a_scan_of_a_sequence_left_behind_writes_nothing(self) -> None:
        other = build_sequence(os.path.join(self.tmp, "other"))
        real_scan = server_module.session.scan_inputs
        release = threading.Event()
        self.addCleanup(release.set)

        def scan(path):
            if path == self.seq:
                self.assertTrue(release.wait(30))
            return real_scan(path)

        with mock.patch.object(server_module.session, "scan_inputs", scan):
            self.call("POST", "/api/open", {"path": self.seq})
            first = self.server.state.inputs_ready
            self.call("POST", "/api/peaks", {"definitions": [PEAK]})
            self.call("POST", "/api/open", {"path": other, "discard": True})
            self.assertTrue(self.server.state.inputs_ready.wait(30))
            release.set()
            self.assertTrue(first.wait(30))
        kept = json.loads(autosave_path(self.seq).read_text(encoding="utf-8"))
        self.assertEqual(kept["inputs"], [])
        self.assertEqual(self.server.state._inputs, real_scan(other))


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

    def test_legacy_condition_matching_description_is_preserved_with_warning(self) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        self.call(
            "POST",
            "/api/edit",
            {"injection_id": IDS[0], "field": "condition", "value": "trp 0"},
        )
        out = self.call("GET", "/api/injections")["output_dir"]
        self.call("POST", "/api/save", {"output_dir": out})
        path = os.path.join(out, "chromafig.json")
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        data.pop("condition_source")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(data, handle)

        self.restart()
        self.call("POST", "/api/open", {"path": self.seq})
        snap = self.call("POST", "/api/restore", {"path": path})
        rows = {row["injection_id"]: row for row in snap["injections"]}
        self.assertEqual(rows[IDS[0]]["condition"], "trp 0")
        self.assertTrue(
            any(
                "match the instrument Description" in warning
                for warning in snap["warnings"]
            ),
            snap["warnings"],
        )

        self.call("POST", "/api/edit", {
            "injection_id": IDS[0],
            "field": "sample_name",
            "value": "legacy autosave",
        })
        autosave = json.loads(
            autosave_path(self.seq).read_text(encoding="utf-8")
        )
        self.assertEqual(autosave["condition_source"], "legacy")
        self.call("POST", "/api/save", {
            "output_dir": out,
            "overwrite": True,
            "discard": True,
        })
        with open(path, encoding="utf-8") as handle:
            saved = json.load(handle)
        self.assertEqual(saved["condition_source"], "legacy")

        self.restart()
        self.call("POST", "/api/open", {"path": self.seq})
        snap = self.call("POST", "/api/restore", {"path": path})
        self.assertTrue(
            any(
                "match the instrument Description" in warning
                for warning in snap["warnings"]
            ),
            snap["warnings"],
        )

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


class AutosaveTest(SessionFlowCase):
    def rows(self, snap: dict) -> dict:
        return {r["injection_id"]: r for r in snap["injections"]}

    def edit(self, injection_id: str, field: str, value) -> dict:
        return self.call(
            "POST",
            "/api/edit",
            {"injection_id": injection_id, "field": field, "value": value},
        )

    def test_edits_after_the_last_save_come_back_after_a_restart(self) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        self.edit_everything()
        out = self.call("GET", "/api/injections")["output_dir"]
        self.call("POST", "/api/save", {"output_dir": out})
        snap = self.call("GET", "/api/injections")
        self.assertEqual(snap["unsaved_changes"], 0)
        self.assertTrue(snap["last_saved_at"])
        self.assertFalse(autosave_path(self.seq).exists())

        snap = self.edit(IDS[2], "sample_name", "after save")
        self.assertEqual(snap["unsaved_changes"], 1)
        self.assertTrue(autosave_path(self.seq).exists())

        self.restart()
        snap = self.call("POST", "/api/open", {"path": self.seq})
        offer = snap["session_offer"]
        self.assertEqual(offer["path"], str(autosave_path(self.seq)))
        self.assertIs(offer["autosave"], True)
        self.assertEqual(offer["changes"], 1)
        self.assertEqual(offer["edits"], 9)
        snap = self.call("POST", "/api/restore", {"path": offer["path"]})
        self.assert_everything_restored(snap)
        self.assertEqual(self.rows(snap)[IDS[2]]["sample_name"], "after save")
        self.assertIs(snap["restored"]["autosave"], True)
        self.assertEqual(snap["unsaved_changes"], 1)
        self.assertTrue(snap["last_saved_at"])

        self.call("POST", "/api/save", {"output_dir": out, "overwrite": True})
        self.assertFalse(autosave_path(self.seq).exists())
        self.restart()
        snap = self.call("POST", "/api/open", {"path": self.seq})
        self.assertEqual(
            snap["session_offer"]["path"], os.path.join(out, "chromafig.json")
        )
        self.assertIs(snap["session_offer"]["autosave"], False)

    def test_table_work_before_any_peak_is_saved_as_the_session_alone(self) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        self.edit(IDS[0], "condition", "kept")
        out = os.path.join(self.tmp, "table only")
        res = self.call("POST", "/api/save", {"output_dir": out})
        session_file = os.path.join(out, "chromafig.json")
        self.assertEqual(res["files"], [session_file])
        self.assertEqual(res["folder"], out)
        self.assertEqual(sorted(os.listdir(out)), ["chromafig.json"])
        with open(session_file, encoding="utf-8") as handle:
            data = json.load(handle)
        self.assertEqual(data["injections"][IDS[0]]["condition"], "kept")
        self.assertEqual(data["peak_definitions"], [])
        # A second Save asks before it replaces the session, like every other file.
        self.call("POST", "/api/save", {"output_dir": out}, expect=409)

        self.restart()
        snap = self.call("POST", "/api/open", {"path": self.seq})
        self.assertEqual(snap["session_offer"]["path"], session_file)
        snap = self.call("POST", "/api/restore", {"path": session_file})
        self.assertEqual(self.rows(snap)[IDS[0]]["condition"], "kept")
        self.assertEqual(snap["unsaved_changes"], 0)

    def test_only_changes_are_counted_and_an_undone_table_is_not_offered(self) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        self.assertEqual(self.call("GET", "/api/injections")["unsaved_changes"], 0)
        self.assertFalse(autosave_path(self.seq).exists())
        self.edit(IDS[0], "condition", "x")
        # The same value again, and figure options sent unchanged, change nothing.
        self.edit(IDS[0], "condition", "x")
        self.call("POST", "/api/figure-options", {})
        self.assertEqual(self.call("GET", "/api/injections")["unsaved_changes"], 1)
        snap = self.call("POST", "/api/undo", {})["snapshot"]
        self.assertEqual(snap["unsaved_changes"], 2)
        self.assertEqual(snap["edit_count"], 0)

        self.restart()
        snap = self.call("POST", "/api/open", {"path": self.seq})
        self.assertIsNone(snap["session_offer"])

    def test_edits_before_restore_do_not_replace_the_offered_autosave(self) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        self.edit(IDS[0], "condition", "from before")
        self.restart()
        snap = self.call("POST", "/api/open", {"path": self.seq})
        offer = snap["session_offer"]
        self.assertIs(offer["autosave"], True)
        # A change confirmed over the offer writes the new state over the autosave file;
        # Restore still brings back what was offered.
        self.call(
            "POST",
            "/api/edit",
            {
                "injection_id": IDS[1],
                "field": "condition",
                "value": "typed now",
                "discard": True,
            },
        )
        snap = self.call("POST", "/api/restore", {"path": offer["path"]})
        rows = self.rows(snap)
        self.assertEqual(rows[IDS[0]]["condition"], "from before")
        self.assertEqual(rows[IDS[1]]["condition"], "")

    def test_a_change_before_restore_asks_before_it_replaces_the_offered_autosave(
        self,
    ) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        for injection_id in IDS[:3]:
            self.edit(injection_id, "condition", f"kept {injection_id}")
        self.restart()
        snap = self.call("POST", "/api/open", {"path": self.seq})
        self.assertEqual(snap["session_offer"]["changes"], 3)

        # The first change while the 3 are on offer asks and changes nothing.
        err = self.call(
            "POST",
            "/api/edit",
            {"injection_id": IDS[0], "field": "sample_name", "value": "renamed now"},
            expect=409,
        )
        self.assertEqual(err["confirm"], "discard")
        self.assertEqual(err["changes"], 3)
        self.assertIn("3 changes not saved", err["error"])
        snap = self.call("GET", "/api/injections")
        self.assertNotEqual(self.rows(snap)[IDS[0]]["sample_name"], "renamed now")
        self.assertEqual(snap["unsaved_changes"], 0)
        self.assertEqual(snap["edit_count"], 0)
        kept = json.loads(autosave_path(self.seq).read_text(encoding="utf-8"))
        self.assertEqual(kept["unsaved_changes"], 3)

        self.restart()
        snap = self.call("POST", "/api/open", {"path": self.seq})
        self.assertEqual(snap["session_offer"]["changes"], 3)

        # Confirmed, the change goes ahead (discard is not a statistics option) and
        # replaces the autosave; later changes in this run are not asked about again.
        snap = self.call("POST", "/api/statistics", {"enabled": True, "discard": True})
        self.assertEqual(snap["unsaved_changes"], 1)
        snap = self.edit(IDS[0], "sample_name", "renamed now")
        self.assertEqual(snap["unsaved_changes"], 2)
        self.restart()
        snap = self.call("POST", "/api/open", {"path": self.seq})
        self.assertEqual(snap["session_offer"]["changes"], 2)

    def test_save_before_restore_asks_before_it_removes_the_offered_autosave(
        self,
    ) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        for injection_id in IDS[:3]:
            self.edit(injection_id, "condition", f"kept {injection_id}")
        self.restart()
        snap = self.call("POST", "/api/open", {"path": self.seq})
        self.assertEqual(snap["session_offer"]["changes"], 3)
        out = os.path.join(self.tmp, "saved")

        # Save of the untouched table asks and writes nothing: the autosave stays at 3.
        err = self.call("POST", "/api/save", {"output_dir": out}, expect=409)
        self.assertEqual(err["confirm"], "discard")
        self.assertEqual(err["changes"], 3)
        self.assertTrue(err["error"].startswith("Save? It removes"), err["error"])
        self.assertFalse(os.path.exists(out))
        kept = json.loads(autosave_path(self.seq).read_text(encoding="utf-8"))
        self.assertEqual(kept["unsaved_changes"], 3)
        self.restart()
        snap = self.call("POST", "/api/open", {"path": self.seq})
        self.assertEqual(snap["session_offer"]["changes"], 3)

        # Confirmed, Save goes ahead and removes the autosave.
        res = self.call("POST", "/api/save", {"output_dir": out, "discard": True})
        self.assertEqual(res["files"], [os.path.join(out, "chromafig.json")])
        self.assertFalse(autosave_path(self.seq).exists())

    def test_opening_another_sequence_starts_from_default_statistics(self) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        self.call(
            "POST",
            "/api/statistics",
            {"enabled": True, "reference": "ctrl-from-A", "show_ns": True},
        )
        other_root = os.path.join(self.tmp, "other")
        os.makedirs(other_root)
        other = build_sequence(other_root)
        snap = self.call("POST", "/api/open", {"path": other, "discard": True})
        self.assertEqual(
            self.server.state.statistics, server_module._default_statistics()
        )
        self.assertEqual(snap["edit_count"], 0)


class HelpLinkTest(SessionFlowCase):
    def test_help_links_open_only_the_known_pages(self) -> None:
        before = self.call("GET", "/api/injections")
        self.assertEqual(before["version"], __version__)
        self.call("POST", "/api/open", {"path": self.seq})
        self.assertEqual(self.call("GET", "/api/injections")["version"], __version__)

        with mock.patch.object(server_module, "_open_url", return_value=True) as opener:
            for target, url in server_module.HELP_LINKS.items():
                res = self.call("POST", "/api/open-link", {"target": target})
                self.assertEqual(res["opened"], url)
            self.assertEqual(
                [c.args[0] for c in opener.call_args_list],
                list(server_module.HELP_LINKS.values()),
            )
            for bad in ("https://example.org", "", None, ["guide"]):
                err = self.call("POST", "/api/open-link", {"target": bad}, expect=400)
                self.assertIn("target must be one of", err["error"])
            self.assertEqual(opener.call_count, len(server_module.HELP_LINKS))

        with mock.patch.object(server_module, "_open_url", return_value=False):
            err = self.call("POST", "/api/open-link", {"target": "guide"}, expect=400)
        self.assertIn(server_module.HELP_LINKS["guide"], err["error"])


class OpenFolderTest(SessionFlowCase):
    def test_open_folder_opens_only_folders_saved_into_in_this_run(self) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        self.call("POST", "/api/peaks", {"definitions": [PEAK]})
        out = os.path.join(self.tmp, "figures")
        with mock.patch.object(server_module, "_open_in_file_manager") as opener:
            err = self.call("POST", "/api/reveal", {"path": out}, expect=403)
            self.assertIn("not a folder chromafig saved into", err["error"])
            res = self.call("POST", "/api/save", {"output_dir": out})
            self.assertEqual(res["folder"], out)
            res = self.call("POST", "/api/reveal", {"path": out})
            self.assertEqual(res["opened"], out)
            opener.assert_called_once_with(out)

            for other in (self.seq, os.path.join(out, "chromafig.json")):
                self.call("POST", "/api/reveal", {"path": other}, expect=403)
            self.call("POST", "/api/reveal", {"path": ""}, expect=400)
            self.assertEqual(opener.call_count, 1)

            shutil.rmtree(out)
            err = self.call("POST", "/api/reveal", {"path": out}, expect=400)
            self.assertIn("moved or deleted", err["error"])
            self.assertEqual(opener.call_count, 1)

    def test_views_folder_can_be_opened_after_save_this_view(self) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        out = os.path.join(self.tmp, "figures")
        res = self.call(
            "POST",
            "/api/view-figure",
            {
                "ids": [IDS[0]],
                "source": "aia",
                "x_range": [0.0, 4.0],
                "mode": "overlay",
                "offset": 0,
                "output_dir": out,
            },
        )
        views = os.path.join(out, "views")
        self.assertEqual(res["folder"], views)
        with mock.patch.object(server_module, "_open_in_file_manager") as opener:
            self.call("POST", "/api/reveal", {"path": views})
        opener.assert_called_once_with(views)

    def test_file_manager_gets_the_folder_and_nothing_to_run(self) -> None:
        folder = self.tmp
        with (
            mock.patch.object(server_module.subprocess, "Popen") as popen,
            mock.patch.object(server_module.sys, "platform", "linux"),
            mock.patch.object(server_module.os, "name", "posix"),
        ):
            server_module._open_in_file_manager(folder)
        self.assertEqual(popen.call_args.args[0], ["xdg-open", folder])
        with (
            mock.patch.object(server_module.subprocess, "Popen") as popen,
            mock.patch.object(server_module.sys, "platform", "darwin"),
            mock.patch.object(server_module.os, "name", "posix"),
        ):
            server_module._open_in_file_manager(folder)
        self.assertEqual(popen.call_args.args[0], ["open", folder])
