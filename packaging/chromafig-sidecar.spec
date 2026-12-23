# PyInstaller spec for the chromafig desktop sidecar (onefile, console).
# Run through scripts/build_sidecar.py.
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821 - SPECPATH is provided by PyInstaller

datas = [
    (str(ROOT / "chromafig" / "webui" / "static"), "chromafig/webui/static"),
    (str(ROOT / "chromafig" / "styles"), "chromafig/styles"),
]
datas += collect_data_files("rainbow")

hiddenimports = collect_submodules("rainbow")

a = Analysis(  # noqa: F821
    [str(ROOT / "chromafig" / "__main__.py")],
    pathex=[str(ROOT)],
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "PyQt5", "PyQt6", "PySide2", "PySide6", "wx"],
)
pyz = PYZ(a.pure)  # noqa: F821
exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="chromafig-sidecar",
    console=True,
    upx=False,
)
