# Sonora Studio

Sonora Studio is a Windows desktop app that takes a lyric and a music direction through to a release package. The window is a local web UI (`index.html`, `app.js`, `studio.js`, `styles.css`) inside pywebview / WebView2. A stdlib Python bridge (`app_server.py`) talks to a music engine on this PC, saves songs under `%USERPROFILE%\Music\Sonora`, and keeps settings under `%LOCALAPPDATA%\Sonora Studio`.

Generation stays on the computer. Sonora does not host an audio API.

## Download

Installers are published on [GitHub Releases](https://github.com/CaszGamerMD/sonora/releases). Download **SonoraSetup.exe**. It installs Sonora for the current Windows user, adds Start menu and optional desktop shortcuts, registers an uninstaller, and includes the LGPL FFmpeg runtime and license notices. It does not include a music engine or model weights. Leave **Set up ACE-Step** checked if you want Sonora to download the official ACE-Step package the first time it opens.

Windows SmartScreen may say “Windows protected your PC” because these builds are not code-signed. Choose **More info**, then **Run anyway**. Code signing is an optional later step. This repository does not store a certificate or any signing secret.

**SonoraStudio-portable.zip** is the same app, FFmpeg, and license files without the setup window. Unzip it and run `SonoraStudio\SonoraStudio.exe`.

Every push and pull request builds these files in GitHub Actions. Publishing a GitHub Release, or pushing a version tag such as `0.1.0` or `v1.0.0`, attaches them to that release. See [Cutting a release](#cutting-a-release).

## Engines

The studio has a pluggable engine layer. Sonora starts the one that is actually available instead of failing with a connection error.

- **ACE-Step 1.5** is the default. Press **Set up ACE-Step**, or generate once when nothing else is installed, and Sonora downloads the official Windows package from `https://files.acemusic.ai/acemusic/win/ACE-Step-1.5.7z` into `%LOCALAPPDATA%\Sonora Studio\ACE-Step-1.5`. You can also point that button at a folder you already have. The package does not contain the weights. When Sonora starts `api_server.py`, ACE-Step downloads them from Hugging Face. The launch uses CPU offload and the `acestep-5Hz-lm-0.6B` language model, the same small-VRAM defaults as the earlier local build. If port 8001 is taken by something else, Sonora uses the next free port through 8010. It reuses an ACE-Step that is already healthy, and it stops only the process it started when the window closes. The code is MIT. The weight repositories are tagged MIT; see `LICENSES/THIRD_PARTY.md` for the open confirmation question.
- **ACE Music v1 Flash** is optional and is never downloaded. If `acemusic.exe` is already on the PC, Sonora finds it and can start it. If ACE-Step is not installed and Flash is, Sonora switches to Flash so generation works. The installer never downloads `acemusic.exe` or the Flash weights. Flash's Community License needs a separate written permission before anyone redistributes those weights. The Generate page shows the required ACE Music link when Flash is selected.

The first launch opens a startup window while Sonora downloads the ACE-Step package, extracts it, starts the engine, or waits for Hugging Face to finish the model weights. Flash setup, model download, and service start use the same window. It names the current step, shows megabytes, speed, and time remaining when the size is known, and elapsed time otherwise, plus a short tail of the log. **Open logs folder** opens the log directory. Closing the window is safe: a package download stops on a `.part` file and resumes next time, and extraction does not start from that partial file.

If the selected engine is down, the Generate page says so in plain language and offers **Start**, **Set up ACE-Step**, and **Switch to Flash** when that copy is installed. The startup log is on the same page.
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

Build the `dist/SonoraStudio` folder with `pyinstaller --noconfirm sonora.spec`, then `dist/SonoraSetup.exe` with `pyinstaller --noconfirm --distpath dist --workpath build/sonora_setup sonora_setup_installer.spec`. Sonora Studio is a folder build: launching it does not unpack into a temporary directory. The local bridge runs inside that same process, on a background thread, instead of starting a second copy of the exe. The setup program is still one file and shows its splash immediately. Sonora Studio opens a status window instead. Task Manager names them **Sonora Setup** and **Sonora Studio**. An upgrade removes a previous one-file `SonoraStudio.exe` so shortcuts open the exe inside the new folder. The per-user installer does not need an administrator. It checks or installs Microsoft's signed WebView2 Evergreen Runtime, copies the LGPL FFmpeg runtime and `LICENSES/THIRD_PARTY.md`, and creates Start menu and optional desktop shortcuts. A checkbox can open Sonora afterward and start the ACE-Step download. GitHub Actions does this build on `windows-latest`; see `.github/workflows/windows-installer.yml`.

It does **not** bundle ACE-Step, ACE Music Flash, or model weights. The app downloads the official ACE-Step package later, from inside the studio. Songs still default to `%USERPROFILE%\Music\Sonora`. Existing `config.json` keys, including an older Flash path, are left in place.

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

Tests mock the music engines, subprocess launches, and the ACE-Step download. They do not run GPU generation or download the package. They cover caption limits, vocal language, library titles, delete, cancel, 320 kbps MP3, loudness, tags, the release zip, the Aethr plan, friendly connection errors, the 0.6B offload launch, a busy port, and Flash startup without a download URL.

Playback runs in Sonora's own process through WASAPI on Windows, using miniaudio. WebView2's player is a different process (`msedgewebview2.exe`), and Discord's window share only hears the process that owns the shared window, so the page's `<audio>` element never showed up in that capture. The song player, takes, stem mix, sample preview, and master preview now open the sound device inside Sonora. There isn't a reliable WebView2 switch that moves that audio session into the host process; forcing Chromium's audio service in-process still leaves it inside `msedgewebview2.exe`.

To verify in Discord on Windows: install this build, play a song, share the Sonora window (not the whole screen), and turn on the window's audio. You should hear the song, and the Windows volume mixer should list Sonora Studio rather than only Microsoft Edge WebView2. Mute, seek, and the stem mixer's mute, solo, and volume should follow what you hear. Then share a different window and confirm Sonora's audio is not coming from that share.

On Windows, after installing:

1. Launch Sonora Studio. The window should open even if no engine is running.
2. Write a short lyric and open Generate. If Flash is already installed, Sonora starts that copy. Otherwise press Set up ACE-Step and wait until the log says the server is up. A refused connection should say "ACE-Step isn't running," with Start, Set up ACE-Step, and Switch to Flash.
3. Generate one take. Confirm the library shows the title you typed, not only the filename.
4. Open Edit, measure loudness, preview the master, and save it as a new WAV.
5. If you opt into Demucs, separate on CPU and mute a stem, then save the mix.
6. Open Release, fill metadata, import a cover, export the package, and open the Aethr checklist. Confirm no API key appears in the project folder.

## Cutting a release

Publish a release on GitHub. Open [Releases](https://github.com/CaszGamerMD/sonora/releases), draft a new release, and choose or create the tag. `0.1.0` and `v0.1.0` both work. Write the notes in that form; GitHub can generate them there. When you publish, the Windows workflow runs the tests, builds `SonoraSetup.exe` and `SonoraStudio-portable.zip`, and attaches those files to the release you just published. The release name and notes you entered stay as you wrote them. Publishing the same tag again replaces those two files.

Pushing a tag does the same build and creates the GitHub Release when one does not exist yet:

```bash
git tag v1.0.0
git push origin v1.0.0
```

`git tag 0.1.0` works too. That path fills in generated notes when it creates the release.

To attach the files to a release that is already published, such as 0.1.0: open **Actions**, choose **Windows installer**, choose **Run workflow**, leave the branch on `main`, and enter the tag `0.1.0`. The run checks out that tag, builds it, and uploads the installer and the portable zip onto that release, replacing assets that are already there.

No certificate, token, or other secret is required. Signing the executables can be added later; do not commit a certificate or a signing password.

## Licensing

Read `LICENSES/THIRD_PARTY.md` before sharing a build. Short version: the app and the LGPL FFmpeg/LAME runtime in this repository can be redistributed with their notices and source. ACE-Step weights are not in the installer. Flash and Demucs weights must not be added to the installer without the permission those licenses still require. A few items are still the owner's to confirm; they are listed at the bottom of that file.
