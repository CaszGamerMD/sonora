"""Server routes and audio pipeline. Engines are mocked; nothing here calls a GPU."""

from __future__ import annotations

import http.client
import io
import json
import threading
import zipfile
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from sonora_engines import ACESTEP_LIMITS, FLASH_LIMITS, PollUpdate, build_music_caption, fit_limits
import sonora_audio
import sonora_library
import sonora_publish
import sonora_studio
from app_server import OUTPUT_DIR, SonoraHandler
from http.server import ThreadingHTTPServer


@pytest.fixture()
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), SonoraHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd
    httpd.shutdown()


def request(server, method, path, body=None, headers=None):
    connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=60)
    data = None if body is None else json.dumps(body).encode("utf-8")
    header_map = {}
    if body is not None:
        header_map["Content-Type"] = "application/json"
    if headers:
        header_map.update(headers)
    connection.request(method, path, body=data, headers=header_map)
    response = connection.getresponse()
    raw = response.read()
    connection.close()
    if not raw:
        return response.status, {}
    content_type = response.getheader("Content-Type", "")
    if "json" in content_type or raw[:1] in (b"{", b"["):
        return response.status, json.loads(raw.decode("utf-8"))
    return response.status, raw


def wav_bytes(seconds: float = 1.2, amplitude: float = 0.5, rate: int = 48000) -> bytes:
    time_axis = np.arange(int(seconds * rate)) / rate
    tone = (amplitude * np.sin(2 * np.pi * 440 * time_axis)).astype(np.float32)
    stereo = np.column_stack([tone, tone])
    buffer = io.BytesIO()
    sf.write(buffer, stereo, rate, format="WAV", subtype="PCM_16")
    return buffer.getvalue()


def write_song(name: str = "after-the-rain-ab12cd34.wav") -> Path:
    path = OUTPUT_DIR / name
    path.write_bytes(wav_bytes())
    return path


class FakeEngine:
    id = "acestep"
    display_name = "ACE-Step 1.5"
    limits = ACESTEP_LIMITS
    started = None
    cancelled = False

    def health(self):
        return {
            "ok": True,
            "engineName": self.display_name,
            "model": "acestep-v15-turbo",
            "models": ["acestep-v15-turbo"],
            "supportsPolish": True,
            "supportsSampleReference": True,
            "supportsAdvancedTasks": False,
            "supportsAnalysis": False,
            "host": "http://127.0.0.1:8001",
        }

    def start(self, brief):
        FakeEngine.started = brief
        return {"taskIds": ["task-1"]}

    def poll(self, remote):
        return PollUpdate(status="succeeded", progress=1, audios=[{"data": wav_bytes(), "contentType": "audio/wav", "duration": 1.2}])

    def cancel(self, remote):
        FakeEngine.cancelled = True

    def polish(self, payload):
        return {"caption": "A warmer chorus and a closer vocal.", "lyrics": payload.get("lyrics") or ""}


@pytest.fixture()
def fake_engine(monkeypatch):
    monkeypatch.setattr(sonora_studio, "get_engine", lambda engine_id=None: FakeEngine())
    return FakeEngine


def test_new_install_defaults_to_acestep_even_if_a_flash_path_is_saved(monkeypatch):
    monkeypatch.delenv("SONORA_ENGINE", raising=False)
    from sonora_config import write_settings
    write_settings({"engine": None, "flash_license_accepted": None, "flash_exe": "C:/optional/acemusic.exe"})
    from sonora_engines import active_engine_id
    assert active_engine_id() == "acestep"
    monkeypatch.setenv("SONORA_ENGINE", "acestep")


def test_caption_limits_are_engine_aware():
    direction = "glassy electric piano " * 20
    payload = {
        "genre": "Indie pop",
        "mood": "Dreamy",
        "vocalBalance": "balanced",
        "stylePrompt": direction,
        "vocalLanguage": "ja",
        "lyrics": "line\n" * 100,
        "bpm": 96,
        "vocals": "Female vocals",
    }
    acestep_caption, acestep_lyrics = build_music_caption(payload, ACESTEP_LIMITS)
    assert "glassy electric piano" in acestep_caption
    assert len(acestep_caption) > 75
    assert "Lyrics language: ja" in acestep_caption
    assert acestep_lyrics == ("line\n" * 100).strip()
    flash_caption, flash_lyrics = build_music_caption(payload, FLASH_LIMITS)
    assert len(flash_caption) + len(flash_lyrics) <= 4096
    short_caption, short_lyrics = fit_limits("direction " * 50, "lyric " * 20, FLASH_LIMITS)
    assert len(short_caption) + len(short_lyrics) <= 4096


