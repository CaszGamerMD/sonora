"""Pluggable local music engines.

ACE-Step 1.5 is the default. ACE Music v1 Flash is optional and is never
downloaded by Sonora. Both engines are local HTTP services the user runs.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

from sonora_config import read_settings


class EngineError(Exception):
    def __init__(self, message: str, status: int = 502, *, actions: list | None = None, code: str = ""):
        super().__init__(message)
        self.status = status
        self.actions = actions or []
        self.code = code


def friendly_connection_message(target: str, error: BaseException) -> str:
    """Turn socket failures into a sentence a musician can act on."""
    text = str(error).casefold()
    refused = any(token in text for token in ("10061", "connection refused", "actively refused", "errno 111", "winerror 10061"))
    timed_out = "timed out" in text or "timeout" in text
    lowered = target.casefold()
    if "8001" in lowered or "acestep" in lowered:
        name = "ACE-Step"
    elif "2376" in lowered or "acemusic" in lowered or "flash" in lowered:
        name = "ACE Music Flash"
    else:
        name = "The music engine"
    if refused:
        return f"{name} isn't running."
    if timed_out:
        return f"{name} didn't answer in time."
    return f"Can't reach {name}."


@dataclass(frozen=True)
class EngineLimits:
    """Character budgets applied before a brief is sent to an engine."""

    caption_chars: int
    lyrics_chars: int
    combined_chars: int | None = None


FLASH_LIMITS = EngineLimits(caption_chars=4096, lyrics_chars=4096, combined_chars=4096)
# ACE-Step 1.5 takes the description and lyrics as separate fields. The old
# 75-character music-direction cap and 512-character caption cap belonged to
# the previous ACE-Step integration and are not reapplied here.
ACESTEP_LIMITS = EngineLimits(caption_chars=4096, lyrics_chars=10_000, combined_chars=None)

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def loopback_base_url(value: str, default: str) -> str:
    """Accept only a loopback HTTP(S) origin so the bridge cannot be pointed at the network."""
    raw = (value or "").strip() or default
    parsed = urllib.parse.urlsplit(raw)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or host not in LOOPBACK_HOSTS or not parsed.port:
        raise EngineError("Music engines must be an http://127.0.0.1 or localhost address with a port.", 400)
    return f"{parsed.scheme}://{parsed.netloc}".rstrip("/")


def active_engine_id() -> str:
    requested = os.environ.get("SONORA_ENGINE", "").strip().lower()
    if requested in {"acestep", "flash"}:
        return requested
    settings = read_settings()
    chosen = str(settings.get("engine", "")).strip().lower()
    if chosen in {"acestep", "flash"}:
        return chosen
    # Existing Flash installs recorded acceptance in config. A new install may
    # store a Flash path without that flag; that path is optional and is not
    # the default engine.
    if settings.get("flash_license_accepted") is True:
        return "flash"
    return "acestep"


def mix_balance_direction(value: str) -> str:
    return {
        "vocal-forward": "Lead vocal clear and upfront; tuck accompaniment slightly beneath",
        "balanced": "Keep lead vocal and accompaniment clear at similar levels",
        "music-forward": "Make accompaniment more prominent while keeping vocals clear",
    }.get(value, "Keep lead vocal and accompaniment clear at similar levels")


def fit_limits(caption: str, lyrics: str, limits: EngineLimits) -> tuple[str, str]:
    caption = caption.strip()
    lyrics = lyrics.strip()
    if limits.combined_chars:
        budget = limits.combined_chars
        if len(lyrics) >= budget:
            reserve = min(len(caption), 160)
            lyrics = lyrics[: max(0, budget - reserve)].rstrip()
        room = max(0, budget - len(lyrics))
        caption = caption[:room].rstrip(" ;,.") if room else ""
        return caption, lyrics
    return caption[: limits.caption_chars].rstrip(" ;,."), lyrics[: limits.lyrics_chars]


def build_music_caption(payload: dict, limits: EngineLimits) -> tuple[str, str]:
    """Build an engine prompt without the old per-field character caps."""
    vocals = str(payload.get("vocals", ""))
    vocal_preset = {
        "Instrumental": "instrumental, no vocals",
        "Duet": "male and female duet vocals",
        "Male vocals": "male lead vocals",
        "Female vocals": "female lead vocals",
    }.get(vocals, "")
    language = str(payload.get("vocalLanguage", "")).strip()
    vocal_character = ", ".join(
        part for part in (vocal_preset, str(payload.get("vocalDirection", "")).strip()) if part
    )
    fields = [
        ("Genre", payload.get("genre", "")),
        ("Mood", payload.get("mood", "")),
        ("Mix balance", mix_balance_direction(str(payload.get("vocalBalance", "balanced")))),
        ("Instruments and groove", payload.get("instrumentDirection", "")),
        ("Arrangement", payload.get("structureDirection", "")),
        ("Vocal character", vocal_character),
        ("Lyrics language", language),
        ("Music direction", payload.get("stylePrompt", "")),
    ]
    if payload.get("polishedCaption") and str(payload.get("stylePrompt", "")).strip():
        caption = str(payload.get("stylePrompt", "")).strip()
        if language and "lyrics language" not in caption.casefold():
            caption = f"{caption}; Lyrics language: {language}"
    else:
        caption = "; ".join(
            f"{label}: {str(value).strip()}" for label, value in fields if str(value or "").strip()
        )
    key_scale = str(payload.get("keyScale", "")).strip()
    meter = str(payload.get("timeSignature", "")).strip()
    if key_scale:
        caption = f"{caption}; Key: {key_scale}" if caption else f"Key: {key_scale}"
    if meter:
        shown = "6/8" if meter == "6" else f"{meter}/4"
        caption = f"{caption}; Time signature: {shown}" if caption else f"Time signature: {shown}"
    lyrics = str(payload.get("lyrics", ""))
    caption, lyrics = fit_limits(caption, lyrics, limits)
    if not caption.strip():
        caption, lyrics = fit_limits(
            f"{str(payload.get('genre') or 'Music').strip()}, {int(payload.get('bpm') or 96)} BPM",
            lyrics,
            limits,
        )
    return caption, lyrics


def request_json(url: str, payload: dict | list | None = None, *, timeout: int = 30, method: str | None = None):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    verb = method or ("POST" if data is not None else "GET")
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=verb)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read()
            content_type = response.headers.get("Content-Type", "")
    except urllib.error.HTTPError as error:
        detail = error.read(4096).decode("utf-8", "replace")
        try:
            parsed = json.loads(detail)
            detail = parsed.get("error") or parsed.get("message") or detail
        except (json.JSONDecodeError, AttributeError):
            pass
        raise EngineError(f"The music engine returned HTTP {error.code}: {detail}", 502) from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise EngineError(friendly_connection_message(url, error), 503) from error
    if "json" in content_type or body[:1] in (b"{", b"["):
        try:
            return json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise EngineError("The music engine returned a response Sonora could not read.", 502) from error
    return {"raw": body.decode("utf-8", "replace")}


def request_bytes(url: str, *, timeout: int = 300) -> tuple[bytes, str]:
    request = urllib.request.Request(url, headers={"Accept": "application/octet-stream, audio/*, */*"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read(), response.headers.get("Content-Type", "application/octet-stream")
    except urllib.error.HTTPError as error:
        raise EngineError(f"The music engine could not return audio (HTTP {error.code}).", 502) from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise EngineError(f"Couldn't download generated audio: {error}", 503) from error


@dataclass
class PollUpdate:
    status: str
    progress: float = 0.0
    stage: str = ""
    progress_text: str = ""
    error: str = ""
    audios: list[dict] = field(default_factory=list)


class AceStepEngine:
    id = "acestep"
    display_name = "ACE-Step 1.5"
    limits = ACESTEP_LIMITS

    def base_url(self) -> str:
        settings = read_settings()
        return loopback_base_url(
            os.environ.get("ACESTEP_HOST", "") or str(settings.get("acestep_host", "")),
            "http://127.0.0.1:8001",
        )

    def _models(self) -> list[str]:
        try:
            payload = request_json(f"{self.base_url()}/v1/models", timeout=5)
        except EngineError:
            return []
        models = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(models, dict):
            models = models.get("models") or models.get("data")
        names: list[str] = []
        if isinstance(models, list):
            for item in models:
                if isinstance(item, str):
                    names.append(item)
                elif isinstance(item, dict):
                    names.append(str(item.get("id") or item.get("name") or ""))
        return [name for name in names if name]

    def health(self) -> dict:
        url = self.base_url()
        try:
            probe = request_json(f"{url}/health", timeout=4)
        except EngineError as error:
            return {
                "ok": False,
                "engine": self.id,
                "engineName": self.display_name,
                "host": url,
                "error": str(error),
                "models": [],
            }
        models = self._models()
        ready = True
        if isinstance(probe, dict) and str(probe.get("status", "ok")).lower() in {"error", "failed", "loading"}:
            ready = False
        base_loaded = any("base" in name.lower() and "turbo" not in name.lower() for name in models)
        return {
            "ok": ready,
            "engine": self.id,
            "engineName": self.display_name,
            "host": url,
            "model": ", ".join(models) or "ACE-Step 1.5",
            "models": models,
            "supportsAnalysis": False,
            "supportsPolish": True,
            "supportsSampleReference": True,
            "supportsAdvancedTasks": base_loaded,
            "advancedTasks": ["extract", "lego", "complete"] if base_loaded else [],
            "error": "" if ready else "ACE-Step is running but not ready yet.",
        }

    def _model_name(self, brief: dict) -> str:
        task = str(brief.get("taskType") or "text2music")
        if task in {"extract", "lego", "complete"}:
            return str(brief.get("model") or "acestep-v15-base")
        settings = read_settings()
        return str(brief.get("model") or settings.get("acestep_model") or os.environ.get("ACESTEP_MODEL", "") or "acestep-v15-turbo")

    def start(self, brief: dict) -> dict:
        model = self._model_name(brief)
        turbo = "turbo" in model.lower()
        task = str(brief.get("taskType") or "text2music")
        payload: dict = {
            "prompt": brief["caption"],
            "lyrics": brief["lyrics"],
            "bpm": int(brief["bpm"]),
            "audio_format": "flac",
            "batch_size": int(brief["takeCount"]),
            "thinking": task in {"text2music", "lego", "complete"},
            "task_type": task,
            "model": model,
            "inference_steps": 8 if turbo else 32,
            "shift": 3.0 if turbo else 1.0,
            "guidance_scale": 1.0 if turbo else 7.0,
        }
        language = str(brief.get("vocalLanguage") or "").strip()
        if language:
            payload["vocal_language"] = language[:16]
        if brief.get("keyScale"):
            payload["key_scale"] = brief["keyScale"]
        if brief.get("timeSignature"):
            payload["time_signature"] = str(brief["timeSignature"])
        if brief.get("referenceAudio") and task == "text2music":
            payload["reference_audio_path"] = brief["referenceAudio"]
            payload["task_type"] = "cover"
        if brief.get("sourceAudio") and task in {"extract", "lego", "complete"}:
            payload["src_audio_path"] = brief["sourceAudio"]
            payload["instruction"] = brief.get("instruction") or ""
        response = request_json(f"{self.base_url()}/release_task", payload, timeout=90)
        data = response.get("data") if isinstance(response, dict) else None
        task_id = ""
        if isinstance(data, dict):
            task_id = str(data.get("task_id") or data.get("taskId") or "")
        elif isinstance(data, str):
            task_id = data
        if not task_id and isinstance(response, dict):
            task_id = str(response.get("task_id") or response.get("taskId") or "")
        if not task_id:
            raise EngineError("ACE-Step did not accept the song request.")
        return {"taskIds": [task_id], "model": model, "taskType": payload["task_type"]}

    def poll(self, remote: dict) -> PollUpdate:
        response = request_json(
            f"{self.base_url()}/query_result",
            {"task_id_list": remote.get("taskIds") or []},
            timeout=30,
        )
        rows = response.get("data") if isinstance(response, dict) else None
        if not isinstance(rows, list) or not rows:
            return PollUpdate(status="running", progress=0.05, stage="Queued", progress_text="Waiting for ACE-Step…")
        row = rows[0] if isinstance(rows[0], dict) else {}
        status_code = int(row.get("status", 0) or 0)
        if status_code == 2:
            return PollUpdate(status="failed", error=str(row.get("error") or "ACE-Step could not finish this song."))
        if status_code != 1:
            return PollUpdate(
                status="running",
                progress=0.45,
                stage="Composing",
                progress_text="ACE-Step is generating on this computer…",
            )
        result = row.get("result")
        if isinstance(result, str):
            try:
                result = json.loads(result)
            except json.JSONDecodeError:
                result = []
        if isinstance(result, dict):
            result = [result]
        audios = []
        for item in result or []:
            if not isinstance(item, dict):
                continue
            if int(item.get("status", 1) or 1) == 2:
                continue
            file_url = str(item.get("file") or "")
            if not file_url:
                continue
            if file_url.startswith("/"):
                file_url = f"{self.base_url()}{file_url}"
            data, content_type = request_bytes(file_url, timeout=300)
            if not data:
                continue
            metas = item.get("metas") if isinstance(item.get("metas"), dict) else {}
            audios.append({
                "data": data,
                "contentType": content_type if content_type.startswith("audio/") else "audio/flac",
                "duration": metas.get("duration"),
            })
        if not audios:
            return PollUpdate(status="failed", error="ACE-Step finished without returning audio.")
        return PollUpdate(status="succeeded", progress=1.0, stage="Ready", audios=audios)

    def cancel(self, remote: dict) -> None:
        # ACE-Step's public API has no documented cancel route. Local cancel
        # stops Sonora from saving the result; the server may still finish.
        return None

    def polish(self, payload: dict) -> dict:
        body = {
            "prompt": str(payload.get("caption") or payload.get("prompt") or ""),
            "lyrics": str(payload.get("lyrics") or ""),
            "param_obj": json.dumps({
                "bpm": payload.get("bpm"),
                "key_scale": payload.get("keyScale") or "",
                "time_signature": payload.get("timeSignature") or "",
                "language": payload.get("language") or payload.get("vocalLanguage") or "",
            }),
        }
        response = request_json(f"{self.base_url()}/format_input", body, timeout=120)
        data = response.get("data") if isinstance(response, dict) else None
        if not isinstance(data, dict):
            raise EngineError("ACE-Step did not return a polished brief.")
        return data


class FlashEngine:
    id = "flash"
    display_name = "ACE Music v1 Flash"
    limits = FLASH_LIMITS

    def base_url(self) -> str:
        settings = read_settings()
        return loopback_base_url(
            os.environ.get("ACEMUSIC_HOST", "") or str(settings.get("flash_host", "")),
            "http://127.0.0.1:23765",
        )

    def health(self) -> dict:
        url = self.base_url()
        try:
            identity = request_json(f"{url}/api/identity", timeout=4)
            if not isinstance(identity, dict) or identity.get("service") != "acemusic":
                raise EngineError(f"The service at {url} is not ACE Music.", 503)
            info = request_json(f"{url}/api/info", timeout=4)
        except EngineError as error:
            return {
                "ok": False,
                "engine": self.id,
                "engineName": self.display_name,
                "host": url,
                "error": str(error),
                "models": [],
            }
        ready = isinstance(info, dict) and info.get("readiness") == "ready"
        return {
            "ok": ready,
            "engine": self.id,
            "engineName": self.display_name,
            "host": url,
            "model": "ACE Music v1 Flash",
            "lmModel": info.get("flash_precision", "") if isinstance(info, dict) else "",
            "readiness": info.get("readiness", "unknown") if isinstance(info, dict) else "unknown",
            "models": ["ACE Music v1 Flash"],
            "supportsAnalysis": False,
            "supportsPolish": False,
            "supportsSampleReference": False,
            "supportsAdvancedTasks": False,
            "advancedTasks": [],
            "error": "" if ready else "ACE Music Flash is not ready yet.",
        }

    def start(self, brief: dict) -> dict:
        payload = {
            "caption": brief["caption"],
            "lyrics": brief["lyrics"],
            "bpm": int(brief["bpm"]),
            "batch": int(brief["takeCount"]),
            "music": True,
        }
        if brief.get("keyScale"):
            payload["keyscale"] = brief["keyScale"]
        if brief.get("timeSignature"):
            payload["timesignature"] = int(brief["timeSignature"])
        response = request_json(f"{self.base_url()}/api/sessions", payload, timeout=60)
        session_ids = response.get("batch") if isinstance(response, dict) and isinstance(response.get("batch"), list) else [response.get("id") if isinstance(response, dict) else None]
        session_ids = [str(session_id) for session_id in session_ids if session_id]
        if not session_ids:
            raise EngineError("ACE Music Flash did not accept the song request.")
        return {
            "sessions": session_ids,
            "sessionState": {
                session_id: {"seq": 0, "status": "queued", "duration": 0.0, "audioSeconds": 0.0, "stage": "Composing"}
                for session_id in session_ids
            },
        }

    def poll(self, remote: dict) -> PollUpdate:
        sessions = remote["sessions"]
        states = remote["sessionState"]
        for session_id in sessions:
            state = states[session_id]
            if state["status"] in {"created", "queued"}:
                session = request_json(f"{self.base_url()}/api/sessions/{session_id}", timeout=10)
                queued = str(session.get("status", state["status"]))
                state["status"] = queued
                if queued in {"created", "queued"}:
                    continue
            try:
                page = request_json(f"{self.base_url()}/api/sessions/{session_id}/events?since={state['seq']}", timeout=20)
            except EngineError as error:
                message = str(error).casefold()
                if "http 400" not in message or not ("os error 2" in message or "cannot find the file specified" in message):
                    raise
                session = request_json(f"{self.base_url()}/api/sessions/{session_id}", timeout=10)
                queued = str(session.get("status", state["status"]))
                if queued in {"created", "queued", "running"}:
                    state["status"] = queued
                    continue
                raise
            for event in page.get("events", []):
                state["seq"] = max(state["seq"], int(event.get("seq", state["seq"])))
                if event.get("event") == "metadata" and event.get("metadata", {}).get("duration"):
                    state["duration"] = float(event["metadata"]["duration"])
                elif event.get("event") == "audio":
                    sample_rate = int(event.get("sample_rate") or 48000)
                    state["audioSeconds"] = max(state["audioSeconds"], float(event.get("end", 0)) / sample_rate)
                elif event.get("event") == "lm_progress":
                    state["stage"] = str(event.get("stage", "Composing"))
                elif event.get("event") == "error":
                    state["error"] = str(event.get("message", "ACE Music Flash could not finish this song."))
            state["status"] = str(page.get("status", state["status"]))
            if state["status"] == "failed" and not state.get("error"):
                state["error"] = "ACE Music Flash could not finish this song."
        failed = next((states[sid] for sid in sessions if states[sid]["status"] in {"failed", "stopped"}), None)
        if failed:
            return PollUpdate(status="failed", error=failed.get("error") or "Generation was stopped before the song was complete.")
        if not all(states[sid]["status"] == "complete" for sid in sessions):
            progress = []
            for sid in sessions:
                state = states[sid]
                if state["status"] == "complete":
                    progress.append(1.0)
                elif state["duration"]:
                    progress.append(min(0.98, state["audioSeconds"] / state["duration"]))
                else:
                    progress.append(0.05 if state["status"] == "running" else 0.0)
            current = next((index for index, sid in enumerate(sessions) if states[sid]["status"] != "complete"), 0)
            stage = states[sessions[current]].get("stage", "Composing")
            percent = sum(progress) / max(len(progress), 1)
            return PollUpdate(
                status="running",
                progress=percent,
                stage=f"Take {current + 1} of {len(sessions)} · {stage}",
                progress_text=f"ACE Music Flash is generating take {current + 1} of {len(sessions)} locally…",
            )
        audios = []
        for session_id in sessions:
            data, content_type = request_bytes(f"{self.base_url()}/api/sessions/{session_id}/flac", timeout=300)
            if not data:
                raise EngineError("ACE Music Flash returned an empty audio file.")
            audios.append({
                "data": data,
                "contentType": content_type if str(content_type).startswith("audio/") else "audio/flac",
                "duration": states[session_id].get("duration"),
            })
        return PollUpdate(status="succeeded", progress=1.0, stage="Ready", audios=audios)

    def cancel(self, remote: dict) -> None:
        for session_id in remote.get("sessions") or []:
            for path in (f"/api/sessions/{session_id}/cancel", f"/api/sessions/{session_id}"):
                try:
                    request_json(f"{self.base_url()}{path}", {} if path.endswith("/cancel") else None, timeout=5, method="POST" if path.endswith("/cancel") else "DELETE")
                    break
                except EngineError:
                    continue

    def polish(self, payload: dict) -> dict:
        raise EngineError("ACE Music v1 Flash does not provide prompt polishing.", 501)


def get_engine(engine_id: str | None = None):
    chosen = engine_id or active_engine_id()
    if chosen == "flash":
        return FlashEngine()
    if chosen == "acestep":
        return AceStepEngine()
    raise EngineError(f"Unknown music engine {chosen!r}.", 400)


def engine_catalog() -> list[dict]:
    return [
        {
            "id": AceStepEngine.id,
            "name": AceStepEngine.display_name,
            "summary": "Default local engine. Install and run ACE-Step 1.5 yourself; Sonora does not bundle or download its weights.",
            "limits": {"captionChars": ACESTEP_LIMITS.caption_chars, "lyricsChars": ACESTEP_LIMITS.lyrics_chars, "combinedChars": ACESTEP_LIMITS.combined_chars},
        },
        {
            "id": FlashEngine.id,
            "name": FlashEngine.display_name,
            "summary": "Optional. Point Sonora at an ACE Music Flash service you installed. The installer never downloads it.",
            "limits": {"captionChars": FLASH_LIMITS.caption_chars, "lyricsChars": FLASH_LIMITS.lyrics_chars, "combinedChars": FLASH_LIMITS.combined_chars},
        },
    ]
