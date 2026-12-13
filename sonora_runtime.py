"""Install and start the local music engines Sonora owns.

ACE-Step's Windows portable package is downloaded from ACE Music on request.
Model weights are not in that package; the API server downloads them from
Hugging Face the first time it loads. Flash is never downloaded. Sonora only
starts an acemusic.exe the user already installed.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

from sonora_config import ACE_DIR, ACE_MODEL_DIR, FLASH_EXE, FLASH_INSTALL_DIR, LOG_DIR, MODEL_DIR, USER_DATA_DIR, read_settings, write_settings
from sonora_engines import EngineError, active_engine_id, request_json

ACE_PACKAGE_URL = "https://files.acemusic.ai/acemusic/win/ACE-Step-1.5.7z"
ACE_PACKAGE_HOST = "files.acemusic.ai"
ACE_PACKAGE_MAX_BYTES = 12 * 1024 ** 3
# Rough Hugging Face payload for the turbo DiT plus the 0.6B language model.
# The startup window uses it as "about this much" while the real byte count keeps moving.
ACE_WEIGHT_ESTIMATE_BYTES = 6 * 1024 ** 3
FLASH_MODEL_ESTIMATE_BYTES = 13 * 1024 ** 3
ACE_PORTS = range(8001, 8011)
FLASH_PORTS = range(23765, 23785)
LM_MODEL = "acestep-5Hz-lm-0.6B"
DIT_MODEL = "acestep-v15-turbo"
JOBS: dict[str, dict] = {}
_LOCK = threading.Lock()
_PROCESSES: dict[str, subprocess.Popen] = {}


class SetupCancelled(Exception):
    """The startup window was closed. Partial downloads are left in place."""


def format_bytes(amount: int) -> str:
    amount = max(0, int(amount))
    if amount >= 1024 ** 3:
        return f"{amount / 1024 ** 3:.1f} GB"
    if amount >= 1024 ** 2:
        return f"{amount / 1024 ** 2:.0f} MB"
    if amount >= 1024:
        return f"{amount / 1024:.0f} KB"
    return f"{amount} B"


def format_duration(seconds: float) -> str:
    remaining = max(0, int(seconds))
    hours, rest = divmod(remaining, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours} h {minutes} min"
    if minutes:
        return f"{minutes} min {secs} s"
    return f"{secs} s"


def format_speed(speed: float) -> str:
    if speed >= 1024 ** 2:
        return f"{speed / 1024 ** 2:.1f} MB/s"
    if speed >= 1024:
        return f"{speed / 1024:.0f} KB/s"
    if speed > 0:
        return f"{speed:.0f} B/s"
    return "starting"


def describe_transfer(*, received: int, total: int, elapsed: float, speed: float) -> tuple[str, str]:
    """Status line, and whether the bar can show a fraction of a known size."""
    elapsed_text = f"Elapsed {format_duration(elapsed)}"
    if total > 0:
        remaining = max(0, total - received)
        eta = f" · about {format_duration(remaining / speed)} left" if speed > 1 and remaining else ""
        line = f"{format_bytes(received)} of {format_bytes(total)} · {format_speed(speed)}{eta} · {elapsed_text}"
        return line, "determinate"
    return elapsed_text, "indeterminate"


def directory_size(path: Path) -> int:
    total = 0
    if not path.exists():
        return 0
    for dirpath, _dirnames, filenames in os.walk(path, followlinks=False):
        for name in filenames:
            try:
                total += (Path(dirpath) / name).stat().st_size
            except OSError:
                continue
    return total


def weight_cache_bytes() -> int:
    """Bytes already on disk for ACE-Step weights, including the Hugging Face cache."""
    huggingface = Path.home() / ".cache" / "huggingface"
    return directory_size(ACE_MODEL_DIR) + directory_size(huggingface)


def _partial_path(destination: Path) -> Path:
    return destination.with_name(destination.name + ".part")


def _header(response, name: str) -> str:
    headers = getattr(response, "headers", None)
    if headers is None:
        return ""
    value = headers.get(name) if hasattr(headers, "get") else None
    return str(value or "")


def _response_code(response) -> int:
    if hasattr(response, "getcode"):
        code = response.getcode()
        if code:
            return int(code)
    return int(getattr(response, "status", 0) or 0)


def _total_from_content_range(value: str) -> int:
    if not value or "/" not in value:
        return 0
    total = value.rsplit("/", 1)[-1].strip()
    return int(total) if total.isdigit() else 0


def _download_total(response, code: int, offset: int) -> int:
    if code == 206:
        total = _total_from_content_range(_header(response, "Content-Range"))
        if total:
            return total
    length = int(_header(response, "Content-Length") or "0")
    if code == 206 and length:
        return offset + length
    return length if code == 200 else 0


def _setup_log(message: str) -> None:
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with (LOG_DIR / "ace-step-setup.log").open("a", encoding="utf-8") as handle:
            handle.write(message.rstrip() + "\n")
    except OSError:
        return


def _pid_path() -> Path:
    return USER_DATA_DIR / "engine-processes.json"


def _read_pids() -> dict:
    try:
        data = json.loads(_pid_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_pids(data: dict) -> None:
    path = _pid_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def remember_process(engine: str, pid: int, port: int, *, owned: bool) -> None:
    current = _read_pids()
    current[engine] = {"pid": pid, "port": port, "owned": owned}
    _write_pids(current)


def stop_owned_engines() -> None:
    """Stop only the engine processes Sonora started."""
    current = _read_pids()
    for engine, record in list(current.items()):
        if not isinstance(record, dict) or not record.get("owned"):
            continue
        process = _PROCESSES.pop(engine, None)
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
        else:
            _terminate_pid(int(record.get("pid") or 0))
        current.pop(engine, None)
    _write_pids(current)


def _terminate_pid(pid: int) -> None:
    if pid <= 0:
        return
    if os.name == "nt":
        subprocess.run(["taskkill.exe", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=15, check=False)
        return
    try:
        os.kill(pid, 15)
    except OSError:
        return


def is_acestep_root(path: Path) -> bool:
    return path.is_dir() and (path / "acestep" / "api_server.py").is_file()


def find_ace_python(root: Path) -> Path | None:
    for relative in (
        Path("python_embeded") / "python.exe",
        Path("python_embedded") / "python.exe",
        Path(".venv") / "Scripts" / "python.exe",
        Path(".venv") / "bin" / "python",
    ):
        candidate = root / relative
        if candidate.is_file():
            return candidate
    return None


def acestep_candidates() -> list[Path]:
    settings = read_settings()
    found = []
    for value in (
        os.environ.get("SONORA_ACE_ROOT", ""),
        settings.get("ace_root", ""),
        str(ACE_DIR),
        str(USER_DATA_DIR / "ACE-Step-1.5"),
        str(Path.home() / "AI" / "ACE-Step-1.5"),
    ):
        text = str(value or "").strip()
        if not text:
            continue
        path = Path(os.path.expandvars(text)).expanduser()
        if path not in found:
            found.append(path)
    return found


def find_acestep_root() -> Path | None:
    for candidate in acestep_candidates():
        if is_acestep_root(candidate):
            return candidate
    return None


def flash_candidates() -> list[Path]:
    settings = read_settings()
    found = []
    for value in (
        os.environ.get("SONORA_FLASH_EXE", ""),
        settings.get("flash_exe", ""),
        str(FLASH_EXE),
        str(FLASH_INSTALL_DIR / "acemusic.exe"),
        str(USER_DATA_DIR / "ACE Music Flash" / "acemusic.exe"),
    ):
        text = str(value or "").strip()
        if not text:
            continue
        path = Path(os.path.expandvars(text)).expanduser()
        if path not in found:
            found.append(path)
    return found


def find_flash_exe() -> Path | None:
    for candidate in flash_candidates():
        if candidate.is_file():
            return candidate
    return None


def port_is_open(port: int) -> bool:
    with socket.socket() as connection:
        connection.settimeout(0.3)
        return connection.connect_ex(("127.0.0.1", port)) == 0


def _health_url(port: int) -> str:
    return f"http://127.0.0.1:{port}/health"


def acestep_is_ready(port: int) -> bool:
    try:
        payload = request_json(_health_url(port), timeout=2)
    except EngineError:
        return False
    if not isinstance(payload, dict):
        return True
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    status = str(data.get("status", "ok")).lower()
    if status in {"error", "failed", "loading"}:
        return False
    if data.get("models_initialized") is False:
        return False
    return True


def flash_service_url() -> str | None:
    for port in FLASH_PORTS:
        if not port_is_open(port):
            continue
        try:
            identity = request_json(f"http://127.0.0.1:{port}/api/identity", timeout=1)
        except EngineError:
            continue
        if isinstance(identity, dict) and identity.get("service") == "acemusic":
            return f"http://127.0.0.1:{port}"
    return None


def choose_acestep_port() -> tuple[int, bool]:
    """Return a port and whether Sonora should start a new process on it."""
    for port in ACE_PORTS:
        if acestep_is_ready(port):
            return port, False
        if not port_is_open(port):
            return port, True
    raise EngineError(
        "Ports 8001–8010 are already in use, and none of them is ACE-Step. Close the program using one of those ports and try again.",
        409,
        code="port_busy",
        actions=engine_actions(),
    )


def acestep_command(root: Path, python: Path, port: int) -> list[str]:
    return [
        str(python),
        str(root / "acestep" / "api_server.py"),
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--init-llm",
        "--lm-model-path",
        LM_MODEL,
    ]


def acestep_environment() -> dict[str, str]:
    env = os.environ.copy()
    env.update({
        "ACESTEP_CHECKPOINTS_DIR": str(ACE_MODEL_DIR),
        "ACESTEP_CONFIG_PATH": DIT_MODEL,
        "ACESTEP_LM_MODEL_PATH": LM_MODEL,
        "ACESTEP_INIT_LLM": "true",
        "ACESTEP_NO_INIT": "false",
        "ACESTEP_OFFLOAD_TO_CPU": "true",
        "ACESTEP_DOWNLOAD_SOURCE": "huggingface",
        "ACESTEP_API_HOST": "127.0.0.1",
    })
    return env


def engine_actions(*, flash_installed: bool | None = None, acestep_installed: bool | None = None) -> list[dict]:
    if flash_installed is None:
        flash_installed = find_flash_exe() is not None
    if acestep_installed is None:
        acestep_installed = find_acestep_root() is not None
    actions = []
    if acestep_installed:
        actions.append({"id": "start", "label": "Start ACE-Step"})
    actions.append({"id": "setup", "label": "Set up ACE-Step"})
    if flash_installed:
        actions.append({"id": "switch_flash", "label": "Switch to Flash"})
    elif active_engine_id() == "flash":
        actions.append({"id": "setup", "label": "Set up ACE-Step"})
    return actions


def log_tail(name: str, limit: int = 40) -> str:
    path = LOG_DIR / name
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - 24000))
            data = handle.read()
    except OSError:
        return ""
    text = data.decode("utf-8", "replace").replace("\r", "\n")
    lines = [line for line in text.splitlines() if line.strip()]
    return "\n".join(lines[-limit:])


def describe_engines() -> dict:
    root = find_acestep_root()
    flash = find_flash_exe()
    ace_port = None
    ace_ready = False
    for port in ACE_PORTS:
        if acestep_is_ready(port):
            ace_port, ace_ready = port, True
            break
    flash_url = flash_service_url()
    selected = active_engine_id()
    ace_error = ""
    flash_error = ""
    if not ace_ready:
        ace_error = "ACE-Step isn't running." if root else "ACE-Step isn't set up yet."
    if not flash_url:
        flash_error = "ACE Music Flash isn't running." if flash else "ACE Music Flash isn't installed. Sonora will not download it."
    suggestion = ""
    if selected == "acestep" and not ace_ready and flash_url:
        suggestion = "Flash is already running on this PC. Sonora can switch to it."
    elif selected == "acestep" and not root and flash:
        suggestion = "ACE-Step isn't installed. Flash is on this PC, so Sonora can start that instead."
    elif selected == "flash" and not flash and root:
        suggestion = "Flash isn't installed. ACE-Step is on this PC, so Sonora can start that instead."
    job = next((item for item in JOBS.values() if item.get("status") == "running"), None)
    return {
        "active": selected,
        "suggestion": suggestion,
        "job": _public_job(job) if job else None,
        "acestep": {
            "installed": root is not None,
            "root": str(root or ACE_DIR),
            "ready": ace_ready,
            "host": f"http://127.0.0.1:{ace_port}" if ace_port else "",
            "error": ace_error,
            "log": log_tail("ace-step.log"),
        },
        "flash": {
            "installed": flash is not None,
            "exe": str(flash or ""),
            "ready": bool(flash_url),
            "host": flash_url or "",
            "error": flash_error,
            "downloads": False,
            "log": log_tail("flash-service.log"),
        },
        "actions": engine_actions(flash_installed=flash is not None, acestep_installed=root is not None),
    }


def _public_job(job: dict | None) -> dict | None:
    if not job:
        return None
    return {
        "id": job.get("id"),
        "kind": job.get("kind"),
        "status": job.get("status"),
        "stage": job.get("stage"),
        "received": job.get("received", 0),
        "total": job.get("total", 0),
        "error": job.get("error", ""),
    }


def _spawn(engine: str, command: list[str], *, cwd: Path, env: dict[str, str], log_name: str, port: int) -> subprocess.Popen:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOG_DIR / log_name
    log = log_path.open("ab", buffering=0)
    log.write(f"\n--- Sonora starting {engine} {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n".encode())
    log.write((" ".join(command) + "\n").encode("utf-8", "replace"))
    process = subprocess.Popen(
        command,
        cwd=cwd,
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    _PROCESSES[engine] = process
    remember_process(engine, process.pid, port, owned=True)
    return process


def _pid_alive(pid: int) -> bool:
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


def _owned_start_in_progress(engine: str) -> bool:
    record = _read_pids().get(engine)
    return isinstance(record, dict) and bool(record.get("owned")) and _pid_alive(int(record.get("pid") or 0))


def start_acestep() -> dict:
    """Start the ACE-Step API if it is installed. Reuse it when a port is already healthy."""
    if _owned_start_in_progress("acestep"):
        return {"ok": True, "started": False, "message": "ACE-Step is already starting."}
    root = find_acestep_root()
    if root is None:
        raise EngineError(
            "ACE-Step isn't set up yet.",
            409,
            code="engine_offline",
            actions=engine_actions(),
        )
    python = find_ace_python(root)
    if python is None:
        raise EngineError(
            f"ACE-Step is at {root}, but its Python runtime is missing. Set it up again or point Sonora at a complete folder.",
            409,
            code="engine_offline",
            actions=engine_actions(),
        )
    port, should_start = choose_acestep_port()
    host = f"http://127.0.0.1:{port}"
    write_settings({"acestep_host": host, "ace_root": str(root)})
    if not should_start:
        remember_process("acestep", 0, port, owned=False)
        return {"ok": True, "started": False, "host": host, "message": "ACE-Step is already running."}
    ACE_MODEL_DIR.mkdir(parents=True, exist_ok=True)
    _spawn(
        "acestep",
        acestep_command(root, python, port),
        cwd=root,
        env=acestep_environment(),
        log_name="ace-step.log",
        port=port,
    )
    return {
        "ok": True,
        "started": True,
        "host": host,
        "message": "Starting ACE-Step. The first launch downloads the model weights from Hugging Face. Offload is on, and the language model is acestep-5Hz-lm-0.6B.",
    }


def flash_start_plan(exe: Path, *, models_ready: bool) -> list[list[str]]:
    """Commands for a Flash CLI the user already has. No download URL is included."""
    plan = []
    if not models_ready:
        plan.append([str(exe), "setup"])
        plan.append([str(exe), "download", "--models", str(MODEL_DIR)])
    work = USER_DATA_DIR / "flash-sessions"
    plan.append([str(exe), "service", "start", "--models", str(MODEL_DIR), "--out", str(work), "--staged"])
    return plan


def start_flash() -> dict:
    """Start Flash only when acemusic.exe is already on disk."""
    if _owned_start_in_progress("flash"):
        return {"ok": True, "started": False, "message": "ACE Music Flash is already starting."}
    existing = flash_service_url()
    if existing:
        write_settings({"engine": "flash", "flash_host": existing})
        return {"ok": True, "started": False, "host": existing, "message": "ACE Music Flash is already running."}
    exe = find_flash_exe()
    if exe is None:
        raise EngineError(
            "ACE Music Flash isn't installed. Sonora will not download it. Install the official CLI yourself, or set up ACE-Step.",
            409,
            code="engine_offline",
            actions=engine_actions(flash_installed=False),
        )
    from start_sonora import flash_models_ready

    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    (USER_DATA_DIR / "flash-sessions").mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.setdefault("ACEMUSIC_RUNTIME_DIR", str(USER_DATA_DIR / "ACE Music Flash Runtime"))
    env.setdefault("UV_CACHE_DIR", str(USER_DATA_DIR / "ace-music-cache"))
    plan = flash_start_plan(exe, models_ready=flash_models_ready())
    # The service command is long-running. Run the prep commands, then spawn the service.
    prep = plan[:-1]
    service = plan[-1]
    if prep:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with (LOG_DIR / "flash-service.log").open("ab", buffering=0) as log:
            for command in prep:
                log.write(("\n--- " + " ".join(command) + " ---\n").encode())
                completed = subprocess.run(command, cwd=exe.parent, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=3 * 60 * 60, check=False)
                if completed.returncode != 0:
                    raise EngineError("ACE Music Flash didn't finish preparing. The log is on the Generate page.", 502, code="engine_starting", actions=engine_actions())
    process = _spawn("flash", service, cwd=exe.parent, env=env, log_name="flash-service.log", port=23765)
    write_settings({"engine": "flash", "flash_exe": str(exe), "flash_host": "http://127.0.0.1:23765"})
    return {"ok": True, "started": True, "pid": process.pid, "message": "Starting the ACE Music Flash you already installed. Sonora did not download it."}


def download_official_package(destination: Path, progress, cancel=None) -> None:
    """Download the official package to a .part file and rename it only when complete.

    An existing .part file, or a final file left by an older interrupted download,
    is resumed with HTTP Range. Extraction must use the renamed file, never the part.
    """
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = _partial_path(destination)
    if destination.is_file() and not partial.is_file():
        os.replace(destination, partial)
    offset = partial.stat().st_size if partial.is_file() else 0
    headers = {"User-Agent": "Sonora-Studio"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
        _setup_log(f"Resuming the ACE-Step package from {format_bytes(offset)}.")
    else:
        _setup_log("Downloading the official ACE-Step package.")
    request = urllib.request.Request(ACE_PACKAGE_URL, headers=headers)
    try:
        response = urllib.request.urlopen(request, timeout=60)
    except urllib.error.HTTPError as error:
        total = _total_from_content_range(_header(error, "Content-Range"))
        if getattr(error, "code", 0) == 416 and offset and total and offset == total:
            os.replace(partial, destination)
            progress(offset, total)
            _setup_log(f"ACE-Step package already complete ({format_bytes(total)}).")
            return
        raise EngineError(f"Couldn't download ACE-Step from {ACE_PACKAGE_HOST}: {error}", 502) from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise EngineError(f"Couldn't download ACE-Step from {ACE_PACKAGE_HOST}: {error}", 502) from error
    with response:
        final = urllib.parse.urlparse(response.geturl())
        if final.scheme != "https" or (final.hostname or "").lower() != ACE_PACKAGE_HOST:
            raise EngineError("The ACE-Step download left the official files.acemusic.ai address. Sonora stopped.", 502)
        code = _response_code(response)
        if offset and code == 200:
            offset = 0
            _setup_log("The download server restarted the ACE-Step package from the beginning.")
        elif offset and code != 206:
            raise EngineError(f"The ACE-Step download could not resume (HTTP {code}). Sonora kept the partial file.", 502)
        total = _download_total(response, code, offset)
        if total > ACE_PACKAGE_MAX_BYTES:
            raise EngineError("The ACE-Step package was larger than expected. Sonora stopped.", 502)
        mode = "ab" if offset and code == 206 else "wb"
        received = offset if mode == "ab" else 0
        noted = -1
        stopped = False
        with partial.open(mode) as output:
            while True:
                if cancel is not None and cancel.is_set():
                    stopped = True
                    break
                chunk = response.read(1024 * 256)
                if not chunk:
                    break
                received += len(chunk)
                if received > ACE_PACKAGE_MAX_BYTES:
                    raise EngineError("The ACE-Step package grew past the expected size. Sonora stopped.", 502)
                output.write(chunk)
                if total and int(received * 20 / total) != noted:
                    noted = int(received * 20 / total)
                    _setup_log(f"ACE-Step package {format_bytes(received)} of {format_bytes(total)}.")
                progress(received, total)
        if total and received == total:
            os.replace(partial, destination)
            progress(received, total)
            _setup_log(f"ACE-Step package download finished ({format_bytes(received)}).")
            return
        if stopped:
            _setup_log(f"Download stopped at {format_bytes(received)}. It will resume next time.")
            raise SetupCancelled()
        if not total or received != total:
            _setup_log(f"Download incomplete at {format_bytes(received)}. The partial file was kept.")
            raise EngineError(
                "The ACE-Step download stopped before the full package arrived. Sonora kept the partial file and will resume it next time.",
                502,
            )


def extract_archive(archive: Path, destination: Path) -> None:
    if archive.name.endswith(".part") or not archive.is_file():
        raise EngineError("Sonora won't extract an unfinished ACE-Step download.", 500)
    destination.mkdir(parents=True, exist_ok=True)
    seven = shutil.which("7z") or shutil.which("7za")
    if seven:
        completed = subprocess.run([seven, "x", "-y", f"-o{destination}", str(archive)], capture_output=True, text=True, timeout=60 * 60, check=False)
        if completed.returncode != 0:
            raise EngineError(completed.stderr.strip()[-400:] or "7-Zip could not extract ACE-Step.", 500)
        return
    try:
        import py7zr
    except ImportError as error:
        raise EngineError("Sonora needs py7zr or 7-Zip to extract the official ACE-Step package.", 500) from error
    with py7zr.SevenZipFile(archive, mode="r") as bundle:
        bundle.extractall(path=destination)


def _normalize_extracted_root(destination: Path) -> Path:
    if is_acestep_root(destination):
        return destination
    for child in destination.iterdir():
        if child.is_dir() and is_acestep_root(child):
            return child
    raise EngineError("The official package extracted, but Sonora couldn't find acestep/api_server.py in it.", 500)


def _wait_for(work, on_tick) -> None:
    """Run work on this thread, or beside a tick callback so a window can repaint."""
    if on_tick is None:
        work()
        return
    errors: list[BaseException] = []

    def target() -> None:
        try:
            work()
        except BaseException as error:
            errors.append(error)

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    while thread.is_alive():
        on_tick()
        time.sleep(0.15)
    thread.join(timeout=1)
    if errors:
        raise errors[0]


def setup_acestep(job: dict, *, root: Path | None = None, cancel=None, on_tick=None) -> Path:
    if root is not None:
        if not is_acestep_root(root):
            raise EngineError("That folder doesn't look like ACE-Step. It needs acestep/api_server.py.", 400)
        write_settings({"ace_root": str(root)})
        job["stage"] = "Using the ACE-Step folder you chose."
        job["status"] = "succeeded"
        return root
    archive = USER_DATA_DIR / "downloads" / "ACE-Step-1.5.7z"
    job["stage"] = "Downloading the ACE-Step package"
    job["log"] = "ace-step-setup.log"
    job["received"] = 0
    job["total"] = 0

    def progress(received: int, total: int) -> None:
        job["received"] = received
        job["total"] = total
        job["stage"] = "Downloading the ACE-Step package"
        if on_tick is not None:
            on_tick()

    download_official_package(archive, progress, cancel=cancel)
    if cancel is not None and cancel.is_set():
        raise SetupCancelled()
    job["stage"] = "Extracting the ACE-Step package"
    job["received"] = 0
    job["total"] = 0
    _setup_log("Extracting the ACE-Step package.")
    if on_tick is not None:
        on_tick()
    staging = USER_DATA_DIR / "ACE-Step-1.5"

    def unpack() -> None:
        if staging.exists():
            shutil.rmtree(staging)
        extract_archive(archive, staging)

    _wait_for(unpack, on_tick)
    if cancel is not None and cancel.is_set():
        raise SetupCancelled()
    installed = _normalize_extracted_root(staging)
    write_settings({"ace_root": str(installed)})
    job["stage"] = "ACE-Step package is installed"
    job["status"] = "succeeded"
    _setup_log("ACE-Step package is installed. Model weights download when the engine starts.")
    return installed


def begin_job(kind: str, worker) -> dict:
    job = {"id": uuid.uuid4().hex, "kind": kind, "status": "running", "stage": "Starting…", "received": 0, "total": 0, "error": ""}
    JOBS[job["id"]] = job

    def run() -> None:
        try:
            worker(job)
            if job.get("status") == "running":
                job["status"] = "succeeded"
        except Exception as error:
            job["status"] = "failed"
            job["error"] = str(error)
            job["stage"] = str(error)

    threading.Thread(target=run, daemon=True).start()
    return job


def begin_setup(root: Path | None = None) -> dict:
    return begin_job("acestep-setup", lambda job: setup_acestep(job, root=root))


def begin_start(engine: str) -> dict:
    def worker(job: dict) -> None:
        if engine == "flash":
            job["stage"] = "Starting ACE Music Flash…"
            result = start_flash()
        else:
            job["stage"] = "Starting ACE-Step…"
            result = start_acestep()
        job["stage"] = result.get("message") or "Engine starting."
        job["status"] = "succeeded"

    return begin_job(f"{engine}-start", worker)


def autostart() -> None:
    """Start an engine that is already installed. Never downloads ACE-Step or Flash."""
    try:
        info = describe_engines()
    except Exception:
        return
    selected = info["active"]
    if info[selected]["ready"] or info[selected]["installed"]:
        if not info[selected]["ready"] and info[selected]["installed"]:
            begin_start(selected)
        return
    other = "flash" if selected == "acestep" else "acestep"
    if info[other]["ready"]:
        write_settings({"engine": other})
        return
    if info[other]["installed"]:
        write_settings({"engine": other})
        begin_start(other)


def prepare_for_generation() -> str:
    """Pick a reachable engine, or start one and tell the studio what to show."""
    info = describe_engines()
    selected = info["active"]
    other = "flash" if selected == "acestep" else "acestep"
    names = {"acestep": "ACE-Step", "flash": "ACE Music Flash"}
    if info[selected]["ready"]:
        return selected
    if info[other]["ready"]:
        write_settings({"engine": other})
        if other == "flash" and info["flash"]["host"]:
            write_settings({"flash_host": info["flash"]["host"]})
        if other == "acestep" and info["acestep"]["host"]:
            write_settings({"acestep_host": info["acestep"]["host"]})
        return other
    if info[selected]["installed"]:
        begin_start(selected)
        raise EngineError(
            f"{names[selected]} isn't running. Sonora is starting it. The log is on this page.",
            409,
            code="engine_starting",
            actions=info["actions"],
        )
    if info[other]["installed"]:
        write_settings({"engine": other})
        begin_start(other)
        raise EngineError(
            f"Switched to {names[other]} because {names[selected]} isn't set up. Sonora is starting it.",
            409,
            code="engine_fallback",
            actions=info["actions"],
        )
    running = next((job for job in JOBS.values() if job.get("kind") == "acestep-setup" and job.get("status") == "running"), None)
    job = running or begin_setup()
    raise EngineError(
        "ACE-Step isn't installed. Sonora is downloading the official package. The model weights stay on Hugging Face until ACE-Step starts.",
        409,
        code="engine_setup",
        actions=info["actions"],
    )
