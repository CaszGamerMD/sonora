"""One Sonora window, and no leftover bridge processes from an earlier launch."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

GUI_RECORD = "sonora-gui.json"
BRIDGE_RECORD = "sonora-bridge.json"
_MUTEX = None


def _user_dir() -> Path:
    from sonora_config import USER_DATA_DIR
    return USER_DATA_DIR


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        ctypes.windll.kernel32.CloseHandle(handle)
        return True
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def terminate_tree(pid: int) -> None:
    if pid <= 0:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill.exe", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            timeout=15,
            check=False,
        )
        return
    try:
        os.kill(pid, 15)
    except OSError:
        return


def _read(name: str) -> dict:
    try:
        data = json.loads((_user_dir() / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(name: str, payload: dict) -> None:
    directory = _user_dir()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def _remove(name: str) -> None:
    try:
        (_user_dir() / name).unlink()
    except OSError:
        return


def _acquire_windows_mutex() -> bool:
    """Return False when another Sonora GUI already holds the mutex."""
    global _MUTEX
    import ctypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.CreateMutexW(None, False, "Local\\SonoraStudio.SingleInstance")
    already_running = ctypes.get_last_error() == 183
    if already_running:
        if handle:
            kernel32.CloseHandle(handle)
        return False
    if not handle:
        return True
    _MUTEX = handle
    return True


def claim_gui_instance() -> bool:
    """Return False when a Sonora window is already running."""
    if os.name == "nt" and not _acquire_windows_mutex():
        return False
    record = _read(GUI_RECORD)
    other = int(record.get("pid") or 0)
    if other and other != os.getpid() and pid_alive(other):
        return False
    _write(GUI_RECORD, {"pid": os.getpid()})
    return True


def focus_running_window() -> bool:
    """Bring an existing Sonora window forward. Windows only."""
    if os.name != "nt":
        return False
    import ctypes
    user32 = ctypes.windll.user32
    hwnd = user32.FindWindowW(None, "Sonora Studio")
    if not hwnd:
        return False
    user32.ShowWindow(hwnd, 9)
    user32.SetForegroundWindow(hwnd)
    return True


def remember_bridge(pid: int, port: int) -> None:
    _write(BRIDGE_RECORD, {"pid": pid, "port": port})


def forget_bridge() -> None:
    _remove(BRIDGE_RECORD)


def stop_recorded_bridge() -> None:
    """Stop the bridge this user started, including one reused from an earlier run."""
    record = _read(BRIDGE_RECORD)
    pid = int(record.get("pid") or 0) if record else 0
    if pid_alive(pid):
        terminate_tree(pid)
    forget_bridge()


def reclaim_owned_bridge(probe) -> dict | None:
    """Reuse a healthy bridge we started, or stop an orphan that is still ours.

    ``probe(port)`` returns the status payload, or None when that port is not our bridge.
    """
    record = _read(BRIDGE_RECORD)
    if not record:
        return None
    pid = int(record.get("pid") or 0)
    port = int(record.get("port") or 0)
    if not pid_alive(pid):
        forget_bridge()
        return None
    status = probe(port) if port else None
    if isinstance(status, dict) and int(status.get("bridgeVersion") or 0) >= 16:
        return {"port": port, "status": status}
    terminate_tree(pid)
    forget_bridge()
    return None
