"""The app version is written in nine places; a release tag builds from all of them."""

from __future__ import annotations

import json
import re
import tomllib
import unittest
from pathlib import Path

import chromafig

ROOT = Path(__file__).resolve().parent.parent


class VersionTest(unittest.TestCase):
    def test_every_version_string_matches_the_package(self) -> None:
        version = chromafig.__version__
        pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        cargo = tomllib.loads((ROOT / "src-tauri" / "Cargo.toml").read_text(encoding="utf-8"))
        lock = tomllib.loads((ROOT / "src-tauri" / "Cargo.lock").read_text(encoding="utf-8"))
        package = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
        package_lock = json.loads((ROOT / "package-lock.json").read_text(encoding="utf-8"))
        tauri = json.loads((ROOT / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
        desktop = re.search(
            r"<title>chromafig ([^<]+)</title>",
            (ROOT / "desktop" / "index.html").read_text(encoding="utf-8"),
        )
        assert desktop is not None
        found = {
            "pyproject.toml": pyproject["project"]["version"],
            "src-tauri/Cargo.toml": cargo["package"]["version"],
            "src-tauri/Cargo.lock": next(
                p["version"] for p in lock["package"] if p["name"] == cargo["package"]["name"]
            ),
            "package.json": package["version"],
            "package-lock.json": package_lock["version"],
            "package-lock.json packages['']": package_lock["packages"][""]["version"],
            "src-tauri/tauri.conf.json": tauri["version"],
            "src-tauri/tauri.conf.json window title": next(
                w["title"] for w in tauri["app"]["windows"]
            ).removeprefix("chromafig "),
            "desktop/index.html title": desktop.group(1),
        }
        self.assertEqual({k: v for k, v in found.items() if v != version}, {}, version)


if __name__ == "__main__":
    unittest.main()