def test_library_uses_titles_and_delete_keeps_other_songs(server):
    write_song("after-the-rain-take-01-ab12cd34.wav")
    named = write_song("city-lights-aa11bb22.wav")
    sonora_library.write_sidecar(OUTPUT_DIR, named.name, {"title": "City Lights", "artist": "North Room"})
    status, payload = request(server, "GET", "/api/library")
    assert status == 200
    titles = {item["filename"]: item["title"] for item in payload["tracks"]}
    assert titles[named.name] == "City Lights"
    assert titles["after-the-rain-take-01-ab12cd34.wav"] == "after the rain"
    status, deleted = request(server, "DELETE", f"/api/audio/{named.name}")
    assert status == 200 and deleted["ok"] is True
    assert not named.exists()
    status, payload = request(server, "GET", "/api/library")
    assert "after-the-rain-take-01-ab12cd34.wav" in {item["filename"] for item in payload["tracks"]}


def test_generation_sends_vocal_language_and_saves_a_title(server, fake_engine):
    status, queued = request(server, "POST", "/api/generate", {
        "title": "After the Rain",
        "lyrics": "[Chorus]\nColors come through",
        "genre": "Indie pop",
        "mood": "Hopeful",
        "vocals": "Female vocals",
        "vocalLanguage": "es",
        "stylePrompt": "A wide chorus with a round bass and air around the vocal.",
        "bpm": 96,
        "takeCount": 1,
        "sampleBlend": {"enabled": False},
        "mastering": {"enabled": False},
    })
    assert status == 202
    assert fake_engine.started["vocalLanguage"] == "es"
    assert "Lyrics language: es" in fake_engine.started["caption"]
    assert len(fake_engine.started["caption"]) > 75
    status, done = request(server, "GET", f"/api/tasks/{queued['taskId']}")
    assert status == 200 and done["status"] == "succeeded"
    assert done["title"] == "After the Rain"
    listed, library = request(server, "GET", "/api/library")
    assert listed == 200
    match = next(item for item in library["tracks"] if item["filename"] == done["downloadName"])
    assert match["title"] == "After the Rain"


def test_generation_cancel(server, fake_engine):
    status, queued = request(server, "POST", "/api/generate", {
        "title": "Hold",
        "lyrics": "wait",
        "vocals": "Female vocals",
        "bpm": 90,
        "takeCount": 1,
    })
    assert status == 202
    status, cancelled = request(server, "POST", f"/api/tasks/{queued['taskId']}/cancel", {})
    assert status == 200 and cancelled["status"] == "cancelled"
    status, follow = request(server, "GET", f"/api/tasks/{queued['taskId']}")
    assert follow["status"] == "cancelled"


def test_mp3_export_defaults_to_320(server, monkeypatch):
    source = write_song("export-me.wav")
    seen = {}

    def fake_run(command, **kwargs):
        seen["command"] = command
        Path(command[-1]).write_bytes(b"ID3-test-mp3")
        import subprocess
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(sonora_audio, "ffmpeg_executable", lambda: "ffmpeg")
    import app_server
    monkeypatch.setattr(app_server.subprocess, "run", fake_run)
    destination = OUTPUT_DIR / "outside.mp3"
    # The download route requires the destination's parent to exist and the file to be outside the source.
    parent = OUTPUT_DIR / "exports"
    parent.mkdir(exist_ok=True)
    destination = parent / "outside.mp3"
    status, payload = request(server, "POST", "/api/download", {"filename": source.name, "destination": str(destination)})
    assert status == 200, payload
    assert "320k" in seen["command"]
    assert "192k" not in seen["command"]
    assert destination.is_file()


