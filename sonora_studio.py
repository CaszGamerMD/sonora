"""Studio routes: generation, stems, mastering, metadata, and publishing."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.parse
import uuid
from pathlib import Path

import sonora_audio
import sonora_library
import sonora_publish
from sonora_audio import DEMUCS_NOTICE, STEM_MODELS
from sonora_config import USER_DATA_DIR, read_settings, write_settings
from sonora_engines import ACESTEP_LIMITS, EngineError, active_engine_id, build_music_caption, engine_catalog, get_engine

BRIDGE_VERSION = 17
_STATUS_LOCK = threading.Lock()
_STATUS_REFRESH_LOCK = threading.Lock()
_STATUS_STATE = {"cache": {}, "logged": False, "started": False}
_REQUEST_NOTES: set[str] = set()
ADVANCED_TASKS = {"extract", "lego", "complete"}
ACE_TRACKS = {
    "vocals", "backing_vocals", "drums", "bass", "guitar", "keyboard",
    "percussion", "strings", "synth", "fx", "brass", "woodwinds",
}
ISRC_PATTERN = re.compile(r"^[A-Z]{2}[A-Z0-9]{3}\d{7}$")


def write_response_body(handler, data: bytes) -> bool:
    """Write a response body. A client that already gave up is not a server failure."""
    try:
        handler.wfile.write(data)
        return True
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        return False


def starting_status() -> dict:
    """Answer before the first engine probe. This read does not touch the engine."""
    try:
        pending = bool(read_settings().get("pending_acestep_setup"))
    except (OSError, ValueError, TypeError):
        pending = False
    return {
        "bridgeVersion": BRIDGE_VERSION,
        "ok": False,
        "modelsInitialized": False,
        "lmInitialized": False,
        "engine": "",
        "engineName": "",
        "model": "",
        "lmModel": "",
        "readiness": "starting",
        "host": "",
        "models": [],
        "supportsAnalysis": False,
        "supportsPolish": False,
        "supportsSampleReference": False,
        "supportsAdvancedTasks": False,
        "advancedTasks": [],
        "limits": {
            "captionChars": ACESTEP_LIMITS.caption_chars,
            "lyricsChars": ACESTEP_LIMITS.lyrics_chars,
            "combinedChars": ACESTEP_LIMITS.combined_chars,
        },
        "stems": {"available": False, "models": list(STEM_MODELS), "device": "cpu", "notice": DEMUCS_NOTICE},
        "aethr": {"saved": False, "last4": ""},
        "error": "",
        "engines": [],
        "pendingAcestepSetup": pending,
        "actions": [],
        "suggestion": "",
        "job": None,
        "log": "",
    }


def ping_payload() -> dict:
    return {"ok": True, "service": "sonora", "bridgeVersion": BRIDGE_VERSION}


def cached_status() -> dict:
    """The last status snapshot. Never probes an engine, model, or port."""
    with _STATUS_LOCK:
        current = _STATUS_STATE["cache"]
    if not current:
        return starting_status()
    return current


def _timed(timings: list[tuple[str, float]] | None, name: str, fn):
    started = time.perf_counter()
    try:
        return fn()
    finally:
        if timings is not None:
            timings.append((name, time.perf_counter() - started))


def build_status_payload(timings: list[tuple[str, float]] | None = None) -> dict:
    """Collect engine, stem, and runtime details. Call this off the request thread."""
    engine = _timed(timings, "engine", get_engine)

    def read_health() -> dict:
        try:
            return engine.health()
        except EngineError as error:
            return {"ok": False, "error": str(error), "engine": engine.id, "engineName": engine.display_name, "models": []}

    health = _timed(timings, "health", read_health)
    limits = engine.limits

    def read_stems() -> dict:
        return {
            "available": sonora_audio.demucs_available(),
            "models": list(STEM_MODELS),
            "device": "cpu",
            "notice": DEMUCS_NOTICE,
        }

    payload = {
        "bridgeVersion": BRIDGE_VERSION,
        "ok": bool(health.get("ok")),
        "modelsInitialized": bool(health.get("ok")),
        "lmInitialized": bool(health.get("ok")),
        "engine": engine.id,
        "engineName": health.get("engineName") or engine.display_name,
        "model": health.get("model") or engine.display_name,
        "lmModel": health.get("lmModel", ""),
        "readiness": "ready" if health.get("ok") else "offline",
        "host": health.get("host", ""),
        "models": health.get("models") or [],
        "supportsAnalysis": bool(health.get("supportsAnalysis")),
        "supportsPolish": bool(health.get("supportsPolish")),
        "supportsSampleReference": bool(health.get("supportsSampleReference")),
        "supportsAdvancedTasks": bool(health.get("supportsAdvancedTasks")),
        "advancedTasks": health.get("advancedTasks") or [],
        "limits": {
            "captionChars": limits.caption_chars,
            "lyricsChars": limits.lyrics_chars,
            "combinedChars": limits.combined_chars,
        },
        "stems": _timed(timings, "stems", read_stems),
        "aethr": _timed(timings, "aethr", sonora_publish.aethr_key_status),
        "error": health.get("error") or "",
        "engines": _timed(timings, "catalog", engine_catalog),
        "pendingAcestepSetup": bool(_timed(timings, "settings", read_settings).get("pending_acestep_setup")),
    }
    try:
        import sonora_runtime

        runtime = _timed(timings, "runtime", sonora_runtime.describe_engines)
        selected = runtime.get(engine.id) if isinstance(runtime.get(engine.id), dict) else {}
        if not health.get("ok"):
            payload["error"] = selected.get("error") or "The music engine isn't running."
            payload["suggestion"] = runtime.get("suggestion") or ""
        payload["actions"] = runtime.get("actions") or []
        payload["job"] = runtime.get("job")
        payload["log"] = selected.get("log") or ""
        payload["runtime"] = {
            "acestep": {key: runtime.get("acestep", {}).get(key) for key in ("installed", "ready", "host", "error", "root")},
            "flash": {key: runtime.get("flash", {}).get(key) for key in ("installed", "ready", "host", "error", "exe", "downloads")},
        }
    except Exception:
        payload.setdefault("actions", [])
    return payload


def _log_status_timings(timings: list[tuple[str, float]], total: float, *, failed: str = "") -> None:
    slow = bool(failed) or total >= 1 or any(elapsed >= 0.5 for _, elapsed in timings)
    if _STATUS_STATE["logged"] and not slow:
        return
    _STATUS_STATE["logged"] = True
    detail = ", ".join(f"{name} {elapsed:.2f}s" for name, elapsed in timings) or "no phase finished"
    from sonora_instance import append_bridge_log
    if failed:
        append_bridge_log(f"Status refresh failed after {total:.2f}s ({detail}): {failed}")
        return
    append_bridge_log(f"Status refresh took {detail} (total {total:.2f}s).")


def refresh_status_cache() -> dict:
    """Rebuild the status snapshot away from the request thread."""
    timings: list[tuple[str, float]] = []
    started = time.perf_counter()
    try:
        payload = build_status_payload(timings)
    except Exception as error:
        import traceback
        _log_status_timings(timings, time.perf_counter() - started, failed=f"{type(error).__name__}: {error}\n{traceback.format_exc()}")
        return cached_status()
    if _STATUS_STATE.get("hold"):
        return cached_status()
    with _STATUS_LOCK:
        _STATUS_STATE["cache"] = payload
    _log_status_timings(timings, time.perf_counter() - started)
    return payload


def start_status_refresher() -> None:
    """Keep /api/status warm so a request never waits on the engine."""
    with _STATUS_REFRESH_LOCK:
        if _STATUS_STATE["started"]:
            return
        _STATUS_STATE["started"] = True

    def loop() -> None:
        while True:
            refresh_status_cache()
            time.sleep(2)

    threading.Thread(target=loop, name="sonora-status", daemon=True).start()


def note_bridge_request(path: str, elapsed: float) -> None:
    first = path not in _REQUEST_NOTES
    if first:
        _REQUEST_NOTES.add(path)
    if not first and elapsed < 0.25:
        return
    try:
        from sonora_instance import append_bridge_log
        append_bridge_log(f"{path} responded in {elapsed:.3f}s.")
    except Exception:
        return


def _bridge_error(message: str, status: int = 400):
    from app_server import BridgeError
    return BridgeError(message, status)


def _output_dir():
    from app_server import OUTPUT_DIR
    return OUTPUT_DIR


def _tasks():
    from app_server import TASKS
    return TASKS


def _stem_jobs():
    from app_server import STEM_JOBS
    return STEM_JOBS


def song_file(filename: str) -> Path:
    from app_server import OUTPUT_DIR
    safe = sonora_library.safe_audio_filename(urllib.parse.unquote(filename))
    if not safe:
        raise _bridge_error("Choose a song from your library.", 404)
    path = (OUTPUT_DIR / safe).resolve()
    try:
        path.relative_to(OUTPUT_DIR.resolve())
    except ValueError:
        raise _bridge_error("Choose a song from your library.", 404) from None
    if not path.is_file():
        raise _bridge_error("That song is no longer in your library.", 404)
    return path


def clean_metadata(payload: dict) -> dict:
    year = str(payload.get("year") or "").strip()
    if year and not re.fullmatch(r"\d{4}", year):
        raise _bridge_error("Year should be four digits, or left blank.", 400)
    isrc = str(payload.get("isrc") or "").strip().upper().replace("-", "")
    if isrc and not ISRC_PATTERN.fullmatch(isrc):
        raise _bridge_error("ISRC should look like CCXXXYYNNNNN, or be left blank.", 400)
    return {
        "title": str(payload.get("title") or "").strip()[:200],
        "artist": str(payload.get("artist") or "").strip()[:200],
        "album": str(payload.get("album") or "").strip()[:200],
        "genre": str(payload.get("genre") or "").strip()[:120],
        "year": year,
        "lyrics": str(payload.get("lyrics") or "")[:20_000],
        "isrc": isrc,
    }


def _instruction(task: str, track: str) -> str:
    if task == "extract":
        return f"Extract the {track} track from the audio:"
    if task == "lego":
        return f"Generate the {track} track based on the audio context:"
    return f"Complete the input track with {track}:"


class StudioMixin:
    def read_request_json(self, limit: int) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > limit:
            raise _bridge_error("The request is empty or too large.", 413)
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise _bridge_error(f"Invalid request: {error}", 400) from error
        if not isinstance(payload, dict):
            raise _bridge_error("Invalid request.", 400)
        return payload

    def status_payload(self) -> dict:
        return build_status_payload()

    def try_get(self, parsed) -> bool:
        path = parsed.path
        if path == "/api/library":
            try:
                self.send_json({"tracks": sonora_library.list_tracks(_output_dir()), "folder": str(_output_dir())})
            except OSError as error:
                self.send_json({"error": f"Couldn't read the Sonora music folder: {error}"}, 500)
            return True
        if path == "/api/ping":
            started = time.perf_counter()
            self.send_json(ping_payload())
            note_bridge_request(path, time.perf_counter() - started)
            return True
        if path == "/api/status":
            started = time.perf_counter()
            self.send_json(cached_status())
            note_bridge_request(path, time.perf_counter() - started)
            return True
        if path == "/api/engines":
            self.send_json({"active": active_engine_id(), "engines": engine_catalog()})
            return True
        if path == "/api/engines/status":
            import sonora_runtime
            self.send_json(sonora_runtime.describe_engines())
            return True
        if path == "/api/publish/platforms":
            self.send_json({"platforms": sonora_publish.PLATFORMS, "aethr": sonora_publish.aethr_key_status()})
            return True
        if path == "/api/stems/status":
            job_id = urllib.parse.parse_qs(parsed.query).get("job", [""])[0]
            job = _stem_jobs().get(job_id) if job_id else None
            self.send_json({
                "available": sonora_audio.demucs_available(),
                "notice": DEMUCS_NOTICE,
                "models": list(STEM_MODELS),
                "device": "cpu",
                "job": job,
            })
            return True
        if path == "/licenses/third-party":
            notice = Path(__file__).resolve().parent / "LICENSES" / "THIRD_PARTY.md"
            if not notice.is_file():
                self.send_error(404)
                return True
            body = notice.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/markdown; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            write_response_body(self, body)
            return True
        if path.startswith("/api/tasks/"):
            self.send_generation_task(urllib.parse.unquote(path.removeprefix("/api/tasks/")))
            return True
        if path.startswith("/api/songs/"):
            return self._song_get(urllib.parse.unquote(path.removeprefix("/api/songs/")))
        return False

    def _song_get(self, route: str) -> bool:
        if route.endswith("/stems.zip"):
            filename = route[: -len("/stems.zip")]
            try:
                path = song_file(filename)
            except Exception as error:
                self._send_known(error)
                return True
            folder = sonora_library.stems_dir(_output_dir(), path.name)
            if not folder.is_dir() or not any(folder.glob("*.wav")):
                self.send_json({"error": "Separate stems before exporting them."}, 404)
                return True
            temporary = Path(tempfile.mkstemp(prefix="sonora-stems-", suffix=".zip")[1])
            try:
                sonora_audio.zip_stems(folder, temporary)
                self.send_download(temporary, f"{path.stem}-stems.zip", "application/zip")
            finally:
                temporary.unlink(missing_ok=True)
            return True
        parts = route.split("/")
        if len(parts) == 2 and parts[1] in {"meta", "loudness", "stems", "cover"}:
            try:
                path = song_file(parts[0])
            except Exception as error:
                self._send_known(error)
                return True
            if parts[1] == "meta":
                sidecar = sonora_library.read_sidecar(_output_dir(), path.name)
                tags = sonora_library.embedded_tags(path)
                merged = {**tags, **{key: value for key, value in sidecar.items() if value not in (None, "")}}
                merged["title"] = sonora_library.display_title(_output_dir(), path)
                merged["filename"] = path.name
                merged["loudness"] = sidecar.get("loudness") or {}
                self.send_json(merged)
            elif parts[1] == "loudness":
                try:
                    self.send_json(sonora_audio.measure_loudness(path))
                except sonora_audio.AudioError as error:
                    self.send_json({"error": str(error)}, error.status)
            elif parts[1] == "stems":
                folder = sonora_library.stems_dir(_output_dir(), path.name)
                stems = []
                if folder.is_dir():
                    for stem in sorted(folder.glob("*.wav")):
                        stems.append({"name": stem.stem, "filename": stem.name, "size": stem.stat().st_size})
                self.send_json({"stems": stems, "model": sonora_library.read_sidecar(_output_dir(), path.name).get("stemModel", "")})
            else:
                cover = sonora_library.cover_path(_output_dir(), path.name)
                if not cover:
                    self.send_error(404)
                    return True
                self.send_download(cover, cover.name, "image/jpeg" if cover.suffix.lower() in {".jpg", ".jpeg"} else "image/png")
            return True
        if len(parts) == 3 and parts[1] == "stems":
            try:
                path = song_file(parts[0])
            except Exception as error:
                self._send_known(error)
                return True
            stem_name = parts[2]
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", stem_name):
                self.send_error(404)
                return True
            stem = sonora_library.stems_dir(_output_dir(), path.name) / f"{stem_name}.wav"
            if not stem.is_file():
                self.send_error(404)
                return True
            self.send_download(stem, stem.name, "audio/wav")
            return True
        return False

    def send_download(self, path: Path, filename: str, content_type: str) -> None:
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        write_response_body(self, body)

    def try_delete(self, route: str) -> bool:
        if not route.startswith("/api/audio/"):
            return False
        filename = urllib.parse.unquote(route.removeprefix("/api/audio/"))
        try:
            path = song_file(filename)
        except Exception as error:
            self._send_known(error)
            return True
        output = _output_dir()
        try:
            path.unlink(missing_ok=True)
            sonora_library.sidecar_path(output, path.name).unlink(missing_ok=True)
            cover = sonora_library.cover_path(output, path.name)
            if cover:
                cover.unlink(missing_ok=True)
            stem_folder = sonora_library.stems_dir(output, path.name)
            if stem_folder.is_dir():
                shutil.rmtree(stem_folder)
        except OSError as error:
            self.send_json({"error": f"Couldn't delete this song: {error}"}, 500)
            return True
        self.send_json({"ok": True})
        return True

    def try_post(self, route: str) -> bool:
        if route == "/api/generate":
            try:
                self.start_generation()
            except Exception as error:
                self._send_known(error)
            return True
        if route.startswith("/api/tasks/") and route.endswith("/cancel"):
            task_id = urllib.parse.unquote(route.removeprefix("/api/tasks/").removesuffix("/cancel"))
            try:
                self.cancel_generation(task_id)
            except Exception as error:
                self._send_known(error)
            return True
        handlers = {
            "/api/settings": self.save_engine_settings,
            "/api/polish": self.polish_brief,
            "/api/analyze": self.reject_analysis,
            "/api/songs/meta": self.save_metadata,
            "/api/songs/master": self.master_song,
            "/api/songs/stems": self.separate_song,
            "/api/songs/stems/mix": self.mix_song_stems,
            "/api/songs/stems/sample": self.stem_to_sample,
            "/api/songs/release": self.export_release,
            "/api/songs/video": self.export_video,
            "/api/songs/cover": self.import_cover,
            "/api/songs/cover/generate": self.generate_cover,
            "/api/publish": self.publish_song,
            "/api/publish/aethr-key": self.save_aethr_key,
            "/api/stems/install": self.install_stems,
            "/api/playback": self.playback_command,
            "/api/engines/acestep/setup": self.setup_acestep_engine,
            "/api/engines/acestep/start": self.start_acestep_engine,
            "/api/engines/flash/start": self.start_flash_engine,
            "/api/engines/use": self.use_engine,
        }
        handler = handlers.get(route)
        if handler is None:
            return False
        try:
            handler()
        except Exception as error:
            self._send_known(error)
        return True

    def _send_known(self, error: Exception) -> None:
        from app_server import BridgeError
        if isinstance(error, (BridgeError, EngineError, sonora_audio.AudioError, __import__("sonora_playback").PlaybackError)):
            body = {"error": str(error)}
            actions = getattr(error, "actions", None)
            if actions:
                body["actions"] = actions
            code = getattr(error, "code", "")
            if code:
                body["code"] = code
            self.send_json(body, getattr(error, "status", 500))
            return
        if isinstance(error, (OSError, ValueError, TypeError, RuntimeError, subprocess.SubprocessError)):
            self.send_json({"error": str(error)}, 500)
            return
        raise error

    def reject_analysis(self) -> None:
        self.send_json({"error": "Audio analysis is not available on the active engine."}, 501)

    def save_engine_settings(self) -> None:
        payload = self.read_request_json(8192)
        updates = {}
        engine = str(payload.get("engine") or "").strip().lower()
        if engine:
            if engine not in {"acestep", "flash"}:
                raise _bridge_error("Choose ACE-Step 1.5 or ACE Music Flash.", 400)
            updates["engine"] = engine
        if "acestepHost" in payload:
            from sonora_engines import loopback_base_url
            updates["acestep_host"] = loopback_base_url(str(payload.get("acestepHost") or ""), "http://127.0.0.1:8001")
        if "flashHost" in payload:
            from sonora_engines import loopback_base_url
            updates["flash_host"] = loopback_base_url(str(payload.get("flashHost") or ""), "http://127.0.0.1:23765")
        if "acestepModel" in payload:
            model = str(payload.get("acestepModel") or "").strip()
            if model and not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", model):
                raise _bridge_error("That model name is not valid.", 400)
            updates["acestep_model"] = model
        if updates:
            write_settings(updates)
        self.send_json({"ok": True, "active": active_engine_id(), "settings": {key: read_settings().get(key, "") for key in ("engine", "acestep_host", "flash_host", "acestep_model")}})

    def polish_brief(self) -> None:
        payload = self.read_request_json(64_000)
        engine = get_engine()
        if not engine.health().get("supportsPolish"):
            raise EngineError(f"{engine.display_name} does not polish prompts.", 501)
        data = engine.polish(payload)
        self.send_json({"caption": data.get("caption") or data.get("prompt") or "", "lyrics": data.get("lyrics") or "", "bpm": data.get("bpm"), "keyScale": data.get("key_scale") or "", "timeSignature": data.get("time_signature") or ""})

    def playback_command(self) -> None:
        import sonora_playback
        payload = self.read_request_json(64_000)
        try:
            self.send_json(sonora_playback.handle_command(payload))
        except sonora_playback.PlaybackError as error:
            self.send_json({"error": str(error)}, error.status)

    def setup_acestep_engine(self) -> None:
        import sonora_runtime
        payload = {}
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            payload = self.read_request_json(8192)
        root = None
        if payload.get("root"):
            root = Path(str(payload.get("root"))).expanduser()
        job = sonora_runtime.begin_setup(root)
        write_settings({"pending_acestep_setup": False})
        self.send_json({"ok": True, "job": sonora_runtime._public_job(job)}, 202)

    def start_acestep_engine(self) -> None:
        import sonora_runtime
        job = sonora_runtime.begin_start("acestep")
        self.send_json({"ok": True, "job": sonora_runtime._public_job(job)}, 202)

    def start_flash_engine(self) -> None:
        import sonora_runtime
        write_settings({"engine": "flash"})
        job = sonora_runtime.begin_start("flash")
        self.send_json({"ok": True, "job": sonora_runtime._public_job(job)}, 202)

    def use_engine(self) -> None:
        payload = self.read_request_json(4096)
        engine = str(payload.get("engine") or "").strip().lower()
        if engine not in {"acestep", "flash"}:
            raise _bridge_error("Choose ACE-Step or ACE Music Flash.", 400)
        write_settings({"engine": engine})
        self.send_json({"ok": True, "engine": engine})

    def start_generation(self) -> None:
        from app_server import MAX_BODY_BYTES, BridgeError, sample_path_for_id
        from sonora_runtime import prepare_for_generation
        payload = self.read_request_json(MAX_BODY_BYTES)
        engine = get_engine()
        try:
            healthy = bool(engine.health().get("ok"))
        except Exception:
            healthy = False
        if not healthy:
            engine = get_engine(prepare_for_generation())
        title = str(payload.get("title", "Untitled song"))[:200].strip() or "Untitled song"
        vocals = str(payload.get("vocals", "Female vocals"))[:40].strip()
        time_signature = str(payload.get("timeSignature", ""))[:8].strip()
        if time_signature and time_signature not in {"2", "3", "4", "6"}:
            raise BridgeError("Choose a supported meter: 2/4, 3/4, 4/4, or 6/8.", 400)
        lyrics = str(payload.get("lyrics", ""))
        if not lyrics.strip() and vocals != "Instrumental" and str(payload.get("taskType") or "text2music") == "text2music":
            raise BridgeError("Add some lyrics, or select Instrumental vocals.", 400)
        task_type = str(payload.get("taskType") or "text2music")
        if task_type not in {"text2music", *ADVANCED_TASKS}:
            raise BridgeError("That generation task is not supported.", 400)
        if task_type in ADVANCED_TASKS:
            health = engine.health()
            if engine.id != "acestep" or not health.get("supportsAdvancedTasks"):
                raise BridgeError("Extract, Lego, and Complete need ACE-Step 1.5 base loaded in the local API. Turbo does not include them.", 409)
        track_name = str(payload.get("trackName") or "vocals").strip().lower().replace(" ", "_")
        if task_type in ADVANCED_TASKS and track_name not in ACE_TRACKS:
            raise BridgeError("Choose a supported track name for this ACE-Step task.", 400)
        source_audio = ""
        if payload.get("sourceFilename"):
            source_audio = str(song_file(str(payload.get("sourceFilename"))))
        elif task_type in ADVANCED_TASKS:
            raise BridgeError("Choose a saved song to extract, extend, or complete.", 400)
        sample_paths = []
        sample_ids = payload.get("sampleIds") if isinstance(payload.get("sampleIds"), list) else []
        sample_ids = list(dict.fromkeys(str(sample_id)[:100] for sample_id in sample_ids))[:16]
        blend_raw = payload.get("sampleBlend") if isinstance(payload.get("sampleBlend"), dict) else {}
        if blend_raw.get("enabled"):
            for sample_id in sample_ids:
                sample_path = sample_path_for_id(sample_id)
                if not sample_path:
                    raise BridgeError("A selected sample is no longer in the library.", 400)
                sample_paths.append(sample_path)
            if not sample_paths:
                raise BridgeError("Select at least one sample before blending.", 400)
        reference = ""
        if payload.get("sampleReferenceEnabled") and sample_ids:
            sample_path = sample_path_for_id(sample_ids[0])
            if sample_path and engine.health().get("supportsSampleReference"):
                reference = str(sample_path)
        max_takes = 4 if engine.id == "acestep" else 2
        take_count = max(1, min(max_takes, int(payload.get("takeCount", 2))))
        bpm = max(30, min(300, int(payload.get("bpm", 96))))
        brief_fields = {
            **payload,
            "lyrics": lyrics,
            "title": title,
            "vocals": vocals,
            "timeSignature": time_signature,
            "bpm": bpm,
            "vocalLanguage": str(payload.get("vocalLanguage") or "").strip()[:16],
        }
        caption, fitted_lyrics = build_music_caption(brief_fields, engine.limits)
        mastering_raw = payload.get("mastering") if isinstance(payload.get("mastering"), dict) else {}
        remote = engine.start({
            "caption": caption,
            "lyrics": fitted_lyrics,
            "bpm": bpm,
            "takeCount": take_count,
            "keyScale": str(payload.get("keyScale") or "")[:40].strip(),
            "timeSignature": time_signature,
            "vocalLanguage": brief_fields["vocalLanguage"],
            "taskType": task_type,
            "sourceAudio": source_audio,
            "instruction": _instruction(task_type, track_name) if task_type in ADVANCED_TASKS else "",
            "referenceAudio": reference,
            "model": str(payload.get("model") or ""),
        })
        task_id = uuid.uuid4().hex
        _tasks()[task_id] = {
            "title": title,
            "engine": engine.id,
            "remote": remote,
            "mastering": {
                "enabled": bool(mastering_raw.get("enabled", False)),
                "preset": str(mastering_raw.get("preset", "balanced")),
                "intensity": max(0, min(100, int(mastering_raw.get("intensity", 60) or 0))),
            },
            "sampleBlend": {
                "enabled": bool(blend_raw.get("enabled", False)),
                "level": max(0, min(100, int(blend_raw.get("level", 25) or 0))),
                "mode": blend_raw.get("mode") if blend_raw.get("mode") in {"repeat", "once"} else "repeat",
                "beats": blend_raw.get("beats") if blend_raw.get("beats") in {1, 2, 4} else 4,
                "role": blend_raw.get("role") if blend_raw.get("role") in {"beat", "instrument"} else "beat",
            },
            "samplePaths": sample_paths,
            "bpm": bpm,
            "lyrics": fitted_lyrics,
            "genre": str(payload.get("genre") or "")[:160],
            "vocalLanguage": brief_fields["vocalLanguage"],
            "caption": caption,
            "created": time.time(),
            "cancelled": False,
        }
        self.send_json({"taskId": task_id, "status": "queued", "title": title, "engine": engine.id}, 202)

    def cancel_generation(self, task_id: str) -> None:
        task = _tasks().get(task_id)
        if not task:
            self.send_json({"error": "Generation task not found."}, 404)
            return
        task["cancelled"] = True
        try:
            get_engine(task.get("engine")).cancel(task.get("remote") or {})
        except EngineError:
            pass
        self.send_json({"ok": True, "status": "cancelled"})

    def send_generation_task(self, task_id: str) -> None:
        from app_server import OUTPUT_DIR, TASK_TIMEOUT_SECONDS, blend_sample_audio, master_audio, safe_song_name
        task = _tasks().get(task_id)
        if not task:
            self.send_json({"error": "Generation task not found."}, 404)
            return
        if task.get("cancelled"):
            _tasks().pop(task_id, None)
            self.send_json({"status": "cancelled", "error": "Generation cancelled. A take that already finished on the engine was not saved."})
            return
        if time.time() - task.get("created", time.time()) > TASK_TIMEOUT_SECONDS:
            _tasks().pop(task_id, None)
            self.send_json({"status": "failed", "error": "Song generation timed out. Check the local engine and try again."})
            return
        created: list[Path] = []
        try:
            update = get_engine(task.get("engine")).poll(task["remote"])
            if task.get("cancelled"):
                _tasks().pop(task_id, None)
                self.send_json({"status": "cancelled", "error": "Generation cancelled."})
                return
            if update.status == "running":
                self.send_json({"status": "running", "progress": update.progress, "stage": update.stage, "progressText": update.progress_text or update.stage})
                return
            if update.status != "succeeded":
                _tasks().pop(task_id, None)
                self.send_json({"status": "failed", "error": update.error or "The music engine could not finish this song."})
                return
            OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
            saved = []
            for index, audio in enumerate(update.audios, start=1):
                audio_bytes = audio["data"]
                content_type = audio.get("contentType") or "audio/flac"
                extension = ".wav" if "wav" in content_type else ".flac" if "flac" in content_type else ".flac"
                if task.get("sampleBlend", {}).get("enabled"):
                    for sample_path in task.get("samplePaths", []):
                        audio_bytes = blend_sample_audio(
                            audio_bytes, Path(sample_path), task["sampleBlend"].get("level", 25),
                            task["sampleBlend"].get("mode", "repeat"), task.get("bpm", 96),
                            task["sampleBlend"].get("beats", 4), task["sampleBlend"].get("role", "beat"),
                        )
                    extension, content_type = ".wav", "audio/wav"
                if task.get("mastering", {}).get("enabled"):
                    audio_bytes = master_audio(audio_bytes, task["mastering"])
                    extension, content_type = ".wav", "audio/wav"
                take_suffix = f"-take-{index:02d}" if len(update.audios) > 1 else ""
                filename = f"{safe_song_name(task['title'])}{take_suffix}-{uuid.uuid4().hex[:8]}{extension}"
                output_path = OUTPUT_DIR / filename
                descriptor, temporary_name = tempfile.mkstemp(prefix=".sonora-", suffix=extension, dir=OUTPUT_DIR)
                os.close(descriptor)
                temporary = Path(temporary_name)
                try:
                    temporary.write_bytes(audio_bytes)
                    os.replace(temporary, output_path)
                finally:
                    temporary.unlink(missing_ok=True)
                created.append(output_path)
                sonora_library.write_sidecar(OUTPUT_DIR, filename, {
                    "title": task["title"] if len(update.audios) == 1 else f"{task['title']} (Take {index})",
                    "genre": task.get("genre") or "",
                    "lyrics": task.get("lyrics") or "",
                    "engine": task.get("engine") or "",
                    "bpm": task.get("bpm"),
                    "vocalLanguage": task.get("vocalLanguage") or "",
                })
                saved.append({
                    "audioUrl": f"/api/audio/{urllib.parse.quote(filename)}",
                    "downloadName": filename,
                    "contentType": content_type,
                    "duration": audio.get("duration"),
                    "take": index,
                    "title": task["title"] if len(update.audios) == 1 else f"{task['title']} (Take {index})",
                })
            first = saved[0]
            self.send_json({"status": "succeeded", **first, "tracks": saved, "mastered": bool(task.get("mastering", {}).get("enabled"))})
            _tasks().pop(task_id, None)
        except Exception as error:
            for output_path in created:
                output_path.unlink(missing_ok=True)
            _tasks().pop(task_id, None)
            self._send_known(error)

    def save_metadata(self) -> None:
        payload = self.read_request_json(64_000)
        path = song_file(str(payload.get("filename") or ""))
        meta = clean_metadata(payload)
        if not meta["title"]:
            meta["title"] = sonora_library.display_title(_output_dir(), path)
        sonora_library.write_sidecar(_output_dir(), path.name, meta)
        cover = sonora_library.cover_path(_output_dir(), path.name)
        try:
            sonora_audio.write_tags(path, meta, cover)
            tagged = True
        except sonora_audio.AudioError:
            tagged = False
        self.send_json({"ok": True, "filename": path.name, "title": meta["title"], "tagsWritten": tagged, **meta})

    def master_song(self) -> None:
        from app_server import safe_song_name
        payload = self.read_request_json(4096)
        path = song_file(str(payload.get("filename") or ""))
        audio, sample_rate = sonora_audio.read_audio(path)
        mastered, report = sonora_audio.apply_streaming_master(audio, sample_rate)
        if not payload.get("apply"):
            preview = _output_dir() / ".sonora" / "preview-master.wav"
            sonora_audio.write_wav(preview, mastered, sample_rate, subtype="PCM_24")
            self.send_json({"preview": True, **report, "filename": path.name, "previewReady": True})
            return
        output = _output_dir()
        filename = f"{safe_song_name(path.stem)}-master-{uuid.uuid4().hex[:8]}.wav"
        destination = output / filename
        sonora_audio.write_wav(destination, mastered, sample_rate, subtype="PCM_24")
        previous = sonora_library.read_sidecar(output, path.name)
        title = str(previous.get("title") or sonora_library.display_title(output, path))
        sonora_library.write_sidecar(output, filename, {
            **{key: previous.get(key) for key in ("artist", "album", "genre", "year", "lyrics", "isrc", "engine") if previous.get(key)},
            "title": f"{title} (Master)",
            "loudness": report,
            "masterOf": path.name,
        })
        self.send_json({"preview": False, "filename": filename, "title": f"{title} (Master)", **report})

    def separate_song(self) -> None:
        payload = self.read_request_json(4096)
        if not payload.get("confirmResearchWeights"):
            raise _bridge_error(DEMUCS_NOTICE, 409)
        if not sonora_audio.demucs_available():
            raise _bridge_error("The optional Demucs runtime is not installed. Install it from the Edit page first. " + DEMUCS_NOTICE, 409)
        path = song_file(str(payload.get("filename") or ""))
        model = str(payload.get("model") or "htdemucs")
        destination = sonora_library.stems_dir(_output_dir(), path.name)
        if destination.exists():
            shutil.rmtree(destination)
        produced = sonora_audio.separate_stems(path, destination, model)
        sonora_library.write_sidecar(_output_dir(), path.name, {"stemModel": model})
        self.send_json({"ok": True, "stems": [item.stem for item in produced], "device": "cpu", "model": model})

    def mix_song_stems(self) -> None:
        from app_server import safe_song_name
        payload = self.read_request_json(16_000)
        path = song_file(str(payload.get("filename") or ""))
        folder = sonora_library.stems_dir(_output_dir(), path.name)
        files = {stem.stem: stem for stem in folder.glob("*.wav")} if folder.is_dir() else {}
        settings = payload.get("stems") if isinstance(payload.get("stems"), list) else []
        cleaned = []
        for item in settings:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "")
            if name not in files:
                continue
            cleaned.append({
                "name": name,
                "gain": max(0, min(150, int(item.get("gain", 100) or 0))),
                "mute": bool(item.get("mute")),
                "solo": bool(item.get("solo")),
            })
        filename = f"{safe_song_name(path.stem)}-mix-{uuid.uuid4().hex[:8]}.wav"
        destination = _output_dir() / filename
        report = sonora_audio.mix_stems(files, cleaned, destination)
        previous = sonora_library.read_sidecar(_output_dir(), path.name)
        title = str(previous.get("title") or sonora_library.display_title(_output_dir(), path))
        sonora_library.write_sidecar(_output_dir(), filename, {
            "title": f"{title} (Mix)",
            "lyrics": previous.get("lyrics") or "",
            "artist": previous.get("artist") or "",
            "loudness": report,
            "mixOf": path.name,
        })
        self.send_json({"ok": True, "filename": filename, "title": f"{title} (Mix)", **report})

    def stem_to_sample(self) -> None:
        from app_server import reserve_unique_sample_path
        payload = self.read_request_json(4096)
        path = song_file(str(payload.get("filename") or ""))
        name = str(payload.get("stem") or "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", name):
            raise _bridge_error("Choose a stem from this song.", 400)
        source = sonora_library.stems_dir(_output_dir(), path.name) / f"{name}.wav"
        if not source.is_file():
            raise _bridge_error("That stem is not on disk.", 404)
        target = reserve_unique_sample_path(f"{path.stem}-{name}", ".wav")
        shutil.copyfile(source, target)
        self.send_json({"sample": {"id": target.stem, "name": target.stem, "filename": target.name, "size": target.stat().st_size}})

    def import_cover(self) -> None:
        from app_server import MAX_COVER_BYTES
        length = int(self.headers.get("Content-Length", "0"))
        filename = urllib.parse.unquote(self.headers.get("X-Song", ""))
        image_name = urllib.parse.unquote(self.headers.get("X-Filename", "cover.png"))
        if length <= 0 or length > MAX_COVER_BYTES:
            raise _bridge_error("Choose an image smaller than 20 MB.", 413)
        extension = Path(image_name).suffix.lower()
        if extension not in {".png", ".jpg", ".jpeg", ".webp"}:
            raise _bridge_error("Use a PNG, JPEG, or WebP image.", 415)
        path = song_file(filename)
        raw = self.rfile.read(length)
        folder = sonora_library.meta_dir(_output_dir()) / "covers"
        folder.mkdir(parents=True, exist_ok=True)
        stored = folder / f"{path.stem}{extension}"
        stored.write_bytes(raw)
        square = folder / f"{path.stem}-3000.jpg"
        try:
            sonora_audio.square_cover(stored, square, 3000)
            final = folder / f"{path.stem}.jpg"
            os.replace(square, final)
            if stored != final:
                stored.unlink(missing_ok=True)
            stored = final
        except sonora_audio.AudioError:
            pass
        sonora_library.write_sidecar(_output_dir(), path.name, {"cover": stored.name})
        self.send_json({"ok": True, "cover": stored.name})

    def generate_cover(self) -> None:
        payload = self.read_request_json(8000)
        path = song_file(str(payload.get("filename") or ""))
        prompt = str(payload.get("prompt") or path.stem)[:1000]
        command = os.environ.get("SONORA_COVER_COMMAND", "").strip()
        if not command:
            raise _bridge_error(
                "No cover generator is configured. Import an image, or set SONORA_COVER_COMMAND to a program that reads the prompt on stdin and prints an image path.",
                501,
            )
        completed = subprocess.run(
            command,
            input=prompt,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
            shell=True,
        )
        image = Path((completed.stdout or "").strip().splitlines()[-1] if completed.stdout.strip() else "")
        if completed.returncode != 0 or not image.is_file():
            raise _bridge_error(completed.stderr.strip()[-400:] or "The cover generator did not return an image.", 502)
        folder = sonora_library.meta_dir(_output_dir()) / "covers"
        folder.mkdir(parents=True, exist_ok=True)
        destination = folder / f"{path.stem}.jpg"
        sonora_audio.square_cover(image, destination, 3000)
        self.send_json({"ok": True, "cover": destination.name})

    def export_release(self) -> None:
        payload = self.read_request_json(4096)
        path = song_file(str(payload.get("filename") or ""))
        sidecar = sonora_library.read_sidecar(_output_dir(), path.name)
        tags = sonora_library.embedded_tags(path)
        meta = {**tags, **sidecar}
        meta["title"] = meta.get("title") or sonora_library.display_title(_output_dir(), path)
        package = sonora_audio.build_release_package(_output_dir(), path, meta)
        self.send_json({"ok": True, "package": str(package), "filename": package.name})

    def export_video(self) -> None:
        from app_server import safe_song_name
        payload = self.read_request_json(4096)
        path = song_file(str(payload.get("filename") or ""))
        mode = "waves" if payload.get("mode") == "waves" else "cover"
        cover = sonora_library.cover_path(_output_dir(), path.name)
        if mode == "cover" and cover is None:
            mode = "waves"
        destination = _output_dir() / "Releases" / f"{safe_song_name(path.stem)}.mp4"
        sonora_audio.render_video(path, cover, destination, mode=mode)
        self.send_json({"ok": True, "video": str(destination), "mode": mode})

    def publish_song(self) -> None:
        payload = self.read_request_json(4096)
        platform = str(payload.get("platform") or "aethr")
        filename = str(payload.get("filename") or "")
        package = None
        title = ""
        if filename:
            path = song_file(filename)
            title = sonora_library.display_title(_output_dir(), path)
            releases = _output_dir() / "Releases"
            candidate = releases / f"{path.stem}.zip"
            package = candidate if candidate.is_file() else None
            if package is None and releases.is_dir():
                zips = sorted(releases.glob("*.zip"), key=lambda item: item.stat().st_mtime, reverse=True)
                package = zips[0] if zips else None
        try:
            plan = sonora_publish.publish_plan(platform, package=package, song_title=title)
        except KeyError:
            raise _bridge_error("Choose AethrMusik, DistroKid, YouTube, SoundCloud, or Bandcamp.", 400) from None
        self.send_json(plan)

    def save_aethr_key(self) -> None:
        payload = self.read_request_json(4096)
        key = str(payload.get("apiKey") or "")
        if payload.get("probe") and key.strip():
            status = sonora_publish.probe_aethr(key.strip())
            sonora_publish.save_aethr_key(key)
            self.send_json({"saved": sonora_publish.aethr_key_status(), "probe": {key: value for key, value in status.items() if key != "tools"} | {"toolCount": len(status.get("tools") or [])}})
            return
        self.send_json(sonora_publish.save_aethr_key(key))

    def install_stems(self) -> None:
        payload = self.read_request_json(4096)
        if not payload.get("confirmResearchWeights"):
            raise _bridge_error(DEMUCS_NOTICE, 409)
        job_id = uuid.uuid4().hex
        job = {"id": job_id, "status": "running", "stage": "Creating a CPU stem runtime…", "error": ""}
        _stem_jobs()[job_id] = job

        def run() -> None:
            runtime = USER_DATA_DIR / "stems-runtime"
            try:
                launcher = sonora_audio.install_demucs_command()
                if not runtime.exists():
                    subprocess.run([*launcher, "-m", "venv", str(runtime)], check=True, timeout=180, capture_output=True, text=True)
                python = sonora_audio.demucs_python()
                if python is None:
                    raise RuntimeError("The stem runtime did not create a Python executable.")
                job["stage"] = "Installing the CPU build of PyTorch…"
                subprocess.run(
                    [str(python), "-m", "pip", "install", "--upgrade", "pip"],
                    check=True, timeout=600, capture_output=True, text=True,
                )
                subprocess.run(
                    [str(python), "-m", "pip", "install", "torch", "torchaudio", "--index-url", "https://download.pytorch.org/whl/cpu"],
                    check=True, timeout=60 * 60, capture_output=True, text=True,
                )
                job["stage"] = "Installing Demucs…"
                subprocess.run(
                    [str(python), "-m", "pip", "install", "demucs"],
                    check=True, timeout=60 * 60, capture_output=True, text=True,
                )
                job["status"] = "succeeded"
                job["stage"] = "Stem tools are installed and will run on CPU."
            except Exception as error:
                detail = error
                if isinstance(error, subprocess.CalledProcessError):
                    detail = (error.stderr or error.stdout or str(error))[-500:]
                job["status"] = "failed"
                job["error"] = str(detail)

        threading.Thread(target=run, daemon=True).start()
        self.send_json({"ok": True, "jobId": job_id, "notice": DEMUCS_NOTICE}, 202)
