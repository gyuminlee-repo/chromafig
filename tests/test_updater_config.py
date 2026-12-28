from __future__ import annotations

import base64
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class UpdaterConfigTest(unittest.TestCase):
    def setUp(self) -> None:
        self.conf = json.loads((ROOT / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
        self.workflow = (ROOT / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")

    def test_app_reads_the_manifest_of_this_repository_with_a_minisign_key(self) -> None:
        updater = self.conf["plugins"]["updater"]
        self.assertEqual(
            updater["endpoints"],
            ["https://github.com/gyuminlee-repo/chromafig/releases/latest/download/latest.json"],
        )
        key = base64.b64decode(updater["pubkey"]).decode("ascii")
        self.assertTrue(key.startswith("untrusted comment: minisign public key"), key)
        self.assertIs(self.conf["bundle"]["createUpdaterArtifacts"], True)

    def test_release_build_signs_and_uploads_the_updater_files(self) -> None:
        for needed in (
            "TAURI_SIGNING_PRIVATE_KEY: ${{ secrets.TAURI_SIGNING_PRIVATE_KEY }}",
            "TAURI_SIGNING_PRIVATE_KEY_PASSWORD: ${{ secrets.TAURI_SIGNING_PRIVATE_KEY_PASSWORD }}",
            "*.msi.sig",
            "*.exe.sig",
            "*.app.tar.gz.sig",
            "*.AppImage.sig",
            "scripts/gen_latest_json.py",
            "files+=(latest.json)",
        ):
            self.assertIn(needed, self.workflow)

    def test_release_job_runs_the_manifest_script_on_python_3_11_or_newer(self) -> None:
        # gen_latest_json.py imports tomllib, which ubuntu-22.04's system python3 lacks.
        release = self.workflow.split("\n  release:\n", 1)[1]
        setup = release.index("actions/setup-python@v6")
        self.assertLess(setup, release.index("run: python source/scripts/gen_latest_json.py"))
        version = release[setup:].split("python-version:", 1)[1].split("\n", 1)[0]
        major, minor = (int(x) for x in version.strip().strip('"').split(".")[:2])
        self.assertGreaterEqual((major, minor), (3, 11))

    def test_empty_bundle_check_runs_before_the_manifest_is_added(self) -> None:
        release = self.workflow.split("\n  release:\n", 1)[1]
        self.assertLess(release.index('"${#files[@]}" -eq 0'), release.index("files+=(latest.json)"))


if __name__ == "__main__":
    unittest.main()
