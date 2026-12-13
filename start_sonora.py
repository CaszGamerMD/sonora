"""Launch Sonora Studio in a native WebView2 window with ACE Music v1 Flash."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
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
BRIDGE_START_SECONDS = 120
BRIDGE_PHASE = "Starting the Sonora engine bridge…"
FLASH_WORK_DIR = USER_DATA_DIR / "flash-sessions"
FLASH_LICENSE_URL = "https://huggingface.co/ACE-Music/ACE-Music-V1-Flash"
SAFE_CLOSE_NOTE = "Closing this window is safe. Downloads stop, and the next launch resumes them."
OPEN_LOGS_LABEL = "Open logs folder"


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


def show_message(title: str, message: str, *, error: bool = False, parent=None) -> None:
    close_boot_splash()
    try:
        import tkinter as tk
        from tkinter import messagebox

        own_root = parent is None
        root = parent
        if own_root:
            root = tk.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
        try:
            if error:
                messagebox.showerror(title, message, parent=root)
            else:
                messagebox.showinfo(title, message, parent=root)
        finally:
            if own_root and root is not None:
                root.destroy()
    except Exception:
        print(f"{title}: {message}")


class StartupStatus:
    """First-run window. It stays up for downloads that take a long time and reports each step."""

    def __init__(self):
        import tkinter as tk
        from tkinter import ttk

        self.root = tk.Tk()
        self.root.title("Starting Sonora")
        self.root.geometry("680x460")
        self.root.minsize(560, 380)
        self.root.resizable(True, True)
        self.root.attributes("-topmost", True)
        self.opened = time.monotonic()
        self.cancelled = False
        self.cancel_event = threading.Event()
        self.job = None
        self.step = "Starting Sonora"
        self.received = 0
        self.total = 0
        self.log_name = ""
        self._measure = None
        self._last_measure = 0.0
        self._sample_step = ""
        self._phase_started = self.opened
        self._samples: list[tuple[float, int]] = []
        self._log_text = ""
        self._bar_mode = ""
        body = tk.Frame(self.root, padx=20, pady=16)
        body.pack(fill="both", expand=True)
        tk.Label(body, text="Sonora", font=("Segoe UI", 11)).pack(anchor="w")
        self.step_label = tk.Label(body, text=self.step, font=("Segoe UI", 14, "bold"), justify="left", anchor="w")
        self.step_label.pack(anchor="w", fill="x", pady=(8, 10))
        self.progress = ttk.Progressbar(body, mode="indeterminate")
        self.progress.pack(fill="x", pady=(0, 8))
        self.progress.start(12)
        self._bar_mode = "indeterminate"
        self.detail = tk.Label(body, text="Elapsed 0 s", font=("Segoe UI", 9), justify="left", anchor="w")
        self.detail.pack(anchor="w", fill="x")
        self.log = tk.Text(body, height=8, wrap="word", font=("Consolas", 9), relief="solid", borderwidth=1)
        self.log.pack(fill="both", expand=True, pady=(12, 8))
        self.log.insert("1.0", "Log output will appear here.")
        self.log.configure(state="disabled")
        tk.Label(body, text=SAFE_CLOSE_NOTE, font=("Segoe UI", 9), justify="left", anchor="w", wraplength=620).pack(anchor="w", fill="x", pady=(0, 8))
        ttk.Button(body, text=OPEN_LOGS_LABEL, command=self.open_logs).pack(anchor="w")
        self.note = body.winfo_children()[-2]
        self.root.bind("<Configure>", self._resize)
        self.root.protocol("WM_DELETE_WINDOW", self.cancel)
        self.root.update_idletasks()
        self.root.update()
        close_boot_splash()

    def follow(self, job: dict) -> None:
        self.job = job
        self._measure = None

    def set_phase(self, step: str, *, log_name: str = "", total: int = 0, measure=None) -> None:
        self.job = None
        self.step = step
        self.log_name = log_name
        self.total = int(total)
        self.received = 0
        self._measure = measure
        self._last_measure = 0.0

    def _snapshot(self) -> tuple[str, int, int, str]:
        job = self.job
        if job is not None:
            return (
                str(job.get("stage") or self.step),
                int(job.get("received") or 0),
                int(job.get("total") or 0),
                str(job.get("log") or ""),
            )
        return self.step, int(self.received), int(self.total), self.log_name

    def _resize(self, event) -> None:
        if event.widget is not self.root:
            return
        width = max(240, event.width - 48)
        self.step_label.configure(wraplength=width)
        self.detail.configure(wraplength=width)
        self.note.configure(wraplength=width)

    def open_logs(self) -> None:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        try:
            if os.name == "nt":
                os.startfile(LOG_DIR)  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", str(LOG_DIR)])
        except OSError:
            pass

    def cancel(self) -> None:
        self.cancelled = True
        self.cancel_event.set()
        self.step_label.configure(text="Closing…")
        self.detail.configure(text="Downloads already saved will resume the next time Sonora starts.")

    def update(self) -> bool:
        import sonora_runtime

        now = time.monotonic()
        if now - self.opened > 5:
            try:
                if self.root.attributes("-topmost"):
                    self.root.attributes("-topmost", False)
            except Exception:
                pass
        if self.job is None and self._measure is not None and now - self._last_measure > 1:
            self._last_measure = now
            try:
                received, total = self._measure()
            except OSError:
                received, total = self.received, self.total
            self.received = int(received)
            self.total = int(total)
        step, received, total, log_name = self._snapshot()
        if step != self._sample_step:
            self._sample_step = step
            self._phase_started = now
            self._samples = []
        self._samples.append((now, received))
        self._samples = [item for item in self._samples if now - item[0] <= 8]
        speed = 0.0
        if len(self._samples) >= 2:
            elapsed_window = self._samples[-1][0] - self._samples[0][0]
            delta = self._samples[-1][1] - self._samples[0][1]
            if elapsed_window > 0 and delta > 0:
                speed = delta / elapsed_window
        line, mode = sonora_runtime.describe_transfer(
            received=received,
            total=total,
            elapsed=now - self._phase_started,
            speed=speed,
        )
        self.step_label.configure(text=step)
        self.root.title(step)
        self.detail.configure(text=line)
        if mode != self._bar_mode:
            if self._bar_mode == "indeterminate":
                self.progress.stop()
            self.progress.configure(mode=mode, maximum=100)
            if mode == "indeterminate":
                self.progress.start(12)
            self._bar_mode = mode
        if mode == "determinate":
            self.progress["value"] = 0 if total <= 0 else min(100, received * 100 / total)
        tail = sonora_runtime.log_tail(log_name, 14) if log_name else ""
        if not tail:
            tail = "Log output will appear here."
        if tail != self._log_text:
            self._log_text = tail
            self.log.configure(state="normal")
            self.log.delete("1.0", "end")
            self.log.insert("1.0", tail)
            self.log.configure(state="disabled")
            self.log.see("end")
        self.root.update_idletasks()
        self.root.update()
        return not self.cancelled

    def close(self) -> None:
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
    from sonora_instance import reclaim_owned_bridge

    def probe(port: int):
        return get_json(f"http://127.0.0.1:{port}/api/status", timeout=0.5)

    reclaimed = reclaim_owned_bridge(probe)
    if reclaimed:
        return int(reclaimed["port"]), reclaimed["status"]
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
                    from sonora_runtime import SetupCancelled
                    raise SetupCancelled()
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
    import sonora_runtime
    status_window.set_phase("Preparing Flash", log_name="flash-setup.log")
    run_flash_command([str(FLASH_EXE), "setup"], name="flash-setup.log", label="Preparing Flash", status_window=status_window, env=env)
    if not flash_models_ready():
        status_window.set_phase(
            "Downloading Flash models",
            log_name="flash-download.log",
            total=sonora_runtime.FLASH_MODEL_ESTIMATE_BYTES,
            measure=lambda: (sonora_runtime.directory_size(MODEL_DIR), sonora_runtime.FLASH_MODEL_ESTIMATE_BYTES),
        )
        run_flash_command([str(FLASH_EXE), "download", "--models", str(MODEL_DIR)], name="flash-download.log", label="Downloading Flash models", status_window=status_window, env=env)
    status_window.set_phase("Starting Flash", log_name="flash-service.log")
    run_flash_command(
        [str(FLASH_EXE), "service", "start", "--models", str(MODEL_DIR), "--out", str(FLASH_WORK_DIR), "--staged"],
        name="flash-service.log", label="Starting Flash", status_window=status_window,
        env=env, timeout=60 * 60,
    )
    host = flash_service_url()
    if not host:
        raise RuntimeError(f"ACE Music Flash didn't become available. Review {LOG_DIR / 'flash-service.log'}.")
    return host


def run_acestep_first_launch(window: StartupStatus) -> None:
    """Download, extract, and start ACE-Step while the startup window is on screen."""
    import sonora_runtime
    from sonora_config import read_settings, write_settings

    root = sonora_runtime.find_acestep_root()
    pending = bool(read_settings().get("pending_acestep_setup"))
    if root is None:
        job = {
            "stage": "Downloading the ACE-Step package",
            "status": "running",
            "received": 0,
            "total": 0,
            "log": "ace-step-setup.log",
        }
        window.follow(job)

        def tick() -> None:
            window.update()

        sonora_runtime.setup_acestep(job, cancel=window.cancel_event, on_tick=tick)
        write_settings({"pending_acestep_setup": False})
    elif pending:
        write_settings({"pending_acestep_setup": False})
    if window.cancelled:
        raise sonora_runtime.SetupCancelled()
    result = sonora_runtime.start_acestep()
    message = str(result.get("message") or "").lower()
    if result.get("started") is False and "already running" in message:
        return
    job = {"stage": "Starting ACE-Step", "status": "running", "received": 0, "total": 0, "log": "ace-step.log"}
    window.follow(job)
    baseline = sonora_runtime.weight_cache_bytes()
    while not window.cancelled:
        grown = max(0, sonora_runtime.weight_cache_bytes() - baseline)
        if grown >= 8 * 1024 * 1024:
            job["stage"] = "Downloading model weights"
            job["received"] = grown
            job["total"] = sonora_runtime.ACE_WEIGHT_ESTIMATE_BYTES
        else:
            job["stage"] = "Starting ACE-Step"
            job["received"] = 0
            job["total"] = 0
        window.update()
        if any(sonora_runtime.acestep_is_ready(port) for port in sonora_runtime.ACE_PORTS):
            job["stage"] = "ACE-Step is ready"
            window.update()
            return
        process = sonora_runtime._PROCESSES.get("acestep")
        if process is not None and process.poll() is not None:
            raise sonora_runtime.EngineError(
                "ACE-Step stopped while it was starting. The log is in the logs folder. Sonora will still open.",
                502,
            )
        time.sleep(0.35)
    raise sonora_runtime.SetupCancelled()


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


def bridge_failure_message(port: int, reason: str) -> str:
    import sonora_runtime
    tail = sonora_runtime.log_tail("sonora-bridge.log", 24)
    detail = tail or "The bridge log has no output yet."
    return f"{reason}\n\n{detail}\n\nLog: {LOG_DIR / 'sonora-bridge.log'}"


def stop_bridge_process(process) -> None:
    from sonora_instance import forget_bridge, terminate_tree
    if process is None:
        return
    if process.poll() is None:
        terminate_tree(process.pid)
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
    forget_bridge()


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

    from sonora_instance import claim_gui_instance, focus_running_window
    if not claim_gui_instance():
        if not focus_running_window():
            show_message("Sonora Studio", "Sonora Studio is already running.")
        return 0

    try:
        configure_launch_log()
    except OSError:
        pass
    sys.excepthook = report_uncaught_exception
    print(f"Sonora startup logs: {LOG_DIR}")

    if not getattr(sys, "frozen", False) and sys.version_info < (3, 14):
        print("Sonora desktop needs Python 3.14 with pywebview installed.")
        return 1
    from sonora_engines import active_engine_id
    flash_terms_ok = True
    if active_engine_id() == "flash" and FLASH_EXE.is_file() and flash_service_url() is None:
        flash_terms_ok = ensure_flash_license()
        if not flash_terms_ok:
            print("ACE Music Flash terms were not accepted. Sonora will open without starting Flash.")
    # Onedir has no PyInstaller splash. This window is up before the slow imports.
    status = StartupStatus()
    try:
        status.set_phase("Starting Sonora")
        status.update()
        import webview
    except Exception as error:
        message = (
            "Sonora could not load its desktop window component. "
            "If this mentions pythonnet, CLR, or pywebview, the app package may be incomplete."
        )
        print(f"{message}\n{type(error).__name__}: {error}")
        show_message("Sonora desktop startup failed", f"{message}\n\n{type(error).__name__}: {error}\n\nLog: {LOG_DIR / 'launcher.log'}", error=True, parent=status.root)
        status.close()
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
            parent=status.root,
        )
        status.close()
        return 1
    print(f"WebView2 Runtime: {runtime_version}")

    host = None
    import sonora_runtime
    try:
        from sonora_engines import active_engine_id
        if active_engine_id() == "flash":
            host = flash_service_url()
            if host is None and FLASH_EXE.is_file():
                if flash_terms_ok:
                    host = ensure_flash_service(status)
                else:
                    print("ACE Music Flash terms were not accepted. Sonora will open without starting Flash.")
            elif host is None:
                print(f"ACE Music Flash is the selected engine, but {FLASH_EXE} is not installed. Sonora will open without it.")
                sonora_runtime.autostart()
        elif sonora_runtime.describe_engines()["acestep"]["ready"]:
            print("ACE-Step is already running.")
        else:
            run_acestep_first_launch(status)
            print("ACE-Step startup finished. Sonora will open.")
    except sonora_runtime.SetupCancelled:
        print("Startup window closed. Sonora will open, and the next launch resumes downloads.")
        status.cancelled = False
        status.cancel_event.clear()
    except Exception as error:
        print(f"Music engine startup failed: {error}")
        show_message("Music engine", f"{error}\n\nSonora will still open so you can edit and export.\n\nLogs: {LOG_DIR}", error=True, parent=status.root)

    try:
        bridge_port, bridge = select_bridge_port()
    except RuntimeError as error:
        show_message("Sonora startup", str(error), error=True, parent=status.root)
        status.close()
        return 1
    studio_url = f"http://127.0.0.1:{bridge_port}/"
    env = setup_flash_environment(host, bridge_port)
    env["SONORA_SKIP_ENGINE_AUTOSTART"] = "1"
    bridge_process = None
    if bridge is None:
        if getattr(sys, "frozen", False):
            bridge_command = [sys.executable, "--bridge"]
            bridge_cwd = Path(sys.executable).resolve().parent
        else:
            bridge_command = [sys.executable, str(ROOT / "app_server.py")]
            bridge_cwd = ROOT
        from sonora_instance import remember_bridge
        bridge_process = start_logged_process(
            "sonora-bridge.log",
            bridge_command,
            cwd=bridge_cwd,
            env=env,
        )
        remember_bridge(bridge_process.pid, bridge_port)
        status.set_phase(BRIDGE_PHASE, log_name="sonora-bridge.log")
        deadline = time.monotonic() + BRIDGE_START_SECONDS
        while time.monotonic() < deadline:
            if not status.update():
                print("Startup window closed while the bridge was starting.")
                stop_bridge_process(bridge_process)
                status.close()
                return 0
            bridge = get_json(f"http://127.0.0.1:{bridge_port}/api/status")
            if bridge is not None and int(bridge.get("bridgeVersion", 0) or 0) >= 16:
                break
            if bridge_process.poll() is not None:
                print("The Sonora local bridge stopped during startup.")
                show_message(
                    "Sonora startup",
                    bridge_failure_message(bridge_port, f"The local bridge stopped before it was ready on 127.0.0.1:{bridge_port}."),
                    error=True,
                    parent=status.root,
                )
                stop_bridge_process(bridge_process)
                status.close()
                return 1
            time.sleep(0.25)
        else:
            print(f"The Sonora local bridge did not start on 127.0.0.1:{bridge_port}.")
            show_message(
                "Sonora startup",
                bridge_failure_message(bridge_port, f"The local bridge did not start on 127.0.0.1:{bridge_port} within {BRIDGE_START_SECONDS} seconds."),
                error=True,
                parent=status.root,
            )
            stop_bridge_process(bridge_process)
            status.close()
            return 1
    if bridge is None or int(bridge.get("bridgeVersion", 0) or 0) < 16:
        show_message(
            "Sonora startup",
            bridge_failure_message(bridge_port, "The Sonora bridge on this port is an older copy. Quit that copy, then open Sonora again."),
            error=True,
            parent=status.root,
        )
        status.close()
        return 1

    status.close()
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
        from sonora_instance import stop_recorded_bridge
        stop_bridge_process(bridge_process)
        stop_recorded_bridge()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
