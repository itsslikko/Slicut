<div align="center">

<img src="assets/logo.png" alt="SliCut Logo" width="108" />

# SLICUT

**Fast, Offline-First Linux Video Editor — Hardware-Accelerated Preview & 4-Tier GPU Export**

[![SliCut Tests](https://github.com/itsslikko/Slicut/actions/workflows/tests.yml/badge.svg)](https://github.com/itsslikko/Slicut/actions/workflows/tests.yml)
[![Release](https://img.shields.io/github/v/release/itsslikko/Slicut?include_prereleases&label=release&color=E53935&style=for-the-badge)](https://github.com/itsslikko/Slicut/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-1F232A?style=for-the-badge&labelColor=E53935)](LICENSE)
[![Platform](https://img.shields.io/badge/Linux-PySide6%20%7C%20libmpv%20%7C%20FFmpeg-1F232A?style=for-the-badge)](https://itsslikko.github.io/Slicut/)

[Features](#key-features) • [Export Engine](#4-tier-hybrid-gpu-export-engine) • [Creator Kits](#creator-kits) • [Installation](#installation--running) • [Website](https://itsslikko.github.io/Slicut/) • [License](#license)

</div>

---

**SliCut** is a free, open-source Linux desktop non-linear video editor built with **PySide6 (Qt6)**, **libmpv**, **FFmpeg**, and **NumPy** — engineered for crisp hardware-accelerated editing, fast GPU renders, and built-in offline creator tools even on 8 GB RAM laptops.

<div align="center">

<a href="https://github.com/itsslikko/Slicut/releases"><img src="assets/card_download.svg" alt="Download SliCut" width="184" /></a>
&nbsp;
<a href="https://www.youtube.com/@ItsSlikko"><img src="assets/card_videos.svg" alt="Watch Tutorials" width="184" /></a>
&nbsp;
<a href="https://itsslikko.github.io/Slicut/kits.html"><img src="assets/card_kits.svg" alt="Creator Kits Store" width="184" /></a>
&nbsp;
<a href="https://github.com/itsslikko/Slicut/issues"><img src="assets/card_issues.svg" alt="Report Issues" width="184" /></a>

</div>

<br />

<div align="center">
  <img src="assets/screenshot.png" alt="SliCut Timeline & Preview" width="96%" />
</div>

> **Verified Hardware:** Tested on **Fedora KDE Plasma (Wayland), 11th-Gen Intel Core i3 (Intel UHD VAAPI), 8 GB RAM**.
> Feedback is welcome on **NVIDIA (NVENC/CUDA)**, **AMD VAAPI**, **Ubuntu / Debian / Arch**, and **no-libmpv** setups — please [open a bug report](https://github.com/itsslikko/Slicut/issues) if anything falls back or breaks.

---

## Key Features

* **Hardware-Accelerated Preview & Multi-Track Audio:** Stage-locked OpenGL `libmpv` playback with PipeWire hardware audio-clock slaving (up to 10 simultaneous audio tracks), native `lavfi` GPU effects, persistent PyAV / raw-pipe software fallback, VFR import warnings, and a `Full / 1/2 / 1/4` preview quality toggle.
* **Unified Single-Engine Compositor:** 62 video FX, 58 transitions (plus custom luma-matte wipes), 28 audio FX, 14 built-in text/caption presets, 10 procedural motion graphics, Bezier keyframe curves, `.cube` 3D LUTs, chroma key, crop, background removal, and 2D character bone rigging.
* **Project Safety:** Atomic project saves with `.bak` backups, autosave crash recovery, integer `schema_version` migrations, persistent Media Bin state, missing-media relinking, and output + temp-folder export pre-flight checks.
* **Optional Offline AI Tools:** Natural local voiceovers with **Kokoro-ONNX** (plus lightweight **Piper TTS**) and offline auto-captions with **Faster-Whisper** (`av<19` pinned) — all version-pinned and installed on-demand with explicit confirmation inside **Settings → AI Tools**.

## 4-Tier Hybrid GPU Export Engine

SliCut automatically splits your timeline into exact integer-frame segments and routes each piece through the fastest available pipeline, while premixing multi-track audio in parallel:

| Tier | Route | When It Runs |
| :--- | :--- | :--- |
| **Tier 1** | **Pure-GPU VAAPI / CUDA VRAM** | Plain clips, speed ramps (`setpts`), scaling, basic grade (`procamp_vaapi`), and sharpen (`sharpness_vaapi`) |
| **Tier 2** | **Native C FFmpeg + GPU Encode** | Crop, aspect padding, temperature/gamma grading, and static FFmpeg-native Video FX |
| **Tier 3** | **Baked Static PNG Overlay** | Base video + static text, shapes, watermarks, or images composited natively in C |
| **Tier 4** | **Python `UnifiedCompositor`** | Dynamic transitions, 2D bone rigs, Particle Rain, animated captions, keyframes, and `.cube` 3D LUTs |

## Creator Kits

SliCut ships with **3 offline Starter Kits** (`YouTube & Shorts`, `Gaming & Phonk`, `Cinema & Documentary`) plus an in-app **Community Kits Browser** backed by [`itsslikko/slicut-kits`](https://github.com/itsslikko/slicut-kits) with SHA-256 verification, atomic staging, and ZIP-safety validation. Build and share your own `.slicutpack` bundles using the built-in **Kit Builder**.

---

## Installation & Running

### 1. Install System Dependencies

**Fedora:**
```bash
sudo dnf install ffmpeg mpv-libs mpv-devel intel-media-driver libva-utils espeak-ng
```

**Ubuntu / Debian:**
```bash
sudo apt install ffmpeg libmpv2 libmpv-dev intel-media-va-driver vainfo espeak-ng
```

**Arch Linux:**
```bash
sudo pacman -S ffmpeg mpv intel-media-driver libva-utils espeak-ng
```

### 2. Clone & Launch

```bash
git clone https://github.com/itsslikko/Slicut.git
cd Slicut
chmod +x run.sh install_desktop_icon.sh
./run.sh
```

`run.sh` automatically creates a Python `.venv` (preferring Python 3.13), installs `requirements.txt`, and launches SliCut. To add SliCut to your KDE / GNOME application launcher, run `./install_desktop_icon.sh`.

---

## License

* **SliCut Source Code:** Licensed under the **MIT License** — see [`LICENSE`](LICENSE) for full terms.
* **Bundled Starter Kit Assets:** Procedural SFX, luma-matte transitions, and LUTs shipped inside `starter_kits/` are licensed under **CC0-1.0** (Public Domain).
