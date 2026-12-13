"""One Sonora window, and no leftover bridge processes from an earlier launch."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import time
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
    """Stop a bridge process recorded from an earlier run. Never kill this process."""
    record = _read(BRIDGE_RECORD)
    pid = int(record.get("pid") or 0) if record else 0
    if pid and pid != os.getpid() and pid_alive(pid):
        terminate_tree(pid)
    forget_bridge()


def append_bridge_log(message: str) -> None:
    from datetime import datetime
    from sonora_config import LOG_DIR
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().astimezone().isoformat(timespec="seconds")
    with (LOG_DIR / "sonora-bridge.log").open("a", encoding="utf-8") as handle:
        for line in (message.rstrip() or "").splitlines() or [""]:
            handle.write(f"{stamp} {line}\n")


def is_sonora_process(image: str) -> bool:
    name = str(image or "").replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name in {"sonorastudio.exe", "sonora.exe", "sonorastudio", "sonora"}


def _port_is_open(port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.2)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _process_image(pid: int) -> str:
    if os.name != "nt" or pid <= 0:
        return ""
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        return ""
    try:
        buffer = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buffer))
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return ""
        return buffer.value
    finally:
        kernel32.CloseHandle(handle)


def listener_on_port(port: int) -> tuple[int, str] | None:
    """Return the PID and image path listening on 127.0.0.1:port, when Windows can say."""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes
    owner_row = type(
        "MIB_TCPROW_OWNER_PID",
        (ctypes.Structure,),
        {"_fields_": [
            ("dwState", wintypes.DWORD),
            ("dwLocalAddr", wintypes.DWORD),
            ("dwLocalPort", wintypes.DWORD),
            ("dwRemoteAddr", wintypes.DWORD),
            ("dwRemotePort", wintypes.DWORD),
            ("dwOwningPid", wintypes.DWORD),
        ]},
    )
    iphlpapi = ctypes.WinDLL("iphlpapi", use_last_error=True)
    size = wintypes.DWORD(0)
    # TCP_TABLE_OWNER_PID_LISTENER = 3, AF_INET = 2
    iphlpapi.GetExtendedTcpTable(None, ctypes.byref(size), False, 2, 3, 0)
    if size.value <= 0:
        return None
    buffer = ctypes.create_string_buffer(size.value)
    if iphlpapi.GetExtendedTcpTable(buffer, ctypes.byref(size), False, 2, 3, 0) != 0:
        return None
    count = ctypes.cast(buffer, ctypes.POINTER(wintypes.DWORD)).contents.value
    row_size = ctypes.sizeof(owner_row)
    base = ctypes.addressof(buffer) + ctypes.sizeof(wintypes.DWORD)
    for index in range(int(count)):
        row = owner_row.from_address(base + index * row_size)
        if socket.ntohs(row.dwLocalPort & 0xFFFF) != port:
            continue
        pid = int(row.dwOwningPid)
        return pid, _process_image(pid)
    return None


def _wait_until_closed(port: int) -> bool:
    for _ in range(25):
        if not _port_is_open(port):
            return True
        time.sleep(0.1)
    return not _port_is_open(port)


def choose_bridge_port(log, ports=range(5174, 5200)) -> int:
    """Pick a port. Stop an old Sonora process that is holding one; otherwise skip it."""
    for port in ports:
        if not _port_is_open(port):
            log(f"Port {port} is free.")
            return port
        owner = listener_on_port(port)
        if owner is None:
            log(f"Port {port} is in use, but the owning process could not be identified. Trying the next port.")
            continue
        pid, image = owner
        log(f"Port {port} is held by PID {pid} ({image or 'unknown process'}).")
        if pid != os.getpid() and is_sonora_process(image):
            log(f"Stopping old Sonora process {pid} ({image}).")
            terminate_tree(pid)
            if _wait_until_closed(port):
                log(f"Port {port} is free after stopping PID {pid}.")
                return port
            log(f"Port {port} stayed busy after stopping PID {pid}.")
            continue
        log(f"Leaving PID {pid} ({image or 'unknown process'}) on port {port}.")
    raise RuntimeError("No free local Sonora port is available in 5174–5199.")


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
