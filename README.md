# Sonora Studio

Sonora Studio is a Windows desktop app that takes a lyric and a music direction through to a release package. The window is a local web UI (`index.html`, `app.js`, `studio.js`, `styles.css`) inside pywebview / WebView2. A stdlib Python bridge (`app_server.py`) talks to a music engine on this PC, saves songs under `%USERPROFILE%\Music\Sonora`, and keeps settings under `%LOCALAPPDATA%\Sonora Studio`.

Generation stays on the computer. Sonora does not host an audio API.

## Engines

The studio has a pluggable engine layer.

- **ACE-Step 1.5** is the default. Install and run it yourself, then leave the Generate page pointed at `http://127.0.0.1:8001`. Sonora does not bundle or download the code or the weights. The code is MIT. The weight repositories are tagged MIT; see `LICENSES/THIRD_PARTY.md` for the open confirmation question.
- **ACE Music v1 Flash** is optional. If you already installed the official CLI, set the engine to Flash and the host (usually `http://127.0.0.1:23765`). The installer never downloads `acemusic.exe` or the Flash weights. Flash's Community License needs a separate written permission before anyone redistributes those weights or offers Flash as the generation app. A personal install is the user's own acceptance of that license. The Generate page shows the required ACE Music link when Flash is selected.
- Caption limits follow the engine. Flash shares one 4096-character budget between the description and the lyrics. ACE-Step 1.5 sends them as separate fields, up to 4096 and 10000 characters, without the old 75-character music-direction cap. `vocalLanguage` is sent to ACE-Step and written into the Flash caption.

When ACE-Step 1.5 **base** is the loaded model, Edit can run Extract, Lego, and Complete. Turbo does not implement those tasks.

## Stems, master, release

Edit can separate a song with Demucs `htdemucs` (4 stems) or `htdemucs_6s` (6 stems) on CPU, so the job does not take the generator's GPU. Demucs is not bundled. The weights are not licensed for redistribution; the Edit page asks before it installs a local CPU runtime or runs a separation. Each stem can be played, muted, soloed, leveled, exported, or copied into the sample library.

The streaming master aims at about **-14 LUFS integrated** and **-1 dBTP** true peak, with a preview before it writes a new 24-bit WAV. Original takes stay put.

Release writes ID3, FLAC, and Vorbis-style tags (title, artist, album, genre, year, lyrics, ISRC) when mutagen is installed, accepts a cover image, and can call `SONORA_COVER_COMMAND` if you set one. The command reads the prompt on stdin and prints an image path. Export builds a zip with:

- 24-bit WAV, FLAC, and 320 kbps MP3
- `stems.zip` when stems exist
- `cover.jpg` at 3000×3000 when a cover exists
- `lyrics.txt`, an estimated `lyrics.lrc`, and `metadata.json`

An optional MP4 uses the bundled LGPL FFmpeg build (MPEG-4 video, not H.264, because this FFmpeg is LGPL). One mode holds the cover; the other draws a waveform.

Publish opens a checklist for **AethrMusik** (primary), DistroKid, YouTube, SoundCloud, and Bandcamp. Aethr's public MCP server at `https://aethrmusik.com/mcp` is for Aethr Create (images, video, music generation, upscales) with a personal API key. It is not a documented track-upload API. Sonora stores a key you type in `%LOCALAPPDATA%\Sonora Studio\secrets.json`, probes the tool list, and otherwise opens https://aethrmusik.com/uploads with the package path on screen. The key is never committed.

## Windows app and installer

Build `dist/SonoraStudio.exe` with `pyinstaller --noconfirm sonora.spec`, then `dist/SonoraStudioSetup.exe` with `pyinstaller --noconfirm --distpath dist --workpath build/sonora_setup sonora_setup_installer.spec`. The per-user installer does not need an administrator. It checks or installs Microsoft's signed WebView2 Evergreen Runtime, copies the LGPL FFmpeg runtime and `LICENSES/THIRD_PARTY.md`, and creates Start menu and optional desktop shortcuts.

It does **not** download ACE-Step, ACE Music Flash, or Demucs. Songs still default to `%USERPROFILE%\Music\Sonora`. Existing `config.json` keys, including an older Flash path, are left in place.

`python sonora_setup.py` prints a read-only readiness report. `python sonora_setup.py --json` emits JSON. Development startup is `start-sonora.bat` (Windows, Python 3.14 with pywebview). The bridge also runs on its own with `python app_server.py` for UI work.

Useful environment variables: `SONORA_ENGINE` (`acestep` or `flash`), `ACESTEP_HOST`, `ACEMUSIC_HOST`, `SONORA_ACESTEP` is not required, `SONORA_OUTPUT_DIR`, `SONORA_USER_DATA_DIR`, `SONORA_FFMPEG_DIR`, `SONORA_DEMUCS_PYTHON`, `SONORA_COVER_COMMAND`, `SONORA_PORT`.

## Develop and test

Python dependencies for the bridge and tests:

```bash
pip install -r requirements.txt
pip install -r requirements-dev.txt
pytest
```

Optional stems, CPU wheels only:

```bash
pip install -r requirements-stems.txt
```

Tests mock the music engines. They do not run GPU generation. They cover caption limits, vocal language, library titles, delete, cancel, 320 kbps MP3, loudness, tags, the release zip, and the Aethr manual publish plan.

On Windows, after installing:

1. Launch Sonora Studio. The window should open even if no engine is running.
2. Write a short lyric and open Generate. ACE-Step should be selected. Start ACE-Step's API, or switch to Flash only if you installed it yourself.
3. Generate one take. Confirm the library shows the title you typed, not only the filename.
4. Open Edit, measure loudness, preview the master, and save it as a new WAV.
5. If you opt into Demucs, separate on CPU and mute a stem, then save the mix.
6. Open Release, fill metadata, import a cover, export the package, and open the Aethr checklist. Confirm no API key appears in the project folder.

## Licensing

Read `LICENSES/THIRD_PARTY.md` before sharing a build. Short version: the app and the LGPL FFmpeg/LAME runtime in this repository can be redistributed with their notices and source. ACE-Step weights are not in the installer. Flash and Demucs weights must not be added to the installer without the permission those licenses still require. A few items are still the owner's to confirm; they are listed at the bottom of that file.
