"""Per-user Sonora Studio installer with the verified ACE Music Flash CLI."""

from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import webbrowser
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

APP_NAME = "Sonora Studio"
WEBVIEW2_BOOTSTRAPPER_URL = "https://go.microsoft.com/fwlink/p/?LinkId=2124703"
FLASH_RELEASE_URL = "https://github.com/ACE-Music/ACE-Music-V1-Flash/releases/latest/download"
FLASH_ARCHIVE_NAME = "acemusic-windows-amd64.zip"
FLASH_LICENSE_URL = "https://huggingface.co/ACE-Music/ACE-Music-V1-Flash"
APP_DATA = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / APP_NAME
APP_INSTALL_DEFAULT = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "Programs" / APP_NAME
FLASH_DEFAULT = APP_DATA / "ACE Music Flash"
MODEL_DEFAULT = Path.home() / "AI" / "ACE-Music-Flash" / "models"
OUTPUT_DEFAULT = Path.home() / "Music" / "Sonora"


def webview2_runtime_version() -> str | None:
    """Return the registered Evergreen WebView2 Runtime version, if present."""
    if os.name != "nt":
        return None
    try:
        import winreg
    except ImportError:
        return None
    locations = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
    )
    for hive, key in locations:
        try:
            with winreg.OpenKey(hive, key) as entry:
                version, _ = winreg.QueryValueEx(entry, "pv")
            if version and version != "0.0.0.0":
                return str(version)
        except OSError:
            continue
    return None


def verify_microsoft_signature(path: Path) -> None:
    """Require a valid Authenticode signature issued to Microsoft Corporation."""
    command = (
        "$signature = Get-AuthenticodeSignature -LiteralPath "
        f"{powershell_literal(str(path))}; "
        "if ($signature.Status -ne 'Valid') { Write-Error ('Invalid Authenticode signature: ' + $signature.Status); exit 2 }; "
        "if ($signature.SignerCertificate.Subject -notmatch 'CN=Microsoft Corporation') { Write-Error ('Unexpected signer: ' + $signature.SignerCertificate.Subject); exit 3 }; "
        "Write-Output $signature.SignerCertificate.Subject"
    )
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", command],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError(f"Could not verify Microsoft's WebView2 installer signature: {error}") from error
    if result.returncode != 0:
        details = result.stderr.strip() or result.stdout.strip() or f"PowerShell exited with {result.returncode}"
        raise RuntimeError(f"Microsoft's WebView2 installer signature could not be verified: {details}")
    if "CN=Microsoft Corporation" not in result.stdout:
        raise RuntimeError("The WebView2 installer is not signed by Microsoft Corporation.")


