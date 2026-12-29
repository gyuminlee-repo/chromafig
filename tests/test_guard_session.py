"""Session replacement and recovery across server restarts."""

from pathlib import Path
from unittest import mock

from chromafig import figure, session
from chromafig.webui.server import autosave_path
from tests.test_webui import IDS, build_sequence
from tests.test_webui_samplemap import MAP_TEXT, MAPPING
from tests.test_webui_session import SessionFlowCase


class SessionGuardTest(SessionFlowCase):
    def change(self, value, discard=False):
        return self.call("POST", "/api/edit", {
            "injection_id": IDS[0], "field": "condition", "value": value,
            "discard": discard,
        })

    def test_external_autosave_requires_literal_true_to_discard(self) -> None:
        self.call("POST", "/api/open", {"path": self.seq})
        self.change("saved")
        saved = str(Path(self.tmp) / "saved")
        self.call("POST", "/api/save", {"output_dir": saved})
        self.change("external")
        self.assertTrue(self.server.state.inputs_ready.wait(5))
        auto = autosave_path(self.seq)
        external = auto.read_bytes()
        edit = {"injection_id": IDS[0], "field": "condition", "value": "local"}
        for value in ("false", 1, True):
            output = Path(self.tmp) / f"new_{value}"
            for route, body in (
                ("/api/open", {"path": saved}),
                ("/api/restore", {"path": saved}),
                ("/api/edit", edit),
                ("/api/save", {"output_dir": str(output)}),
            ):
                with self.subTest(route=route, discard=value):
                    self.restart()
                    auto.write_bytes(external)
                    before = self.call("POST", "/api/open", {"path": self.seq})
                    request = {**body, "discard": value}
                    if value is not True:
                        err = self.call("POST", route, request, expect=409)
                        self.assertEqual(err["confirm"], "discard")
                        self.assertEqual(auto.read_bytes(), external)
                        snap = self.call("GET", "/api/injections")
                        self.assertEqual(snap["injections"], before["injections"])
                        self.assertFalse(output.exists())
                        continue
                    result = self.call("POST", route, request)
                    if route == "/api/save":
                        self.assertTrue((output / "chromafig.json").is_file())
                        self.assertFalse(auto.exists())
                    else:
                        expected = "local" if route == "/api/edit" else "saved"
                        self.assertEqual(result["injections"][0]["condition"], expected)

    def test_partial_map_requires_literal_true_for_anyway(self) -> None:
        before = self.call("POST", "/api/open", {"path": self.seq})
        body = {"text": MAP_TEXT, "mapping": MAPPING}
        for value in ("false", 1):
            with self.subTest(anyway=value):
                err = self.call("POST", "/api/map-apply", {**body, "anyway": value}, expect=400)
                self.assertIn("Apply anyway", err["error"])
                snap = self.call("GET", "/api/injections")
                self.assertEqual(snap["injections"], before["injections"])
        result = self.call("POST", "/api/map-apply", {**body, "anyway": True})
        self.assertEqual(result["snapshot"]["injections"][0]["condition"], "10 A")

    def test_direct_open_protects_target_even_after_restart(self):
        self.call("POST", "/api/open", {"path": self.seq})
        self.change("saved")
        out = str(Path(self.tmp) / "output")
        self.call("POST", "/api/save", {"output_dir": out})
        self.change("later")
        self.restart()
        saved = str(Path(out) / "chromafig.json")
        auto = autosave_path(self.seq)
        before = auto.read_bytes()
        for path in (saved, out):
            err = self.call("POST", "/api/open", {"path": path}, expect=409)
            self.assertEqual(err["confirm"], "discard")
            self.assertIn("autosave", err["error"])
            self.assertEqual(auto.read_bytes(), before)
        self.call("POST", "/api/open", {"path": self.seq})
        err = self.call("POST", "/api/restore", {"path": saved}, expect=409)
        self.assertEqual(err["confirm"], "discard")
        self.assertEqual(auto.read_bytes(), before)
        snap = self.call("POST", "/api/open", {"path": saved, "discard": True})
        self.assertEqual(snap["injections"][0]["condition"], "saved")
        self.assertFalse(auto.exists())

    def test_only_explicit_restore_can_replace_live_autosave(self):
        self.call("POST", "/api/open", {"path": self.seq})
        self.change("saved")
        out = str(Path(self.tmp) / "output")
        self.call("POST", "/api/save", {"output_dir": out})
        self.change("local")
        self.assertTrue(self.server.state.inputs_ready.wait(5))
        auto = autosave_path(self.seq)
        before = auto.read_bytes()
        self.call("POST", "/api/open", {"path": out}, expect=409)
        self.assertEqual(auto.read_bytes(), before)
        snap = self.call("POST", "/api/restore", {"path": out})
        self.assertEqual(snap["injections"][0]["condition"], "saved")
        self.assertEqual(snap["unsaved_changes"], 0)
        self.assertFalse(auto.exists())

    def test_restore_offer_preserves_external_replacement_of_live_autosave(self):
        self.call("POST", "/api/open", {"path": self.seq})
        self.change("saved")
        out = str(Path(self.tmp) / "output")
        self.call("POST", "/api/save", {"output_dir": out})
        self.restart()
        snap = self.call("POST", "/api/open", {"path": self.seq})
        saved = snap["session_offer"]["path"]
        self.change("local")
        self.assertTrue(self.server.state.inputs_ready.wait(5))
        auto = autosave_path(self.seq)
        external = auto.read_bytes().replace(b'"local"', b'"other"')
        auto.write_bytes(external)
        self.assertEqual(session.load(auto)["injections"][IDS[0]]["condition"], "other")
        err = self.call("POST", "/api/restore", {"path": saved}, expect=409)
        self.assertEqual(err["confirm"], "discard")
        self.assertEqual(auto.read_bytes(), external)
        snap = self.call("GET", "/api/injections")
        self.assertEqual(snap["injections"][0]["condition"], "local")

    def replaced_offer(self):
        self.call("POST", "/api/open", {"path": self.seq})
        self.change("original")
        self.restart()
        snap = self.call("POST", "/api/open", {"path": self.seq})
        self.change("replacement", discard=True)
        return snap["session_offer"]["path"]

    def test_recovery_does_not_overwrite_an_external_autosave(self):
        path = self.replaced_offer()
        self.assertTrue(self.server.state.inputs_ready.wait(5))
        auto = autosave_path(self.seq)
        data = session.load(auto)
        data["injections"][IDS[0]]["condition"] = "external"
        session.save(auto, data)
        before = auto.read_bytes()
        self.call("POST", "/api/restore", {"path": path}, expect=409)
        self.assertEqual(auto.read_bytes(), before)
        snap = self.call("GET", "/api/injections")
        self.assertEqual(snap["session_offer"]["path"], path)
        self.assertEqual(snap["injections"][0]["condition"], "replacement")

    def test_recovered_offer_survives_another_restart(self):
        path = self.replaced_offer()
        self.call("POST", "/api/restore", {"path": path})
        self.restart()
        snap = self.call("POST", "/api/open", {"path": self.seq})
        restored = self.call("POST", "/api/restore", {"path": snap["session_offer"]["path"]})
        self.assertEqual(restored["injections"][0]["condition"], "original")
        self.assertEqual(restored["unsaved_changes"], 1)

    def test_failed_recovery_write_keeps_offer_and_current_changes(self):
        path = self.replaced_offer()
        self.assertTrue(self.server.state.inputs_ready.wait(5))
        with mock.patch.object(session, "save", side_effect=OSError("disk full")):
            self.call("POST", "/api/restore", {"path": path}, expect=400)
        snap = self.call("GET", "/api/injections")
        self.assertEqual(snap["session_offer"]["path"], path)
        self.assertEqual(snap["injections"][0]["condition"], "replacement")
        self.assertEqual(session.load(path)["injections"][IDS[0]]["condition"], "replacement")

    def test_invalid_figure_preserves_error_bar(self):
        self.call("POST", "/api/open", {"path": self.seq})
        path = Path(self.tmp) / "bad.json"
        bar = next(key for key in figure.ERROR_BARS if key != "sd")
        session.save(path, {"source_path": self.seq, "figure": {"error_bar": bar, "order": 3}})
        self.call("POST", "/api/restore", {"path": str(path)}, expect=400)
        self.assertEqual(self.server.state.error_bar, "sd")

    def test_invalid_direct_open_preserves_previous_sequence_and_undo(self):
        self.call("POST", "/api/open", {"path": self.seq})
        before = self.change("keep")
        state = self.server.state
        ready = state.inputs_ready
        other = build_sequence(str(Path(self.tmp) / "other"))
        path = Path(self.tmp) / "bad.json"
        session.save(path, {"source_path": other, "injections": {IDS[0]: {"role": "bad"}}})
        self.call("POST", "/api/open", {"path": str(path), "discard": True}, expect=400)
        after = self.call("GET", "/api/injections")
        for key in ("seq_dir", "injections", "undo", "unsaved_changes", "output_dir"):
            self.assertEqual(after[key], before[key], key)
        self.assertIs(state.inputs_ready, ready)
