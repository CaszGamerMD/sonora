"""Song titles, sidecars, and library listing that survive older saved files."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

AUDIO_EXTENSIONS = {".wav", ".mp3", ".flac", ".ogg", ".opus", ".aac", ".m4a"}
_TAKE_HASH = re.compile(r"(?:-take-\d{2})?-[0-9a-f]{8}$", re.IGNORECASE)
_TAKE_ONLY = re.compile(r"-take-\d{2}$", re.IGNORECASE)


def meta_dir(output_dir: Path) -> Path:
    return output_dir / ".sonora"


def sidecar_path(output_dir: Path, filename: str) -> Path:
    return meta_dir(output_dir) / "songs" / f"{filename}.json"


def cover_path(output_dir: Path, filename: str) -> Path | None:
    folder = meta_dir(output_dir) / "covers"
    stem = Path(filename).stem
    for extension in (".jpg", ".jpeg", ".png", ".webp"):
        candidate = folder / f"{stem}{extension}"
        if candidate.is_file():
            return candidate
    return None


def stems_dir(output_dir: Path, filename: str) -> Path:
    return output_dir / "Stems" / Path(filename).stem


def read_sidecar(output_dir: Path, filename: str) -> dict:
    path = sidecar_path(output_dir, filename)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_sidecar(output_dir: Path, filename: str, updates: dict) -> dict:
    current = read_sidecar(output_dir, filename)
    for key, value in updates.items():
        if value is None:
            current.pop(key, None)
        else:
            current[key] = value
    current["filename"] = filename
    path = sidecar_path(output_dir, filename)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(current, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)
    return current


def human_title_from_filename(filename: str) -> str:
    stem = Path(filename).stem
    stem = _TAKE_HASH.sub("", stem)
    stem = _TAKE_ONLY.sub("", stem)
    text = re.sub(r"\s+", " ", stem.replace("_", " ").replace("-", " ")).strip()
    return text or Path(filename).stem


def embedded_tags(path: Path) -> dict:
    try:
        from mutagen import File
    except ImportError:
        return {}
    try:
        audio = File(str(path), easy=True)
    except Exception:
        return {}
    if audio is None:
        return {}
    found = {}
    for key, target in (
        ("title", "title"),
        ("artist", "artist"),
        ("album", "album"),
        ("genre", "genre"),
        ("date", "year"),
        ("isrc", "isrc"),
    ):
        values = audio.get(key) or audio.get(target)
        if values:
            found[target] = str(values[0])
    lyrics = audio.get("lyrics")
    if lyrics:
        found["lyrics"] = str(lyrics[0])
    return found


def display_title(output_dir: Path, path: Path) -> str:
    sidecar = read_sidecar(output_dir, path.name)
    title = str(sidecar.get("title") or "").strip()
    if title:
        return title
    tags = embedded_tags(path)
    if tags.get("title"):
        return tags["title"]
    return human_title_from_filename(path.name)


def list_tracks(output_dir: Path) -> list[dict]:
    output_dir.mkdir(parents=True, exist_ok=True)
    tracks = []
    for audio_path in output_dir.iterdir():
        if not audio_path.is_file() or audio_path.suffix.lower() not in AUDIO_EXTENSIONS:
            continue
        if audio_path.name.startswith("."):
            continue
        stat = audio_path.stat()
        sidecar = read_sidecar(output_dir, audio_path.name)
        tags = embedded_tags(audio_path)
        title = str(sidecar.get("title") or tags.get("title") or "").strip() or human_title_from_filename(audio_path.name)
        tracks.append({
            "filename": audio_path.name,
            "title": title,
            "artist": str(sidecar.get("artist") or tags.get("artist") or ""),
            "album": str(sidecar.get("album") or tags.get("album") or ""),
            "modified": stat.st_mtime,
            "size": stat.st_size,
            "hasCover": cover_path(output_dir, audio_path.name) is not None,
            "hasStems": stems_dir(output_dir, audio_path.name).is_dir(),
        })
    tracks.sort(key=lambda track: track["modified"], reverse=True)
    return tracks


def safe_audio_filename(filename: str) -> str | None:
    if not filename or Path(filename).name != filename or "\\" in filename or "/" in filename:
        return None
    if Path(filename).suffix.lower() not in AUDIO_EXTENSIONS:
        return None
    return filename