def install_webview2_runtime(emit, cancelled: threading.Event) -> str:
    """Install the Microsoft Evergreen Runtime only when it is not already present."""
    runtime = webview2_runtime_version()
    if runtime:
        emit(("status", f"Microsoft WebView2 Runtime {runtime} is already installed."))
        return runtime

    emit(("status", "Downloading the official Microsoft WebView2 Runtime installer…"))
    download_dir = APP_DATA / "downloads"
    download_dir.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix="WebView2-", suffix=".exe", dir=download_dir)
    bootstrapper = Path(temporary_name)
    try:
        request = urllib.request.Request(WEBVIEW2_BOOTSTRAPPER_URL, headers={"User-Agent": "Sonora-Studio-Setup/1.0"})
        try:
            with urllib.request.urlopen(request, timeout=45) as response:
                if urlsplit(response.geturl()).scheme.lower() != "https":
                    raise RuntimeError("Microsoft's WebView2 download redirected to an insecure URL; setup stopped safely.")
                length_header = response.headers.get("Content-Length", "")
                try:
                    expected_size = int(length_header) if length_header else 0
                except ValueError:
                    expected_size = 0
                if expected_size > 25 * 1024**2:
                    raise RuntimeError("Microsoft's WebView2 bootstrapper was unexpectedly large; setup stopped safely.")
                received = 0
                with os.fdopen(descriptor, "wb") as output:
                    descriptor = -1
                    while True:
                        if cancelled.is_set():
                            raise RuntimeError("WebView2 download cancelled.")
                        chunk = response.read(128 * 1024)
                        if not chunk:
                            break
                        received += len(chunk)
                        if received > 25 * 1024**2:
                            raise RuntimeError("Microsoft's WebView2 bootstrapper exceeded the expected size; setup stopped safely.")
                        output.write(chunk)
                    output.flush()
                    os.fsync(output.fileno())
        except urllib.error.URLError as error:
            raise RuntimeError(f"Could not download the WebView2 Runtime installer from Microsoft: {error}") from error
        if received < 128 * 1024 or (expected_size and received != expected_size):
            raise RuntimeError("Microsoft's WebView2 installer download was incomplete. Check your internet connection and try again.")

        verify_microsoft_signature(bootstrapper)
        emit(("status", "Installing Microsoft WebView2 Runtime for this Windows account…"))
        try:
            result = subprocess.run(
                [str(bootstrapper), "/silent", "/install"],
                capture_output=True,
                text=True,
                timeout=10 * 60,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as error:
            raise RuntimeError("The WebView2 Runtime installer took too long. Restart setup and try again.") from error
        except OSError as error:
            raise RuntimeError(f"Could not run Microsoft's WebView2 Runtime installer: {error}") from error

        deadline = time.monotonic() + 30
        runtime = webview2_runtime_version()
        while not runtime and time.monotonic() < deadline:
            time.sleep(1)
            runtime = webview2_runtime_version()
        if runtime:
            emit(("status", f"Microsoft WebView2 Runtime {runtime} is ready."))
            return runtime
        details = result.stderr.strip() or result.stdout.strip()
        if details:
            details = f" Installer details: {details}"
        raise RuntimeError(
            f"Microsoft's WebView2 Runtime did not register successfully (installer exit {result.returncode}).{details} "
            "Install it manually from https://developer.microsoft.com/microsoft-edge/webview2/ and retry setup."
        )
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        bootstrapper.unlink(missing_ok=True)


def paths_overlap(left: Path, right: Path) -> bool:
    left_text = os.path.normcase(os.path.abspath(left)).replace("\\", "/").casefold().rstrip("/")
    right_text = os.path.normcase(os.path.abspath(right)).replace("\\", "/").casefold().rstrip("/")
    return left_text == right_text or left_text.startswith(right_text + "/") or right_text.startswith(left_text + "/")


def save_settings(flash_install_dir: Path, models_dir: Path, output_dir: Path, *, license_accepted: bool) -> None:
    APP_DATA.mkdir(parents=True, exist_ok=True)
    path = APP_DATA / "config.json"
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(config, dict):
            config = {}
    except (OSError, ValueError):
        config = {}
    config.update({
        "flash_install_dir": str(flash_install_dir),
        "flash_exe": str(flash_install_dir / "acemusic.exe"),
        "flash_models_dir": str(models_dir),
        "output_dir": str(output_dir),
    })
    if license_accepted:
        config["flash_license_accepted"] = True
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def install_flash_cli(target_dir: Path, emit, cancelled: threading.Event) -> Path:
    target_dir.mkdir(parents=True, exist_ok=True)
    executable = target_dir / "acemusic.exe"
    if executable.is_file():
        try:
            result = subprocess.run([str(executable), "--version"], capture_output=True, text=True, timeout=15, check=False)
            if result.returncode == 0:
                emit(("status", "Using the existing ACE Music Flash CLI; it will not be overwritten."))
                return executable
        except (OSError, subprocess.SubprocessError):
            pass

    downloads = APP_DATA / "downloads"
    downloads.mkdir(parents=True, exist_ok=True)
    archive = downloads / FLASH_ARCHIVE_NAME
    checksum_url = f"{FLASH_RELEASE_URL}/{FLASH_ARCHIVE_NAME}.sha256"
    archive_url = f"{FLASH_RELEASE_URL}/{FLASH_ARCHIVE_NAME}"
    headers = {"User-Agent": "Sonora-Studio-Setup/1.0"}
    try:
        with urllib.request.urlopen(urllib.request.Request(checksum_url, headers=headers), timeout=30) as response:
            if urlsplit(response.geturl()).scheme.lower() != "https":
                raise RuntimeError("The ACE Music checksum download was redirected to an insecure URL.")
            checksum_text = response.read(4096).decode("ascii", "strict")
        match = re.search(r"\b([0-9a-fA-F]{64})\b", checksum_text)
        if not match:
            raise RuntimeError("The official ACE Music release did not return a valid SHA-256 checksum.")
        expected_hash = match.group(1).lower()
        emit(("status", "Downloading ACE Music Flash's official Windows CLI…"))
        with urllib.request.urlopen(urllib.request.Request(archive_url, headers=headers), timeout=45) as response:
            if urlsplit(response.geturl()).scheme.lower() != "https":
                raise RuntimeError("The ACE Music download was redirected to an insecure URL.")
            try:
                expected_size = int(response.headers.get("Content-Length", "0") or 0)
            except ValueError:
                expected_size = 0
            if expected_size > 32 * 1024**2:
                raise RuntimeError("The ACE Music CLI archive is unexpectedly large; setup stopped safely.")
            received = 0
            with archive.open("wb") as output:
                while True:
                    if cancelled.is_set():
                        raise RuntimeError("ACE Music CLI download cancelled.")
                    chunk = response.read(128 * 1024)
                    if not chunk:
                        break
                    received += len(chunk)
                    if received > 32 * 1024**2:
                        raise RuntimeError("The ACE Music CLI archive exceeded the expected size; setup stopped safely.")
                    output.write(chunk)
                    emit(("flash-download", received, expected_size))
                output.flush()
                os.fsync(output.fileno())
    except urllib.error.URLError as error:
        raise RuntimeError(f"Could not download the official ACE Music Flash CLI: {error}") from error
    if archive.stat().st_size < 100_000 or (expected_size and archive.stat().st_size != expected_size):
        raise RuntimeError("The ACE Music CLI download is incomplete. Rerun setup to download it again.")
    actual_hash = hashlib.sha256(archive.read_bytes()).hexdigest()
    if actual_hash != expected_hash:
        archive.unlink(missing_ok=True)
        raise RuntimeError("The ACE Music CLI archive failed its official SHA-256 integrity check.")
    if cancelled.is_set():
        raise RuntimeError("Setup was cancelled before installing the ACE Music CLI.")

    temporary = target_dir / "acemusic.exe.new"
    try:
        with zipfile.ZipFile(archive) as bundle:
            entries = [entry for entry in bundle.infolist() if entry.filename == "acemusic.exe" and not entry.is_dir()]
            if len(entries) != 1 or entries[0].file_size > 32 * 1024**2:
                raise RuntimeError("The official ACE Music archive did not contain the expected CLI executable.")
            with bundle.open(entries[0]) as source, temporary.open("wb") as output:
                shutil.copyfileobj(source, output)
                output.flush()
                os.fsync(output.fileno())
        result = subprocess.run([str(temporary), "--version"], capture_output=True, text=True, timeout=15, check=False)
        if result.returncode != 0 or "acemusic" not in (result.stdout + result.stderr).casefold():
            raise RuntimeError("The extracted ACE Music CLI failed its version check.")
        if executable.exists():
            backup = target_dir / "acemusic.previous.exe"
            if backup.exists():
                backup = target_dir / f"acemusic.previous-{int(time.time())}.exe"
            os.replace(executable, backup)
        os.replace(temporary, executable)
        emit(("status", f"Installed verified ACE Music Flash CLI: {executable}"))
        return executable
    finally:
        temporary.unlink(missing_ok=True)
        archive.unlink(missing_ok=True)


def powershell_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def create_shortcuts(app_path: Path, app_dir: Path, *, desktop: bool) -> None:
    start = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / APP_NAME
    start.mkdir(parents=True, exist_ok=True)
    script = [
        "$ErrorActionPreference = 'Stop'",
        "$shell = New-Object -ComObject WScript.Shell",
        f"$app = {powershell_literal(str(app_path))}",
        f"$work = {powershell_literal(str(app_dir))}",
        f"$start = {powershell_literal(str(start))}",
        "$shortcut = $shell.CreateShortcut((Join-Path $start 'Sonora Studio.lnk'))",
        "$shortcut.TargetPath = $app",
        "$shortcut.WorkingDirectory = $work",
        "$shortcut.IconLocation = $app + ',0'",
        "$shortcut.Save()",
    ]
    if desktop:
        script += [
            "$desktop = $shell.SpecialFolders.Item('Desktop')",
            "$shortcut = $shell.CreateShortcut((Join-Path $desktop 'Sonora Studio.lnk'))",
            "$shortcut.TargetPath = $app",
            "$shortcut.WorkingDirectory = $work",
            "$shortcut.IconLocation = $app + ',0'",
            "$shortcut.Save()",
        ]
    encoded = __import__("base64").b64encode("\n".join(script).encode("utf-16le")).decode("ascii")
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded],
        check=True,
        timeout=30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def verify_ffmpeg_bundle(root: Path) -> None:
    binary_dir = root / "ffmpeg"
    if not binary_dir.is_dir():
        binary_dir = root / "binaries"
    materials_dir = root / "licenses" / "ffmpeg-lgpl"
    if not materials_dir.is_dir():
        materials_dir = root
    manifest = materials_dir / "binaries-SHA256SUMS.txt"
    try:
        expected = {}
        for line in manifest.read_text(encoding="utf-8").splitlines():
            digest, name = line.split(None, 1)
            expected[name.strip()] = digest
        required = ("ffmpeg.exe", "avcodec-62.dll", "avfilter-11.dll", "avformat-62.dll", "avutil-60.dll", "swresample-6.dll", "libmp3lame-0.dll")
        for name in required:
            path = binary_dir / name
            if name not in expected or not path.is_file():
                raise RuntimeError(f"The installer is missing the FFmpeg component {name}.")
            actual = hashlib.sha256(path.read_bytes()).hexdigest()
            if actual != expected[name]:
                raise RuntimeError(f"The bundled FFmpeg component {name} failed its integrity check.")
        version = subprocess.run([str(binary_dir / "ffmpeg.exe"), "-version"], capture_output=True, text=True, timeout=15, check=False)
        if version.returncode != 0 or "ffmpeg version 8.1.3" not in version.stdout.lower():
            raise RuntimeError("The bundled FFmpeg runtime failed its version check.")
        source_archives = {
            "ffmpeg-8.1.3.tar.xz": "7138d28c96d9d3e3af4ee3d8cad72741f8ffb40da90c1112235dea3ecd3178a3",
            "lame-4.1.tar.gz": "9e429838b6f7d222c1c8b13aba22adf51a3dbb5e85ef835a1a9dc3d17967bb11",
        }
        for name, digest in source_archives.items():
            source = materials_dir / "source" / name
            if not source.is_file() or hashlib.sha256(source.read_bytes()).hexdigest() != digest:
                raise RuntimeError(f"The corresponding source archive {name} is missing or failed its integrity check.")
        required_materials = (
            "README.md", "build-windows.md", "patches/configure.patch",
            "patches/library.mak.patch", "patches/makedef.patch",
            "licenses/COPYING.LGPLv2.1", "licenses/COPYING.LGPLv3",
            "licenses/LAME-COPYING", "licenses/LAME-LICENSE",
        )
        absent_materials = [name for name in required_materials if not (materials_dir / name).is_file()]
        if absent_materials:
            raise RuntimeError(f"The installer is missing source or license materials: {', '.join(absent_materials)}")
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise RuntimeError(f"The bundled local audio runtime is incomplete or corrupt: {error}") from error


