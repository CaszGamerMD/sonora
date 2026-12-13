# Sonora Studio

Sonora Studio is a Windows desktop lyric-to-song app intended to run locally with **ACE Music v1 Flash**. It saves generated songs and imported samples under `%USERPROFILE%\Music\Sonora`, and keeps the app settings, logs, and Flash CLI outside the app folder. Music generation and post-processing use local services; there is no hosted audio-generation backend.

## Windows app and installer

Build `dist/SonoraStudio.exe` with `pyinstaller --noconfirm sonora.spec`, then build `dist/SonoraStudioSetup.exe` with `pyinstaller --noconfirm --distpath dist --workpath build/sonora_setup sonora_setup_installer.spec`. The per-user installer does not require administrator access. It checks or installs Microsoft's signed WebView2 Evergreen Runtime, downloads the official ACE Music Flash Windows CLI, verifies its published SHA-256 checksum, and creates Start menu and optional desktop shortcuts. The CLI and user settings are installed under `%LOCALAPPDATA%\Sonora Studio`; model weights default to `%USERPROFILE%\AI\ACE-Music-Flash\models` and remain separate from the installer.

On first launch, ACE Music Flash prepares a local inference environment and may download about 13 GB of model files, plus additional runtime and download-cache data. The managed environment and cache stay under `%LOCALAPPDATA%\\Sonora Studio`; models default to `%USERPROFILE%\\AI\\ACE-Music-Flash\\models`. Allow at least 15 GB on the model drive and additional free space for runtime setup, and keep an internet connection available. Sonora searches for the Flash service on `127.0.0.1:23765` through `23784`, and chooses a free bridge port from `5174` through `5199`. It does not stop services on other ports, including existing services on `8001` or `5174`. The older ACE-Step installation and model folders are left untouched.

The installer asks the user to accept ACE Music v1 Flash's Community License Agreement for local use. **That acknowledgement does not authorize distributing the model weights or offering the generation app to others. Sonora is not share-ready until ACE Music grants the separate written license required for that use.** Do not distribute the app or weights before that license is obtained.

## Release status — not share-ready

The bundled FFmpeg/LAME build and its source and notice materials are documented under `third_party/ffmpeg-lgpl/`, but their redistribution status still needs review. A clean-Windows/first-run test and final packaged installer/app tests also remain open. Keep all three release gates open: ACE Music distribution licensing, FFmpeg legal/source-material review, and clean-Windows validation. Local use or a successful build is not distribution clearance.

## Local features

- Write lyrics and describe genre, mood, instruments, arrangement, vocals, and production. Generation accepts up to two variations in one batch. The Flash engine receives a music caption, lyrics, BPM, key, and meter as supported by its API.
- Imported audio stays in the local sample library. Samples can be auditioned, trimmed, pitch/speed adjusted, leveled, and filtered; optional sample blending and tonal finishing are applied locally after generation. Flash does **not** support ACE-Step's audio-analysis, prompt-polishing, or sample-as-reference features; those controls are clearly disabled.
- Generated songs appear in the local library. MP3 export uses the bundled local FFmpeg runtime and a native Save As dialog; the source song remains unchanged.
- GPU and driver compatibility depend on the user's PC. Check ACE Music Flash's hardware guidance before setup; the installer does not guarantee a working CUDA environment.

`python sonora_setup.py` prints a read-only local readiness report; `python sonora_setup.py --json` emits JSON. It does not start or stop services. Development startup is available through `start-sonora.bat`. User path overrides include `SONORA_FLASH_INSTALL_DIR`, `SONORA_FLASH_EXE`, `SONORA_FLASH_MODELS_DIR`, `SONORA_OUTPUT_DIR`, `SONORA_USER_DATA_DIR`, `SONORA_LOG_DIR`, and `SONORA_APP_DIR`.
