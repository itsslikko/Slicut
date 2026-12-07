# SliCut

[![SliCut Tests](https://github.com/itsslikko/Slicut/actions/workflows/tests.yml/badge.svg)](https://github.com/itsslikko/Slicut/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-red.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/release/itsslikko/Slicut?include_prereleases&label=release&color=E53935)](https://github.com/itsslikko/Slicut/releases)

A fast, offline-first Linux desktop video editor built with **PySide6 (Qt6)**, **libmpv**, **FFmpeg**, and **NumPy** — tuned for smooth editing and low-CPU exports even on 8 GB RAM laptops.

![SliCut Timeline & Preview](assets/screenshot.png)

> **Latest Release (`v4.2.0`):** Verified on **Fedora KDE Plasma (Wayland), 11th-Gen Intel Core i3 (Intel UHD VAAPI), 8 GB RAM**.
> Testing feedback is welcome on **NVIDIA (NVENC/CUDA)**, **AMD VAAPI**, **Ubuntu / Debian / Arch**, and **no-libmpv** setups — please [open a bug report](https://github.com/itsslikko/Slicut/issues/new?template=bug_report.yml) if anything falls back or breaks.

## Key Features
- **Hardware-Accelerated Preview & Multi-Track Audio:** Native OpenGL `libmpv` playback with PipeWire hardware audio-clock slaving (up to 10 simultaneous audio tracks), real-time Audio FX (`lavfi`), live Fade In/Out curves, VFR import warnings, and a `Full / 1/2 / 1/4` preview quality toggle.
- **4-Tier Hybrid GPU Smart-Segment Export:** Automatically splits timelines across Pure-GPU VAAPI/CUDA VRAM (`setpts`, `scale_vaapi`/`scale_cuda`, `procamp_vaapi`, `sharpness_vaapi`), native C FFmpeg filters (`fps` applied before CPU FX), baked static PNG overlays, and the Python `UnifiedCompositor` safety net — with automatic per-segment fallbacks, temp-folder disk fallback (`~/.cache/slicut/tmp`), and a 180 s stall watchdog.
- **Unified Single-Engine Compositor:** 62 video FX, 58 transitions (plus custom luma-matte wipes), 28 audio FX, 14 built-in text/caption presets, 10 procedural motion graphics, Bezier keyframe curves, `.cube` 3D LUTs, chroma key, crop, background removal, and 2D character bone rigging.
- **Creator Kits (`.slicutpack`) & Community Browser:** Ships with 3 offline Starter Kits (YouTube & Shorts, Gaming & Phonk, Cinema & Documentary) plus a thumbnail-grid Community Kits Browser with detail previews, SHA-256 verification, atomic staging, and ZIP-safety validation.
- **Project Safety:** Atomic project saves with `.bak` backups, autosave crash recovery, integer `schema_version` migrations, persistent Media Bin state, missing-media relinking, and output + temp-folder export pre-flight checks.
- **Optional Offline AI Tools:** Natural local voiceovers with **Kokoro-ONNX** (plus lightweight **Piper TTS**) and offline auto-captions with **Faster-Whisper** (`av<19` pinned) — all version-pinned and installed on-demand with explicit confirmation inside **Settings → AI Tools**.

## System Requirements
- **OS:** Linux (tested on Fedora KDE Plasma / Wayland; works on Ubuntu, Debian, Arch)
- **Python:** Python 3.12 or 3.13 recommended (`run.sh` automatically prefers `python3.13`)
- **System Libraries:** `ffmpeg`, `ffprobe`, `libmpv`, `espeak-ng` (optional, for Kokoro TTS), and optional hardware acceleration (Intel VAAPI `intel-media-driver`, AMD VAAPI `mesa-va-drivers`, or NVIDIA NVENC)

## Installation & Running

### 1. Install System Dependencies
**Fedora:**
```bash
sudo dnf install ffmpeg mpv-libs mpv-devel intel-media-driver libva-utils espeak-ng
```
*(AMD GPUs on Fedora: install `mesa-va-drivers-freeworld` from RPM Fusion for H.264 VAAPI.)*

**Ubuntu / Debian:**
```bash
sudo apt install python3-venv ffmpeg libmpv2 libmpv-dev libxcb-cursor0 espeak-ng
```

**Arch Linux:**
```bash
sudo pacman -S ffmpeg mpv espeak-ng
```

### 2. Launch SliCut
Run the launcher script — it automatically creates `.venv` (preferring Python 3.13), installs Python packages from `requirements.txt`, and opens SliCut:
```bash
chmod +x run.sh
./run.sh
```
*(On KDE Plasma, you can also right-click `run.sh` in Dolphin → **Run in Konsole**.)*

### 3. Add KDE Application Launcher Icon (Optional)
```bash
chmod +x install_desktop_icon.sh
./install_desktop_icon.sh
```
This registers **SliCut** with its icon in your Application Launcher and lets you open `.slicut.json` files directly.

## Running Tests
```bash
.venv/bin/python -m unittest discover -s tests -v
```

## Troubleshooting

### `libmpv.so` not detected (FFmpeg preview fallback)
SliCut still runs using its FFmpeg frame decoder, but installing `libmpv` unlocks smooth GPU playback and multi-track audio:
- **Fedora:** `sudo dnf install mpv-libs mpv-devel`
- **Ubuntu/Debian:** `sudo apt install libmpv2 libmpv-dev`

### VAAPI hardware encoding not working / no `/dev/dri/renderD128`
- Check **Settings → Playback & Performance** to pick your detected `/dev/dri/renderD*` node or switch **Video Encoder** to **Auto** / **Software CPU (`libx264`)**.
- On Intel GPUs (Fedora), install `intel-media-driver` and verify with `vainfo`.
- If a hardware encoder fails at export start, SliCut automatically falls back to software `libx264`.

### Optional AI tools (`faster-whisper` / `kokoro-onnx`) fail to build on Python 3.14/3.15
Delete `.venv` and re-run `./run.sh` with `python3.13` installed (`sudo dnf install python3.13`) so prebuilt wheels are used.

## Default Keyboard Shortcuts
Presets for **Premiere Pro**, **DaVinci Resolve**, **Kdenlive**, and **CapCut** are also available in **Settings → Keyboard Shortcuts**.

| Action | Default Shortcut |
| :--- | :--- |
| Play / Pause | `Space` |
| Stop Playback | `Escape` |
| Shuttle Back (J) | `J` |
| Shuttle Pause (K) | `K` |
| Shuttle Forward (L) | `L` |
| Step Back 1 Frame | `Left` |
| Step Forward 1 Frame | `Right` |
| Split Clip at Playhead | `S` |
| Delete Selected Item / Clip | `Delete` |
| Ripple Delete Clip | `Shift+Delete` |
| Undo | `Ctrl+Z` |
| Redo | `Ctrl+Y` |
| Copy Clip | `Ctrl+C` |
| Paste Clip at Playhead | `Ctrl+V` |
| Timeline Zoom In | `Ctrl+=` |
| Timeline Zoom Out | `Ctrl+-` |
| Fit Timeline to Screen | `Shift+Z` |
| Toggle Magnetic Snapping | `N` |
| Add Beat Marker | `M` |
| Add Keyframe at Playhead | `I` |
| Detach Audio to Timeline | `Ctrl+Shift+A` |
| Insert Freeze Frame | `F` |
| Save Selected Clip as Video | `Ctrl+Shift+S` |
| Save Project | `Ctrl+S` |
| Open Project | `Ctrl+O` |
| Export Video | `Ctrl+E` |

## License & Bundled Assets
- **Source Code:** Licensed under the **MIT License** (see [`LICENSE`](LICENSE)).
- **Bundled Starter Kits (`starter_kits/*.slicutpack`):** All 3 official starter kits (`cinema_doc_kit`, `gaming_phonk_kit`, `youtube_shorts_kit`) contain original/procedurally generated presets, `.cube` LUTs, `.wav` SFX, and wipe maps released under **CC0-1.0** (Public Domain Dedication), as declared in each kit's `manifest.json`.
- **Third-Party Dependencies:** Runtime and optional dependencies (`PySide6`, `python-mpv` / `libmpv`, `FFmpeg`, `NumPy`, `kokoro-onnx`, `soundfile`, `piper-tts`, `faster-whisper`, `yt-dlp`) are governed by their respective upstream licenses.