def write_uninstaller(app_dir: Path, app_path: Path, *, desktop: bool) -> None:
    start_folder = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / APP_NAME
    script = f"""$ErrorActionPreference = 'SilentlyContinue'
$install = {powershell_literal(str(app_dir))}
$start = {powershell_literal(str(start_folder))}
$uninstallKey = 'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\SonoraStudio'
Start-Sleep -Seconds 2
Remove-Item -LiteralPath $install -Recurse -Force
Remove-Item -LiteralPath $start -Recurse -Force
""" + ("$desktop = [Environment]::GetFolderPath('Desktop')\nRemove-Item -LiteralPath (Join-Path $desktop 'Sonora Studio.lnk') -Force\n" if desktop else "") + "Remove-Item -LiteralPath $uninstallKey -Recurse -Force\n"
    (app_dir / "uninstall.ps1").write_text(script, encoding="utf-8-sig")
    display = powershell_literal(APP_NAME)
    install = powershell_literal(str(app_dir))
    uninstall = powershell_literal(f'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "{app_dir / "uninstall.ps1"}"')
    registry = f"""$key = 'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\SonoraStudio'
New-Item -Path $key -Force | Out-Null
Set-ItemProperty -Path $key -Name DisplayName -Value {display}
Set-ItemProperty -Path $key -Name DisplayVersion -Value '1.0.0'
Set-ItemProperty -Path $key -Name Publisher -Value 'Sonora Studio'
Set-ItemProperty -Path $key -Name InstallLocation -Value {install}
Set-ItemProperty -Path $key -Name UninstallString -Value {uninstall}
Set-ItemProperty -Path $key -Name NoModify -Value 1 -Type DWord
Set-ItemProperty -Path $key -Name NoRepair -Value 1 -Type DWord
"""
    temporary = APP_DATA / "register-sonora.ps1"
    temporary.parent.mkdir(parents=True, exist_ok=True)
    temporary.write_text(registry, encoding="utf-8-sig")
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(temporary)],
        check=True,
        timeout=30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    temporary.unlink(missing_ok=True)


