"""Local-only bridge between the Sonora browser UI and ACE Music v1 Flash."""

from __future__ import annotations

import io
import json
import mimetypes
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from sonora_config import APP_DIR as ROOT, OUTPUT_DIR


def ffmpeg_executable() -> str:
    """Locate Sonora's separately replaceable FFmpeg runtime."""
    override = os.environ.get("SONORA_FFMPEG_DIR", "").strip()
    candidates = [Path(override) / "ffmpeg.exe"] if override else []
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent / "ffmpeg" / "ffmpeg.exe")
        candidates.append(Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)) / "ffmpeg" / "ffmpeg.exe")
    else:
        candidates.append(Path(__file__).resolve().parent / "third_party" / "ffmpeg-lgpl" / "binaries" / "ffmpeg.exe")
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    if getattr(sys, "frozen", False):
        raise FileNotFoundError("Sonora's local FFmpeg runtime is missing. Repair the installation or restore its ffmpeg folder.")
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()

HOST = "127.0.0.1"
PORT = int(os.environ.get("SONORA_PORT", "5174"))
FLASH_URL = os.environ.get("ACEMUSIC_HOST", "http://127.0.0.1:23765").rstrip("/")
SAMPLE_DIR = OUTPUT_DIR / "Samples"
TASKS: dict[str, dict] = {}
MAX_BODY_BYTES = 256_000
MAX_SAMPLE_BYTES = 50 * 1024 * 1024
MAX_CAPTION_CHARS = 512
REFERENCE_EXTENSIONS = {".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aac", ".opus"}
POLL_INTERVAL = 2
TASK_TIMEOUT_SECONDS = 30 * 60


class BridgeError(Exception):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


def api_request(path: str, *, payload: dict | None = None, timeout: int = 30):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        f"{FLASH_URL}{path}",
        data=data,
        headers={"Content-Type": "application/json", "Accept": "application/json"} if data is not None else {"Accept": "application/json"},
        method="POST" if data is not None else "GET",
    )
    try:
        return urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as error:
        detail = error.read(2048).decode("utf-8", "replace")
        try:
            detail = json.loads(detail).get("error", detail)
        except (json.JSONDecodeError, AttributeError):
            pass
        raise BridgeError(f"ACE Music Flash returned HTTP {error.code}: {detail}", 502) from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise BridgeError(f"Can't reach ACE Music Flash at {FLASH_URL}. Start the local studio launcher and try again.", 503) from error


def read_json_response(response) -> dict:
    with response:
        return json.loads(response.read().decode("utf-8"))


def safe_song_name(title: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "-", title.strip()).strip("-_")[:48]
    return cleaned or "sonora-song"


def safe_sample_name(title: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "-", Path(title).stem.strip()).strip("-_")[:48]
    return cleaned or "sample"


def reserve_unique_sample_path(title: str, extension: str) -> Path:
    SAMPLE_DIR.mkdir(parents=True, exist_ok=True)
    for _ in range(10):
        candidate = SAMPLE_DIR / f"{safe_sample_name(title)}-{uuid.uuid4().hex}{extension}"
        try:
            with candidate.open("xb"):
                pass
            return candidate
        except FileExistsError:
            continue
    raise OSError("Couldn't reserve a unique sample filename.")


def sample_path_for_id(sample_id: str) -> Path | None:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", sample_id):
        return None
    for path in SAMPLE_DIR.glob(f"{sample_id}.*"):
        if path.is_file() and path.suffix.lower() in REFERENCE_EXTENSIONS:
            return path
    return None


def mix_balance_direction(value: str) -> str:
    return {
        "vocal-forward": "Lead vocal clear and upfront; tuck accompaniment slightly beneath",
        "balanced": "Keep lead vocal and accompaniment clear at similar levels",
        "music-forward": "Make accompaniment more prominent while keeping vocals clear",
    }.get(value, "Keep lead vocal and accompaniment clear at similar levels")


def add_generation_directions(caption: str, balance: str, include_lyric_phrasing: bool) -> str:
    base = re.sub(r"(?i)(?:^|;\s*)Mix balance:\s*[^;]*", "", caption)
    base = re.sub(r"(?i)(?:^|;\s*)Lyric phrasing:\s*[^;]*", "", base).strip().rstrip(" ;,. ")
    directions = []
    if include_lyric_phrasing:
        directions.append("Lyric phrasing: Follow supplied line breaks and section order; don't merge or skip lines")
    directions.append(f"Mix balance: {mix_balance_direction(balance)}")
    suffix = "; ".join(directions)
    available = MAX_CAPTION_CHARS - len(suffix) - (2 if base else 0)
    concise = base[:available].rstrip(" ;,. ")
    return f"{concise}; {suffix}" if concise else suffix


def build_music_caption(payload: dict, vocal_preset: str) -> str:
    fields = [
        ("Genre", str(payload.get("genre", ""))[:50]),
        ("Mood", str(payload.get("mood", ""))[:35]),
        ("Mix balance", mix_balance_direction(str(payload.get("vocalBalance", "balanced")))),
        ("Instruments and groove", str(payload.get("instrumentDirection", ""))[:55]),
        ("Arrangement", str(payload.get("structureDirection", ""))[:50]),
        ("Vocal character", ", ".join(part for part in (vocal_preset, str(payload.get("vocalDirection", ""))[:55]) if part)),
        ("Music direction", str(payload.get("stylePrompt", ""))[:75]),
    ]
    return "; ".join(f"{label}: {value.strip()}" for label, value in fields if value and value.strip())[:MAX_CAPTION_CHARS].rstrip(" ;,.")


