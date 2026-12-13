"""Launch Sonora Studio in a native WebView2 window with ACE Music v1 Flash."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from sonora_boot import close_boot_splash
from sonora_config import APP_DIR as ROOT, FLASH_EXE, FLASH_INSTALL_DIR, LOG_DIR, MODEL_DIR, USER_DATA_DIR

FLASH_PORTS = range(23765, 23785)
BRIDGE_PORTS = range(5174, 5200)
FLASH_WORK_DIR = USER_DATA_DIR / "flash-sessions"
FLASH_LICENSE_URL = "https://huggingface.co/ACE-Music/ACE-Music-V1-Flash"


class TeeStream:
    def __init__(self, console, log):
        self.console = console
        self.log = log

    def write(self, text: str) -> int:
        if self.console is not None:
            try:
                self.console.write(text)
            except (UnicodeEncodeError, AttributeError):
                encoding = getattr(self.console, "encoding", None) or "utf-8"
                try:
                    self.console.write(text.encode(encoding, "replace").decode(encoding))
                except (AttributeError, UnicodeError):
                    pass
        self.log.write(text)
        return len(text)

    def flush(self) -> None:
        if self.console is not None:
            try:
                self.console.flush()
            except AttributeError:
                pass
        self.log.flush()


def configure_launch_log() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log = (LOG_DIR / "launcher.log").open("a", encoding="utf-8", buffering=1)
    log.write(f"\n--- Sonora launch {datetime.now().astimezone().isoformat(timespec='seconds')} ---\n")
    sys.stdout = TeeStream(sys.stdout, log)
    sys.stderr = TeeStream(sys.stderr, log)


def report_uncaught_exception(exc_type, exc_value, exc_traceback) -> None:
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_traceback)
        return
    traceback.print_exception(exc_type, exc_value, exc_traceback, file=sys.stderr)
    show_message(
        "Sonora startup failed",
        f"{exc_type.__name__}: {exc_value}\n\nDetails were written to:\n{LOG_DIR / 'launcher.log'}",
        error=True,
    )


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


def start_logged_process(name: str, command: list[str], *, cwd: Path, env: dict[str, str]):
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with (LOG_DIR / name).open("ab", buffering=0) as log:
        stamp = datetime.now().astimezone().isoformat(timespec="seconds")
        log.write(f"\r\n--- Sonora launch {stamp} ---\r\n".encode("utf-8"))
        return subprocess.Popen(
            command,
            cwd=cwd,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )


def show_message(title: str, message: str, *, error: bool = False) -> None:
    close_boot_splash()
    try:
        import tkinter as tk
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        try:
            if error:
                messagebox.showerror(title, message, parent=root)
            else:
                messagebox.showinfo(title, message, parent=root)
        finally:
            root.destroy()
    except Exception:
        print(f"{title}: {message}")


class StartupStatus:
    """Small native status window while ACE Music Flash prepares or loads."""

    def __init__(self):
        import tkinter as tk
        from tkinter import ttk

        self.root = tk.Tk()
        self.root.title("Starting Sonora Studio")
        self.root.geometry("480x170")
        self.root.resizable(False, False)
        self.root.attributes("-topmost", True)
        self.cancelled = False
        self.label = tk.Label(
            self.root,
            text="Preparing the local music engine…",
            font=("Segoe UI", 12, "bold"),
            wraplength=420,
            justify="left",
        )
        self.label.pack(padx=24, pady=(24, 12), anchor="w")
        self.detail = tk.Label(
            self.root,
            text="First-time setup may download the inference environment and about 13 GB of model files.\nKeep this window open and stay connected to the internet.",
            font=("Segoe UI", 9),
            wraplength=420,
            justify="left",
        )
        self.detail.pack(padx=24, pady=(0, 14), anchor="w")
        self.progress = ttk.Progressbar(self.root, mode="indeterminate", length=430)
        self.progress.pack(padx=24, pady=(0, 16))
        self.progress.start(12)
        self.root.protocol("WM_DELETE_WINDOW", self.cancel)
        self.root.update_idletasks()
        self.root.update()
        close_boot_splash()

    def cancel(self):
        self.cancelled = True
        self.label.configure(text="Closing Sonora…")
        self.detail.configure(text="Any local model download already underway will be left untouched.")
        self.root.update_idletasks()

    def update(self):
        self.root.update_idletasks()
        self.root.update()
        return not self.cancelled

    def close(self):
        try:
            self.progress.stop()
            self.root.destroy()
        except Exception:
            pass


def get_json(url: str, timeout: float = 2.0) -> dict | None:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError, urllib.error.URLError):
        return None


def port_is_open(port: int) -> bool:
    import socket

    with socket.socket() as connection:
        return connection.connect_ex(("127.0.0.1", port)) == 0


def flash_service_url() -> str | None:
    for port in FLASH_PORTS:
        if not port_is_open(port):
            continue
        identity = get_json(f"http://127.0.0.1:{port}/api/identity", timeout=0.5)
        if identity and identity.get("service") == "acemusic":
            return f"http://127.0.0.1:{port}"
    return None


def select_bridge_port() -> tuple[int, dict | None]:
    for port in BRIDGE_PORTS:
        if not port_is_open(port):
            return port, None
        status = get_json(f"http://127.0.0.1:{port}/api/status", timeout=0.5)
        if status and int(status.get("bridgeVersion", 0) or 0) >= 16:
            return port, status
    raise RuntimeError("No free local Sonora port is available in 5174–5199. Existing services were left untouched.")


def save_license_acceptance() -> None:
    settings_path = USER_DATA_DIR / "config.json"
    try:
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        if not isinstance(settings, dict):
            settings = {}
    except (OSError, ValueError):
        settings = {}
    settings["flash_license_accepted"] = True
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = settings_path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, settings_path)


def ensure_flash_license() -> bool:
    settings_path = USER_DATA_DIR / "config.json"
    try:
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        settings = {}
    if isinstance(settings, dict) and settings.get("flash_license_accepted") is True:
        return True
    import tkinter as tk
    from tkinter import messagebox

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        accepted = messagebox.askyesno(
            "ACE Music v1 Flash model terms",
            "Sonora uses ACE Music v1 Flash model weights, which have a separate Community License Agreement and Acceptable Use Policy.\n\n"
            "Read the agreement before proceeding:\n" + FLASH_LICENSE_URL + "\n\n"
            "By choosing Yes, you confirm that you have read and agree to the model terms for your own local use. "
            "Sonora does not distribute Flash. Offering Flash to other people as a music-generation app needs a separate written license from ACE Music.",
            parent=root,
        )
        if accepted:
            save_license_acceptance()
        return accepted
    finally:
        root.destroy()


def run_flash_command(command: list[str], *, name: str, label: str, status_window: StartupStatus, env: dict[str, str], timeout: float = 3 * 60 * 60) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOG_DIR / name
    with log_path.open("ab", buffering=0) as log:
        log.write(f"\r\n--- {label} {datetime.now().astimezone().isoformat(timespec='seconds')} ---\r\n".encode("utf-8"))
        process = subprocess.Popen(
            command, cwd=FLASH_INSTALL_DIR, env=env, stdout=log, stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        deadline = time.monotonic() + timeout
        try:
            while process.poll() is None and time.monotonic() < deadline:
                if not status_window.update():
                    process.terminate()
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                    raise RuntimeError(f"{label} was cancelled. Any completed downloads remain available for resuming.")
                time.sleep(0.2)
            if process.poll() is None:
                process.terminate()
                raise RuntimeError(f"{label} timed out. See {log_path}.")
            if process.returncode != 0:
                try:
                    details = log_path.read_text(encoding="utf-8", errors="replace")[-2500:].strip()
                except OSError:
                    details = ""
                raise RuntimeError(f"{label} failed (exit {process.returncode}). See {log_path}.\n{details[-1200:]}")
        finally:
            if process.poll() is None:
                process.terminate()


def has_model_files(folder: Path) -> bool:
    try:
        return folder.is_dir() and any(path.is_file() and path.stat().st_size > 1024 * 1024 for path in folder.rglob("*"))
    except OSError:
        return False


def flash_models_ready() -> bool:
    if not all(has_model_files(MODEL_DIR / name) for name in ("dit", "decoder")):
        return False
    language_models = ("lm-int4", "lm-int8", "lm", "lm-fp8", "lm-mxfp8")
    return any(has_model_files(MODEL_DIR / name) for name in language_models)


def available_space(path: Path) -> int:
    current = path
    while not current.exists() and current != current.parent:
        current = current.parent
    return shutil.disk_usage(current).free


def ensure_flash_service(status_window: StartupStatus) -> str:
    if not ensure_flash_license():
        raise RuntimeError("The ACE Music v1 Flash model terms were not accepted. Sonora did not start the model service.")
    host = flash_service_url()
    if host:
        print(f"Using the existing local ACE Music service at {host}; no other service was stopped or restarted.")
        return host
    if not FLASH_EXE.is_file():
        raise RuntimeError(f"ACE Music Flash's official CLI is not installed at:\n{FLASH_EXE}\nRun the Sonora installer, or install the official Windows CLI from https://github.com/ACE-Music/ACE-Music-V1-Flash/releases.")
    if available_space(MODEL_DIR) < 15 * 1024**3:
        raise RuntimeError(f"The Flash model drive needs at least 15 GB of free space before the first model download:\n{MODEL_DIR}")
    env = os.environ.copy()
    env.pop("ACEMUSIC_HOST", None)
    runtime_dir = Path(env.setdefault("ACEMUSIC_RUNTIME_DIR", str(USER_DATA_DIR / "ACE Music Flash Runtime"))).expanduser()
    cache_dir = Path(env.setdefault("UV_CACHE_DIR", str(USER_DATA_DIR / "ace-music-cache"))).expanduser()
    if available_space(runtime_dir) < 10 * 1024**3 or available_space(cache_dir) < 10 * 1024**3:
        raise RuntimeError(
            "The ACE Music inference-environment and download-cache locations each need at least 10 GB free "
            f"before first-run setup:\nRuntime: {runtime_dir}\nCache: {cache_dir}"
        )
    FLASH_WORK_DIR.mkdir(parents=True, exist_ok=True)
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    run_flash_command([str(FLASH_EXE), "setup"], name="flash-setup.log", label="Preparing the ACE Music inference environment…", status_window=status_window, env=env)
    if not flash_models_ready():
        run_flash_command([str(FLASH_EXE), "download", "--models", str(MODEL_DIR)], name="flash-download.log", label="Downloading ACE Music Flash models…", status_window=status_window, env=env)
    run_flash_command(
        [str(FLASH_EXE), "service", "start", "--models", str(MODEL_DIR), "--out", str(FLASH_WORK_DIR), "--staged"],
        name="flash-service.log", label="Loading ACE Music v1 Flash…", status_window=status_window,
        env=env, timeout=60 * 60,
    )
    host = flash_service_url()
    if not host:
        raise RuntimeError(f"ACE Music Flash didn't become available. Review {LOG_DIR / 'flash-service.log'}.")
    return host


def setup_flash_environment(host: str | None, bridge_port: int) -> dict[str, str]:
    env = os.environ.copy()
    if host:
        env["ACEMUSIC_HOST"] = host
    env["SONORA_PORT"] = str(bridge_port)
    env.setdefault("ACEMUSIC_RUNTIME_DIR", str(USER_DATA_DIR / "ACE Music Flash Runtime"))
    env.setdefault("UV_CACHE_DIR", str(USER_DATA_DIR / "ace-music-cache"))
    return env


class SonoraBridge:
    def __init__(self, port: int):
        self.port = port
        self._window = None

    def playback(self, payload) -> dict:
        """Play in this process so Discord's window share hears Sonora."""
        import sonora_playback
        if isinstance(payload, str):
            payload = json.loads(payload)
        if not isinstance(payload, dict):
            return {"error": "Invalid playback request."}
        try:
            return sonora_playback.handle_command(payload)
        except sonora_playback.PlaybackError as error:
            return {"error": str(error)}

    def save_mp3(self, filename: str) -> dict:
        import tkinter as tk
        from tkinter import filedialog

        filename = str(filename)
        if Path(filename).name != filename or "\\" in filename or Path(filename).suffix.lower() not in {".wav", ".mp3", ".flac", ".ogg", ".opus", ".aac", ".m4a"}:
            return {"ok": False, "cancelled": False, "error": "Invalid song file."}
        if self._window is None:
            return {"ok": False, "cancelled": False, "error": "The desktop save dialog is unavailable."}
        suggested_name = Path(filename).with_suffix(".mp3").name
        try:
            # pywebview dispatches exposed API calls on a worker thread. Its
            # WinForms SaveFileDialog path isn't marshaled to the UI thread,
            # which can make it silently return None; own the Tk dialog and
            # its interpreter on this same worker thread instead.
            dialog_root = tk.Tk()
            dialog_root.withdraw()
            dialog_root.title("Save song as MP3")
            dialog_root.attributes("-topmost", True)
            try:
                selection = filedialog.asksaveasfilename(
                    parent=dialog_root,
                    title="Save song as MP3",
                    initialdir=str(Path.home() / "Music"),
                    initialfile=suggested_name,
                    defaultextension=".mp3",
                    filetypes=(("MP3 audio", "*.mp3"),),
                )
            finally:
                dialog_root.destroy()
            if not selection:
                return {"ok": False, "cancelled": True}
            destination = Path(selection)
            if destination.suffix.lower() != ".mp3":
                destination = destination.with_suffix(".mp3")
            response = urllib.request.urlopen(urllib.request.Request(
                f"http://127.0.0.1:{self.port}/api/download",
                data=json.dumps({"filename": filename, "destination": str(destination)}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            ), timeout=10 * 60)
            result = json.loads(response.read().decode("utf-8"))
            return {"ok": True, "savedTo": str(destination)} if result.get("ok") else {"ok": False, "cancelled": False, "error": result.get("error", "MP3 conversion failed.")}
        except urllib.error.HTTPError as error:
            try:
                detail = json.loads(error.read().decode("utf-8")).get("error", "")
            except (ValueError, AttributeError):
                detail = ""
            return {"ok": False, "cancelled": False, "error": detail or f"MP3 conversion failed (HTTP {error.code})."}
        except (OSError, ValueError, TimeoutError, tk.TclError) as error:
            return {"ok": False, "cancelled": False, "error": f"Couldn't save the MP3: {error}"}


def main() -> int:
    if "--self-test" in sys.argv[1:] or "--bridge" in sys.argv[1:]:
        close_boot_splash()
    if "--self-test" in sys.argv[1:]:
        required = ("index.html", "app.js", "styles.css")
        missing = [name for name in required if not (ROOT / name).is_file()]
        try:
            import app_server
        except Exception as error:
            print(f"Self-test failed: {error}")
            return 2
        if missing:
            print(f"Self-test failed; missing bundled UI files: {', '.join(missing)}")
            return 2
        try:
            ffmpeg = Path(app_server.ffmpeg_executable())
            if not ffmpeg.is_file():
                raise FileNotFoundError(ffmpeg)
            result = subprocess.run([str(ffmpeg), "-version"], capture_output=True, text=True, timeout=15, check=False)
            if result.returncode != 0 or "ffmpeg version 8.1.3" not in result.stdout.lower():
                raise RuntimeError(result.stderr.strip() or "The packaged FFmpeg runtime failed its version check.")
            required = ("avcodec-62.dll", "avfilter-11.dll", "avformat-62.dll", "avutil-60.dll", "swresample-6.dll", "libmp3lame-0.dll")
            absent = [name for name in required if not (ffmpeg.parent / name).is_file()]
            if absent:
                raise FileNotFoundError(f"Missing FFmpeg libraries: {', '.join(absent)}")
        except Exception as error:
            print(f"Self-test failed; bundled FFmpeg runtime: {error}")
            return 2
        print("Sonora bundle self-test passed.")
        return 0

    if "--bridge" in sys.argv[1:]:
        try:
            import app_server
            app_server.main()
            return 0
        except Exception as error:
            show_message("Sonora Studio", f"The local Sonora bridge could not start.\n\n{error}", error=True)
            return 1

    try:
        configure_launch_log()
    except OSError:
        pass
    sys.excepthook = report_uncaught_exception
    print(f"Sonora startup logs: {LOG_DIR}")

    if not getattr(sys, "frozen", False) and sys.version_info < (3, 14):
        print("Sonora desktop needs Python 3.14 with pywebview installed.")
        return 1
    try:
        import webview
    except Exception as error:
        message = (
            "Sonora could not load its desktop window component. "
            "If this mentions pythonnet, CLR, or pywebview, the app package may be incomplete."
        )
        print(f"{message}\n{type(error).__name__}: {error}")
        show_message("Sonora desktop startup failed", f"{message}\n\n{type(error).__name__}: {error}\n\nLog: {LOG_DIR / 'launcher.log'}", error=True)
        return 1

    runtime_version = webview2_runtime_version()
    if not runtime_version:
        message = (
            "The Microsoft Edge WebView2 Runtime is not installed. "
            "Install Microsoft's Evergreen Runtime, then launch Sonora again."
        )
        print(message)
        show_message(
            "WebView2 Runtime required",
            f"{message}\n\nDownload: https://developer.microsoft.com/microsoft-edge/webview2/\n\n"
            f"After installing, check the log here if Sonora still won't open:\n{LOG_DIR / 'launcher.log'}",
            error=True,
        )
        return 1
    print(f"WebView2 Runtime: {runtime_version}")

    host = None
    try:
        from sonora_engines import active_engine_id
        if active_engine_id() == "flash":
            host = flash_service_url()
            if host is None and FLASH_EXE.is_file():
                if not ensure_flash_license():
                    print("ACE Music Flash terms were not accepted. Sonora will open without starting Flash.")
                else:
                    status_window = StartupStatus()
                    try:
                        host = ensure_flash_service(status_window)
                    finally:
                        status_window.close()
            elif host is None:
                print(f"ACE Music Flash is the selected engine, but {FLASH_EXE} is not installed. Sonora will open without it.")
        else:
            import sonora_runtime
            sonora_runtime.autostart()
            print("Sonora will start ACE-Step when it is installed, or Flash when that program is already on this PC.")
    except Exception as error:
        print(f"Music engine startup failed: {error}")
        show_message("Music engine", f"{error}\n\nSonora will still open so you can edit and export.\n\nLogs: {LOG_DIR}", error=True)

    try:
        bridge_port, bridge = select_bridge_port()
    except RuntimeError as error:
        show_message("Sonora startup", str(error), error=True)
        return 1
    studio_url = f"http://127.0.0.1:{bridge_port}/"
    env = setup_flash_environment(host, bridge_port)
    bridge_process = None
    if bridge is None:
        if getattr(sys, "frozen", False):
            bridge_command = [sys.executable, "--bridge"]
            bridge_cwd = Path(sys.executable).resolve().parent
        else:
            bridge_command = [sys.executable, str(ROOT / "app_server.py")]
            bridge_cwd = ROOT
        bridge_process = start_logged_process(
            "sonora-bridge.log",
            bridge_command,
            cwd=bridge_cwd,
            env=env,
        )
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            bridge = get_json(f"http://127.0.0.1:{bridge_port}/api/status")
            if bridge is not None and int(bridge.get("bridgeVersion", 0) or 0) >= 16:
                break
            if bridge_process.poll() is not None:
                print("The Sonora local bridge stopped during startup.")
                show_message("Sonora startup", f"The local bridge stopped during startup.\n\nLogs: {LOG_DIR / 'sonora-bridge.log'}", error=True)
                return 1
            time.sleep(0.25)
        else:
            print(f"The Sonora local bridge did not start on 127.0.0.1:{bridge_port}.")
            close_boot_splash()
            return 1
    if int(bridge.get("bridgeVersion", 0) or 0) < 16:
        print("The current Sonora bridge is outdated; it was left untouched. Select another free local bridge port and restart.")
        close_boot_splash()
        return 1

    print("Sonora Studio is running locally. Close its window to leave the app.")
    bridge_api = SonoraBridge(bridge_port)
    try:
        bridge_api._window = webview.create_window(
            "Sonora Studio",
            studio_url,
            js_api=bridge_api,
            width=1390,
            height=920,
            min_size=(760, 650),
            background_color="#111210",
        )
        close_boot_splash()
        webview.start(gui="edgechromium", debug=False)
    except Exception as error:
        print(f"Sonora's WebView2 window failed to open: {type(error).__name__}: {error}")
        show_message(
            "Sonora window failed to open",
            f"{type(error).__name__}: {error}\n\n"
            f"Check the WebView2 Runtime and restart Sonora.\nLog: {LOG_DIR / 'launcher.log'}",
            error=True,
        )
        return 1
    finally:
        try:
            import sonora_runtime
            sonora_runtime.stop_owned_engines()
        except Exception:
            pass
        if bridge_process is not None and bridge_process.poll() is None:
            bridge_process.terminate()
            try:
                bridge_process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                bridge_process.kill()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
