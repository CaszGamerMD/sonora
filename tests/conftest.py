"""Isolate Sonora settings and songs before any application module is imported."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

_ROOT = Path(tempfile.mkdtemp(prefix="sonora-tests-"))
os.environ["SONORA_OUTPUT_DIR"] = str(_ROOT / "Music")
os.environ["SONORA_USER_DATA_DIR"] = str(_ROOT / "user")
os.environ["SONORA_LOG_DIR"] = str(_ROOT / "logs")
os.environ["SONORA_ENGINE"] = "acestep"
os.environ["ACESTEP_HOST"] = "http://127.0.0.1:8001"
os.environ["LOCALAPPDATA"] = str(_ROOT / "localapp")
(_ROOT / "Music").mkdir(parents=True, exist_ok=True)
(_ROOT / "user").mkdir(parents=True, exist_ok=True)
