# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path
from PyInstaller.utils.hooks import collect_dynamic_libs, collect_submodules

root = Path(SPECPATH)
datas = [
    (str(root / "index.html"), "."),
    (str(root / "app.js"), "."),
    (str(root / "studio.js"), "."),
    (str(root / "styles.css"), "."),
    (str(root / "assets" / "icon.svg"), "assets"),
    (str(root / "LICENSES" / "THIRD_PARTY.md"), "LICENSES"),
]
hiddenimports = [
    "app_server",
    "sonora_engines",
    "sonora_audio",
    "sonora_library",
    "sonora_publish",
    "sonora_studio",
    "sonora_runtime",
    "sonora_config",
    "py7zr",
    "mutagen",
    "mutagen.id3",
    "mutagen.flac",
    "mutagen.oggvorbis",
    "mutagen.oggopus",
    "mutagen.wave",
    "webview.platforms.edgechromium",
    "clr",
    "clr_loader",
    "pythonnet",
    "imageio_ffmpeg.binaries",
]
hiddenimports += ["sonora_playback", "miniaudio", "_miniaudio"]
hiddenimports += collect_submodules("clr_loader")
hiddenimports += collect_submodules("miniaudio")

a = Analysis(
    [str(root / "start_sonora.py")],
    pathex=[str(root)],
    binaries=collect_dynamic_libs("miniaudio"),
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
# Onedir: the exe and _internal folder stay on disk. Launching does not unpack
# a second copy into %TEMP%\_MEI…, and the bridge child does not re-extract.
# A splash screen only works for onefile builds, so the Tk startup window is
# what appears immediately instead.
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="SonoraStudio",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    version=str(root / "assets" / "sonora_studio_version.txt"),
    icon=str(root / "assets" / "sonora.ico"),
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="SonoraStudio",
)
