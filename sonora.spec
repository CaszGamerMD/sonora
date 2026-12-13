# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules

root = Path(SPECPATH)
datas = [
    (str(root / "index.html"), "."),
    (str(root / "app.js"), "."),
    (str(root / "styles.css"), "."),
    (str(root / "assets" / "icon.svg"), "assets"),
]
hiddenimports = [
    "app_server",
    "webview.platforms.edgechromium",
    "clr",
    "clr_loader",
    "pythonnet",
    "imageio_ffmpeg.binaries",
]
hiddenimports += collect_submodules("clr_loader")

a = Analysis(
    [str(root / "start_sonora.py")],
    pathex=[str(root)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[str(root / "hooks")],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["PyQt5", "PyQt6", "PySide2", "PySide6", "gi", "gtk", "cefpython3"],
    noarchive=False,
    optimize=1,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="SonoraStudio",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=str(root / "assets" / "sonora.ico"),
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
