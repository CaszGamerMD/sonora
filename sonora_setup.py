"""Read-only prerequisite checker for Sonora Studio."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from sonora_config import APP_DIR, FLASH_EXE, FLASH_INSTALL_DIR, LOG_DIR, MODEL_DIR, OUTPUT_DIR, USER_DATA_DIR

FLASH_PORTS = range(23765, 23785)
BRIDGE_PORTS = range(5174, 5200)
BRIDGE_VERSION = 16
LANGUAGE_MODELS = ("lm-int4", "lm-int8", "lm", "lm-fp8", "lm-mxfp8")


def result(name: str, status: str, details: str, *, required: bool = True) -> dict[str, Any]:
    return {"name": name, "status": status, "details": details, "required": required}


def get_json(url: str, timeout: float = 1.0) -> dict[str, Any] | None:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        return payload if isinstance(payload, dict) else None
    except (OSError, ValueError, urllib.error.URLError):
        return None


def directory_has_model_file(path: Path) -> bool:
    try:
        return path.is_dir() and any(file.is_file() and file.stat().st_size > 1024**2 for file in path.rglob("*"))
    except OSError:
        return False


def discover_disk_path(path: Path) -> Path:
    candidate = path
    while not candidate.exists() and candidate != candidate.parent:
        candidate = candidate.parent
    return candidate


def check_environment() -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    if getattr(sys, "frozen", False):
        app_files_ok = all((APP_DIR / name).is_file() for name in ("index.html", "app.js", "styles.css"))
    else:
        app_files_ok = (APP_DIR / "index.html").is_file() and (APP_DIR / "app_server.py").is_file()
    checks.append(result("Sonora application files", "ready" if app_files_ok else "missing", str(APP_DIR)))

    cli_ready = FLASH_EXE.is_file()
    cli_detail = str(FLASH_EXE)
    if cli_ready:
        try:
            completed = subprocess.run([str(FLASH_EXE), "--version"], capture_output=True, text=True, timeout=15, check=False)
            cli_detail = (completed.stdout or completed.stderr).strip() or cli_detail
            cli_ready = completed.returncode == 0
        except (OSError, subprocess.SubprocessError) as error:
            cli_ready = False
            cli_detail = f"{cli_detail} ({error})"
    checks.append(result("ACE Music Flash CLI (optional, not bundled)", "ready" if cli_ready else "not installed", cli_detail, required=False))

    shared_ready = all(directory_has_model_file(MODEL_DIR / name) for name in ("dit", "decoder"))
    language_ready = any(directory_has_model_file(MODEL_DIR / name) for name in LANGUAGE_MODELS)
    models_ready = shared_ready and language_ready
    found = [name for name in ("dit", "decoder", *LANGUAGE_MODELS) if directory_has_model_file(MODEL_DIR / name)]
    checks.append(result(
        "ACE Music Flash model weights (optional, not bundled)",
        "ready" if models_ready else "not installed",
        f"Found {', '.join(found) if found else 'no model folders'} under {MODEL_DIR}. Sonora does not download these.",
        required=False,
    ))

    disk_path = discover_disk_path(MODEL_DIR)
    try:
        free_gb = shutil.disk_usage(disk_path).free / 1024**3
        checks.append(result(
            "Model storage space",
            "ready" if free_gb >= 15 else "low",
            f"{free_gb:.1f} GB free at {disk_path}. Only needed if you choose to download an engine yourself.",
            required=False,
        ))
    except OSError as error:
        checks.append(result("Model storage space", "unknown", str(error)))

    for name, variable, default in (
        ("Inference environment space", "ACEMUSIC_RUNTIME_DIR", USER_DATA_DIR / "ACE Music Flash Runtime"),
        ("Download cache space", "UV_CACHE_DIR", USER_DATA_DIR / "ace-music-cache"),
    ):
        location = Path(os.environ.get(variable, str(default))).expanduser()
        try:
            free_gb = shutil.disk_usage(discover_disk_path(location)).free / 1024**3
            checks.append(result(
                name,
                "ready" if free_gb >= 10 else "low",
                f"{free_gb:.1f} GB free for {location}. Only used if you run ACE Music Flash yourself.",
                required=False,
            ))
        except OSError as error:
            checks.append(result(name, "unknown", str(error)))

    nvidia_smi = shutil.which("nvidia-smi")
    if nvidia_smi:
        try:
            gpu = subprocess.run([nvidia_smi, "--query-gpu=name,memory.total", "--format=csv,noheader"], capture_output=True, text=True, timeout=8, check=False)
            detail = gpu.stdout.strip() if gpu.returncode == 0 and gpu.stdout.strip() else (gpu.stderr.strip() or "NVIDIA GPU not detected")
            checks.append(result("NVIDIA GPU", "detected" if gpu.returncode == 0 and gpu.stdout.strip() else "not detected", detail, required=False))
        except (OSError, subprocess.SubprocessError) as error:
            checks.append(result("NVIDIA GPU", "unknown", str(error), required=False))
    else:
        checks.append(result("NVIDIA GPU", "not detected", "nvidia-smi is unavailable; check the ACE Music hardware requirements.", required=False))

    flash_host = None
    for port in FLASH_PORTS:
        identity = get_json(f"http://127.0.0.1:{port}/api/identity")
        if identity and identity.get("service") == "acemusic":
            flash_host = f"http://127.0.0.1:{port}"
            break
    if flash_host:
        info = get_json(f"{flash_host}/api/info")
        readiness = (info or {}).get("readiness", "unknown")
        status = "ready" if readiness == "ready" else "loading"
        details = f"{flash_host}; readiness={readiness}"
    else:
        status, details = "stopped", "No ACE Music Flash service responded on ports 23765–23784; Sonora starts it when launched."
    checks.append(result("Local ACE Music Flash service", status, details, required=False))

    bridge = None
    for port in BRIDGE_PORTS:
        candidate = get_json(f"http://127.0.0.1:{port}/api/status")
        if candidate and candidate.get("bridgeVersion"):
            bridge = candidate
            break
    if bridge is None:
        bridge_status, bridge_detail = "stopped", "No local Sonora bridge responded; the desktop launcher starts it."
    else:
        version = int(bridge.get("bridgeVersion", 0) or 0)
        bridge_status = "ready" if version >= BRIDGE_VERSION else "outdated"
        bridge_detail = f"Bridge version {version}; Sonora requires {BRIDGE_VERSION}."
    checks.append(result("Local Sonora bridge", bridge_status, bridge_detail, required=False))

    try:
        import importlib.util
        webview_found = importlib.util.find_spec("webview") is not None
    except (ImportError, ValueError):
        webview_found = False
    checks.append(result(
        "Python desktop wrapper (development only)",
        "ready" if webview_found else "missing",
        f"Python {sys.version.split()[0]} at {sys.executable}; the packaged app bundles its runtime.",
        required=False,
    ))

    required_ok = all(item["status"] == "ready" for item in checks if item["required"])
    return {
        "ready": required_ok,
        "paths": {
            "app": str(APP_DIR),
            "flashRuntime": str(FLASH_INSTALL_DIR),
            "models": str(MODEL_DIR),
            "songsAndSamples": str(OUTPUT_DIR),
            "logs": str(LOG_DIR),
        },
        "checks": checks,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Check whether this PC can open Sonora. Engines and stem weights are optional.")
    parser.add_argument("--json", action="store_true", help="Print machine-readable setup results.")
    args = parser.parse_args()
    report = check_environment()
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print("Sonora setup check (read-only; no services are started or stopped)\n")
        for item in report["checks"]:
            marker = "OK" if item["status"] in {"ready", "detected"} else "CHECK" if item["required"] else "INFO"
            print(f"[{marker}] {item['name']}: {item['details']}")
        print(f"\nRequired setup: {'ready' if report['ready'] else 'incomplete'}")
        print(f"Logs: {report['paths']['logs']}")
    return 0 if report["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
