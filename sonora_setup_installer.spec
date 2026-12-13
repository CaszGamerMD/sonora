# -*- mode: python ; coding: utf-8 -*-
# The installer ships the app, the LGPL FFmpeg runtime, and license notices.
# It does not bundle ACE-Step, ACE Music Flash, Demucs, or any model weights.
# ACE-Step's official Windows package is downloaded later by Sonora itself.

from pathlib import Path

root = Path(SPECPATH)
app_dir = root / "dist" / "SonoraStudio"


def bundle_tree(source: Path, dest: str) -> list[tuple[str, str]]:
    files = []
    for path in sorted(source.rglob("*")):
        if not path.is_file():
            continue
        parent = path.relative_to(source).parent.as_posix()
        target = dest if parent == "." else f"{dest}/{parent}"
        files.append((str(path), target))
    return files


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
if not (app_dir / "SonoraStudio.exe").is_file():
    raise FileNotFoundError(f"Build the Sonora application first: {app_dir / 'SonoraStudio.exe'}")

a = Analysis(
    [str(root / "sonora_installer.py")],
    pathex=[str(root)],
    binaries=[],
    datas=[*bundle_tree(app_dir, "SonoraStudio"), (str(root / "LICENSES" / "THIRD_PARTY.md"), "LICENSES"), *ffmpeg_payload_files],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["PyQt5", "PyQt6", "PySide2", "PySide6", "gi", "gtk", "cefpython3"],
    noarchive=False,
    optimize=1,
)
pyz = PYZ(a.pure)
# The PNG already says "Starting Sonora setup…". Leave text_pos unset so the
# bootloader does not cover that sentence with extraction progress.
splash = Splash(
    str(root / "assets" / "sonora-setup-splash.png"),
    binaries=a.binaries,
    datas=a.datas,
    always_on_top=True,
    minify_script=True,
)
exe = EXE(
    pyz,
    a.scripts,
    splash,
    splash.binaries,
    a.binaries,
    a.datas,
    [],
    name="SonoraSetup",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    version=str(root / "assets" / "sonora_setup_version.txt"),
    icon=str(root / "assets" / "sonora.ico"),
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
