"""Local-only bridge between the Sonora studio UI and a pluggable music engine."""

from __future__ import annotations

import io
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import sonora_audio
import sonora_library
import sonora_publish
from sonora_audio import ffmpeg_executable
from sonora_config import APP_DIR as ROOT, OUTPUT_DIR, read_settings, write_settings
from sonora_engines import active_engine_id, get_engine
from sonora_studio import StudioMixin, start_status_refresher, write_response_body

HOST = "127.0.0.1"
PORT = int(os.environ.get("SONORA_PORT", "5174"))
SAMPLE_DIR = OUTPUT_DIR / "Samples"
TASKS: dict[str, dict] = {}
STEM_JOBS: dict[str, dict] = {}
MAX_BODY_BYTES = 256_000
MAX_SAMPLE_BYTES = 50 * 1024 * 1024
MAX_COVER_BYTES = 20 * 1024 * 1024
REFERENCE_EXTENSIONS = {".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aac", ".opus"}
BRIDGE_VERSION = 16
TASK_TIMEOUT_SECONDS = 30 * 60
MP3_BITRATE = "320k"
ISRC_PATTERN = re.compile(r"^[A-Z]{2}[A-Z0-9]{3}\d{7}$")


class BridgeError(Exception):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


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


class SonoraHandler(StudioMixin, BaseHTTPRequestHandler):
    server_version = "SonoraLocal/1.0"

    def log_message(self, fmt: str, *args) -> None:
        print(f"[Sonora] {self.address_string()} {fmt % args}")

    def handle_one_request(self) -> None:
        try:
            super().handle_one_request()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            # The launcher or the page closed the socket while a handler was still writing.
            return

    def send_json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        write_response_body(self, body)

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
                if not write_response_body(self, chunk):
                    return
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

        if self.try_get(parsed):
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
                    if not write_response_body(self, chunk):
                        return
                    remaining -= len(chunk)
            return

        static_map = {
            "/": "index.html",
            "/index.html": "index.html",
            "/app.js": "app.js",
            "/styles.css": "styles.css",
            "/studio.js": "studio.js",
            "/assets/icon.svg": "assets/icon.svg",
        }
        if parsed.path not in static_map:
            self.send_error(404)
            return
        static_name = static_map[parsed.path]
        static_path = ROOT / static_name
        content_type = mimetypes.guess_type(static_name)[0] or "application/octet-stream"
        body = static_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type + ("; charset=utf-8" if content_type.startswith(("text/", "application/javascript")) else ""))
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        write_response_body(self, body)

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
        if self.try_delete(route):
            return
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

    def do_POST(self) -> None:
        if not self.local_request_only():
            return
        route = urllib.parse.urlsplit(self.path).path
        if self.try_post(route):
            return
        if route == "/api/reference":
            engine = get_engine()
            if engine.health().get("supportsSampleReference"):
                self.send_json({"ok": True, "supported": True})
            else:
                self.send_json({"error": f"{engine.display_name} does not accept reference audio. You can still blend saved samples into completed songs."}, 501)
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
                        [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(source_path), "-vn", "-codec:a", "libmp3lame", "-b:a", MP3_BITRATE, "-map_metadata", "0", str(temporary_mp3)],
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


def _bridge_note(message: str) -> None:
    from sonora_instance import append_bridge_log
    append_bridge_log(message)
    print(message, flush=True)


def bind_bridge(port: int) -> ThreadingHTTPServer:
    """Bind the studio HTTP server. The caller serves it, in this process or in the foreground."""
    _bridge_note(f"Binding the bridge on {HOST}:{port}.")
    try:
        server = ThreadingHTTPServer((HOST, port), SonoraHandler)
    except OSError as error:
        _bridge_note(f"Bind failed on {HOST}:{port}: {type(error).__name__}: {error}")
        raise
    server.daemon_threads = True
    bound_host, bound_port = server.server_address[:2]
    _bridge_note(f"Bridge is listening on http://{bound_host}:{bound_port}.")
    return server


def serve_in_background(port: int) -> ThreadingHTTPServer:
    """Serve the studio API on a daemon thread inside the GUI process."""
    import traceback
    server = bind_bridge(port)

    def run() -> None:
        try:
            server.serve_forever()
        except Exception:
            _bridge_note("The in-process bridge stopped:\n" + traceback.format_exc())

    threading.Thread(target=run, name="sonora-bridge", daemon=True).start()
    start_status_refresher()
    return server


def main() -> None:
    import atexit
    import traceback
    import sonora_runtime
    atexit.register(sonora_runtime.stop_owned_engines)
    # The desktop launcher already starts the engine. A second autostart here
    # raced that one and looked like a double launch.
    if os.environ.get("SONORA_SKIP_ENGINE_AUTOSTART") != "1":
        threading.Thread(target=sonora_runtime.autostart, name="sonora-engine-autostart", daemon=True).start()
    try:
        server = bind_bridge(PORT)
    except Exception:
        _bridge_note(traceback.format_exc())
        raise
    start_status_refresher()
    _bridge_note(f"Music engine: {active_engine_id()}")
    _bridge_note(f"Generated songs are saved to: {OUTPUT_DIR}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        _bridge_note("Stopping Sonora local studio.")
    except Exception:
        _bridge_note(traceback.format_exc())
        raise
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
