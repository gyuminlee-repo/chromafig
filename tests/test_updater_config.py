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


if __name__ == "__main__":
    unittest.main()