def test_streaming_master_targets_lufs_and_true_peak(tmp_path):
    path = tmp_path / "tone.wav"
    path.write_bytes(wav_bytes(seconds=2.0, amplitude=0.8))
    before = sonora_audio.measure_loudness(path)
    audio, rate = sonora_audio.read_audio(path)
    mastered, report = sonora_audio.apply_streaming_master(audio, rate)
    assert before["integratedLufs"] > -14
    assert -16.5 <= report["afterLufs"] <= -12.5
    assert report["afterTruePeakDbtp"] <= -1.0
    assert report["targetLufs"] == -14.0


def test_metadata_roundtrip_and_release_package(tmp_path):
    ffmpeg = sonora_audio.ffmpeg_executable()
    if not Path(ffmpeg).is_file() and not __import__("shutil").which(ffmpeg):
        pytest.skip("ffmpeg is not available")
    source = OUTPUT_DIR / "release-source.wav"
    source.write_bytes(wav_bytes())
    meta = {
        "title": "Release Title",
        "artist": "North Room",
        "album": "First Light",
        "genre": "Indie pop",
        "year": "2026",
        "lyrics": "[Chorus]\nColors come through",
        "isrc": "USABC2612345",
    }
    sonora_library.write_sidecar(OUTPUT_DIR, source.name, meta)
    package = sonora_audio.build_release_package(OUTPUT_DIR, source, meta)
    with zipfile.ZipFile(package) as archive:
        names = set(archive.namelist())
    assert {"Release Title.wav", "Release Title.flac", "Release Title.mp3", "stems.zip", "lyrics.txt", "lyrics.lrc", "metadata.json"} <= names
    from mutagen.flac import FLAC
    # The package flac is inside the zip; extract and check tags.
    with zipfile.ZipFile(package) as archive:
        extracted = Path(archive.extract("Release Title.flac", path=tmp_path))
        document = json.loads(archive.read("metadata.json"))
        lyrics = archive.read("lyrics.lrc").decode("utf-8")
    tags = FLAC(extracted)
    assert tags["TITLE"] == ["Release Title"]
    assert tags["ARTIST"] == ["North Room"]
    assert tags["ISRC"] == ["USABC2612345"]
    assert document["title"] == "Release Title"
    assert "[00:" in lyrics


def test_publish_plan_is_manual_without_an_upload_api():
    plan = sonora_publish.publish_plan("aethr", package=None, song_title="After the Rain")
    assert plan["mode"] == "manual"
    assert plan["canUpload"] is False
    assert plan["url"] == "https://aethrmusik.com/uploads"
    names = {item["id"] for item in sonora_publish.PLATFORMS}
    assert {"aethr", "distrokid", "youtube", "soundcloud", "bandcamp"} <= names


def test_status_reports_engine_capabilities(server, fake_engine):
    sonora_studio.refresh_status_cache()
    status, payload = request(server, "GET", "/api/status")
    assert status == 200
    assert payload["bridgeVersion"] == 17
    assert payload["engine"] == "acestep"
    assert payload["supportsPolish"] is True
    assert payload["supportsAnalysis"] is False
    assert payload["limits"]["captionChars"] == 4096
    assert payload["stems"]["device"] == "cpu"
    assert "not licensed for redistribution" in payload["stems"]["notice"]


def test_advanced_task_requires_base_model(server, fake_engine):
    write_song("source-song.wav")
    status, payload = request(server, "POST", "/api/generate", {
        "title": "Stem",
        "lyrics": "",
        "vocals": "Instrumental",
        "bpm": 100,
        "takeCount": 1,
        "taskType": "extract",
        "trackName": "vocals",
        "sourceFilename": "source-song.wav",
    })
    assert status == 409
    assert "base" in payload["error"].lower()


def test_aethr_key_is_not_echoed(server, tmp_path):
    status, payload = request(server, "POST", "/api/publish/aethr-key", {"apiKey": "secret-key-1234"})
    assert status == 200
    assert payload["saved"] is True
    assert payload["last4"] == "1234"
    assert "secret-key-1234" not in json.dumps(payload)
    stored = json.loads((Path(sonora_publish.secrets_path())).read_text(encoding="utf-8"))
    assert stored["aethr_api_key"] == "secret-key-1234"
