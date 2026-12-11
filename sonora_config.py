"""Per-user paths for Sonora and its external ACE-Step runtime.

Every location can be overridden with an environment variable so the same
launcher can work in development, portable installs, and a future installer.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def _local_app_data() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))


def _settings_path() -> Path:
    return _local_app_data() / "Sonora Studio" / "config.json"


def _load_settings() -> dict[str, str]:
    try:
        data = json.loads(_settings_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


_SETTINGS = _load_settings()


def configured_path(name: str, default: Path, setting: str | None = None) -> Path:
    value = os.environ.get(name, "").strip()
    if not value and setting:
        value = str(_SETTINGS.get(setting, "")).strip()
    if not value:
        return default
    return Path(os.path.expandvars(value)).expanduser()


def find_ace_python(root: Path) -> Path:
    """Find ACE-Step's venv or official Windows portable interpreter."""
    for relative in (
        Path(".venv/Scripts/python.exe"),
        Path("python_embedded/python.exe"),
        Path("python_embeded/python.exe"),
    ):
        candidate = root / relative
        if candidate.is_file():
            return candidate
    return root / ".venv" / "Scripts" / "python.exe"


APP_DEFAULT = (
    Path(getattr(sys, "_MEIPASS"))
    if getattr(sys, "frozen", False) and getattr(sys, "_MEIPASS", None)
    else Path(os.path.abspath(__file__)).parent
)
USER_DATA_DEFAULT = _local_app_data() / "Sonora Studio"
APP_DIR = configured_path("SONORA_APP_DIR", APP_DEFAULT, "app_dir")
USER_DATA_DIR = configured_path("SONORA_USER_DATA_DIR", USER_DATA_DEFAULT, "user_data_dir")
ACE_DIR = configured_path("SONORA_ACE_ROOT", Path.home() / "AI" / "ACE-Step-1.5", "ace_root")
MODEL_DIR = configured_path("SONORA_MODELS_DIR", Path.home() / "AI" / "ace-step-models", "models_dir")
OUTPUT_DIR = configured_path("SONORA_OUTPUT_DIR", Path.home() / "Music" / "Sonora", "output_dir")
LOG_DIR = configured_path("SONORA_LOG_DIR", USER_DATA_DIR / "logs", "log_dir")
ACE_PYTHON = configured_path("SONORA_ACE_PYTHON", find_ace_python(ACE_DIR), "ace_python")
