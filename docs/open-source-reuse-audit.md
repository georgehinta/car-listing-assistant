# Open-Source Reuse Audit — Initial

**Date:** 2026-11-17 · **Method:** local commands (`ollama`, `docker`, `curl`) and GitHub REST API via `gh`.
Only facts checked directly are recorded. Star counts and activity dates are from the GitHub API on the date above.
Code quality, security, and fitness have **not** been reviewed yet; that is marked "Not evaluated".

This copy keeps the sections that apply to the car listing app. Sections 1, 5 and 9 covered other parts of
the private project it comes from, and section 3 was a survey of other projects. They were left out.

## 2. Core platform licenses (verified from repository license files)

| Repository | License | Stars | Notes for this project |
|---|---|---|---|
| [ollama/ollama](https://github.com/ollama/ollama) | MIT | 187,451 | No restrictions for local use |
| [ollama/ollama-python](https://github.com/ollama/ollama-python) | MIT | 10,717 | Optional client; Milestone 02 may use the standard library instead to avoid an install |
| [n8n-io/n8n](https://github.com/n8n-io/n8n) | Sustainable Use License (`LICENSE.md`); `.ee.` files under separate enterprise license | 210,917 | Fair-code, not OSI open source. Internal business use is the intended use; read the license before offering it as a service to others |
| [open-webui/open-webui](https://github.com/open-webui/open-webui) | "Open WebUI License" (custom, BSD-style text) | 158,972 | Custom license, not plain BSD. Read the branding clauses before any redistribution |
| [microsoft/playwright-python](https://github.com/microsoft/playwright-python) | Apache-2.0 | 15,117 | Candidate for browser automation (Milestone 04). **Not installed** |
| Qwen3 model weights (via Ollama) | Apache-2.0 | — | From `ollama show qwen3:8b --license` |

## 4. Added 2026-11-17 (Milestone 03 planning)

| Component | License | How verified | Role | Status |
|---|---|---|---|---|
| [python-pillow/Pillow](https://github.com/python-pillow/Pillow) 12.0.0 | MIT-CMU | `LICENSE` file via GitHub API; package metadata `License-Expression: MIT-CMU`; already installed (`import PIL`) | Photo orientation, resizing, compression | Installed; **use not yet approved** |
| Tailscale | Not checked | `tailscale` not found on PATH or in Program Files | Private HTTPS access from iPhone | Not installed |
| Ollama vision models | Not checked | None installed (`/api/tags` lists only `qwen3:8b`, `qwen3:14b`) | Screenshot extraction | To benchmark in Milestone 03 |

## 6. Video tooling — verified 2026-11-19

- HyperFrames 0.9.70: installed npm package metadata reports Apache-2.0; upstream
  [LICENSE](https://github.com/heygen-com/hyperframes/blob/main/LICENSE) is Apache-2.0.
  Reuse: existing CLI for template layout checks and rendering. The app pins the cached version and
  invokes npx with `--offline`, with telemetry and update checks disabled.
- GSAP 3.15.0: vendored file preserves its license notice, linked to the
  [standard license](https://gsap.com/standard-license/). This is a custom license, not Apache/MIT.
  The current license permits commercial use and prohibits competing visual animation builders;
  its FAQ explicitly permits AI-generated code and discusses niche visual tools. This app only swaps
  content and presets in a fixed animation; it exposes no animation timeline or animation authoring.
  File SHA-256: `92bb9a96476f983d212a2bc4f54c889039c1696dd4461d40a736860938570fbb`.
- FFmpeg: reuse the existing local executable for H.264 encoding and poster extraction; no binary is
  redistributed by this repository. Node.js and HyperFrames reuse was approved by the owner on
  2026-11-19. No package installation is performed by the app.

Earlier installed-tool inventories above describe their original dates, not the current machine.

## 7. Video voice and music — verified 2026-11-20

Owner-approved on 2026-11-19 (free local voice) and 2026-11-20 (voice and music in the app's videos).
Nothing here is called over the network or charged for.

- Kokoro-82M voice model (`kokoro-v1.0.onnx`, downloaded by HyperFrames' `tts` command into
  `~/.cache/hyperframes/tts/`): Apache-2.0 per its Hugging Face model card (Kokoro-82M).
  Not committed to this repository.
- kokoro-onnx 0.6.1 (pip, user install): MIT, from its `LICENSE` file. onnxruntime 1.32.0: MIT, from its
  package metadata. soundfile 0.14.0: BSD-3-Clause, from its package metadata.
- phonemizer 3.6.0 and espeak-ng (through espeakng-loader 0.2.4), installed with kokoro-onnx: GPL-3.0.
  They run as separate local tools and are not distributed by this repository. GPL conditions apply only
  to redistribution. The speech they help produce is not covered. Revisit this if the app is ever packaged
  for others.
- Music: "A Trap Beat", [Freesound 721440](https://freesound.org/s/721440/), CC0 1.0,
  per Openverse metadata. The first 24 seconds are loudness-normalised with fades and committed as
  `agents/car_video/template/assets/audio/trap-beat.mp3`. CC0 requires no credit, so the credit is here
  for the record.

## 8. Photo polish — verified 2026-11-20

- darktable 5.6.2, installed with the owner's approval through winget (`darktable.darktable`) into
  `%LOCALAPPDATA%\Programs\darktable`. Licence: GPL-3.0, per winget's package metadata and the bundled
  `LICENSE.txt`. The app runs `darktable-cli.exe` as a separate program with its own config folder
  (`DATA_DIR/darktable`). No darktable code is copied into, linked with or distributed by this repository,
  so the GPL's conditions are not triggered.
- The car look is assembled at runtime from darktable's own built-in presets: the tone equalizer
  "compress shadows/highlights | EIGF | medium", local contrast "clarity", color balance rgb
  "basic colorfulness | standard", and sharpen. No third-party presets or models are used.
- Background removal (RF-DETR-Seg plus LaMa ONNX) was tested and dropped on 2026-11-20. The owner judged the
  results worse than the originals. The model files are still in `~/.cache/car-photos/models`; the app does
  not use them.

## 10. Moving video background — verified 2026-11-25

Used by `agents/car_video/motion.py` and `motion_blender.py`. Both run on this PC; nothing is sent out.

- Blender 5.3 (run as a separate program, `blender -b`): GPL-3.0-or-later, per its installed
  `license/license.md`. The app only starts it; no Blender code is copied into this repository,
  and rendered videos are the owner's.
- Depth Anything V2 Small, ONNX weights (`%LOCALAPPDATA%/ai-hq-models/depth-anything-v2-small/model.onnx`):
  Apache-2.0, per the model-card metadata of
  [depth-anything/Depth-Anything-V2-Small](https://huggingface.co/depth-anything/Depth-Anything-V2-Small) and
  [onnx-community/depth-anything-v2-small](https://huggingface.co/onnx-community/depth-anything-v2-small).
  Only the Small model is approved; the larger variants were not checked and must not be swapped in unverified.
- onnxruntime, numpy and Pillow: already in the app's Python for the local voice (section 7). No new install.

