"""Loudness, tags, stems, release packages, and simple release videos.

FFmpeg is a replaceable LGPL runtime. Demucs is optional and is never bundled.
"""

from __future__ import annotations

import io
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import sonora_library
from sonora_config import USER_DATA_DIR

TARGET_LUFS = -14.0
TARGET_TRUE_PEAK = -1.0
MAX_LOUDNESS_GAIN_DB = 24.0
STEM_MODELS = {
    "htdemucs": ["drums", "bass", "other", "vocals"],
    "htdemucs_6s": ["drums", "bass", "other", "vocals", "guitar", "piano"],
}
DEMUCS_NOTICE = (
    "Demucs code is MIT. The htdemucs and htdemucs_6s weights are not licensed for redistribution: "
    "the maintainer describes them as research artifacts because of MusDB and, for the 6-stem model, "
    "a likely non-commercial training set. Sonora does not bundle or download those weights. "
    "Installing stems is optional, runs on CPU, and is your own download from the upstream project."
)


class AudioError(Exception):
    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


def ffmpeg_executable() -> str:
    """Locate a usable FFmpeg. Windows builds prefer Sonora's LGPL runtime."""
    override = os.environ.get("SONORA_FFMPEG_DIR", "").strip()
    candidates = [Path(override) / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")] if override else []
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent / "ffmpeg" / "ffmpeg.exe")
        candidates.append(Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)) / "ffmpeg" / "ffmpeg.exe")
    else:
        bundled = Path(__file__).resolve().parent / "third_party" / "ffmpeg-lgpl" / "binaries" / "ffmpeg.exe"
        if os.name == "nt":
            candidates.append(bundled)
    for candidate in candidates:
        if candidate.is_file() and (os.name == "nt" or os.access(candidate, os.X_OK)):
            return str(candidate)
    found = shutil.which("ffmpeg")
    if found:
        return found
    if getattr(sys, "frozen", False):
        raise AudioError("Sonora's local FFmpeg runtime is missing. Repair the installation or restore its ffmpeg folder.", 500)
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def _run_ffmpeg(args: list[str], *, timeout: int = 600) -> subprocess.CompletedProcess:
    completed = subprocess.run(
        [ffmpeg_executable(), "-nostdin", "-hide_banner", "-loglevel", "error", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "FFmpeg failed.").strip()[-500:]
        raise AudioError(detail, 500)
    return completed


def read_audio(path: Path):
    import numpy as np
    import soundfile as sf

    audio, sample_rate = sf.read(str(path), dtype="float32", always_2d=True)
    if audio.size == 0:
        raise AudioError("The audio file was empty.")
    return np.asarray(audio, dtype=np.float32), int(sample_rate)


def write_wav(path: Path, audio, sample_rate: int, *, subtype: str = "PCM_24") -> None:
    import soundfile as sf

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    sf.write(str(temporary), audio, sample_rate, format="WAV", subtype=subtype)
    os.replace(temporary, path)


def _biquad_sos(fs: float, *, high_shelf: bool) -> list[float]:
    """ITU-R BS.1770-4 K-weighting stage, bilinear transform."""
    if high_shelf:
        f0, gain_db, q = 1681.974450955533, 3.999843853973347, 0.7071752369554196
    else:
        f0, gain_db, q = 38.13547087602444, 0.0, 0.5003270373238773
    k = math.tan(math.pi * f0 / fs)
    if high_shelf:
        vh = 10 ** (gain_db / 20.0)
        vb = vh ** 0.4996667741545416
        a0 = 1.0 + k / q + k * k
        b0 = (vh + vb * k / q + k * k) / a0
        b1 = 2.0 * (k * k - vh) / a0
        b2 = (vh - vb * k / q + k * k) / a0
        a1 = 2.0 * (k * k - 1.0) / a0
        a2 = (1.0 - k / q + k * k) / a0
    else:
        a0 = 1.0 + k / q + k * k
        b0 = 1.0 / a0
        b1 = -2.0 / a0
        b2 = 1.0 / a0
        a1 = 2.0 * (k * k - 1.0) / a0
        a2 = (1.0 - k / q + k * k) / a0
    return [b0, b1, b2, 1.0, a1, a2]


def _channel_weights(channels: int):
    import numpy as np

    # Stereo and mono use 1.0. Extra channels follow BS.1770 (LFE is not expected here).
    weights = np.ones(channels, dtype=np.float64)
    if channels >= 5:
        weights[3] = 1.41
        weights[4] = 1.41
    return weights


def integrated_lufs(audio, sample_rate: int) -> float:
    """Gated integrated loudness, ITU-R BS.1770-4, in LUFS."""
    import numpy as np
    from scipy import signal

    audio = np.asarray(audio, dtype=np.float64)
    if audio.ndim == 1:
        audio = audio[:, None]
    sos = np.vstack([
        _biquad_sos(sample_rate, high_shelf=True),
        _biquad_sos(sample_rate, high_shelf=False),
    ])
    weighted = signal.sosfilt(sos, audio, axis=0)
    block = max(1, int(round(0.4 * sample_rate)))
    hop = max(1, int(round(0.1 * sample_rate)))
    if len(weighted) < block:
        mean_square = np.mean(np.square(weighted), axis=0)
        power = float(np.sum(_channel_weights(weighted.shape[1]) * mean_square))
        if power <= 1e-20:
            return -70.0
        return -0.691 + 10.0 * math.log10(power)
    powers = []
    for start in range(0, len(weighted) - block + 1, hop):
        segment = weighted[start:start + block]
        mean_square = np.mean(np.square(segment), axis=0)
        power = float(np.sum(_channel_weights(segment.shape[1]) * mean_square))
        powers.append(power)
    powers = np.asarray(powers, dtype=np.float64)
    loudness = np.full(powers.shape, -70.0)
    positive = powers > 1e-20
    loudness[positive] = -0.691 + 10.0 * np.log10(powers[positive])
    absolute = powers[loudness >= -70.0]
    if absolute.size == 0:
        return -70.0
    absolute_energy = float(np.mean(absolute))
    relative_gate = (-0.691 + 10.0 * math.log10(absolute_energy)) - 10.0
    relative = powers[loudness >= relative_gate]
    if relative.size == 0:
        return -70.0
    return -0.691 + 10.0 * math.log10(float(np.mean(relative)))


def true_peak_dbtp(audio, sample_rate: int) -> float:
    """Estimated true peak using 4× oversampling. Not a certified BS.1770 meter."""
    import numpy as np
    from scipy.signal import resample_poly

    audio = np.asarray(audio, dtype=np.float64)
    if audio.ndim == 1:
        audio = audio[:, None]
    oversampled = resample_poly(audio, 4, 1, axis=0)
    peak = float(np.max(np.abs(oversampled))) if oversampled.size else 0.0
    if peak <= 1e-12:
        return -120.0
    return 20.0 * math.log10(peak)


def measure_loudness(path: Path) -> dict:
    audio, sample_rate = read_audio(path)
    lufs = integrated_lufs(audio, sample_rate)
    peak = true_peak_dbtp(audio, sample_rate)
    return {
        "integratedLufs": round(lufs, 2),
        "truePeakDbtp": round(peak, 2),
        "targetLufs": TARGET_LUFS,
        "targetTruePeakDbtp": TARGET_TRUE_PEAK,
        "sampleRate": sample_rate,
    }


def apply_streaming_master(audio, sample_rate: int):
    """Gain toward -14 LUFS, then trim so the estimated true peak stays at or under -1 dBTP."""
    import numpy as np

    measured = integrated_lufs(audio, sample_rate)
    if measured <= -69.0:
        raise AudioError("This audio is too quiet to measure. Check that the song exported correctly.")
    gain_db = max(-MAX_LOUDNESS_GAIN_DB, min(MAX_LOUDNESS_GAIN_DB, TARGET_LUFS - measured))
    mastered = np.asarray(audio, dtype=np.float64) * (10 ** (gain_db / 20.0))
    peak = true_peak_dbtp(mastered, sample_rate)
    if peak > TARGET_TRUE_PEAK:
        gain_db -= peak - TARGET_TRUE_PEAK
        mastered = np.asarray(audio, dtype=np.float64) * (10 ** (gain_db / 20.0))
        peak = true_peak_dbtp(mastered, sample_rate)
    ceiling = 10 ** (TARGET_TRUE_PEAK / 20.0)
    np.clip(mastered, -ceiling, ceiling, out=mastered)
    after = integrated_lufs(mastered, sample_rate)
    return mastered.astype(np.float32), {
        "beforeLufs": round(measured, 2),
        "afterLufs": round(after, 2),
        "beforeTruePeakDbtp": round(true_peak_dbtp(audio, sample_rate), 2),
        "afterTruePeakDbtp": round(min(peak, TARGET_TRUE_PEAK), 2),
        "gainDb": round(gain_db, 2),
        "targetLufs": TARGET_LUFS,
        "targetTruePeakDbtp": TARGET_TRUE_PEAK,
    }


def transcode(source: Path, destination: Path, *, kind: str) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if kind == "wav24":
        _run_ffmpeg(["-y", "-i", str(source), "-vn", "-c:a", "pcm_s24le", str(destination)])
    elif kind == "flac":
        _run_ffmpeg(["-y", "-i", str(source), "-vn", "-c:a", "flac", str(destination)])
    elif kind == "mp3":
        _run_ffmpeg(["-y", "-i", str(source), "-vn", "-c:a", "libmp3lame", "-b:a", "320k", str(destination)])
    else:
        raise AudioError(f"Unsupported export format {kind}.", 400)


def write_tags(path: Path, meta: dict, cover: Path | None = None) -> None:
    """Write ID3, FLAC, or Vorbis comments. Missing mutagen leaves the sidecar as the record."""
    try:
        import mutagen
        from mutagen.flac import FLAC, Picture
        from mutagen.id3 import APIC, ID3, ID3NoHeaderError, TALB, TCON, TDRC, TIT2, TPE1, TSRC, USLT
        from mutagen.oggopus import OggOpus
        from mutagen.oggvorbis import OggVorbis
        from mutagen.wave import WAVE
    except ImportError as error:
        raise AudioError("Install mutagen to write audio tags. The release metadata JSON is still saved.", 500) from error

    title = str(meta.get("title") or "")
    artist = str(meta.get("artist") or "")
    album = str(meta.get("album") or "")
    genre = str(meta.get("genre") or "")
    year = str(meta.get("year") or "")
    lyrics = str(meta.get("lyrics") or "")
    isrc = str(meta.get("isrc") or "")
    suffix = path.suffix.lower()
    cover_bytes = cover.read_bytes() if cover and cover.is_file() else b""
    cover_mime = "image/png" if cover and cover.suffix.lower() == ".png" else "image/jpeg"

    def vorbis(audio) -> None:
        audio["TITLE"] = title
        audio["ARTIST"] = artist
        audio["ALBUM"] = album
        audio["GENRE"] = genre
        if year:
            audio["DATE"] = year
        if lyrics:
            audio["LYRICS"] = lyrics
        if isrc:
            audio["ISRC"] = isrc
        audio.save()

    if suffix == ".mp3":
        try:
            tags = ID3(str(path))
        except ID3NoHeaderError:
            tags = ID3()
        tags.delall("TIT2")
        tags.delall("TPE1")
        tags.delall("TALB")
        tags.delall("TCON")
        tags.delall("TDRC")
        tags.delall("TSRC")
        tags.delall("USLT")
        tags.delall("APIC")
        tags.add(TIT2(encoding=3, text=title))
        tags.add(TPE1(encoding=3, text=artist))
        tags.add(TALB(encoding=3, text=album))
        tags.add(TCON(encoding=3, text=genre))
        if year:
            tags.add(TDRC(encoding=3, text=year))
        if isrc:
            tags.add(TSRC(encoding=3, text=isrc))
        if lyrics:
            tags.add(USLT(encoding=3, lang="eng", desc="", text=lyrics))
        if cover_bytes:
            tags.add(APIC(encoding=3, mime=cover_mime, type=3, desc="Cover", data=cover_bytes))
        tags.save(str(path))
        return
    if suffix == ".flac":
        audio = FLAC(str(path))
        audio.clear_pictures()
        vorbis(audio)
        if cover_bytes:
            picture = Picture()
            picture.type = 3
            picture.mime = cover_mime
            picture.desc = "Cover"
            picture.data = cover_bytes
            audio.add_picture(picture)
            audio.save()
        return
    if suffix in {".ogg", ".opus"}:
        audio = OggOpus(str(path)) if suffix == ".opus" else OggVorbis(str(path))
        vorbis(audio)
        return
    if suffix == ".wav":
        audio = WAVE(str(path))
        try:
            tags = audio.tags if audio.tags is not None else ID3()
        except mutagen.MutagenError:
            tags = ID3()
        if audio.tags is None:
            audio.add_tags()
            tags = audio.tags
        tags.add(TIT2(encoding=3, text=title))
        tags.add(TPE1(encoding=3, text=artist))
        if year:
            tags.add(TDRC(encoding=3, text=year))
        if lyrics:
            tags.add(USLT(encoding=3, lang="eng", desc="", text=lyrics))
        audio.save()
        return
    raise AudioError(f"Tag writing is not available for {suffix} files.", 415)


def square_cover(source: Path, destination: Path, size: int = 3000) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    _run_ffmpeg([
        "-y", "-i", str(source),
        "-vf", f"scale={size}:{size}:force_original_aspect_ratio=increase,crop={size}:{size}",
        "-frames:v", "1",
        str(destination),
    ])


def render_video(audio: Path, image: Path | None, destination: Path, *, mode: str = "cover") -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if mode == "waves" or image is None:
        _run_ffmpeg([
            "-y", "-i", str(audio),
            "-filter_complex",
            "color=c=0x111210:s=1920x1080:r=30,format=yuv420p[bg];"
            "[0:a]showwaves=s=1920x1080:mode=cline:rate=30:colors=0xC8EF78[waves];"
            "[bg][waves]overlay=format=auto,format=yuv420p[v]",
            "-map", "[v]", "-map", "0:a",
            "-c:v", "mpeg4", "-q:v", "4",
            "-c:a", "aac", "-b:a", "192k",
            "-shortest",
            str(destination),
        ], timeout=30 * 60)
        return
    _run_ffmpeg([
        "-y", "-loop", "1", "-i", str(image), "-i", str(audio),
        "-vf", "scale=1920:1080:force_original_aspect_ratio=increase,crop=1920:1080,format=yuv420p",
        "-c:v", "mpeg4", "-q:v", "4",
        "-c:a", "aac", "-b:a", "192k",
        "-shortest",
        str(destination),
    ], timeout=30 * 60)


def lyrics_files(meta: dict, duration: float | None) -> tuple[str, str]:
    lyrics = str(meta.get("lyrics") or "").replace("\r\n", "\n").strip()
    text = lyrics + ("\n" if lyrics else "")
    lines = [line.strip() for line in lyrics.split("\n")]
    timed = [line for line in lines if line and not (line.startswith("[") and line.endswith("]"))]
    lrc_lines = [f"[ti:{meta.get('title') or ''}]", f"[ar:{meta.get('artist') or ''}]"]
    span = max(float(duration or 0), float(len(timed) or 1))
    cursor = 0.0
    step = span / max(len(timed), 1)
    for line in lines:
        if not line:
            lrc_lines.append("")
            continue
        if line.startswith("[") and line.endswith("]"):
            lrc_lines.append(line)
            continue
        minutes = int(cursor // 60)
        seconds = cursor - minutes * 60
        lrc_lines.append(f"[{minutes:02d}:{seconds:05.2f}]{line}")
        cursor += step
    lrc_lines.append("")
    note = "" if duration else "[00:00.00]Timing is estimated because the song duration was unknown.\n"
    return text, note + "\n".join(lrc_lines)


def build_release_package(output_dir: Path, source: Path, meta: dict) -> Path:
    """WAV 24-bit, FLAC, 320 kbps MP3, stems zip, 3000² cover, lyrics, and metadata JSON."""
    title = sonora_library.human_title_from_filename(source.name)
    safe = "".join(ch if ch.isalnum() or ch in "-_ " else "-" for ch in str(meta.get("title") or title)).strip() or "sonora-release"
    package_dir = output_dir / "Releases"
    package_dir.mkdir(parents=True, exist_ok=True)
    zip_path = package_dir / f"{safe}.zip"
    cover = sonora_library.cover_path(output_dir, source.name)
    duration = None
    try:
        _audio, sample_rate = read_audio(source)
        duration = len(_audio) / sample_rate
    except (AudioError, OSError):
        duration = None
    lyrics_txt, lyrics_lrc = lyrics_files(meta, duration)
    metadata = {
        "title": meta.get("title") or "",
        "artist": meta.get("artist") or "",
        "album": meta.get("album") or "",
        "genre": meta.get("genre") or "",
        "year": meta.get("year") or "",
        "isrc": meta.get("isrc") or "",
        "lyrics": meta.get("lyrics") or "",
        "source": source.name,
        "loudness": meta.get("loudness") or {},
        "engine": meta.get("engine") or "",
        "targets": {"integratedLufs": TARGET_LUFS, "truePeakDbtp": TARGET_TRUE_PEAK},
    }
    with tempfile.TemporaryDirectory(prefix="sonora-release-") as temporary:
        root = Path(temporary)
        wav_path = root / f"{safe}.wav"
        flac_path = root / f"{safe}.flac"
        mp3_path = root / f"{safe}.mp3"
        transcode(source, wav_path, kind="wav24")
        transcode(source, flac_path, kind="flac")
        transcode(source, mp3_path, kind="mp3")
        for tagged in (wav_path, flac_path, mp3_path):
            try:
                write_tags(tagged, meta, cover)
            except AudioError:
                pass
        stems_zip = root / "stems.zip"
        stem_folder = sonora_library.stems_dir(output_dir, source.name)
        with zipfile.ZipFile(stems_zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            if stem_folder.is_dir():
                for stem in sorted(stem_folder.glob("*.wav")):
                    archive.write(stem, stem.name)
        if cover:
            square_cover(cover, root / "cover.jpg", 3000)
        (root / "lyrics.txt").write_text(lyrics_txt, encoding="utf-8")
        (root / "lyrics.lrc").write_text(lyrics_lrc, encoding="utf-8")
        (root / "metadata.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if zip_path.exists():
            zip_path.unlink()
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for item in sorted(root.iterdir()):
                archive.write(item, item.name)
    return zip_path


def demucs_python() -> Path | None:
    override = os.environ.get("SONORA_DEMUCS_PYTHON", "").strip()
    candidates = [Path(override)] if override else []
    runtime = USER_DATA_DIR / "stems-runtime"
    if os.name == "nt":
        candidates.append(runtime / "Scripts" / "python.exe")
    else:
        candidates.append(runtime / "bin" / "python")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def demucs_available() -> bool:
    python = demucs_python()
    if python is None:
        try:
            import demucs  # noqa: F401
            return True
        except ImportError:
            return False
    completed = subprocess.run([str(python), "-c", "import demucs"], capture_output=True, timeout=60, check=False)
    return completed.returncode == 0


def separate_stems(source: Path, destination: Path, model: str) -> list[Path]:
    if model not in STEM_MODELS:
        raise AudioError("Choose htdemucs or htdemucs_6s.", 400)
    python = demucs_python()
    command_python = [str(python)] if python else [sys.executable]
    destination.mkdir(parents=True, exist_ok=True)
    work = destination / "_work"
    if work.exists():
        shutil.rmtree(work)
    env = os.environ.copy()
    env["CUDA_VISIBLE_DEVICES"] = ""
    completed = subprocess.run(
        [*command_python, "-m", "demucs", "-d", "cpu", "-n", model, "-o", str(work), str(source)],
        capture_output=True,
        text=True,
        timeout=60 * 60,
        check=False,
        env=env,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "Demucs failed.").strip()[-800:]
        raise AudioError(
            f"Stem separation failed. {DEMUCS_NOTICE} Details: {detail}",
            500,
        )
    produced = list(work.rglob("*.wav"))
    if not produced:
        raise AudioError("Demucs finished without writing stems.", 500)
    saved = []
    for stem in produced:
        target = destination / stem.name
        os.replace(stem, target)
        saved.append(target)
    shutil.rmtree(work, ignore_errors=True)
    return saved


def mix_stems(stem_files: dict[str, Path], settings: list[dict], destination: Path) -> dict:
    import numpy as np

    soloed = [item["name"] for item in settings if item.get("solo")]
    sample_rate = None
    mix = None
    for item in settings:
        name = item["name"]
        path = stem_files.get(name)
        if path is None or not path.is_file():
            continue
        if soloed and name not in soloed:
            continue
        if item.get("mute") and not soloed:
            continue
        audio, rate = read_audio(path)
        if sample_rate is None:
            sample_rate = rate
            mix = np.zeros_like(audio)
        if rate != sample_rate:
            raise AudioError("Stems have different sample rates and cannot be mixed.")
        gain = max(0.0, min(1.5, float(item.get("gain", 100)) / 100.0))
        length = min(len(mix), len(audio))
        mix[:length] += audio[:length] * gain
    if mix is None or sample_rate is None:
        raise AudioError("Choose at least one audible stem.", 400)
    peak = float(np.max(np.abs(mix)))
    if peak > 0.98:
        mix *= 0.98 / peak
    write_wav(destination, mix.astype(np.float32), sample_rate, subtype="PCM_24")
    return measure_loudness(destination)


def install_demucs_command() -> list[str]:
    if os.name == "nt":
        return ["py", "-3"]
    return [sys.executable]


def zip_stems(folder: Path, destination: Path) -> None:
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for stem in sorted(folder.glob("*.wav")):
            archive.write(stem, stem.name)


def wav_bytes_to_path(data: bytes, destination: Path) -> None:
    destination.write_bytes(data)
    try:
        audio, rate = read_audio(destination)
    except (AudioError, OSError):
        buffer = io.BytesIO(data)
        import soundfile as sf
        audio, rate = sf.read(buffer, dtype="float32", always_2d=True)
        write_wav(destination, audio, int(rate), subtype="PCM_16")
