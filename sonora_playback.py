"""Play Sonora audio in this process so Windows attributes it to Sonora.

WebView2 renders <audio> in msedgewebview2.exe. Discord's window share captures
the shared window's process, not that renderer. miniaudio opens a WASAPI device
on Windows (and the platform default elsewhere) inside the process that calls it.
The desktop host calls this module directly. Tests use NullOutput.
"""

from __future__ import annotations

import threading
from pathlib import Path

import numpy as np

from sonora_config import OUTPUT_DIR

_ENGINE = None
_LOCK = threading.Lock()


class PlaybackError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


class NullOutput:
    """Records rendered audio and does not open a device."""

    def __init__(self):
        self.callback = None
        self.rate = 0
        self.channels = 0
        self.started = False
        self.blocks: list[np.ndarray] = []

    def start(self, callback, rate: int, channels: int) -> None:
        self.callback = callback
        self.rate = rate
        self.channels = channels
        self.started = True

    def stop(self) -> None:
        self.started = False

    def pull(self, frames: int) -> np.ndarray:
        if not self.started or self.callback is None:
            return np.zeros((frames, self.channels or 2), dtype=np.float32)
        block = self.callback(frames)
        self.blocks.append(block)
        return block


class MiniaudioOutput:
    """WASAPI on Windows. The session belongs to this process."""

    def __init__(self):
        self.device = None
        self.callback = None
        self.rate = 48000
        self.channels = 2
        self.backend = ""

    def start(self, callback, rate: int, channels: int) -> None:
        import miniaudio

        self.stop()
        self.callback = callback
        self.rate = rate
        self.channels = channels
        backends = [miniaudio.Backend.WASAPI] if __import__("os").name == "nt" else None
        self.device = miniaudio.PlaybackDevice(
            output_format=miniaudio.SampleFormat.FLOAT32,
            nchannels=channels,
            sample_rate=rate,
            buffersize_msec=80,
            backends=backends,
            app_name="Sonora Studio",
        )
        self.backend = getattr(self.device, "backend", "") or ("WASAPI" if __import__("os").name == "nt" else "")
        generator = self._frames()
        next(generator)
        self.device.start(generator)

    def _frames(self):
        required = yield np.zeros((1, self.channels), dtype=np.float32)
        while True:
            frames = max(1, int(required))
            block = self.callback(frames) if self.callback else np.zeros((frames, self.channels), dtype=np.float32)
            required = yield np.ascontiguousarray(block, dtype=np.float32)

    def stop(self) -> None:
        device = self.device
        self.device = None
        if device is not None:
            try:
                device.close()
            except Exception:
                pass


def decode_audio(path: Path) -> tuple[np.ndarray, int]:
    import soundfile as sf

    try:
        audio, rate = sf.read(str(path), dtype="float32", always_2d=True)
        audio = np.asarray(audio, dtype=np.float32)
        if audio.size:
            return audio, int(rate)
    except Exception:
        pass
    from sonora_audio import ffmpeg_executable
    import subprocess
    completed = subprocess.run(
        [ffmpeg_executable(), "-v", "error", "-i", str(path), "-ac", "2", "-ar", "48000", "-f", "f32le", "pipe:1"],
        capture_output=True,
        check=False,
        timeout=180,
    )
    if completed.returncode != 0 or not completed.stdout:
        raise PlaybackError(f"Couldn't decode {path.name}.")
    audio = np.frombuffer(completed.stdout, dtype="<f4").reshape(-1, 2).copy()
    return audio, 48000


def _as_stereo(audio: np.ndarray) -> np.ndarray:
    if audio.shape[1] == 1:
        return np.repeat(audio, 2, axis=1)
    if audio.shape[1] > 2:
        return audio[:, :2].copy()
    return audio