def install_worker(app_target: Path, flash_target: Path, model_target: Path, output_target: Path, desktop: bool, license_accepted: bool, events: queue.Queue, cancelled: threading.Event) -> None:
    try:
        APP_DATA.mkdir(parents=True, exist_ok=True)
        install_webview2_runtime(events.put, cancelled)
        install_flash_cli(flash_target, events.put, cancelled)
        app_target.mkdir(parents=True, exist_ok=True)
        existing_app = app_target / "SonoraStudio.exe"
        if existing_app.exists() and (not existing_app.is_file() or not os.access(existing_app, os.W_OK)):
            raise RuntimeError(f"The existing Sonora application can't be replaced. Close Sonora Studio and check permissions:\n{existing_app}")
        events.put(("status", "Installing Sonora and saving the per-user settings…"))
        if cancelled.is_set():
            raise RuntimeError("Setup was cancelled before installing Sonora.")
        bundle_root = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
        bundled_app = bundle_root / "SonoraStudio.exe"
        if not bundled_app.is_file():
            raise RuntimeError("The installer package is missing its bundled Sonora application. Rebuild the setup file and try again.")
        verify_ffmpeg_bundle(bundle_root)
        app_path = app_target / "SonoraStudio.exe"
        temporary_app = app_target / "SonoraStudio.exe.new"
        try:
            shutil.copy2(bundled_app, temporary_app)
            os.replace(temporary_app, app_path)
            bundled_ffmpeg = bundle_root / "ffmpeg"
            target_ffmpeg = app_target / "ffmpeg"
            if target_ffmpeg.exists():
                shutil.rmtree(target_ffmpeg)
            shutil.copytree(bundled_ffmpeg, target_ffmpeg)
            bundled_licenses = bundle_root / "licenses" / "ffmpeg-lgpl"
            target_licenses = app_target / "licenses" / "ffmpeg-lgpl"
            if target_licenses.exists():
                shutil.rmtree(target_licenses)
            shutil.copytree(bundled_licenses, target_licenses)
        finally:
            temporary_app.unlink(missing_ok=True)
        output_target.mkdir(parents=True, exist_ok=True)
        save_settings(flash_target, model_target, output_target, license_accepted=license_accepted)
        write_uninstaller(app_target, app_path, desktop=desktop)
        create_shortcuts(app_path, app_target, desktop=desktop)
        events.put(("complete", str(app_path)))
    except Exception as error:
        events.put(("error", str(error)))


