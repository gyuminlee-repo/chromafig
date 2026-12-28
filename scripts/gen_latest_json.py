"""Write the updater manifest (latest.json) of a release from the signed bundles.

The desktop app reads
https://github.com/<repo>/releases/latest/download/latest.json at start-up, so the
release job runs this after downloading the build artifacts and uploads its output
with the bundles. Each entry points at one release asset and carries the text of
its .sig file; the app checks that signature against the public key in
src-tauri/tauri.conf.json before installing.

The updater first looks for "<os>-<arch>-<installer>", then "<os>-<arch>", so an
app installed from the .msi updates from the .msi and one installed with the setup
.exe updates from the setup .exe. Linux has only the AppImage entry: a .deb install
reads its version and sends the user to the release page.

Usage: python scripts/gen_latest_json.py <tag> <artifacts dir> <output file>
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tomllib
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent

SIGNATURE_SUFFIX_OF_TARGET = {
    "windows-x86_64-nsis": "-setup.exe.sig",
    "windows-x86_64-msi": ".msi.sig",
    "windows-x86_64": "-setup.exe.sig",
    "darwin-aarch64": ".app.tar.gz.sig",
    "linux-x86_64-appimage": ".AppImage.sig",
}


class ManifestError(Exception):
    pass


def build_manifest(tag: str, artifacts: Path, repo: str, project_version: str) -> dict:
    match = re.fullmatch(r"v?(\d+\.\d+\.\d+)", tag)
    if not match:
        raise ManifestError(f"tag {tag!r} is not v<major>.<minor>.<patch>")
    version = match.group(1)
    if version != project_version:
        raise ManifestError(
            f"tag {tag} does not match the app version {project_version} in pyproject.toml"
        )
    files = [p for p in artifacts.rglob("*") if p.is_file()]
    platforms = {}
    for key, suffix in SIGNATURE_SUFFIX_OF_TARGET.items():
        sigs = [p for p in files if p.name.endswith(suffix)]
        if len(sigs) != 1:
            found = ", ".join(str(p) for p in sigs) or "none"
            raise ManifestError(
                f"{key}: expected one *{suffix} under {artifacts}, found {found}. "
                "Did the build run with TAURI_SIGNING_PRIVATE_KEY set?"
            )
        sig = sigs[0]
        bundle = sig.with_name(sig.name.removesuffix(".sig"))
        if not bundle.is_file():
            raise ManifestError(f"{key}: {bundle} is missing next to its signature")
        # The macOS updater bundle is named after the app only; the others carry the version.
        if not bundle.name.endswith(".app.tar.gz") and f"_{version}_" not in bundle.name:
            raise ManifestError(f"{key}: {bundle.name} is not a {version} bundle")
        signature = sig.read_text(encoding="utf-8").strip()
        if not signature:
            raise ManifestError(f"{key}: {sig} is empty")
        platforms[key] = {
            "signature": signature,
            "url": f"https://github.com/{repo}/releases/download/{tag}/{quote(bundle.name)}",
        }
    return {
        "version": version,
        "notes": f"See the release notes of {tag}.",
        "pub_date": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "platforms": platforms,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write the updater manifest of a release.")
    parser.add_argument("tag")
    parser.add_argument("artifacts", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--repo", default=os.environ.get("GITHUB_REPOSITORY", "gyuminlee-repo/chromafig")
    )
    args = parser.parse_args(argv)
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    try:
        manifest = build_manifest(
            args.tag, args.artifacts, args.repo, project["project"]["version"]
        )
    except ManifestError as exc:
        print(f"gen_latest_json: {exc}", file=sys.stderr)
        return 1
    args.output.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"gen_latest_json: wrote {args.output} for {manifest['version']}: "
          + ", ".join(manifest["platforms"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
