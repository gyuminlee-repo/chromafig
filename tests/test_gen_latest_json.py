from __future__ import annotations

import importlib.util
import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("gen_latest_json", ROOT / "scripts" / "gen_latest_json.py")
assert _spec is not None and _spec.loader is not None
gen = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gen)

BUNDLES = {
    "chromafig-windows/nsis/chromafig_0.3.0_x64-setup.exe": "SIG-NSIS",
    "chromafig-windows/msi/chromafig_0.3.0_x64_en-US.msi": "SIG-MSI",
    "chromafig-macos/macos/chromafig.app.tar.gz": "SIG-MAC",
    "chromafig-macos/dmg/chromafig_0.3.0_aarch64.dmg": None,
    "chromafig-linux/appimage/chromafig_0.3.0_amd64.AppImage": "SIG-APPIMAGE",
    "chromafig-linux/deb/chromafig_0.3.0_amd64.deb": None,
}


class GenLatestJsonTest(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="chromafig_manifest_"))
        self.addCleanup(shutil.rmtree, self.dir)
        for name, sig in BUNDLES.items():
            path = self.dir / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"bundle")
            if sig:
                path.with_name(path.name + ".sig").write_text(sig + "\n", encoding="utf-8")

    def build(self, tag: str = "v0.3.0", version: str = "0.3.0") -> dict:
        return gen.build_manifest(tag, self.dir, "owner/chromafig", version)

    def test_each_installer_gets_its_own_signed_bundle(self) -> None:
        manifest = self.build()
        self.assertEqual(manifest["version"], "0.3.0")
        self.assertRegex(manifest["pub_date"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        got = {k: (v["url"].rsplit("/", 1)[1], v["signature"]) for k, v in manifest["platforms"].items()}
        self.assertEqual(
            got,
            {
                "windows-x86_64-nsis": ("chromafig_0.3.0_x64-setup.exe", "SIG-NSIS"),
                "windows-x86_64-msi": ("chromafig_0.3.0_x64_en-US.msi", "SIG-MSI"),
                "windows-x86_64": ("chromafig_0.3.0_x64-setup.exe", "SIG-NSIS"),
                "darwin-aarch64": ("chromafig.app.tar.gz", "SIG-MAC"),
                "linux-x86_64-appimage": ("chromafig_0.3.0_amd64.AppImage", "SIG-APPIMAGE"),
            },
        )
        for entry in manifest["platforms"].values():
            self.assertTrue(entry["url"].startswith("https://github.com/owner/chromafig/releases/download/v0.3.0/"))

    def test_main_writes_the_file(self) -> None:
        out = self.dir / "latest.json"
        project = re.search(r'^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M)
        assert project is not None
        version = project.group(1)
        for path in self.dir.rglob("*0.3.0*"):
            path.rename(path.with_name(path.name.replace("0.3.0", version)))
        self.assertEqual(gen.main([f"v{version}", str(self.dir), str(out), "--repo", "o/r"]), 0)
        self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["version"], version)

    def test_refusals(self) -> None:
        cases = {
            "four-part tag": lambda: self.build(tag="v0.3.0.1"),
            "tag differs from the app": lambda: self.build(version="0.2.9"),
        }
        for name, call in cases.items():
            with self.subTest(name), self.assertRaises(gen.ManifestError):
                call()
        (self.dir / "chromafig-macos/macos/chromafig.app.tar.gz.sig").unlink()
        with self.assertRaisesRegex(gen.ManifestError, "darwin-aarch64"):
            self.build()

    def test_a_bundle_of_another_version_is_refused(self) -> None:
        old = self.dir / "chromafig-linux/appimage/chromafig_0.3.0_amd64.AppImage"
        new = old.with_name("chromafig_0.2.9_amd64.AppImage")
        old.rename(new)
        old.with_name(old.name + ".sig").rename(new.with_name(new.name + ".sig"))
        with self.assertRaisesRegex(gen.ManifestError, "not a 0.3.0 bundle"):
            self.build()


if __name__ == "__main__":
    unittest.main()