class Installer:
    def __init__(self):
        import tkinter as tk
        from tkinter import filedialog, ttk

        self.tk = tk
        self.filedialog = filedialog
        self.ttk = ttk
        self.root = tk.Tk()
        self.root.title("Install Sonora Studio")
        self.root.geometry("700x590")
        self.root.minsize(700, 590)
        self.root.resizable(False, False)
        self.root.attributes("-topmost", True)
        try:
            from ctypes import windll
            windll.shell32.SetCurrentProcessExplicitAppUserModelID("SonoraStudio.Setup")
        except (ImportError, AttributeError, OSError):
            pass
        self.events: queue.Queue = queue.Queue()
        self.installing = False
        self.can_cancel = True
        self.cancelled = threading.Event()
        try:
            existing_config = json.loads((APP_DATA / "config.json").read_text(encoding="utf-8"))
            if not isinstance(existing_config, dict):
                existing_config = {}
        except (OSError, ValueError):
            existing_config = {}
        self.app_var = tk.StringVar(value=str(APP_INSTALL_DEFAULT))
        self.flash_var = tk.StringVar(value=existing_config.get("flash_install_dir", str(FLASH_DEFAULT)))
        self.models_var = tk.StringVar(value=existing_config.get("flash_models_dir", str(MODEL_DEFAULT)))
        self.output_var = tk.StringVar(value=existing_config.get("output_dir", str(OUTPUT_DEFAULT)))
        self.license_var = tk.BooleanVar(value=False)
        self.desktop_var = tk.BooleanVar(value=True)
        self.status_var = tk.StringVar(value="Ready to install. First launch downloads about 13 GB of model files, plus the inference environment and cache.")
        self._build()
        self.root.after(150, self._poll)
        self.root.protocol("WM_DELETE_WINDOW", self._close)

    def _build(self):
        tk, ttk = self.tk, self.ttk
        body = ttk.Frame(self.root, padding=(24, 18))
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="Sonora Studio", font=("Segoe UI", 19, "bold")).pack(anchor="w")
        ttk.Label(
            body,
            text="Installs Sonora Studio and the official ACE Music Flash command-line runtime. Music generation and audio processing stay on this PC. First launch downloads about 13 GB of model files, plus the local inference environment and cache.",
            wraplength=640,
            justify="left",
        ).pack(anchor="w", pady=(5, 12))
        self._path_row(body, "App folder", self.app_var)
        self._path_row(body, "Flash runtime", self.flash_var)
        self._path_row(body, "Flash models", self.models_var)
        self._path_row(body, "Songs and samples", self.output_var)
        consent = ttk.Checkbutton(
            body,
            text="I accept the ACE Music v1 Flash Community License Agreement for local use.",
            variable=self.license_var,
        )
        consent.pack(anchor="w", pady=(9, 2))
        terms_link = tk.Label(body, text="Read the model agreement", fg="#2563eb", cursor="hand2", font=("Segoe UI", 9, "underline"))
        terms_link.pack(anchor="w", padx=(24, 0))
        terms_link.bind("<Button-1>", lambda _event: webbrowser.open(FLASH_LICENSE_URL))
        ttk.Label(
            body,
            text="This license does not grant rights to distribute the model weights or offer the generation app to others.",
            wraplength=640,
            justify="left",
        ).pack(anchor="w", padx=(24, 0), pady=(2, 4))
        ttk.Checkbutton(body, text="Create a desktop shortcut", variable=self.desktop_var).pack(anchor="w", pady=(2, 5))
        self.status_label = ttk.Label(body, textvariable=self.status_var, wraplength=640, justify="left")
        self.status_label.pack(anchor="w", pady=(2, 6))
        self.progress = ttk.Progressbar(body, mode="determinate", maximum=100)
        self.progress.pack(fill="x", pady=(0, 8))
        self.install_button = ttk.Button(body, text="Install Sonora Studio", command=self._start_install)
        self.install_button.pack(anchor="e", pady=(3, 0))
        ttk.Label(body, text="GPU/driver support varies by PC. FFmpeg and its corresponding source/license materials are included with the installation.", font=("Segoe UI", 8), wraplength=640).pack(anchor="w", side="bottom", pady=(5, 0))

    def _path_row(self, parent, label: str, variable):
        tk, ttk = self.tk, self.ttk
        row = ttk.Frame(parent)
        row.pack(fill="x", pady=4)
        ttk.Label(row, text=label, width=17).pack(side="left")
        ttk.Entry(row, textvariable=variable).pack(side="left", fill="x", expand=True)
        ttk.Button(row, text="Browse…", width=9, command=lambda v=variable: self._browse(v)).pack(side="left", padx=(6, 0))

    def _browse(self, variable):
        path = self.filedialog.askdirectory(parent=self.root, initialdir=variable.get(), mustexist=False)
        if path:
            variable.set(path)

    def _start_install(self):
        if self.installing:
            return
        if not self.license_var.get():
            from tkinter import messagebox
            messagebox.showerror("Model license acknowledgement required", "Read the ACE Music v1 Flash Community License Agreement and check the local-use acceptance box before installing.", parent=self.root)
            return
        app_target = Path(self.app_var.get()).expanduser()
        flash_target = Path(self.flash_var.get()).expanduser()
        model_target = Path(self.models_var.get()).expanduser()
        output_target = Path(self.output_var.get()).expanduser()
        variables = (self.app_var, self.flash_var, self.models_var, self.output_var)
        paths = (app_target, flash_target, model_target, output_target)
        if any(not variable.get().strip() for variable in variables):
            from tkinter import messagebox
            messagebox.showerror("Sonora setup", "Choose a folder for each install and data location.", parent=self.root)
            return
        if any(not path.is_absolute() for path in paths):
            from tkinter import messagebox
            messagebox.showerror("Sonora setup", "All install and data folders must be absolute paths.", parent=self.root)
            return
        locations = (("App", app_target), ("Flash runtime", flash_target), ("Models", model_target), ("Songs and samples", output_target))
        overlap = next(((left_name, right_name) for index, (left_name, left) in enumerate(locations) for right_name, right in locations[index + 1:] if paths_overlap(left, right)), None)
        if overlap:
            from tkinter import messagebox
            messagebox.showerror("Folders must be separate", f"Choose separate, non-nested folders for {overlap[0]} and {overlap[1]}.", parent=self.root)
            return
        self.cancelled.clear()
        self.can_cancel = True
        self.installing = True
        self.install_button.configure(state="disabled")
        self.status_var.set("Starting the per-user installation…")
        threading.Thread(
            target=install_worker,
            args=(app_target, flash_target, model_target, output_target, self.desktop_var.get(), True, self.events, self.cancelled),
            daemon=True,
        ).start()

    def _poll(self):
        try:
            while True:
                event = self.events.get_nowait()
                kind = event[0]
                if kind == "flash-download":
                    self.can_cancel = True
                    done, total = event[1], event[2]
                    if total:
                        self.progress.configure(mode="determinate", value=min(100, done * 100 / total))
                        self.status_var.set(f"Downloading ACE Music Flash CLI: {done / 1024**2:.1f} / {total / 1024**2:.1f} MB")
                    else:
                        self.progress.configure(mode="indeterminate")
                        self.progress.start(12)
                        self.status_var.set(f"Downloading ACE Music Flash CLI: {done / 1024**2:.1f} MB received")
                elif kind == "status":
                    self.can_cancel = False
                    self.progress.stop()
                    self.progress.configure(mode="indeterminate")
                    self.progress.start(12)
                    self.status_var.set(event[1])
                elif kind == "error":
                    self.installing = False
                    self.can_cancel = True
                    self.install_button.configure(state="normal")
                    self.progress.stop()
                    self.status_var.set("Setup did not complete. Existing files were preserved; partial files may remain in selected folders.")
                    from tkinter import messagebox
                    messagebox.showerror("Sonora setup", event[1], parent=self.root)
                elif kind == "complete":
                    self.progress.stop()
                    self.progress.configure(mode="determinate", value=100)
                    self.status_var.set("Installation complete. First launch downloads ACE Music's local inference environment and model weights if needed.")
                    from tkinter import messagebox
                    messagebox.showinfo("Sonora Studio installed", f"Sonora Studio is installed.\n\n{event[1]}\n\nThe Microsoft WebView2 Runtime has been checked or installed. Start Sonora from your desktop or Start menu. First launch needs internet, about 13 GB free for model files, and additional space for the inference environment and download cache. Your existing ACE-Step folders were not modified.\n\nThis installer does not grant rights to distribute ACE Music weights or offer Sonora with generation to others.\n\nIf the app fails to open, check %LOCALAPPDATA%\\Sonora Studio\\logs\\launcher.log.", parent=self.root)
                    self.root.destroy()
                    return
        except queue.Empty:
            pass
        self.root.after(150, self._poll)

    def _close(self):
        if self.installing:
            from tkinter import messagebox
            if not self.can_cancel:
                messagebox.showinfo("Extraction in progress", "Archive extraction can't be interrupted safely. Wait for it to finish.", parent=self.root)
                return
            if not messagebox.askyesno("Setup is running", "Close the setup window? An active download will stop and can be resumed next time.", parent=self.root):
                return
            self.cancelled.set()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


