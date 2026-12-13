# Sonora Studio third-party notices

This notice is informational. It is not legal advice. The owner should have a lawyer review it before a public release.

Sonora Studio's own application code is distributed by its owner under the terms they choose for this repository. The components below are separate. **The Windows installer does not download or bundle ACE-Step weights, ACE Music Flash, or Demucs weights.**

## What the shipped app includes

| Component | What ships | License | Redistribution |
| --- | --- | --- | --- |
| Sonora application | UI, local bridge, installer | Owner's repository terms | Yes, without the models below |
| FFmpeg 8.1.3 shared build | `third_party/ffmpeg-lgpl/` | LGPL v2.1 or later | Yes, with the source, patches, and license texts already in that folder |
| LAME 4.1 (`libmp3lame`) | Shared DLL beside FFmpeg | GNU LGPL v2 (LAME's notice) | Yes, when the LGPL obligations and LAME acknowledgement are kept |
| Python libraries installed with the app (mutagen, NumPy, SciPy, soundfile, pywebview, miniaudio) | Only if the packager installs them into the build | Their own permissive licenses (BSD, MIT, and similar). miniaudio is MIT. | Yes, keep their notices |

FFmpeg in this tree was built with GPL, version-3, nonfree, and autodetection disabled. It is an LGPL build. The DLLs sit in a replaceable `ffmpeg/` folder next to the app so a recipient can swap them, which is what the LGPL requires. Corresponding source archives and the patches used to build them are in `third_party/ffmpeg-lgpl/`. LAME asks for a credit and a link to https://lame.sourceforge.io/. MP3 patent claims that used to restrict LAME have expired in the jurisdictions that published those expirations; confirm the jurisdiction you ship to.

## ACE-Step 1.5 (default engine, not bundled)

- Code repository: https://github.com/ACE-Music/ACE-Step-1.5
- Code license: MIT (Copyright 2026 ACEStep). The MIT text is in that repository's `LICENSE`.
- Weights: the Hugging Face model card for `ACE-Music/Ace-Step1.5` is tagged **MIT**. The language models are derived from Qwen, which is Apache 2.0.
- Open question: GitHub issue [ACE-Music/ACE-Step-1.5#1392](https://github.com/ACE-Music/ACE-Step-1.5/issues/1392) asks the maintainers to confirm in writing that the MIT tag covers the weights (not only the code), that commercial use of generated music is allowed, and that the Qwen captioner adds no extra restriction. As of 13 December 2026 that issue has no maintainer reply, and the weights repository may not contain its own `LICENSE` file.

Sonora can download the official Windows portable package (`https://files.acemusic.ai/acemusic/win/ACE-Step-1.5.7z`) when you press Set up ACE-Step. That package is the app and its embedded Python runtime, not the model weights. The API server then downloads the weights from Hugging Face into your model folder. The installer does not contain either one.

**Owner action:** do not put the weights inside the installer unless you are satisfied the MIT tag is enough, or until the maintainers confirm issue 1392. If you later auto-download the weights, ship the MIT notice and the Apache 2.0 notice for the Qwen-derived LM.

## ACE Music v1 Flash (optional engine, never bundled)

- Code: Apache License 2.0 (the Flash CLI repository).
- Weights: ACE Music v1 Flash Community License Agreement, Copyright © 2026 TimeDomain, Inc. Text: https://huggingface.co/ACE-Music/ACE-Music-V1-Flash/blob/main/LICENSE
- The language model is derived from Qwen3.5-2B-Base (Apache 2.0).

The Community License allows a person to run the weights locally. It also says:

- Distributing the weights, or a product that contains them, requires giving recipients the agreement and the NOTICE line in section 3.
- A product that uses the weights must show a legible "ACE Music" link to https://acemusic.ai on the create/play screen (section 3). Sonora shows that link on the Generate page when Flash is the selected engine.
- **Section 4.3:** offering the weights to other people as an application whose main purpose is generating music from their prompts or lyrics needs a **separate written license**, whatever the revenue. A personal install by the end user is their own acceptance of the agreement. Sonora downloading Flash for them would be Sonora distributing it.

**Owner action:** do not re-enable the old installer download of `acemusic.exe` or the model files unless ACE Music gives that written license. Users who already installed Flash can select it and point Sonora at `acemusic.exe`.

## Demucs (optional stems, never bundled)

- Code: MIT, Copyright Facebook, Inc. and its affiliates. https://github.com/adefossez/demucs
- Weights: **not cleared for redistribution.** The maintainer has said the pretrained weights are research artifacts. `htdemucs` was trained on MUSDB plus other songs; MUSDB's terms are research-oriented. The maintainer's README says the 6-stem `htdemucs_6s` weights were trained on an internal Meta set and that a CC-BY-NC license is the likely reading, and that they cannot grant a commercial license.

Sonora can run Demucs on CPU (`-d cpu`, `CUDA_VISIBLE_DEVICES` cleared) after the user explicitly installs it. The first run may download weights from the upstream project. That download is the user's, not something this installer performs.

**Owner action:** do not ship `htdemucs` or `htdemucs_6s` weights, and do not describe stem separation as a cleared commercial feature of the redistributed app. If you need stems you can ship, choose a model with a license that allows it.

## AethrMusik

Publishing to Aethr is a user action with the user's account. Sonora does not receive or store an Aethr password. An optional personal API key is saved only in `%LOCALAPPDATA%\Sonora Studio\secrets.json` (or the `SONORA_USER_DATA_DIR` you set) and is never written into this repository.

## What the owner still needs to do

1. Decide whether the ACE-Step MIT tag is enough for any future auto-download. Until then, leave the weights out. Written confirmation on issue 1392 would close the gap.
2. Do not distribute ACE Music Flash without a written license from TimeDomain / ACE Music if Sonora is the thing that installs or offers it.
3. Do not bundle Demucs weights. Keep the stem installer opt-in.
4. Have counsel glance at the FFmpeg/LAME LGPL folder before a wide public release. The source and replaceable binaries are already in the tree; this file is not a clearance letter.
5. If you redistribute Qwen-derived weights yourself, keep the Apache 2.0 notices.
