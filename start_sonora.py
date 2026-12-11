"""Launch Sonora Studio in a native WebView2 window with local ACE-Step."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from sonora_config import ACE_DIR as ACE_ROOT, APP_DIR as ROOT, LOG_DIR, MODEL_DIR, find_ace_python

API_URL = "http://127.0.0.1:8001"
STUDIO_URL = "http://127.0.0.1:5174/"
BRIDGE_PORT = 5174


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
    """Small native status window while ACE-Step initializes or downloads models."""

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
            text="The first launch may download several gigabytes of models.\nKeep this window open and stay connected to the internet.",
            font=("Segoe UI", 9),
            wraplength=420,
            justify="left",
        )
        self.detail.pack(padx=24, pady=(0, 14), anchor="w")
        self.progress = ttk.Progressbar(self.root, mode="indeterminate", length=430)
        self.progress.pack(padx=24, pady=(0, 16))
        self.progress.start(12)
        self.root.protocol("WM_DELETE_WINDOW", self.cancel)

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


def stop_stale_bridge() -> bool:
    """Stop an outdated bridge only when its command line matches this project."""
    if os.name != "nt":
        return False
    try:
        listener = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
             "$listener = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort 5174 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1; if ($listener) { $listener.OwningProcess }"],
            capture_output=True, text=True, timeout=10, check=False,
        )
        pid_text = listener.stdout.strip()
        if not pid_text.isdigit():
            return not port_is_open(BRIDGE_PORT)
        pid = int(pid_text)
        process = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
             f"$p = Get-CimInstance Win32_Process -Filter 'ProcessId = {pid}'; if ($p) {{ $p.CommandLine }}"],
            capture_output=True, text=True, timeout=10, check=False,
        )
        command_line = process.stdout.strip().replace("/", "\\").casefold()
        expected_process = (
            Path(sys.executable).resolve()
            if getattr(sys, "frozen", False)
            else ROOT / "app_server.py"
        )
        expected_process = os.path.normcase(os.path.normpath(str(expected_process))).casefold()
        if expected_process not in command_line:
            print(f"Port {BRIDGE_PORT} is occupied by another service; leaving it untouched.")
            return False
        print(f"Stopping outdated Sonora bridge (PID {pid}) so the current version can start…")
        stopped = subprocess.run(
            ["taskkill.exe", "/PID", str(pid), "/T", "/F"],
            capture_output=True, text=True, timeout=15, check=False,
        )
        if stopped.returncode != 0:
            print(f"Could not stop the outdated Sonora bridge: {stopped.stderr.strip() or stopped.stdout.strip()}")
            return False
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if not port_is_open(BRIDGE_PORT):
                return True
            time.sleep(0.2)
        print(f"The old Sonora bridge did not release port {BRIDGE_PORT} in time.")
        return False
    except (OSError, subprocess.TimeoutExpired) as error:
        print(f"Could not check the outdated Sonora bridge: {error}")
        return False


def setup_ace_environment() -> dict[str, str]:
    env = os.environ.copy()
    env.update({
        "ACESTEP_CHECKPOINTS_DIR": str(MODEL_DIR),
        "ACESTEP_NO_INIT": "false",
        "ACESTEP_INIT_LLM": "true",
        "ACESTEP_LM_MODEL_PATH": "acestep-5Hz-lm-0.6B",
        "ACESTEP_LM_BACKEND": "pt",
        "ACESTEP_OFFLOAD_TO_CPU": "true",
        "ACESTEP_API_HOST": "127.0.0.1",
        "ACESTEP_API_PORT": "8001",
        "ACESTEP_API_URL": API_URL,
        "SONORA_PORT": str(BRIDGE_PORT),
    })
    return env


class SonoraBridge:
    def __init__(self):
        self.window = None

    def save_mp3(self, filename: str) -> dict:
        import tkinter as tk
        from tkinter import filedialog

        filename = str(filename)
        if Path(filename).name != filename or "\\" in filename or Path(filename).suffix.lower() not in {".wav", ".mp3", ".flac", ".ogg", ".opus", ".aac", ".m4a"}:
            return {"ok": False, "cancelled": False, "error": "Invalid song file."}
        if self.window is None:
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
                f"http://127.0.0.1:{BRIDGE_PORT}/api/download",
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
    if "--self-test" in sys.argv[1:]:
        required = ("index.html", "app.js", "styles.css")
        missing = [name for name in required if not (ROOT / name).is_file()]
        try:
            import app_server
            import imageio_ffmpeg
        except Exception as error:
            print(f"Self-test failed: {error}")
            return 2
        if missing:
            print(f"Self-test failed; missing bundled UI files: {', '.join(missing)}")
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

    if not getattr(sys, "frozen", False) and sys.version_info < (3, 14):
        print("Sonora desktop needs Python 3.14 with pywebview installed.")
        return 1
    try:
        import webview
    except ImportError:
        print("Sonora's WebView2 desktop dependency is missing. Run: python -m pip install pywebview")
        return 1

    ace_python = find_ace_python(ACE_ROOT)
    if not ace_python.is_file() or not (ACE_ROOT / "acestep" / "api_server.py").is_file():
        message = (
            f"ACE-Step was not found at:\n{ACE_ROOT}\n\n"
            "Install the official ACE-Step Windows portable package, then set SONORA_ACE_ROOT to its folder."
        )
        print(message)
        show_message("ACE-Step not set up", message, error=True)
        return 1

    try:
        configure_launch_log()
    except OSError as error:
        print(f"Could not create startup logs: {error}")
    print(f"Sonora startup logs: {LOG_DIR}")
    env = setup_ace_environment()
    ace_process = None
    status_window = None
    if not get_json(f"{API_URL}/health"):
        print("Starting the local ACE-Step service. Its first startup can take a while while models download.")
        try:
            status_window = StartupStatus()
        except Exception as error:
            print(f"Could not display startup status: {error}")
        ace_process = start_logged_process(
            "ace-step.log",
            [str(ace_python), "-m", "acestep.api_server"],
            cwd=ACE_ROOT,
            env=env,
        )

    deadline = time.monotonic() + 60 * 60
    service_error = None
    while time.monotonic() < deadline:
        health = get_json(f"{API_URL}/health")
        data = (health or {}).get("data", {})
        if data.get("status") == "ok" and data.get("models_initialized"):
            break
        if status_window is not None and not status_window.update():
            status_window.close()
            return 1
        if ace_process and ace_process.poll() is not None:
            service_error = "ACE-Step stopped during startup. Check the runtime and model files."
            break
        time.sleep(0.5)
    else:
        service_error = f"ACE-Step is still loading. Check {LOG_DIR / 'ace-step.log'} and relaunch Sonora."
    if status_window is not None:
        status_window.close()
    if service_error:
        print(service_error)
        show_message("Sonora startup", f"{service_error}\n\nLogs: {LOG_DIR / 'ace-step.log'}", error=True)
        return 1

    bridge_process = None
    bridge = get_json(f"http://127.0.0.1:{BRIDGE_PORT}/api/status")
    if bridge is not None and bridge.get("bridgeVersion", 0) < 14:
        print("An outdated Sonora bridge is still running; attempting a safe restart.")
        if not stop_stale_bridge():
            print("Close the older Sonora bridge and relaunch the desktop app to load the persistent sample library and sample editing tools.")
            return 1
        bridge = None
    if bridge is None:
        if port_is_open(BRIDGE_PORT):
            print(f"Port {BRIDGE_PORT} is occupied by a different service. Close it and relaunch Sonora.")
            return 1
        if getattr(sys, "frozen", False):
            bridge_command = [sys.executable, "--bridge"]
            bridge_cwd = Path(sys.executable).resolve().parent
        else:
            bridge_command = [str(ace_python), str(ROOT / "app_server.py")]
            bridge_cwd = ROOT
        bridge_process = start_logged_process(
            "sonora-bridge.log",
            bridge_command,
            cwd=bridge_cwd,
            env=env,
        )
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            bridge = get_json(f"http://127.0.0.1:{BRIDGE_PORT}/api/status")
            if bridge is not None:
                break
            if bridge_process.poll() is not None:
                print("The Sonora local bridge stopped during startup.")
                show_message("Sonora startup", f"The local bridge stopped during startup.\n\nLogs: {LOG_DIR / 'sonora-bridge.log'}", error=True)
                return 1
            time.sleep(0.25)
        else:
            print(f"The Sonora local bridge did not start on 127.0.0.1:{BRIDGE_PORT}.")
            return 1
    if bridge.get("bridgeVersion", 0) < 14:
        print("Close the older Sonora launcher window and restart the desktop app to load the persistent sample library and sample editing tools.")
        return 1
    if not bridge.get("ok"):
        print("ACE-Step is not ready yet. Close this window and launch Sonora again when its models have loaded.")
        return 1

    print("Sonora Studio is running locally. Close its window to leave the app.")
    bridge_api = SonoraBridge()
    bridge_api.window = webview.create_window(
        "Sonora Studio",
        STUDIO_URL,
        js_api=bridge_api,
        width=1390,
        height=920,
        min_size=(760, 650),
        background_color="#111210",
    )
    try:
        webview.start(gui="edgechromium", debug=False)
    finally:
        if bridge_process is not None and bridge_process.poll() is None:
            bridge_process.terminate()
            try:
                bridge_process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                bridge_process.kill()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