def main() -> int:
    if "--self-test" in sys.argv:
        bundle_root = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
        bundled_app = bundle_root / "SonoraStudio.exe"
        if not bundled_app.is_file():
            return 1
        try:
            verify_ffmpeg_bundle(bundle_root)
        except Exception as error:
            print(f"Setup bundle self-test failed: {error}")
            return 2
        if not (bundle_root / "licenses" / "ffmpeg-lgpl" / "source" / "ffmpeg-8.1.3.tar.xz").is_file():
            print("Setup bundle self-test failed: the LGPL source material was not bundled.")
            return 2
        try:
            runtime = webview2_runtime_version()
        except Exception as error:
            print(f"Setup bundle self-test failed: WebView2 Runtime detection errored: {error}")
            return 2
        if runtime:
            print(f"WebView2 Runtime detection passed: {runtime} is installed.")
        else:
            print("WebView2 Runtime detection passed: not installed; setup will install it.")
        if "--test-webview2-signature" in sys.argv:
            try:
                signature_arg = sys.argv.index("--test-webview2-signature") + 1
                bootstrapper = Path(sys.argv[signature_arg])
            except (ValueError, IndexError):
                print("Setup bundle self-test failed: provide a downloaded Microsoft WebView2 bootstrapper path.")
                return 2
            try:
                verify_microsoft_signature(bootstrapper)
            except Exception as error:
                print(f"WebView2 signature self-test failed: {error}")
                return 2
            print("Microsoft WebView2 bootstrapper signature test passed.")
        print("Setup bundle self-test passed.")
        return 0
    if os.name != "nt":
        print("Sonora Studio setup is for Windows.")
        return 1
    try:
        Installer().run()
        return 0
    except Exception as error:
        try:
            import tkinter as tk
            from tkinter import messagebox
            root = tk.Tk()
            root.withdraw()
            messagebox.showerror("Sonora setup", str(error), parent=root)
            root.destroy()
        except Exception:
            print(f"Sonora setup failed: {error}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