class PlaybackEngine:
    def __init__(self, output=None):
        self.output = output if output is not None else NullOutput()
        self._lock = threading.Lock()
        self._clips: list[np.ndarray] = []
        self._gains: list[float] = []
        self._rate = 48000
        self._channels = 2
        self._pos = 0
        self._end = 0
        self._start = 0
        self._playing = False
        self._ended = False
        self._volume = 0.8
        self._muted = False
        self._source = ""
        self._peak = 0.0
        self._step = 1.0
        self._opened = False

    def load_array(self, audio: np.ndarray, rate: int, *, source: str = "memory", start: float = 0, end: float | None = None, step: float = 1.0) -> dict:
        audio = _as_stereo(np.asarray(audio, dtype=np.float32))
        rate = int(rate)
        start_frame = max(0, int(start * rate))
        end_frame = audio.shape[0] if end is None else min(audio.shape[0], max(start_frame + 1, int(end * rate)))
        with self._lock:
            self._clips = [audio]
            self._gains = [1.0]
            self._rate = rate
            self._channels = 2
            self._start = start_frame
            self._end = end_frame
            self._pos = start_frame
            self._step = max(0.25, min(4.0, float(step)))
            self._playing = False
            self._ended = False
            self._source = source
            self._peak = 0.0
        self._ensure_device()
        return self.state()

    def load_path(self, path: Path, *, source: str, start: float = 0, end: float | None = None, step: float = 1.0) -> dict:
        audio, rate = decode_audio(path)
        return self.load_array(audio, rate, source=source, start=start, end=end, step=step)

    def load_stems(self, paths: list[tuple[Path, float]], *, source: str = "stems") -> dict:
        if not paths:
            raise PlaybackError("There are no stems to play.")
        decoded = []
        rate = None
        for path, gain in paths:
            audio, file_rate = decode_audio(path)
            audio = _as_stereo(audio)
            if rate is None:
                rate = file_rate
            elif file_rate != rate:
                raise PlaybackError("These stems use different sample rates.")
            decoded.append((audio, gain))
        length = max(audio.shape[0] for audio, _ in decoded)
        clips = []
        gains = []
        for audio, gain in decoded:
            if audio.shape[0] < length:
                padded = np.zeros((length, 2), dtype=np.float32)
                padded[: audio.shape[0]] = audio
                audio = padded
            clips.append(audio)
            gains.append(float(gain))
        with self._lock:
            self._clips = clips
            self._gains = gains
            self._rate = int(rate or 48000)
            self._channels = 2
            self._start = 0
            self._end = length
            self._pos = 0
            self._step = 1.0
            self._playing = False
            self._ended = False
            self._source = source
            self._peak = 0.0
        self._ensure_device()
        return self.state()

    def update_gains(self, gains: list[float]) -> dict:
        with self._lock:
            if len(gains) != len(self._clips):
                raise PlaybackError("The stem mix doesn't match the loaded stems.")
            self._gains = [float(gain) for gain in gains]
        return self.state()

    def play(self) -> dict:
        with self._lock:
            if not self._clips:
                raise PlaybackError("Nothing is loaded.")
            if self._pos >= self._end:
                self._pos = self._start
            self._playing = True
            self._ended = False
        self._ensure_device()
        return self.state()

    def pause(self) -> dict:
        with self._lock:
            self._playing = False
        return self.state()

    def seek(self, seconds: float) -> dict:
        with self._lock:
            frame = int(float(seconds) * self._rate)
            self._pos = min(self._end, max(self._start, frame))
            self._ended = False
        return self.state()

    def set_volume(self, value: float, *, muted: bool | None = None) -> dict:
        with self._lock:
            self._volume = max(0.0, min(1.0, float(value)))
            if muted is not None:
                self._muted = bool(muted)
        return self.state()

    def state(self) -> dict:
        with self._lock:
            duration = (self._end - self._start) / self._rate if self._rate else 0
            position = (self._pos - self._start) / self._rate if self._rate else 0
            return {
                "playing": self._playing,
                "position": round(max(0.0, position), 3),
                "duration": round(max(0.0, duration), 3),
                "volume": self._volume,
                "muted": self._muted,
                "ended": self._ended,
                "source": self._source,
                "peak": round(self._peak, 4),
                "device": getattr(self.output, "backend", "") or self.output.__class__.__name__,
            }

    def render(self, frames: int) -> np.ndarray:
        """Pull the next block. The device callback and the tests both use this."""
        frames = max(0, int(frames))
        with self._lock:
            clips = self._clips
            gains = list(self._gains)
            pos = self._pos
            end = self._end
            step = self._step
            playing = self._playing
            volume = 0.0 if self._muted else self._volume
            channels = self._channels
        out = np.zeros((frames, channels), dtype=np.float32)
        if not clips or not playing or frames == 0:
            return out
        cursor = float(pos)
        for index in range(frames):
            frame = int(cursor)
            if frame >= end:
                with self._lock:
                    self._pos = end
                    self._playing = False
                    self._ended = True
                    self._peak = 0.0
                break
            sample = np.zeros(channels, dtype=np.float32)
            for clip, gain in zip(clips, gains):
                if gain == 0 or frame >= clip.shape[0]:
                    continue
                sample += clip[frame] * gain
            out[index] = sample
            cursor += step
        out *= volume
        peak = float(np.max(np.abs(out))) if out.size else 0.0
        with self._lock:
            if self._playing:
                self._pos = min(end, int(cursor))
                if self._pos >= end:
                    self._playing = False
                    self._ended = True
            self._peak = peak
        return out

    def _ensure_device(self) -> None:
        if self._opened and getattr(self.output, "started", True):
            if getattr(self.output, "rate", self._rate) == self._rate:
                return
        self.output.start(self.render, self._rate, self._channels)
        self._opened = True

    def close(self) -> None:
        self.output.stop()
        self._opened = False


