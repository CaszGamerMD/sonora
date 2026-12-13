"""Per-user paths for Sonora and its external ACE Music Flash runtime.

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


def read_settings() -> dict:
    try:
        data = json.loads(_settings_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_settings(updates: dict) -> dict:
    """Merge keys into the per-user config without dropping settings Sonora does not edit."""
    current = read_settings()
    for key, value in updates.items():
        if value is None:
            current.pop(key, None)
        else:
            current[key] = value
    path = _settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(current, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)
    return current


_SETTINGS = read_settings()


def configured_path(name: str, default: Path, setting: str | None = None) -> Path:
    value = os.environ.get(name, "").strip()
    if not value and setting:
        value = str(_SETTINGS.get(setting, "")).strip()
    if not value:
        return default
    return Path(os.path.expandvars(value)).expanduser()


APP_DEFAULT = (
    Path(getattr(sys, "_MEIPASS"))
    if getattr(sys, "frozen", False) and getattr(sys, "_MEIPASS", None)
    else Path(os.path.abspath(__file__)).parent
)
USER_DATA_DEFAULT = _local_app_data() / "Sonora Studio"
APP_DIR = configured_path("SONORA_APP_DIR", APP_DEFAULT, "app_dir")
USER_DATA_DIR = configured_path("SONORA_USER_DATA_DIR", USER_DATA_DEFAULT, "user_data_dir")
FLASH_INSTALL_DIR = configured_path(
    "SONORA_FLASH_INSTALL_DIR",
    USER_DATA_DIR / "ACE Music Flash",
    "flash_install_dir",
)
FLASH_EXE = configured_path(
    "SONORA_FLASH_EXE",
    FLASH_INSTALL_DIR / "acemusic.exe",
    "flash_exe",
)
MODEL_DIR = configured_path(
    "SONORA_FLASH_MODELS_DIR",
    Path.home() / "AI" / "ACE-Music-Flash" / "models",
    "flash_models_dir",
)
OUTPUT_DIR = configured_path("SONORA_OUTPUT_DIR", Path.home() / "Music" / "Sonora", "output_dir")
LOG_DIR = configured_path("SONORA_LOG_DIR", USER_DATA_DIR / "logs", "log_dir")
ACE_DIR = configured_path("SONORA_ACE_ROOT", USER_DATA_DIR / "ACE-Step-1.5", "ace_root")
ACE_MODEL_DIR = configured_path(
    "SONORA_ACE_MODELS_DIR",
    Path.home() / "AI" / "ace-step-models",
    "ace_models_dir",
)
