"""Read-only prerequisite checker used by the Sonora first-run installer."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from sonora_config import ACE_DIR, ACE_PYTHON, APP_DIR, LOG_DIR, MODEL_DIR, OUTPUT_DIR

API_URL = "http://127.0.0.1:8001"
BRIDGE_URL = "http://127.0.0.1:5174/api/status"
BRIDGE_VERSION = 14
REQUIRED_MODELS = (
    "Qwen3-Embedding-0.6B",
    "acestep-v15-turbo",
    "acestep-5Hz-lm-0.6B",
    "vae",
)


def result(name: str, status: str, details: str, *, required: bool = True) -> dict[str, Any]:
    return {"name": name, "status": status, "details": details, "required": required}


def get_json(url: str, timeout: float = 2.0) -> dict[str, Any] | None:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        return payload if isinstance(payload, dict) else None
    except (OSError, ValueError, urllib.error.URLError):
        return None


def directory_has_files(path: Path) -> bool:
    try:
        return path.is_dir() and next(path.iterdir(), None) is not None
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
    checks.append(result(
        "Sonora application files",
        "ready" if app_files_ok else "missing",
        str(APP_DIR),
    ))

    ace_source_ok = (ACE_DIR / "acestep" / "api_server.py").is_file()
    checks.append(result(
        "ACE-Step installation",
        "ready" if ace_source_ok else "missing",
        str(ACE_DIR),
    ))

    ace_python_ok = ACE_PYTHON.is_file()
    python_detail = str(ACE_PYTHON)
    if ace_python_ok:
        try:
            completed = subprocess.run(
                [str(ACE_PYTHON), "--version"], capture_output=True, text=True,
                timeout=10, check=False,
            )
            python_detail = (completed.stdout or completed.stderr).strip() or python_detail
            ace_python_ok = completed.returncode == 0
        except (OSError, subprocess.TimeoutExpired) as error:
            ace_python_ok = False
            python_detail = f"{python_detail} ({error})"
    checks.append(result(
        "ACE-Step Python runtime",
        "ready" if ace_python_ok else "missing",
        python_detail,
    ))

    present_models = [name for name in REQUIRED_MODELS if directory_has_files(MODEL_DIR / name)]
    missing_models = [name for name in REQUIRED_MODELS if name not in present_models]
    models_ready = not missing_models
    checks.append(result(
        "Required model files",
        "ready" if models_ready else "missing",
        f"Found {len(present_models)}/{len(REQUIRED_MODELS)} under {MODEL_DIR}"
        + (f"; missing: {', '.join(missing_models)}" if missing_models else ""),
    ))

    disk_path = discover_disk_path(MODEL_DIR)
    try:
        free_bytes = shutil.disk_usage(disk_path).free
        free_gb = free_bytes / (1024 ** 3)
        enough_space = free_gb >= 15
        checks.append(result(
            "Model storage space",
            "ready" if enough_space else "low",
            f"{free_gb:.1f} GB free at {disk_path}; allow at least 15 GB for the selected models and download staging.",
        ))
    except OSError as error:
        checks.append(result("Model storage space", "unknown", str(error)))

    nvidia_smi = shutil.which("nvidia-smi")
    if nvidia_smi:
        try:
            gpu = subprocess.run(
                [nvidia_smi, "--query-gpu=name,memory.total", "--format=csv,noheader"],
                capture_output=True, text=True, timeout=8, check=False,
            )
            gpu_detail = gpu.stdout.strip() if gpu.returncode == 0 and gpu.stdout.strip() else (gpu.stderr.strip() or "NVIDIA GPU not detected")
            checks.append(result("NVIDIA GPU", "detected" if gpu.returncode == 0 and gpu.stdout.strip() else "not detected", gpu_detail, required=False))
        except (OSError, subprocess.TimeoutExpired) as error:
            checks.append(result("NVIDIA GPU", "unknown", str(error), required=False))
    else:
        checks.append(result("NVIDIA GPU", "not detected", "nvidia-smi is unavailable; CPU or another supported backend may still be possible.", required=False))

    api = get_json(f"{API_URL}/health")
    api_data = (api or {}).get("data", {})
    api_ready = api_data.get("status") == "ok" and bool(api_data.get("models_initialized"))
    if api_ready:
        api_status, api_detail = "ready", f"{api_data.get('loaded_model', 'ACE-Step')} at {API_URL}"
    elif api:
        api_status, api_detail = "loading", f"ACE-Step is responding but models are not ready at {API_URL}"
    else:
        api_status, api_detail = "stopped", f"No local API response at {API_URL}; the launcher can start it."
    checks.append(result("Local ACE-Step service", api_status, api_detail, required=False))

    bridge = get_json(BRIDGE_URL)
    if bridge is None:
        bridge_status, bridge_detail = "stopped", "No local Sonora bridge response; the launcher can start it."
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
        "Python desktop wrapper (development launcher)",
        "ready" if webview_found else "missing",
        f"Python {sys.version.split()[0]} at {sys.executable}; the packaged app is intended to bundle this runtime.",
        required=False,
    ))

    required_ok = all(item["status"] == "ready" for item in checks if item["required"])
    return {
        "ready": required_ok,
        "paths": {
            "app": str(APP_DIR),
            "aceStep": str(ACE_DIR),
            "models": str(MODEL_DIR),
            "songsAndSamples": str(OUTPUT_DIR),
            "logs": str(LOG_DIR),
        },
        "checks": checks,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Check whether this PC is ready to run Sonora locally.")
    parser.add_argument("--json", action="store_true", help="Print machine-readable setup results.")
    args = parser.parse_args()
    report = check_environment()
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print("Sonora setup check (read-only; no services are started or stopped)\n")
        for item in report["checks"]:
            if item["status"] in {"ready", "detected"}:
                marker = "OK"
            else:
                marker = "CHECK" if item["required"] else "INFO"
            print(f"[{marker}] {item['name']}: {item['details']}")
        print(f"\nRequired setup: {'ready' if report['ready'] else 'incomplete'}")
        print(f"Logs: {report['paths']['logs']}")
    return 0 if report["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