def blend_sample_audio(audio_bytes: bytes, sample_path: Path, level: int, mode: str, bpm: int = 96, beats_per_hit: int = 4, role: str = "beat") -> bytes:
    import numpy as np
    import soundfile as sf
    from scipy.signal import resample_poly
    from math import gcd

    source, sample_rate = sf.read(io.BytesIO(audio_bytes), dtype="float32", always_2d=True)
    if not len(source):
        raise ValueError("The generated song was empty.")
    ffmpeg = ffmpeg_executable()
    decoded = subprocess.run(
        [ffmpeg, "-v", "error", "-i", "pipe:0", "-t", "30", "-f", "wav", "-ac", "2", "-ar", str(sample_rate), "pipe:1"],
        input=sample_path.read_bytes(),
        capture_output=True,
        check=False,
        timeout=120,
    )
    if decoded.returncode != 0 or not decoded.stdout:
        raise ValueError("The sample audio could not be decoded for blending.")
    sample, decoded_rate = sf.read(io.BytesIO(decoded.stdout), dtype="float32", always_2d=True)
    if not len(sample):
        raise ValueError("The uploaded sample contains no audible audio.")
    if decoded_rate != sample_rate:
        factor = gcd(int(sample_rate), int(decoded_rate))
        sample = resample_poly(sample, sample_rate // factor, decoded_rate // factor, axis=0).astype(np.float32)
    if sample.shape[1] == 1 and source.shape[1] > 1:
        sample = np.repeat(sample, source.shape[1], axis=1)
    elif sample.shape[1] != source.shape[1]:
        sample = np.mean(sample, axis=1, keepdims=True).repeat(source.shape[1], axis=1)

    # Treat the uploaded recording as a one-shot, not a second continuous track.
    # Re-trigger at a deterministic grid derived from Sonora's requested tempo.
    bpm = max(30, min(300, int(bpm)))
    beats_per_hit = int(beats_per_hit)
    if beats_per_hit not in {1, 2, 4}:
        beats_per_hit = 4
    beat_samples = max(1, round(sample_rate * 60 / bpm))
    spacing = beat_samples * beats_per_hit
    minimum_gap = max(1, min(int(sample_rate * 0.18), spacing // 4))
    if role == "instrument":
        hit_limit = min(sample_rate * 8, max(1, spacing - minimum_gap))
    elif mode == "repeat":
        hit_limit = min(beat_samples, max(1, spacing - minimum_gap))
    else:
        hit_limit = beat_samples
    hit_length = min(len(sample), hit_limit, len(source))

    # If the upload is a longer field recording, choose its loudest short window
    # so the mix uses a sound event rather than laying the whole recording under
    # the song. Decode is capped at 30s above to keep this local operation bounded.
    frame_size = max(1, sample_rate // 100)
    frame_count = len(sample) // frame_size
    hit_start = 0
    if role != "instrument" and frame_count:
        frame_power = np.mean(
            np.square(sample[:frame_count * frame_size].reshape(frame_count, frame_size, sample.shape[1])),
            axis=(1, 2),
        )
        window_frames = max(1, min(frame_count, hit_length // frame_size))
        if window_frames < frame_count:
            rolling_energy = np.convolve(frame_power, np.ones(window_frames, dtype=np.float32), mode="valid")
            hit_start = int(np.argmax(rolling_energy)) * frame_size
        selected_first_frame = hit_start // frame_size
        selected_last_frame = min(frame_count, (hit_start + hit_length + frame_size - 1) // frame_size)
        selected_power = frame_power[selected_first_frame:selected_last_frame]
        if selected_power.size:
            peak_power = float(np.max(selected_power))
            noise_floor = float(np.percentile(selected_power, 20))
            threshold = max(noise_floor * 4.0, peak_power * 0.02)
            active_frames = np.flatnonzero(selected_power >= threshold)
            if active_frames.size:
                pre_roll = int(sample_rate * 0.02)
                hit_start = max(0, (selected_first_frame + int(active_frames[0])) * frame_size - pre_roll)
    hit_length = min(hit_length, len(sample) - hit_start)
    hit = sample[hit_start:hit_start + hit_length].copy()
    fade = min(int(sample_rate * 0.015), hit_length // 2)
    if fade:
        hit[:fade] *= np.linspace(0.0, 1.0, fade, endpoint=False, dtype=np.float32)[:, None]
        hit[-fade:] *= np.linspace(1.0, 0.0, fade, endpoint=False, dtype=np.float32)[:, None]

    source_rms = float(np.sqrt(np.mean(np.square(source))))
    sample_rms = float(np.sqrt(np.mean(np.square(hit))))
    overlay = np.zeros_like(source)
    if sample_rms > 1e-7 and level > 0:
        target_rms = source_rms if source_rms > 1e-7 else sample_rms
        sample_gain = min(8.0, target_rms / sample_rms) * (max(0, min(100, level)) / 100.0)
        hit *= sample_gain
        starts = range(0, len(source), spacing) if mode == "repeat" else (0,)
        for start in starts:
            count = min(hit_length, len(source) - start)
            overlay[start:start + count] += hit[:count]
        mixed = source + overlay
    else:
        mixed = source.copy()
    peak = float(np.max(np.abs(mixed)))
    if peak > 0.98:
        mixed *= 0.98 / peak
    output = io.BytesIO()
    sf.write(output, mixed, sample_rate, format="WAV", subtype="PCM_16")
    return output.getvalue()


def master_audio(audio_bytes: bytes, settings: dict) -> bytes:
    import numpy as np
    import soundfile as sf
    from scipy import signal

    audio, sample_rate = sf.read(io.BytesIO(audio_bytes), dtype="float32", always_2d=True)
    if not len(audio):
        raise ValueError("The audio file was empty.")
    preset = settings.get("preset", "balanced")
    intensity = max(0.0, min(1.0, settings.get("intensity", 60) / 100.0))
    if preset == "warm":
        bass_db, gain_db = 1.2, 0.5
    elif preset == "punchy":
        bass_db, gain_db = 0.8, 1.0
    elif preset == "vocal":
        bass_db, gain_db = -0.8, 0.3
    else:
        bass_db, gain_db = 0.0, 0.0
    if bass_db and sample_rate > 400:
        cutoff = min(150.0, sample_rate * 0.2)
        bass = signal.sosfilt(signal.butter(2, cutoff, btype="lowpass", fs=sample_rate, output="sos"), audio, axis=0)
        audio = audio + bass * ((10 ** (bass_db * intensity / 20)) - 1.0)
    audio *= 10 ** ((gain_db * intensity) / 20)
    peak = float(np.max(np.abs(audio)))
    if peak > 0.98:
        audio *= 0.98 / peak
    output = io.BytesIO()
    sf.write(output, audio, sample_rate, format="WAV", subtype="PCM_16")
    return output.getvalue()


class SonoraHandler(BaseHTTPRequestHandler):
    server_version = "SonoraLocal/1.0"

    def log_message(self, fmt: str, *args) -> None:
        print(f"[Sonora] {self.address_string()} {fmt % args}")

    def send_json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            # The browser may close its request after timing out while a song finishes.
            return

    def send_audio_path(self, audio_path: Path) -> None:
        if not audio_path.is_file():
            self.send_error(404)
            return
        filename = audio_path.name
        file_size = audio_path.stat().st_size
        range_header = self.headers.get("Range", "")
        byte_range = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
        start, end = 0, file_size - 1
        status = 200
        if range_header:
            if not byte_range or file_size == 0:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{file_size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            first, last = byte_range.groups()
            if first:
                start = int(first)
                end = min(int(last), file_size - 1) if last else file_size - 1
            elif last:
                start = max(0, file_size - int(last))
            else:
                start = file_size
            if start >= file_size or end < start:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{file_size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            status = 206
        content_length = end - start + 1 if file_size else 0
        self.send_response(status)
        self.send_header("Content-Type", mimetypes.guess_type(filename)[0] or "audio/mpeg")
        self.send_header("Content-Length", str(content_length))
        self.send_header("Accept-Ranges", "bytes")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
        self.send_header("Content-Disposition", f'inline; filename="{filename}"')
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        with audio_path.open("rb") as audio_file:
            audio_file.seek(start)
            remaining = content_length
            while remaining:
                chunk = audio_file.read(min(1024 * 1024, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def send_sample_list(self) -> None:
        SAMPLE_DIR.mkdir(parents=True, exist_ok=True)
        samples = []
        for path in SAMPLE_DIR.iterdir():
            if path.is_file() and path.suffix.lower() in REFERENCE_EXTENSIONS:
                stat = path.stat()
                samples.append({"id": path.stem, "name": path.stem, "filename": path.name, "modified": stat.st_mtime, "size": stat.st_size})
        samples.sort(key=lambda sample: sample["modified"], reverse=True)
        self.send_json({"samples": samples, "folder": str(SAMPLE_DIR)})

    def send_flash_task(self, task_id: str) -> None:
        task = TASKS.get(task_id)
        if not task:
            self.send_json({"error": "Generation task not found."}, 404)
            return
        if time.time() - task.get("created", time.time()) > TASK_TIMEOUT_SECONDS:
            TASKS.pop(task_id, None)
            self.send_json({"status": "failed", "error": "Song generation timed out. Check the local studio and try again."})
            return

        created_output_paths: list[Path] = []
        try:
            sessions = task["sessions"]
            states = task["sessionState"]
            for session_id in sessions:
                state = states[session_id]
                if state["status"] in {"created", "queued"}:
                    session = read_json_response(api_request(f"/api/sessions/{session_id}", timeout=10))
                    queued_status = str(session.get("status", state["status"]))
                    if queued_status in {"created", "queued"}:
                        state["status"] = queued_status
                        continue
                    state["status"] = queued_status

                try:
                    page = read_json_response(api_request(
                        f"/api/sessions/{session_id}/events?since={state['seq']}", timeout=20,
                    ))
                except BridgeError as error:
                    message = str(error).casefold()
                    if "http 400" not in message or not (
                        "os error 2" in message or "cannot find the file specified" in message
                    ):
                        raise
                    session = read_json_response(api_request(f"/api/sessions/{session_id}", timeout=10))
                    queued_status = str(session.get("status", state["status"]))
                    if queued_status in {"created", "queued", "running"}:
                        state["status"] = queued_status
                        continue
                    raise
                for event in page.get("events", []):
                    state["seq"] = max(state["seq"], int(event.get("seq", state["seq"])))
                    if event.get("event") == "metadata":
                        metadata = event.get("metadata", {})
                        if metadata.get("duration"):
                            state["duration"] = float(metadata["duration"])
                    elif event.get("event") == "audio":
                        sample_rate = int(event.get("sample_rate") or 48000)
                        state["audioSeconds"] = max(state["audioSeconds"], float(event.get("end", 0)) / sample_rate)
                    elif event.get("event") == "lm_progress":
                        state["stage"] = str(event.get("stage", "Composing"))
                    elif event.get("event") == "error":
                        state["error"] = str(event.get("message", "ACE Music Flash could not finish this song."))
                state["status"] = str(page.get("status", state["status"]))
                if state["status"] == "failed" and not state.get("error"):
                    state["error"] = "ACE Music Flash could not finish this song. Check the local engine log and try again."

            failed = next((states[sid] for sid in sessions if states[sid]["status"] in {"failed", "stopped"}), None)
            if failed:
                TASKS.pop(task_id, None)
                self.send_json({"status": "failed", "error": failed.get("error") or "Generation was stopped before the song was complete."})
                return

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
                self.send_json({
                    "status": "running",
                    "progress": percent,
                    "stage": f"Take {current + 1} of {len(sessions)} · {stage}",
                    "progressText": f"ACE Music Flash is generating take {current + 1} of {len(sessions)} locally…",
                })
                return

            saved_tracks = []
            OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
            for index, session_id in enumerate(sessions, start=1):
                with api_request(f"/api/sessions/{session_id}/flac", timeout=300) as audio_response:
                    audio_bytes = audio_response.read()
                    content_type = audio_response.headers.get("Content-Type", "audio/flac")
                if not audio_bytes:
                    raise BridgeError("ACE Music Flash returned an empty audio file.")
                extension = ".flac"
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
                take_suffix = f"-take-{index:02d}" if len(sessions) > 1 else ""
                filename = f"{safe_song_name(task['title'])}{take_suffix}-{uuid.uuid4().hex[:8]}{extension}"
                output_path = OUTPUT_DIR / filename
                temporary_output = None
                try:
                    temporary = tempfile.NamedTemporaryFile(prefix=".sonora-", suffix=extension, dir=OUTPUT_DIR, delete=False)
                    temporary_output = Path(temporary.name)
                    with temporary:
                        temporary.write(audio_bytes)
                    os.replace(temporary_output, output_path)
                    temporary_output = None
                finally:
                    if temporary_output is not None:
                        temporary_output.unlink(missing_ok=True)
                created_output_paths.append(output_path)
                saved_tracks.append({
                    "audioUrl": f"/api/audio/{urllib.parse.quote(filename)}",
                    "downloadName": filename,
                    "contentType": content_type,
                    "duration": states[session_id].get("duration"),
                    "take": index,
                })
            if not saved_tracks:
                raise BridgeError("ACE Music Flash finished, but returned no usable audio.")
            first_track = saved_tracks[0]
            self.send_json({"status": "succeeded", **first_track, "tracks": saved_tracks, "mastered": bool(task.get("mastering", {}).get("enabled"))})
            TASKS.pop(task_id, None)
        except BridgeError as error:
            for output_path in created_output_paths:
                output_path.unlink(missing_ok=True)
            TASKS.pop(task_id, None)
            self.send_json({"status": "failed", "error": str(error)}, error.status)
        except (OSError, ValueError, TypeError, RuntimeError, subprocess.SubprocessError, ImportError) as error:
            for output_path in created_output_paths:
                output_path.unlink(missing_ok=True)
            TASKS.pop(task_id, None)
            self.send_json({"status": "failed", "error": f"Couldn't retrieve the generated song: {error}"}, 502)

    def send_sample_waveform(self, sample_path: Path) -> None:
        try:
            import numpy as np

            decoded = subprocess.run(
                [ffmpeg_executable(), "-v", "error", "-i", str(sample_path), "-t", "30", "-ac", "1", "-ar", "2000", "-f", "f32le", "pipe:1"],
                capture_output=True,
                check=False,
                timeout=45,
            )
            if decoded.returncode != 0 or not decoded.stdout:
                raise ValueError("The audio could not be decoded.")
            audio = np.frombuffer(decoded.stdout, dtype="<f4")
            if not audio.size:
                raise ValueError("The audio contains no samples.")
            frame_size = 40
            peaks = [round(float(np.max(np.abs(audio[i:i + frame_size]))), 4) for i in range(0, len(audio), frame_size)]
            self.send_json({"duration": round(len(audio) / 2000, 3), "peaks": peaks, "truncated": len(audio) >= 60_000})
        except (OSError, ValueError, ImportError, subprocess.SubprocessError) as error:
            self.send_json({"error": f"Couldn't read this sample waveform: {error}"}, 422)

    def local_request_only(self) -> bool:
        # The server binds to loopback. This additional same-origin guard rejects
        # cross-site browser POSTs that could otherwise trigger local inference.
        origin = self.headers.get("Origin")
        if origin:
            parsed = urllib.parse.urlsplit(origin)
            if parsed.scheme not in {"http", "https"} or parsed.netloc.lower() != self.headers.get("Host", "").lower():
                self.send_json({"error": "Only same-origin requests are allowed."}, 403)
                return False
        return True

    def do_GET(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/api/samples":
            try:
                self.send_sample_list()
            except OSError as error:
                self.send_json({"error": f"Couldn't read the sample library: {error}"}, 500)
            return

        if parsed.path.startswith("/api/samples/"):
            sample_route = urllib.parse.unquote(parsed.path.removeprefix("/api/samples/"))
            if sample_route.endswith("/audio"):
                sample_id = sample_route.removesuffix("/audio")
                sample_path = sample_path_for_id(sample_id)
                if not sample_path:
                    self.send_error(404)
                    return
                self.send_audio_path(sample_path)
                return
            if sample_route.endswith("/waveform"):
                sample_id = sample_route.removesuffix("/waveform")
                sample_path = sample_path_for_id(sample_id)
                if not sample_path:
                    self.send_error(404)
                    return
                self.send_sample_waveform(sample_path)
                return

        if parsed.path == "/api/library":
            OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
            supported = {".wav", ".mp3", ".flac", ".ogg", ".opus", ".aac", ".m4a"}
            tracks = []
            try:
                for audio_path in OUTPUT_DIR.iterdir():
                    if audio_path.is_file() and audio_path.suffix.lower() in supported:
                        stat = audio_path.stat()
                        tracks.append({
                            "filename": audio_path.name,
                            "title": audio_path.stem,
                            "modified": stat.st_mtime,
                            "size": stat.st_size,
                        })
                tracks.sort(key=lambda track: track["modified"], reverse=True)
                self.send_json({"tracks": tracks, "folder": str(OUTPUT_DIR)})
            except OSError as error:
                self.send_json({"error": f"Couldn't read the Sonora music folder: {error}"}, 500)
            return

        if parsed.path == "/api/status":
            try:
                identity = read_json_response(api_request("/api/identity", timeout=5))
                if identity.get("service") != "acemusic":
                    raise BridgeError(f"The service at {FLASH_URL} is not ACE Music.", 503)
                info = read_json_response(api_request("/api/info", timeout=5))
                self.send_json({
                    "bridgeVersion": 15,
                    "ok": info.get("readiness") == "ready",
                    "modelsInitialized": info.get("readiness") == "ready",
                    "lmInitialized": info.get("readiness") == "ready",
                    "model": "ACE Music v1 Flash",
                    "lmModel": info.get("flash_precision", ""),
                    "engine": "ACE Music v1 Flash",
                    "readiness": info.get("readiness", "unknown"),
                    "supportsAnalysis": False,
                    "supportsPolish": False,
                    "supportsSampleReference": False,
                    "host": FLASH_URL,
                })
            except BridgeError as error:
                self.send_json({"ok": False, "modelsInitialized": False, "engine": "ACE Music v1 Flash", "error": str(error)}, 200)
            return

        if parsed.path.startswith("/api/tasks/"):
            self.send_flash_task(parsed.path.removeprefix("/api/tasks/"))
            return

        if parsed.path.startswith("/api/audio/"):
            filename = urllib.parse.unquote(parsed.path.removeprefix("/api/audio/"))
            supported = {".wav", ".mp3", ".flac", ".ogg", ".opus", ".aac", ".m4a"}
            if Path(filename).name != filename or "\\" in filename or Path(filename).suffix.lower() not in supported:
                self.send_error(404)
                return
            audio_path = OUTPUT_DIR / filename
            if not audio_path.is_file():
                self.send_error(404)
                return
            file_size = audio_path.stat().st_size
            range_header = self.headers.get("Range", "")
            byte_range = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
            start, end = 0, file_size - 1
            status = 200
            if range_header:
                if not byte_range or file_size == 0:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{file_size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                first, last = byte_range.groups()
                if first:
                    start = int(first)
                    end = min(int(last), file_size - 1) if last else file_size - 1
                elif last:
                    start = max(0, file_size - int(last))
                else:
                    start = file_size
                if start >= file_size or end < start:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{file_size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = 206
            content_length = end - start + 1 if file_size else 0
            self.send_response(status)
            self.send_header("Content-Type", mimetypes.guess_type(filename)[0] or "audio/mpeg")
            self.send_header("Content-Length", str(content_length))
            self.send_header("Accept-Ranges", "bytes")
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
            self.send_header("Content-Disposition", f'inline; filename="{filename}"')
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            with audio_path.open("rb") as audio_file:
                audio_file.seek(start)
                remaining = content_length
                while remaining:
                    chunk = audio_file.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
            return

        if parsed.path not in {"/", "/index.html", "/app.js", "/styles.css"}:
            self.send_error(404)
            return
        static_name = "index.html" if parsed.path in {"/", "/index.html"} else parsed.path.lstrip("/")
        static_path = ROOT / static_name
        content_type = mimetypes.guess_type(static_name)[0] or "application/octet-stream"
        body = static_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type + ("; charset=utf-8" if content_type.startswith(("text/", "application/javascript")) else ""))
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def upload_sample(self) -> None:
        temporary_path = None
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length >= MAX_SAMPLE_BYTES:
                raise BridgeError("Choose a non-empty audio file smaller than 50 MB.", 413)
            filename = urllib.parse.unquote(self.headers.get("X-Filename", "sample.wav"))
            extension = Path(filename).suffix.lower()
            if extension not in REFERENCE_EXTENSIONS:
                raise BridgeError("Use a WAV, MP3, FLAC, OGG, M4A, AAC, or OPUS audio file.", 415)
            audio_bytes = self.rfile.read(length)
            if len(audio_bytes) != length:
                raise BridgeError("The sample upload was incomplete. Try again.", 400)
            SAMPLE_DIR.mkdir(parents=True, exist_ok=True)
            temporary = tempfile.NamedTemporaryFile(prefix=".sonora-import-", suffix=extension, dir=SAMPLE_DIR, delete=False)
            temporary_path = Path(temporary.name)
            with temporary:
                temporary.write(audio_bytes)
            checked = subprocess.run(
                [ffmpeg_executable(), "-v", "error", "-i", str(temporary_path), "-t", "0.1", "-f", "null", "-"],
                capture_output=True, text=True, check=False, timeout=45,
            )
            if checked.returncode != 0:
                raise BridgeError("This file could not be decoded as audio. Choose a supported audio file.", 415)
            target = reserve_unique_sample_path(filename, extension)
            try:
                os.replace(temporary_path, target)
            except OSError:
                target.unlink(missing_ok=True)
                raise
            temporary_path = None
            self.send_json({"sample": {"id": target.stem, "name": target.stem, "filename": target.name, "modified": target.stat().st_mtime, "size": target.stat().st_size}})
        except BridgeError as error:
            self.send_json({"error": str(error)}, error.status)
        except (OSError, ValueError, ImportError, subprocess.SubprocessError) as error:
            self.send_json({"error": f"Couldn't save this sample locally: {error}"}, 500)
        finally:
            if temporary_path:
                temporary_path.unlink(missing_ok=True)

    def cut_sample(self) -> None:
        temporary_path = None
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 8192:
                raise BridgeError("Invalid sample edit request.", 413)
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(payload, dict):
                raise BridgeError("Invalid sample edit request.", 400)
            source_id = str(payload.get("sampleId", ""))[:100]
            source_path = sample_path_for_id(source_id)
            if not source_path:
                raise BridgeError("That source sample is no longer in the library.", 404)
            start = float(payload.get("start", 0))
            end = float(payload.get("end", 0))
            if not (0 <= start < end <= 30.05):
                raise BridgeError("Choose a trim range between 0 and 30 seconds.", 400)
            trim_duration = end - start
            gain = max(0.0, min(1.5, float(payload.get("gain", 100)) / 100.0))
            pitch = max(-12.0, min(12.0, float(payload.get("pitch", 0))))
            tone = max(500, min(16000, int(payload.get("tone", 16000))))
            speed = 2 ** (pitch / 12.0)
            output_duration = trim_duration / speed
            filters = ["aresample=44100", f"asetrate={44100 * speed:.5f}", "aresample=44100", f"atempo={speed:.6f}", f"volume={gain:.4f}", f"lowpass=f={tone}"]
            if output_duration >= 0.06:
                filters.extend(["afade=t=in:d=0.01", f"afade=t=out:st={max(0.02, output_duration - 0.02):.4f}:d=0.02"])
            filters.append("alimiter=limit=0.97")
            SAMPLE_DIR.mkdir(parents=True, exist_ok=True)
            temporary = tempfile.NamedTemporaryFile(prefix=".sonora-cut-", suffix=".wav", dir=SAMPLE_DIR, delete=False)
            temporary_path = Path(temporary.name)
            temporary.close()
            completed = subprocess.run(
                [ffmpeg_executable(), "-nostdin", "-v", "error", "-y", "-i", str(source_path), "-ss", f"{start:.4f}", "-t", f"{trim_duration:.4f}", "-vn", "-af", ",".join(filters), "-ar", "44100", "-c:a", "pcm_s16le", str(temporary_path)],
                capture_output=True, text=True, check=False, timeout=90,
            )
            if completed.returncode != 0 or not temporary_path.is_file() or temporary_path.stat().st_size <= 44:
                detail = completed.stderr.strip()[-300:]
                raise BridgeError(f"Couldn't make this sample cut: {detail or 'No audio was produced.'}", 422)
            requested_name = str(payload.get("name", ""))[:100].strip() or f"{source_path.stem}-cut"
            target = reserve_unique_sample_path(requested_name, ".wav")
            try:
                os.replace(temporary_path, target)
            except OSError:
                target.unlink(missing_ok=True)
                raise
            temporary_path = None
            self.send_json({"sample": {"id": target.stem, "name": target.stem, "filename": target.name, "modified": target.stat().st_mtime, "size": target.stat().st_size}})
        except BridgeError as error:
            self.send_json({"error": str(error)}, error.status)
        except (json.JSONDecodeError, UnicodeDecodeError, OSError, ValueError, TypeError, ImportError, subprocess.SubprocessError) as error:
            self.send_json({"error": f"Couldn't edit this sample: {error}"}, 422)
        finally:
            if temporary_path:
                temporary_path.unlink(missing_ok=True)

    def do_DELETE(self) -> None:
        if not self.local_request_only():
            return
        route = urllib.parse.urlsplit(self.path).path
        if route.startswith("/api/samples/"):
            sample_id = urllib.parse.unquote(route.removeprefix("/api/samples/"))
            sample_path = sample_path_for_id(sample_id)
            if sample_path:
                try:
                    sample_path.unlink(missing_ok=True)
                except OSError as error:
                    self.send_json({"error": f"Couldn't remove this sample: {error}"}, 500)
                    return
            self.send_json({"ok": True})
            return
        self.send_error(404)

    def start_flash_generation(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > MAX_BODY_BYTES:
                raise BridgeError("The song brief is empty or too large.", 413)
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(payload, dict):
                raise BridgeError("Invalid song brief.", 400)
            lyrics = str(payload.get("lyrics", ""))[:10_000]
            title = str(payload.get("title", "Untitled song"))[:64].strip() or "Untitled song"
            genre = str(payload.get("genre", "Indie pop"))[:160].strip() or "Any genre"
            vocals = str(payload.get("vocals", "Female vocals"))[:40].strip()
            key_scale = str(payload.get("keyScale", ""))[:40].strip()
            time_signature = str(payload.get("timeSignature", ""))[:8].strip()
            if time_signature and time_signature not in {"2", "3", "4", "6"}:
                raise BridgeError("Choose a supported meter: 2/4, 3/4, 4/4, or 6/8.", 400)
            style_prompt = str(payload.get("stylePrompt", ""))[:4_000].strip()
            vocal_balance = str(payload.get("vocalBalance", "balanced"))
            if vocal_balance not in {"vocal-forward", "balanced", "music-forward"}:
                vocal_balance = "balanced"
            if not lyrics.strip() and vocals != "Instrumental":
                raise BridgeError("Add some lyrics, or select Instrumental vocals.", 400)
            sample_ids_raw = payload.get("sampleIds", [])
            if not isinstance(sample_ids_raw, list):
                sample_ids_raw = []
            sample_ids = list(dict.fromkeys(str(sample_id)[:100] for sample_id in sample_ids_raw))
            if len(sample_ids) > 16:
                raise BridgeError("Select 16 samples or fewer for one generation.", 400)
            sample_paths = []
            if bool(payload.get("sampleBlend", {}).get("enabled", False)):
                for sample_id in sample_ids:
                    sample_path = sample_path_for_id(sample_id)
                    if not sample_path:
                        raise BridgeError(f"Sample {sample_id!r} is no longer in the local library. Refresh the sample list and try again.", 400)
                    sample_paths.append(sample_path)
                if not sample_paths:
                    raise BridgeError("Select at least one library sample before enabling the audible blend.", 400)
            take_count = max(1, min(2, int(payload.get("takeCount", 2))))
            bpm = max(30, min(300, int(payload.get("bpm", 96))))
            if style_prompt and bool(payload.get("polishedCaption", False)):
                caption = style_prompt
            else:
                vocal_preset = {
                    "Instrumental": "instrumental, no vocals",
                    "Duet": "male and female duet vocals",
                    "Male vocals": "male lead vocals",
                    "Female vocals": "female lead vocals",
                }.get(vocals, "")
                caption = build_music_caption({**payload, "genre": genre, "vocalBalance": vocal_balance, "stylePrompt": style_prompt}, vocal_preset)
            if key_scale:
                caption = f"{caption}; Key: {key_scale}"[:2000]
            if time_signature:
                meter = "6/8" if time_signature == "6" else f"{time_signature}/4"
                caption = f"{caption}; Time signature: {meter}"[:2000]
            if not caption.strip():
                caption = f"{genre}, {bpm} BPM"
            if len(caption) > 2000:
                caption = caption[:2000].rstrip(" ;,.")
            mastering_raw = payload.get("mastering", {})
            if not isinstance(mastering_raw, dict):
                mastering_raw = {}
            mastering = {
                "enabled": bool(mastering_raw.get("enabled", False)),
                "preset": str(mastering_raw.get("preset", "balanced")),
                "intensity": max(0, min(100, int(mastering_raw.get("intensity", 60)))),
            }
            blend_raw = payload.get("sampleBlend", {})
            if not isinstance(blend_raw, dict):
                blend_raw = {}
            blend = {
                "enabled": bool(blend_raw.get("enabled", False)),
                "level": max(0, min(100, int(blend_raw.get("level", 25)))),
                "mode": str(blend_raw.get("mode", "repeat")) if blend_raw.get("mode") in {"repeat", "once"} else "repeat",
                "beats": int(blend_raw.get("beats", 4)) if blend_raw.get("beats") in {1, 2, 4} else 4,
                "role": str(blend_raw.get("role", "beat")) if blend_raw.get("role") in {"beat", "instrument"} else "beat",
            }
            api_payload = {"caption": caption, "lyrics": lyrics, "bpm": bpm, "batch": take_count, "music": True}
            if key_scale:
                api_payload["keyscale"] = key_scale
            if time_signature:
                api_payload["timesignature"] = int(time_signature)
            response = read_json_response(api_request("/api/sessions", payload=api_payload, timeout=60))
            session_ids = response.get("batch") if isinstance(response.get("batch"), list) else [response.get("id")]
            session_ids = [str(session_id) for session_id in session_ids if session_id]
            if not session_ids:
                raise BridgeError("ACE Music Flash did not accept the song request.")
            task_id = uuid.uuid4().hex
            TASKS[task_id] = {
                "title": title,
                "sessions": session_ids,
                "sessionState": {session_id: {"seq": 0, "status": "queued", "duration": 0.0, "audioSeconds": 0.0, "stage": "Composing"} for session_id in session_ids},
                "mastering": mastering,
                "sampleBlend": blend,
                "samplePaths": sample_paths,
                "bpm": bpm,
                "created": time.time(),
            }
            self.send_json({"taskId": task_id, "status": "queued", "title": title}, 202)
        except BridgeError as error:
            self.send_json({"error": str(error)}, error.status)
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError, TypeError, AttributeError) as error:
            self.send_json({"error": f"Invalid song settings: {error}"}, 400)
        except OSError as error:
            self.send_json({"error": f"Couldn't create the song request: {error}"}, 502)

    def do_POST(self) -> None:
        if not self.local_request_only():
            return
        route = urllib.parse.urlsplit(self.path).path
        if route == "/api/generate":
            self.start_flash_generation()
            return
        if route == "/api/analyze":
            self.send_json({"error": "ACE Music v1 Flash does not provide ACE-Step's audio-analysis endpoint."}, 501)
            return
        if route == "/api/polish":
            self.send_json({"error": "ACE Music v1 Flash does not provide ACE-Step's prompt-polishing endpoint."}, 501)
            return
        if route == "/api/reference":
            self.send_json({"error": "ACE Music v1 Flash does not accept reference audio. You can still blend saved samples into completed songs."}, 501)
            return
        if route == "/api/samples":
            self.upload_sample()
            return
        if route == "/api/samples/cut":
            self.cut_sample()
            return
        if route == "/api/download":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > 4096:
                    self.send_json({"error": "Invalid download request."}, 400)
                    return
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                filename = str(payload.get("filename", ""))
                destination_value = str(payload.get("destination", ""))
                supported = {".wav", ".mp3", ".flac", ".ogg", ".opus", ".aac", ".m4a"}
                if Path(filename).name != filename or "\\" in filename or Path(filename).suffix.lower() not in supported:
                    self.send_json({"error": "Invalid song file."}, 400)
                    return
                source_path = OUTPUT_DIR / filename
                if not source_path.is_file():
                    self.send_json({"error": "Song file not found."}, 404)
                    return
                destination = Path(destination_value).expanduser()
                if not destination.is_absolute() or destination.suffix.lower() != ".mp3":
                    self.send_json({"error": "Choose an absolute file path ending in .mp3."}, 400)
                    return
                destination = destination.resolve()
                if not destination.parent.is_dir():
                    self.send_json({"error": "The selected save folder no longer exists."}, 400)
                    return
                if source_path.resolve() == destination:
                    self.send_json({"error": "Choose a different file so the original song is kept unchanged."}, 400)
                    return
            except (OSError, json.JSONDecodeError, UnicodeDecodeError, TypeError, ValueError) as error:
                self.send_json({"error": f"Invalid download request: {error}"}, 400)
                return
            temporary_mp3 = None
            try:
                temporary = tempfile.NamedTemporaryFile(prefix=".sonora-", suffix=".mp3", dir=destination.parent, delete=False)
                temporary_mp3 = Path(temporary.name)
                temporary.close()
                if source_path.suffix.lower() == ".mp3":
                    import shutil
                    shutil.copyfile(source_path, temporary_mp3)
                else:
                    ffmpeg = ffmpeg_executable()
                    completed = subprocess.run(
                        [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(source_path), "-vn", "-codec:a", "libmp3lame", "-b:a", "192k", "-map_metadata", "0", str(temporary_mp3)],
                        capture_output=True,
                        text=True,
                        timeout=10 * 60,
                        check=False,
                    )
                    if completed.returncode != 0 or not temporary_mp3.is_file() or temporary_mp3.stat().st_size == 0:
                        detail = completed.stderr.strip()[-500:]
                        raise BridgeError(f"MP3 encoding failed: {detail or 'FFmpeg did not produce an MP3 file.'}", 500)
                if not temporary_mp3.is_file() or temporary_mp3.stat().st_size == 0:
                    raise BridgeError("MP3 conversion produced an empty file.", 500)
                os.replace(temporary_mp3, destination)
                temporary_mp3 = None
                self.send_json({"ok": True, "savedTo": str(destination)})
            except BridgeError as error:
                self.send_json({"error": str(error)}, error.status)
            except (OSError, subprocess.SubprocessError, ImportError) as error:
                self.send_json({"error": f"Couldn't convert or save the MP3: {error}"}, 500)
            finally:
                if temporary_mp3 is not None:
                    temporary_mp3.unlink(missing_ok=True)
            return


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), SonoraHandler)
    server.daemon_threads = True
    print(f"Sonora local studio: http://{HOST}:{PORT}")
    print(f"ACE Music Flash API: {FLASH_URL}")
    print(f"Generated songs are saved to: {OUTPUT_DIR}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Sonora local studio.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
