"""Per-user Sonora Studio installer and official ACE-Step portable setup."""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

APP_NAME = "Sonora Studio"
ACE_URL = "https://files.acemusic.ai/acemusic/win/ACE-Step-1.5.7z"
ACE_ARCHIVE_NAME = "ACE-Step-1.5.7z"
APP_DATA = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / APP_NAME
APP_INSTALL_DEFAULT = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "Programs" / APP_NAME
ACE_DEFAULT = Path.home() / "AI" / "ACE-Step-1.5"
MODEL_DEFAULT = Path.home() / "AI" / "ace-step-models"
OUTPUT_DEFAULT = Path.home() / "Music" / "Sonora"
MIN_RUNTIME_SPACE = 10 * 1024**3
MIN_MODEL_SPACE = 15 * 1024**3
CHUNK_SIZE = 1024 * 1024
REQUIRED_MODELS = (
    "Qwen3-Embedding-0.6B",
    "acestep-v15-turbo",
    "acestep-5Hz-lm-0.6B",
    "vae",
)


def existing_parent(path: Path) -> Path:
    current = path
    while not current.exists() and current != current.parent:
        current = current.parent
    return current


def disk_free(path: Path) -> int:
    return shutil.disk_usage(existing_parent(path)).free


def same_volume(left: Path, right: Path) -> bool:
    try:
        return os.path.splitdrive(str(existing_parent(left).resolve()))[0].casefold() == os.path.splitdrive(str(existing_parent(right).resolve()))[0].casefold()
    except OSError:
        return False


def paths_overlap(left: Path, right: Path) -> bool:
    left_text = os.path.normcase(os.path.abspath(left)).replace("\\", "/").casefold().rstrip("/")
    right_text = os.path.normcase(os.path.abspath(right)).replace("\\", "/").casefold().rstrip("/")
    return left_text == right_text or left_text.startswith(right_text + "/") or right_text.startswith(left_text + "/")


def model_source(path: Path, name: str) -> Path | None:
    configured = os.environ.get("SONORA_MODEL_SOURCE", "").strip()
    candidates = ([Path(configured).expanduser()] if configured else []) + [
        Path.home() / "AI" / "ACE-Step-1.5" / "checkpoints",
        Path.home() / "AI" / "ace-step-models",
    ]
    for base in candidates:
        folder = base / name
        if folder.is_dir() and next(folder.iterdir(), None) is not None and folder.resolve() != path.resolve():
            return folder
    return None


def model_space_needed(path: Path) -> int:
    required = 0
    for name in REQUIRED_MODELS:
        destination = path / name
        if destination.is_dir() and next(destination.iterdir(), None) is not None:
            continue
        source = model_source(path, name)
        if source is None:
            return MIN_MODEL_SPACE
        try:
            required += sum(item.stat().st_size for item in source.rglob("*") if item.is_file())
        except OSError:
            return MIN_MODEL_SPACE
    return max(required, 2 * 1024**3) if required else 0


def reuse_local_models(path: Path) -> tuple[str, ...]:
    copied = []
    for name in REQUIRED_MODELS:
        destination = path / name
        source = model_source(path, name)
        if (destination.is_dir() and next(destination.iterdir(), None) is not None) or source is None or destination.exists():
            continue
        temporary = path / (name + ".sonora-copying")
        shutil.rmtree(temporary, ignore_errors=True)
        try:
            shutil.copytree(source, temporary)
            os.replace(temporary, destination)
        finally:
            shutil.rmtree(temporary, ignore_errors=True)
        copied.append(name)
    return tuple(copied)


def locate_ace_root(extraction: Path) -> Path | None:
    for relative in (
        Path("acestep/api_server.py"),
        Path("ACE-Step-1.5/acestep/api_server.py"),
    ):
        candidate = extraction / relative
        if candidate.is_file():
            return candidate.parent.parent
    try:
        for script in extraction.rglob("api_server.py"):
            if script.parent.name.casefold() == "acestep":
                return script.parent.parent
    except OSError:
        pass
    return None


def locate_python(root: Path) -> Path | None:
    for relative in (
        Path(".venv/Scripts/python.exe"),
        Path("python_embedded/python.exe"),
        Path("python_embeded/python.exe"),
    ):
        candidate = root / relative
        if candidate.is_file():
            return candidate
    return None


