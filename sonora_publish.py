"""Release checklists and the AethrMusik publisher adapter.

Aethr's documented MCP server (https://aethrmusik.com/mcp) is for Aethr Create
(images, video, music generation, upscales) with a personal API key. As of
December 2026 it is not a documented track-upload or release API. The adapter
stores a user-supplied key locally, probes the tool list, and otherwise walks
the user through the upload page with a release package ready.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

from sonora_config import USER_DATA_DIR

AETHR_UPLOAD_URL = "https://aethrmusik.com/uploads"
AETHR_MCP_URL = "https://aethrmusik.com/mcp"
AETHR_HOME = "https://aethrmusik.com/"
UPLOAD_TOOL_HINTS = ("upload", "release", "publish", "track")

PLATFORMS = [
    {
        "id": "aethr",
        "name": "AethrMusik",
        "primary": True,
        "url": AETHR_UPLOAD_URL,
        "summary": "Primary target. Aethr streams lossless WAV and allows AI-assisted originals when you hold the rights.",
        "specs": [
            "Upload a WAV from your release package. Aethr streams lossless WAV.",
            "Sign in at aethrmusik.com/uploads. There is no documented public upload API.",
            "Use the metadata JSON for title, artist, and lyrics. Add cover.jpg if you exported one.",
            "Originals can be monetized. Mark covers as covers. Do not upload voice clones or uncleared samples.",
            "AI-assisted music is allowed when your use of the generator complies with that model's terms.",
        ],
    },
    {
        "id": "distrokid",
        "name": "DistroKid",
        "primary": False,
        "url": "https://distrokid.com/new/",
        "summary": "Store delivery. DistroKid wants a WAV or FLAC master, not the MP3.",
        "specs": [
            "Upload the 24-bit WAV or the FLAC from the release package.",
            "44.1 kHz is the usual store expectation. 48 kHz is often accepted and converted.",
            "Cover must be a square JPG, at least 3000×3000, RGB, with no URLs, logos, or contact info.",
            "Streaming loudness is normalized by stores. Sonora's master targets about -14 LUFS and -1 dBTP.",
            "Enter songwriter and performer credits. Leave ISRC blank if DistroKid should assign one.",
            "Disclose AI generation if the store asks. Requirements change; check the current DistroKid form.",
        ],
    },
    {
        "id": "youtube",
        "name": "YouTube",
        "primary": False,
        "url": "https://studio.youtube.com/",
        "summary": "Upload the MP4 visualizer or static-cover video.",
        "specs": [
            "Use the exported MP4. The LGPL FFmpeg build writes MPEG-4 video plus AAC audio.",
            "1920×1080 is a safe canvas. YouTube re-encodes on ingest.",
            "Put the song title and artist in the video title. Paste lyrics.txt into the description if you want them on the page.",
            "Set the altered or synthetic content disclosure when the video includes AI-generated audio or imagery.",
            "Thumbnail: export cover.jpg. YouTube thumbnails are 1280×720; a square cover still works if you pad it.",
        ],
    },
    {
        "id": "soundcloud",
        "name": "SoundCloud",
        "primary": False,
        "url": "https://soundcloud.com/upload",
        "summary": "WAV, FLAC, or 320 kbps MP3. The release package contains all three.",
        "specs": [
            "Prefer the WAV or FLAC. The 320 kbps MP3 is the fallback.",
            "Cover art at least 800×800; 3000×3000 from the package is better.",
            "Add genre, tags, and a description. SoundCloud does not require ISRC for a basic upload.",
            "Check the current AI-music policy before monetizing.",
        ],
    },
    {
        "id": "bandcamp",
        "name": "Bandcamp",
        "primary": False,
        "url": "https://bandcamp.com/login",
        "summary": "Bandcamp accepts WAV, FLAC, and MP3 and transcodes for buyers.",
        "specs": [
            "Upload the 24-bit WAV or FLAC as the master.",
            "Cover art at least 1400×1400, 3000×3000 preferred, square JPG or PNG.",
            "Paste lyrics from lyrics.txt. Credits and a per-track price are set on Bandcamp, not in the audio tags.",
            "Bandcamp's buyer download can include the formats you enable. The package's MP3 is optional.",
        ],
    },
]


def secrets_path() -> Path:
    return USER_DATA_DIR / "secrets.json"


def read_secrets() -> dict:
    try:
        data = json.loads(secrets_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_secrets(updates: dict) -> None:
    current = read_secrets()
    for key, value in updates.items():
        if value in (None, ""):
            current.pop(key, None)
        else:
            current[key] = value
    path = secrets_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(current, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def aethr_key_status() -> dict:
    key = str(read_secrets().get("aethr_api_key") or "")
    if not key:
        return {"saved": False, "last4": ""}
    return {"saved": True, "last4": key[-4:]}


def save_aethr_key(api_key: str) -> dict:
    write_secrets({"aethr_api_key": api_key.strip()})
    return aethr_key_status()


def _mcp_call(api_key: str, payload: dict, *, timeout: int = 20) -> dict:
    request = urllib.request.Request(
        AETHR_MCP_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read(256_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        detail = error.read(1024).decode("utf-8", "replace")
        raise RuntimeError(f"Aethr returned HTTP {error.code}: {detail[:300]}") from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise RuntimeError(f"Couldn't reach Aethr: {error}") from error
    for line in body.splitlines():
        line = line.strip()
        if line.startswith("data:"):
            line = line[5:].strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                continue
    try:
        return json.loads(body)
    except json.JSONDecodeError as error:
        raise RuntimeError("Aethr's MCP server returned a response Sonora could not read.") from error


def probe_aethr(api_key: str | None = None) -> dict:
    key = (api_key or str(read_secrets().get("aethr_api_key") or "")).strip()
    if not key:
        return {
            "ok": False,
            "canUpload": False,
            "mode": "manual",
            "uploadUrl": AETHR_UPLOAD_URL,
            "message": "Save an Aethr personal API key to check the MCP server. Upload still uses the website unless a release tool exists.",
            "tools": [],
        }
    try:
        _mcp_call(key, {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "Sonora Studio", "version": "1.1"},
            },
        })
        listed = _mcp_call(key, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    except RuntimeError as error:
        return {
            "ok": False,
            "canUpload": False,
            "mode": "manual",
            "uploadUrl": AETHR_UPLOAD_URL,
            "message": str(error),
            "tools": [],
        }
    tools = []
    result = listed.get("result") if isinstance(listed, dict) else None
    raw_tools = result.get("tools") if isinstance(result, dict) else None
    if isinstance(raw_tools, list):
        for tool in raw_tools:
            if isinstance(tool, dict) and tool.get("name"):
                tools.append(str(tool["name"]))
    upload_tools = [name for name in tools if any(hint in name.casefold() for hint in UPLOAD_TOOL_HINTS)]
    if upload_tools:
        return {
            "ok": True,
            "canUpload": True,
            "mode": "api",
            "uploadUrl": AETHR_UPLOAD_URL,
            "message": "Aethr listed a tool that may accept a release. Sonora does not send audio until that tool's schema is confirmed.",
            "tools": tools,
            "uploadTools": upload_tools,
        }
    return {
        "ok": True,
        "canUpload": False,
        "mode": "manual",
        "uploadUrl": AETHR_UPLOAD_URL,
        "message": "The Aethr key connected, and the MCP server did not list a track upload or release tool. Use the upload page with your release package.",
        "tools": tools,
    }


def publish_plan(platform_id: str, *, package: Path | None, song_title: str) -> dict:
    platform = next((item for item in PLATFORMS if item["id"] == platform_id), None)
    if platform is None:
        raise KeyError(platform_id)
    steps = list(platform["specs"])
    if package is not None:
        steps.insert(0, f"Your release package is ready at {package}.")
    else:
        steps.insert(0, "Export a release package first so the files are in one folder.")
    aethr = probe_aethr() if platform_id == "aethr" else None
    return {
        "platform": platform["id"],
        "name": platform["name"],
        "url": platform["url"],
        "mode": (aethr or {}).get("mode", "manual"),
        "canUpload": bool((aethr or {}).get("canUpload")),
        "message": (aethr or {}).get("message", platform["summary"]),
        "steps": steps,
        "package": str(package) if package else "",
        "title": song_title,
        "tools": (aethr or {}).get("tools", []),
    }
