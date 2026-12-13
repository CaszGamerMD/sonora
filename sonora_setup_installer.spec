# -*- mode: python ; coding: utf-8 -*-
# The installer ships the app, the LGPL FFmpeg runtime, and license notices.
# It does not bundle ACE-Step, ACE Music Flash, Demucs, or any model weights.
# ACE-Step's official Windows package is downloaded later by Sonora itself.

from pathlib import Path

root = Path(SPECPATH)
app_exe = root / "dist" / "SonoraStudio.exe"
ffmpeg_payload = root / "third_party" / "ffmpeg-lgpl"
ffmpeg_payload_files = [
    (str(path), f"licenses/ffmpeg-lgpl/{path.relative_to(ffmpeg_payload).parent.as_posix()}")
    for path in sorted(ffmpeg_payload.rglob("*"))
    if path.is_file() and path.relative_to(ffmpeg_payload).parts[0] != "binaries"
]
ffmpeg_payload_files += [
    (str(path), "ffmpeg")
    for path in sorted((ffmpeg_payload / "binaries").iterdir())
    if path.is_file()
]
if not app_exe.is_file():
    raise FileNotFoundError(f"Build the Sonora application first: {app_exe}")

a = Analysis(
    [str(root / "sonora_installer.py")],
    pathex=[str(root)],
    binaries=[],
    datas=[(str(app_exe), "."), (str(root / "LICENSES" / "THIRD_PARTY.md"), "LICENSES"), *ffmpeg_payload_files],
    hiddenimports=[],
    hookspath=[],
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
    name="SonoraStudioSetup",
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