def get_engine() -> PlaybackEngine:
    global _ENGINE
    with _LOCK:
        if _ENGINE is None:
            output = NullOutput() if __import__("os").environ.get("SONORA_PLAYBACK", "").lower() == "null" else _live_output()
            _ENGINE = PlaybackEngine(output)
        return _ENGINE


def _live_output():
    try:
        return MiniaudioOutput()
    except Exception:
        return NullOutput()


def set_engine(engine: PlaybackEngine) -> None:
    global _ENGINE
    with _LOCK:
        _ENGINE = engine


def resolve_song(filename: str) -> Path:
    from sonora_library import safe_audio_filename
    safe = safe_audio_filename(filename)
    if not safe:
        raise PlaybackError("Choose a song from your library.", 404)
    path = (OUTPUT_DIR / safe).resolve()
    try:
        path.relative_to(OUTPUT_DIR.resolve())
    except ValueError:
        raise PlaybackError("Choose a song from your library.", 404) from None
    if not path.is_file():
        raise PlaybackError("That song is no longer in your library.", 404)
    return path


def resolve_preview() -> Path:
    path = OUTPUT_DIR / ".sonora" / "preview-master.wav"
    if not path.is_file():
        raise PlaybackError("Preview the master before playing it.", 404)
    return path


def resolve_sample(sample_id: str) -> Path:
    from app_server import sample_path_for_id
    path = sample_path_for_id(sample_id)
    if path is None:
        raise PlaybackError("That sample is no longer in the library.", 404)
    return path


def resolve_stems(filename: str, stems: list[dict]) -> list[tuple[Path, float]]:
    from sonora_library import stems_dir
    folder = stems_dir(OUTPUT_DIR, filename)
    soloed = [str(item.get("name") or "") for item in stems if item.get("solo")]
    chosen = []
    for item in stems:
        name = str(item.get("name") or "")
        path = folder / f"{name}.wav"
        if not path.is_file():
            continue
        if soloed and name not in soloed:
            gain = 0.0
        elif item.get("mute") and not soloed:
            gain = 0.0
        else:
            gain = max(0.0, min(1.5, float(item.get("gain", 100)) / 100.0))
        chosen.append((path, gain))
    if not chosen:
        raise PlaybackError("Separate stems before playing the mix.", 404)
    return chosen


def handle_command(payload: dict, engine: PlaybackEngine | None = None) -> dict:
    engine = engine or get_engine()
    command = str(payload.get("command") or "state")
    if command == "state":
        return engine.state()
    if command == "load":
        source = str(payload.get("source") or "song")
        start = float(payload.get("start") or 0)
        end = payload.get("end")
        end_value = None if end in (None, "") else float(end)
        pitch = float(payload.get("pitch") or 0)
        step = 2 ** (max(-12.0, min(12.0, pitch)) / 12.0)
        if source == "preview":
            path = resolve_preview()
        elif source == "sample":
            path = resolve_sample(str(payload.get("filename") or payload.get("id") or ""))
        else:
            path = resolve_song(str(payload.get("filename") or ""))
        state = engine.load_path(path, source=source, start=start, end=end_value, step=step)
        gain = payload.get("gain")
        if gain is not None:
            engine.update_gains([max(0.0, min(1.5, float(gain)))])
        if payload.get("autoplay"):
            return engine.play()
        return state
    if command == "stems":
        pairs = resolve_stems(str(payload.get("filename") or ""), payload.get("stems") if isinstance(payload.get("stems"), list) else [])
        state = engine.load_stems(pairs)
        if payload.get("autoplay", True):
            return engine.play()
        return state
    if command == "gains":
        stems = payload.get("stems") if isinstance(payload.get("stems"), list) else []
        soloed = [str(item.get("name") or "") for item in stems if item.get("solo")]
        gains = []
        for item in stems:
            name = str(item.get("name") or "")
            if soloed and name not in soloed:
                gains.append(0.0)
            elif item.get("mute") and not soloed:
                gains.append(0.0)
            else:
                gains.append(max(0.0, min(1.5, float(item.get("gain", 100)) / 100.0)))
        return engine.update_gains(gains)
    if command == "play":
        return engine.play()
    if command == "pause":
        return engine.pause()
    if command == "seek":
        return engine.seek(float(payload.get("seconds") or 0))
    if command == "volume":
        muted = payload.get("muted")
        return engine.set_volume(float(payload.get("value") if payload.get("value") is not None else engine.state()["volume"]), muted=None if muted is None else bool(muted))
    raise PlaybackError(f"Unknown playback command {command}.")