def save_settings(ace_root: Path, models_dir: Path, output_dir: Path) -> None:
    APP_DATA.mkdir(parents=True, exist_ok=True)
    path = APP_DATA / "config.json"
    config = {
        "ace_root": str(ace_root),
        "models_dir": str(models_dir),
        "output_dir": str(output_dir),
    }
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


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


def download_archive(partial: Path, emit, cancelled: threading.Event) -> Path:
    partial.parent.mkdir(parents=True, exist_ok=True)
    remote_size = 0
    try:
        request = urllib.request.Request(ACE_URL, method="HEAD", headers={"User-Agent": "Sonora-Studio-Setup/1.0"})
        with urllib.request.urlopen(request, timeout=25) as response:
            head_url = urlsplit(response.geturl())
            if head_url.scheme != "https" or head_url.hostname != "files.acemusic.ai":
                raise RuntimeError("The ACE-Step download redirected to an unexpected host; refusing to continue.")
            remote_size = int(response.headers.get("Content-Length", "0") or 0)
    except urllib.error.URLError:
        remote_size = 0
    except ValueError:
        remote_size = 0
    if remote_size and partial.exists():
        if partial.stat().st_size == remote_size:
            return partial
        if partial.stat().st_size > remote_size:
            partial.unlink()
    offset = partial.stat().st_size if partial.exists() else 0
    headers = {"User-Agent": "Sonora-Studio-Setup/1.0"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    request = urllib.request.Request(ACE_URL, headers=headers)
    try:
        response = urllib.request.urlopen(request, timeout=45)
    except urllib.error.URLError as error:
        raise RuntimeError(f"Couldn't connect to the official ACE-Step download: {error}") from error
    with response:
        final_url = urlsplit(response.geturl())
        if final_url.scheme != "https" or final_url.hostname != "files.acemusic.ai":
            raise RuntimeError("The ACE-Step download redirected to an unexpected location; refusing to continue.")
        status = getattr(response, "status", 200)
        if offset and status != 206:
            offset = 0
        mode = "ab" if offset else "wb"
        content_length = response.headers.get("Content-Length")
        try:
            response_length = int(content_length) if content_length else 0
        except ValueError:
            response_length = 0
        total = offset + response_length if status == 206 else response_length
        partial_size = offset
        if offset and status == 206:
            content_range = response.headers.get("Content-Range", "")
            if not content_range.startswith(f"bytes {offset}-"):
                raise RuntimeError("The server returned an invalid resume range; remove the partial download and retry.")
        with partial.open(mode) as output:
            last_emit = 0.0
            while True:
                if cancelled.is_set():
                    raise RuntimeError("Download cancelled. Its partial file is retained so setup can resume next time.")
                chunk = response.read(CHUNK_SIZE)
                if not chunk:
                    break
                output.write(chunk)
                partial_size += len(chunk)
                now = time.monotonic()
                if now - last_emit >= 0.25:
                    emit(("download", partial_size, total))
                    last_emit = now
            output.flush()
            os.fsync(output.fileno())
    if partial_size < 1024**3:
        raise RuntimeError("The downloaded ACE-Step archive is unexpectedly small. The incomplete file is retained so setup can retry.")
    if remote_size and partial_size != remote_size:
        raise RuntimeError(f"The ACE-Step download ended early ({partial_size:,} of {remote_size:,} bytes). Retry to resume it.")
    if total and partial_size != total:
        raise RuntimeError(f"The ACE-Step download ended early ({partial_size:,} of {total:,} bytes). Retry to resume it.")
    return partial


def extract_runtime(archive: Path, target: Path, emit) -> Path:
    windows = Path(os.environ.get("WINDIR", r"C:\Windows"))
    tar = windows / "System32" / "tar.exe"
    if not tar.is_file():
        raise RuntimeError("Windows' built-in tar.exe was not found. Install current Windows updates, or manually extract the ACE-Step 7z archive.")
    if target.exists():
        if not target.is_dir():
            raise RuntimeError(f"The ACE-Step destination is a file, not a folder:\n{target}")
        if any(target.iterdir()):
            if locate_ace_root(target) and locate_python(locate_ace_root(target)):
                return locate_ace_root(target)
            raise RuntimeError(f"The ACE-Step destination is not empty and doesn't contain a recognized installation:\n{target}\nChoose an empty folder to avoid overwriting files.")
        target.rmdir()
    target.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=target.name + ".sonora-extracting-", dir=target.parent))
    emit(("extracting", "Extracting the ACE-Step runtime. This may take several minutes…"))
    log_dir = APP_DATA / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "setup.log"
    with log_path.open("ab") as log:
        log.write(f"\n--- Extract ACE-Step {datetime.now().astimezone().isoformat(timespec='seconds')} ---\n".encode("utf-8"))
        try:
            completed = subprocess.run(
                [str(tar), "-xf", str(archive), "-C", str(stage)],
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=3 * 60 * 60,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as error:
            shutil.rmtree(stage, ignore_errors=True)
            raise RuntimeError(f"ACE-Step extraction timed out. See {log_path}.") from error
    if completed.returncode != 0:
        shutil.rmtree(stage, ignore_errors=True)
        raise RuntimeError(f"Windows could not extract the ACE-Step archive (exit {completed.returncode}). See {log_path}.")
    source = locate_ace_root(stage)
    if source is None or locate_python(source) is None:
        shutil.rmtree(stage, ignore_errors=True)
        raise RuntimeError(f"The archive extracted, but its ACE-Step API/Python runtime wasn't found. See {log_path}.")
    target.parent.mkdir(parents=True, exist_ok=True)
    if source == stage:
        shutil.move(str(stage), str(target))
        return target
    shutil.move(str(source), str(target))
    shutil.rmtree(stage, ignore_errors=True)
    return target


def install_worker(app_target: Path, ace_target: Path, model_target: Path, output_target: Path, do_download: bool, desktop: bool, events: queue.Queue, cancelled: threading.Event) -> None:
    try:
        APP_DATA.mkdir(parents=True, exist_ok=True)
        app_target.mkdir(parents=True, exist_ok=True)
        existing_app = app_target / "SonoraStudio.exe"
        if existing_app.exists() and (not existing_app.is_file() or not os.access(existing_app, os.W_OK)):
            raise RuntimeError(f"The existing Sonora application can't be replaced. Close Sonora Studio and check permissions:\n{existing_app}")
        existing_root = locate_ace_root(ace_target)
        if existing_root and locate_python(existing_root):
            ace_root = existing_root
            events.put(("status", "Using the existing ACE-Step runtime…"))
        elif ace_target.exists() and any(ace_target.iterdir()):
            raise RuntimeError(f"The ACE-Step destination is not empty and doesn't contain a recognized installation:\n{ace_target}\nChoose an empty folder so setup won't overwrite files.")
        elif do_download:
            model_reserve = model_space_needed(model_target)
            runtime_reserve = MIN_RUNTIME_SPACE
            download_reserve = 4 * 1024**3 if same_volume(APP_DATA / "downloads", ace_target) else 0
            if disk_free(ace_target) < runtime_reserve + download_reserve + (model_reserve if same_volume(ace_target, model_target) else 0):
                raise RuntimeError(f"There isn't enough free space for runtime extraction and the first model download.\\n\\nKeep at least {runtime_reserve / 1024**3:.0f} GB free for the runtime{f' and {model_reserve / 1024**3:.0f} GB for models on this drive' if model_reserve and same_volume(ace_target, model_target) else ''}.")
            download_dir = APP_DATA / "downloads"
            archive = download_archive(download_dir / (ACE_ARCHIVE_NAME + ".partial"), events.put, cancelled)
            if cancelled.is_set():
                raise RuntimeError("Setup was cancelled. The partial download is retained so it can resume next time.")
            model_reserve = model_space_needed(model_target)
            extra_download_space = archive.stat().st_size if same_volume(download_dir, ace_target) else 0
            if disk_free(ace_target) < runtime_reserve + extra_download_space + (model_reserve if same_volume(ace_target, model_target) else 0):
                raise RuntimeError("There isn't enough free space to unpack ACE-Step and keep room for models. Choose a drive with more free space.")
            ace_root = extract_runtime(archive, ace_target, events.put)
            archive.unlink(missing_ok=True)
        else:
            ace_root = ace_target
        if not ace_root.is_dir() or not (ace_root / "acestep" / "api_server.py").is_file() or locate_python(ace_root) is None:
            raise RuntimeError(f"ACE-Step isn't installed at:\n{ace_root}\nCheck the selected folder or enable its automatic setup.")
        model_reserve = model_space_needed(model_target)
        if model_reserve and disk_free(model_target) < model_reserve:
            raise RuntimeError(f"There isn't enough free space for ACE-Step's first local model download. Keep at least {model_reserve / 1024**3:.1f} GB free on the model drive.")
        if model_reserve and same_volume(model_target, ace_target):
            same_drive_reserve = model_reserve + (4 * 1024**3 if do_download and same_volume(APP_DATA / "downloads", ace_target) else 0)
            if disk_free(ace_target) < same_drive_reserve:
                raise RuntimeError(f"There isn't enough free space to keep room for the first local model download. Free at least {same_drive_reserve / 1024**3:.1f} GB on the ACE-Step/model drive.")
        events.put(("status", "Installing Sonora and creating shortcuts…"))
        if cancelled.is_set():
            raise RuntimeError("Setup was cancelled before installing Sonora.")
        bundled_app = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)) / "SonoraStudio.exe"
        if not bundled_app.is_file():
            raise RuntimeError("The installer package is missing its bundled Sonora application. Rebuild the setup file and try again.")
        app_path = app_target / "SonoraStudio.exe"
        temporary_app = app_target / "SonoraStudio.exe.new"
        try:
            shutil.copy2(bundled_app, temporary_app)
            os.replace(temporary_app, app_path)
        finally:
            temporary_app.unlink(missing_ok=True)
        model_target.mkdir(parents=True, exist_ok=True)
        reused_models = reuse_local_models(model_target)
        output_target.mkdir(parents=True, exist_ok=True)
        save_settings(ace_root, model_target, output_target)
        if reused_models:
            events.put(("status", "Reused existing local models: " + ", ".join(reused_models)))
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
        self.root.geometry("680x500")
        self.root.minsize(680, 500)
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
        self.app_var = tk.StringVar(value=str(APP_INSTALL_DEFAULT))
        self.ace_var = tk.StringVar(value=str(ACE_DEFAULT))
        self.models_var = tk.StringVar(value=str(MODEL_DEFAULT))
        self.output_var = tk.StringVar(value=str(OUTPUT_DEFAULT))
        self.download_var = tk.BooleanVar(value=True)
        self.desktop_var = tk.BooleanVar(value=True)
        self.status_var = tk.StringVar(value="Ready to install. Model files download on the first launch of Sonora.")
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
            text="Installs the local music studio for your Windows account. ACE-Step is downloaded only from its official project host; generation and audio stay on this PC.",
            wraplength=615,
            justify="left",
        ).pack(anchor="w", pady=(5, 12))
        self._path_row(body, "App folder", self.app_var)
        self._path_row(body, "ACE-Step folder", self.ace_var)
        self._path_row(body, "Model folder", self.models_var)
        self._path_row(body, "Songs and samples", self.output_var)
        ttk.Checkbutton(
            body,
            text="Download ACE-Step portable runtime now (about 2.4 GB; model files download on first launch)",
            variable=self.download_var,
        ).pack(anchor="w", pady=(7, 2))
        ttk.Checkbutton(body, text="Create a desktop shortcut", variable=self.desktop_var).pack(anchor="w", pady=(0, 8))
        self.status_label = ttk.Label(body, textvariable=self.status_var, wraplength=615, justify="left")
        self.status_label.pack(anchor="w", pady=(2, 6))
        self.progress = ttk.Progressbar(body, mode="determinate", maximum=100)
        self.progress.pack(fill="x", pady=(0, 8))
        self.install_button = ttk.Button(body, text="Install Sonora Studio", command=self._start_install)
        self.install_button.pack(anchor="e", pady=(3, 0))
        ttk.Label(body, text="ACE-Step is MIT-licensed. Models download locally on first launch. GPU/driver support varies by PC.", font=("Segoe UI", 8), wraplength=615).pack(anchor="w", side="bottom", pady=(5, 0))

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
        app_target = Path(self.app_var.get()).expanduser()
        ace_target = Path(self.ace_var.get()).expanduser()
        model_target = Path(self.models_var.get()).expanduser()
        output_target = Path(self.output_var.get()).expanduser()
        if any(not variable.get().strip() for variable in (self.app_var, self.ace_var, self.models_var, self.output_var)):
            from tkinter import messagebox
            messagebox.showerror("Sonora setup", "Choose a folder for each install and data location.", parent=self.root)
            return
        if any(not path.is_absolute() for path in (app_target, ace_target, model_target, output_target)):
            from tkinter import messagebox
            messagebox.showerror("Sonora setup", "All install and data folders must be absolute paths.", parent=self.root)
            return
        locations = (("App", app_target), ("ACE-Step", ace_target), ("Models", model_target), ("Songs and samples", output_target))
        overlap = next(((left_name, right_name) for index, (left_name, left) in enumerate(locations) for right_name, right in locations[index + 1:] if paths_overlap(left, right)), None)
        if overlap:
            from tkinter import messagebox
            messagebox.showerror("Folders must be separate", f"Choose separate, non-nested folders for {overlap[0]} and {overlap[1]}.", parent=self.root)
            return
        ace_exists = locate_ace_root(ace_target)
        ace_ready = bool(ace_exists and locate_python(ace_exists))
        model_reserve = model_space_needed(model_target)
        if model_reserve and disk_free(model_target) < model_reserve:
            from tkinter import messagebox
            messagebox.showerror("Not enough model space", f"Allow at least {model_reserve / 1024**3:.1f} GB free for ACE-Step's local model download, or choose a folder where the required models are already installed.", parent=self.root)
            return
        if self.download_var.get() and not ace_ready:
            download_dir = APP_DATA / "downloads"
            if disk_free(download_dir) < 4 * 1024**3:
                from tkinter import messagebox
                messagebox.showerror("Not enough download space", "The download drive needs at least 4 GB free for the ACE-Step portable archive.", parent=self.root)
                return
            model_reserve = model_space_needed(model_target)
            download_reserve = 4 * 1024**3 if same_volume(APP_DATA / "downloads", ace_target) else 0
            required_runtime = MIN_RUNTIME_SPACE + download_reserve + (model_reserve if same_volume(ace_target, model_target) else 0)
            if disk_free(ace_target) < required_runtime:
                from tkinter import messagebox
                messagebox.showerror("Not enough installation space", f"The runtime drive needs at least {required_runtime / 1024**3:.0f} GB free for extraction{f' and models on this same drive' if model_reserve and same_volume(ace_target, model_target) else ''}.", parent=self.root)
                return
        self.cancelled.clear()
        self.can_cancel = True
        self.installing = True
        self.install_button.configure(state="disabled")
        self.status_var.set("Starting the per-user installation…")
        threading.Thread(
            target=install_worker,
            args=(app_target, ace_target, model_target, output_target, self.download_var.get(), self.desktop_var.get(), self.events, self.cancelled),
            daemon=True,
        ).start()

    def _poll(self):
        try:
            while True:
                event = self.events.get_nowait()
                kind = event[0]
                if kind == "download":
                    self.can_cancel = True
                    done, total = event[1], event[2]
                    if total:
                        self.progress.configure(mode="determinate", value=min(100, done * 100 / total))
                        self.status_var.set(f"Downloading ACE-Step: {done / 1024**3:.2f} / {total / 1024**3:.2f} GB")
                    else:
                        self.progress.configure(mode="indeterminate")
                        self.progress.start(12)
                        self.status_var.set(f"Downloading ACE-Step: {done / 1024**3:.2f} GB received")
                elif kind == "extracting":
                    self.can_cancel = False
                    self.progress.stop()
                    self.progress.configure(mode="indeterminate")
                    self.progress.start(12)
                    self.status_var.set(event[1])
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
                    self.status_var.set("Installation complete. First launch uses local models; missing models may need downloading.")
                    from tkinter import messagebox
                    messagebox.showinfo("Sonora Studio installed", f"Sonora Studio is installed.\n\n{event[1]}\n\nStart it from your desktop or Start menu. The first launch needs internet only if required local models still need downloading.", parent=self.root)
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
        bundled_app = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)) / "SonoraStudio.exe"
        return 0 if bundled_app.is_file() else 1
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
