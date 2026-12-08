## [4.2.1] - 2026-12-08
### Fixed
- **Preview Stage Alignment & Stretching:** Locked `MpvGLWidget` geometry directly to the aspect-preserving preview stage, enforced `keepaspect=yes`, normalized non-square SAR (`setsar=1`) during software decoding, and applied video rotation metadata in `probe_media()`.
- **Preview Quality Drops & Lag:** Replaced per-frame PNG FFmpeg subprocesses with a persistent streaming decoder (`PyAV` multi-threaded `AUTO` with persistent raw-RGB24 FFmpeg pipe fallback), prevented blurry scrub frames from overwriting sharp frames, rendered software frames at full HiDPI (`devicePixelRatioF()`), and fixed multi-track MPV layer sorting.
- **Playback Reliability:** Isolated MPV seek errors from pause-state toggling, added EOF recovery and automatic rewind when pressing Play at timeline end, synced `play_timer` to project FPS, and removed forced re-seeks on clip selection.
- **Exporter Bugs:** Fixed `ReverseClipWorker` cutting the wrong segment by moving `-ss`/`-t` before `-i`, fixed speed-changed direct-segment start offsets, eliminated the `frame_queue.put()` deadlock on FFmpeg crash/cancel, fixed concat single-quote escaping, and made audio premix failures report loudly.
- **Proxy Deadlock:** Switched `ProxyManager` from `stderr=PIPE` to `stderr=DEVNULL` with `-threads 0`.

### Improved
- **Faster Exports:** Enabled parallel background audio premixing, `-threads 0` across FFmpeg workers, direct RGBA piping with `memoryview`, PyAV reader support, and buffered progress reads.
- **Expanded GPU Preview FX:** Merged stacked MPV `lavfi` filters into a single graph and added 10 additional static FX to `MPV_NATIVE_FX_IDS`.
- **Docs & Website:** Refreshed `README.md` with custom SVG action cards and added a GitHub Pages site under `docs/`.

# SliCut Changelog

All notable changes to SliCut are documented in this file, newest first.

---

## SliCut 4.2.0 — Offline Kokoro-ONNX TTS, Faster-Whisper PyAV Fix & UI Polish

### Offline AI Upgrades & Fixes
- **Natural Offline Kokoro-ONNX TTS (`ai_engine.py`, `main.py`, `ui/settings_dialog.py`, `config.py`):** Added Kokoro-ONNX as the primary offline narrator engine alongside Piper TTS with 8 built-in narrator voices (`am_michael`, `am_fenrir`, `am_onyx`, `bm_george`, `bm_fable`, `af_heart`, `af_bella`, `bf_emma`), thread-safe lazy model caching, and one-click **Install Kokoro TTS** + **Download Models (~350 MB)** controls in **Settings → AI Tools**.
- **Fixed Faster-Whisper `metadata_errors` Crash (`ai_engine.py`, `ui/settings_dialog.py`, `requirements.txt`):** Pinned `av>=11.0.0,<19.0.0` alongside `faster-whisper` so fresh installs avoid PyAV 19's removed `metadata_errors` argument.

### UI & Workflow Redesign
- **Clean 2-Tab AI Drawer (`main.py`):** Split the AI sidebar into **Voiceover** and **Captions** sub-tabs matching the Overlay drawer, giving the voiceover script editor full vertical expansion.
- **Thumbnail Grid Community Kits Browser (`ui/community_kits.py`):** Redesigned the Community Kits Browser into a responsive multi-column thumbnail card grid with async cover loading, a sleek collapsible Catalog & Direct URL bar, and a click-to-expand detail view with full description, tags, checksum info, and install/update actions.
- **Compact Single-Row Search & Filter (`ui/preview_cards.py`, `main.py`):** Removed redundant hint labels in Audio FX, Video FX, and Transitions drawers and merged the Search input and Category dropdown into a single compact row.

---

## SliCut 4.1.1 — Directional Speed Blur Fix & Cross-Vendor Pure-GPU Export (Intel, AMD, NVIDIA)

### Bug Fixes
- **Fixed Directional Speed Blur & Horizontal Motion Blur Green-Half Corruption (`fx_library.py`, `compositor.py`):** Replaced `boxblur` in `libmpv` `lavfi` and FFmpeg export with planar `format=yuv420p,avgblur=sizeX=<r>:sizeY=1`, fixing the bright-green right-half `nv12` chroma corruption in MPV GPU preview and producing a true horizontal directional blur. Added `_np_horiz_blur_rgba()` in `compositor.py` for 100% software/export parity, and added `format=yuv420p` guards to all planar `lavfi` MPV FX (`gaussian_blur`, `sharpen`, `rgb_split`, `film_grain`, `crt_tv`, `vhs_scanlines`, `pixelate`, `fisheye`, `pinch_bulge`).

### Cross-Vendor Pure-GPU Export Upgrades
- **Pure-GPU VAAPI Speed, Color Grading & Sharpen (`exporter.py`):** Promoted speed (`setpts`), Exposure/Contrast/Saturation grading (`procamp_vaapi`), and Sharpen (`sharpness_vaapi`) into Tier 1 zero-copy VAAPI VRAM (`gpu_direct`) for Intel and AMD GPUs—cutting CPU usage back down to ~12–15% on graded/sped-up footage, with automatic fallback to CPU filter → VAAPI encode if a driver lacks a VPP filter.
- **NVIDIA CUDA Zero-Copy Path (`exporter.py`):** Added `-hwaccel cuda -hwaccel_output_format cuda` + `scale_cuda` zero-copy GPU encoding on Tier 1 `gpu_direct` segments for NVIDIA (`h264_nvenc`), with automatic fallback to CPU decode → `h264_nvenc` → `libx264` → `UnifiedCompositor`.
- **Transparent Native FFmpeg Fallback Reasons (`exporter.py`):** Logs the exact reason whenever a segment uses `Native FFmpeg+GPU` instead of Pure-GPU VRAM (e.g., `crop`, `aspect pad`, `grade: temp/gamma`, `fx: vignette`).

---

## SliCut 4.1.0 — 4-Tier Native FFmpeg+VAAPI Multi-Layer & FX Export Engine

### Export Speed & Hardware Acceleration
- **Tier 3 Native FFmpeg+GPU Static Overlay Compositing (`exporter.py`):** Timelines with a main video plus 1 or more static overlays (Images, Logos, static Text, Shapes, 2D Lights, Screen Markers, or Placeholders—including static per-clip crop, opacity, rotation, blur, chroma key, or background removal on the overlay) now bake all active overlays **once** into a full-stage transparent PNG using SliCut's exact Qt renderer and composite natively inside FFmpeg (`overlay=0:0:shortest=1:format=auto`) straight into `h264_vaapi` / `h264_nvenc` / `libx264`—eliminating per-frame Python piping on multi-layer edits.
- **Tier 2 Native FFmpeg+GPU Video FX (`exporter.py`):** Added `FFMPEG_SAFE_NATIVE_FX_IDS` (36 static pixel FX including B&W, Sepia, Gaussian/Motion/Directional Blur, Sharpen, Vignette, RGB Split, VHS Scanlines, CRT TV, Film Grain, Mirror H/V, Fisheye, Pinch Bulge, Letterbox, and Pillarbox) so single-video and static-overlay segments with these FX run natively in C FFmpeg + VAAPI without touching Python.
- **Automatic Per-Segment Compositor Safety Net (`exporter.py`):** Dynamic segments (2D Bone Rigging, animated Motion Graphics, Word-Pop/Karaoke/Typewriter animated text, Particle Rain, transitions, visual keyframes, 3D `.cube` LUTs, Blend Modes, Adjustment Layers, or multi-video PiP) stay on `UnifiedCompositor`, and any native FFmpeg segment automatically falls back to `UnifiedCompositor` if FFmpeg returns non-zero.

---

## SliCut 4.0.5 — 3-Tier Native FFmpeg+GPU Smart-Segment Export & Lower Render RAM

### Export Speed & CPU Usage Fixes
- **3-Tier Hybrid Smart-Segment Export (`exporter.py`):** Added a native C `ffmpeg_direct` tier alongside `gpu_direct` so single-video segments with **speed changes** (`setpts`), **4-sided crop** (`crop=`), **aspect-ratio letterboxing** (`scale+pad`), or **non-LUT Color Grading** (`eq=` + `colorbalance=`) run 100% inside FFmpeg + VAAPI/NVENC with **zero Python frame piping**.
- **Volume Keyframes No Longer Block Direct GPU (`exporter.py`):** Excluded audio-only `"volume"` keyframes (e.g., Auto-Ducking) from the visual keyframe check in `_plan_export_segments()` so ducked video clips stay on pure GPU VAAPI.
- **Zero-Scale VAAPI Pass-Through & Smaller Direct Sliver Threshold (`exporter.py`):** Skips redundant `scale_vaapi` resizing when source resolution already matches export resolution (`same_dims=True`), lowers minimum direct segment length from `2.0s` to `1.0s`, and logs the exact reason whenever a segment falls back to Python `UnifiedCompositor`.
- **Lower Export RAM Footprint (`exporter.py`):** Reduced compositor raw-frame queue depth from `4` to `2` to prevent 8 GB laptops from spilling into swap during composited segments.

---

## SliCut 4.0.4 — Audio Classification Fix, Safe Track Placement, Rigid Group Dragging & Smooth Timeline

### Bug Fixes
- **Audio Files with Cover Art Stay Audio (`media_engine.py`, `project_io.py`):** Treated audio-only extensions (`.mp3`, `.wav`, `.flac`, `.ogg`, `.m4a`, `.aac`, `.opus`, `.wma`) and `attached_pic` streams strictly as `"audio"` instead of `"video"`, and added automatic legacy project healing on open so previously misclassified MP3 clips are cleaned up automatically.
- **Zero-Overlap Media Bin Drops (`ui/timeline.py`, `main.py`):** Added `TimelineCanvas.find_or_create_free_track()` so dropping clips (and their auto-split audio) onto an occupied track places them cleanly on the next free track of that type (or auto-creates a new track) instead of overlapping or pushing clips far down the timeline.
- **Rigid Grouped Clip Dragging (`ui/timeline.py`):** Anchored group drags to `_drag_orig_state`, clamped `total_delta` against `min_member_start` so hitting `0.0s` never compresses group spacing, excluded all groupmates from `_snap_time()` so groups never snap to themselves, and checked overlap across all members on drag and drop.
- **Media Bin Double-Click Setting (`config.py`, `ui/settings_dialog.py`, `ui/media_bin.py`, `main.py`):** Added **Double-click Media Bin item to add to timeline** (`media_bin_double_click_to_timeline`, **OFF by default**) in **Settings → Playback & Performance**, keeping drag-and-drop and right-click → *Add to Timeline* always available.

### Timeline & Scrubbing Polish
- **Async MPV Scrub Seeks & Cached Properties (`media_engine.py`):** Switched paused `fast_scrub` seeks in `MpvGLWidget` to `command_async("seek", ...)` and cached `speed`/`volume` to avoid redundant IPC calls on the GUI thread.
- **Batched Waveform Painting & Reduced Scrollbar Churn (`ui/timeline.py`):** Batched clip waveform rendering into a single `painter.drawLines(wf_lines)` call per clip and suppressed `viewport_changed` emissions during drags unless timeline duration actually changes.

---

## SliCut 4.0.3 — Smooth Scrubbing, Zero-Lag Sliders, Preview Optimization & Bug Fix Polish

### Performance & Responsiveness Fixes
- **Smooth Playhead Scrubbing (`playback_controller.py`, `media_engine.py`, `main.py`):** Coalesces paused scrub seeks through a 25 ms latest-wins `QTimer`, skips synchronous exact audio seeks while actively dragging the playhead, and runs a single exact A/V sync on mouse release.
- **Cached Timeline Backing Pixmap (`ui/timeline.py`):** Renders static tracks, clips, thumbnails, waveforms, fade curves, and markers onto an offscreen `QPixmap` so playhead scrubbing and 30 FPS playback ticks blit the cache and draw only the playhead line and cap.
- **Faster Preview & Clean MPV Pass-Through (`ui/preview_canvas.py`, `playback_controller.py`, `compositor.py`):** Cached media dimensions instead of decoding video frames inside `_clip_screen_box()`, skipped redundant translucent overlay repaints during clean OpenGL MPV playback, and cached static text/shape/placeholder `QImage` renders so `_FX_IMG_CACHE` hits consistently.
- **Zero-Lag Right-Dock Sliders (`ui/inspector.py`, `ui/color_grading.py`, `main.py`):** Routed all visual sliders—including keyframed Transform/FX, Bone Rig angle, 2D Light, Shape Border, Crop, Chroma Key, and Transition Duration—through debounced `preview_repaint_only` / `visual_fx_changed` without triggering full A/V re-seeks.
- **Interactive Preview Downscale (`ui/preview_canvas.py`, `compositor.py`, `ui/inspector.py`, `ui/color_grading.py`):** Temporarily caps software compositor resolution to `0.5x` / `480px` while actively scrubbing or dragging heavy NumPy sliders, restoring full preview resolution automatically on release.

### Bug Fixes
- **Warmth / Temperature Live Preview (`ui/preview_canvas.py`):** Automatically switches from MPV to Unified Compositor when global Temperature is non-zero so live preview matches export 1:1.
- **Adjustment Layer Double-Decoding (`playback_controller.py`, `ui/preview_canvas.py`):** Pauses `libmpv` whenever an Adjustment Layer is active at the playhead.
- **Fast-Forward Shuttle (`L`) Speed Sync (`playback_controller.py`, `media_engine.py`, `ui/preview_canvas.py`):** Propagates `shuttle_rate` into both `libmpv` video and multi-track audio slots.
- **Live Speed Slider Sync (`ui/inspector.py`):** Debounces clip speed changes into full playback sync so MPV and audio update immediately.
- **Multi-File `AsyncFrameDecoder` (`media_engine.py`):** Replaced single-slot pending decode with a per-file latest-wins queue so PiP and joined transitions never starve each other.
- **Removed Double `Pop-In Bounce` Scale (`compositor.py`):** Eliminated duplicate scale animation in `draw_clip()`.
- **Chroma Key Cache Invalidation (`compositor.py`):** Included `orig_key` (`img.cacheKey()`) in stacked `chroma_green` and `chroma_black` cache keys.
- **Audio-Only Export Temp Cleanup (`exporter.py`):** Guaranteed `/tmp/slicut_exp_*` cleanup in `finally:` for MP3 and WAV exports.
- **Undo & Dirty State Hygiene (`ui/timeline.py`, `main.py`, `ui/settings_dialog.py`):** Push undo lazily on first drag/trim movement instead of simple clicks, emit `state_changed` on trim/add/group actions, and fixed the `640p Height (Default)` proxy label.

---

## SliCut 4.0.2 — Settings Overhaul, Optional AI Polish, Unbound Power Shortcuts & Decluttered Export

- **Clean, Expanded Settings (`ui/settings_dialog.py`, `config.py`, `ui/timeline.py`, `main.py`):**
  - Reorganized Settings into 6 uncluttered, section-grouped tabs: **Appearance & Theme**, **Video & Resolution**, **Playback & Performance**, **AI Tools (Optional)**, **Keyboard Shortcuts**, and **Storage & Cache**.
  - Fixed the Qt `&` mnemonic underscore bug (`Resolution && Aspect Preset:`).
  - Added **UI Font Size** (`Small / Normal / Large`), **Timeline Track Height** (`Compact / Normal / Tall`), **Reset Theme to Default**, **Show AI Tools Tab in Sidebar** toggle, **Default Overlay / Text Duration**, **Default Transition Duration**, **Default Preview Quality**, **Proxy Resolution** (`360p / 540p / 640px / 720p`), and **Undo History Limit** (`10–200` steps).
  - Added **Storage & Cache** tab with Web Downloads folder picker and 1-click disk cache cleanup for Proxy Clips and Generated Media.
- **Graceful Optional AI (`ui/settings_dialog.py`, `main.py`):**
  - Marked Piper TTS and Faster-Whisper clearly as optional with neutral status badges, clarified that `.SRT` subtitle import works with zero AI packages installed, added a **Browse...** picker for the Piper executable and **Reset Paths**, and added the sidebar toggle to hide the AI tab completely.
- **Searchable, Unbound-by-Default Power Shortcuts (`config.py`, `ui/settings_dialog.py`, `ui/timeline.py`, `main.py`):**
  - Kept all 26 core shortcuts pre-bound while adding 18 unbound-by-default power-user actions (Jump Next/Prev Marker, Clear All Markers, Jump Start/End, Duplicate Clip, Group/Ungroup, Toggle Mute/Reverse/Gapless, Add Video/Audio Track, Quick Add Text/Shape/Adjustment Layer, Toggle Proxy Playback, Cycle Preview Quality).
  - Added a live **Search** bar, **All / Bound / Unbound** filter dropdown, and 1-click **`×` Clear** button per action, plus dynamic conflict-tab navigation.
- **Decluttered Export Dialog (`ui/export_dialog.py`):**
  - Grouped Preset, specs, Quality slider, live CRF/bitrate/size estimate, and Save To path into one clean primary card, and moved **Advanced Render Settings** and **Render Log** into collapsed-by-default toggles (with the log auto-expanding when a render starts).


---

## SliCut 4.0.1 — Beat Marker Deletion & Ruler Flags

- **Delete Markers One-by-One or All at Once (`ui/timeline.py`, `main.py`):**
  - **Toggle at Playhead (`M` / `Marker` button):** Pressing `M` or clicking **Marker** on an existing marker now removes it cleanly (with full `Ctrl+Z` Undo support).
  - **Right-Click to Delete:** Added amber marker flags on the timeline ruler; right-click any marker flag on the ruler, any marker line on empty timeline space, or **Markers → Delete Marker Here / Clear All Markers** inside the clip right-click menu.
  - **1-Click Clear All:** Added a **Clear Markers** button right next to **Marker** in the timeline toolbar (undoable with `Ctrl+Z`).

---

## SliCut 4.0.0 — Automated Editing, Proxy Media Pipeline, Export Presets & Kit Builder Polish

### 1. Quick Polish & Kit Builder Fixes
- **Fixed `&` Underscores in Kit Builder (`ui/kit_builder.py`):** Escaped `&` as `&&` in all tab titles (`1. Kit Info & Cover`, `2. Presets, Themes & Templates`, `3. Media, LUTs & Fonts`) and the `Build & Export .slicutpack...` button.
- **Edit Existing Kits (`ui/kit_builder.py`, `ui/kits_panel.py`, `kit_manager.py`):** Load any installed local kit back into Kit Builder (via the Mode dropdown or the **Edit** button inside a kit's detail page) to add/remove presets, LUTs, SFX, overlays, fonts, tweak colors, or bump the version while preserving custom luma-matte wipe transitions.
- **1-Click Theme Reset (`ui/kits_panel.py`, `main.py`):** Added a **Reset Theme** pill button in the Kits panel header and inside every kit's UI Themes section to revert back to Studio Charcoal (Default) in one click.

### 2. Automated Editing Tools (Zero Extra Dependencies)
- **Auto Beat-Marker Detection (`auto_edit.py`, `ui/auto_edit_dialogs.py`):** Analyzes any audio/video clip using FFmpeg audio-only PCM + NumPy onset energy flux to automatically drop Beat Markers on drum hits and bass drops, with Sensitivity and Min Gap controls.
- **Auto Silence Remover / Jump-Cut Tool (`auto_edit.py`, `ui/auto_edit_dialogs.py`, `main.py`):** Runs a fast audio-only FFmpeg `silencedetect` pass (`-vn`) with configurable dB threshold, minimum pause length, breathing-room padding, and ripple gap closing to slice out dead air (including grouped video+audio clips).
- **Keyframeable Volume & 1-Click Auto-Duck Music (`audio_fx.py`, `media_engine.py`, `ui/inspector.py`, `ui/timeline.py`, `auto_edit.py`):** Added volume keyframe diamonds (`♦`) in the Audio Inspector, emerald volume envelope curves on the timeline, real-time evaluation during libmpv playback, piecewise FFmpeg `volume='...':eval=frame` export parity, and a 1-click **Auto-Duck Music Under Voice** tool.

### 3. Performance & Export Upgrades
- **Working Proxy Media Pipeline (`proxy_manager.py`, `compositor.py`, `ui/preview_canvas.py`, `main.py`):** Generates lightweight VAAPI/NVENC/x264 scrubbing proxies in the background on import, with a **Proxy** toggle button right in the transport bar. Exports always use original full-resolution files.
- **Export Presets & Quality Control (`exporter.py`, `ui/export_dialog.py`, `compositor.py`):** Added 8 one-click export profiles (Project Default MP4, YouTube 1080p, YouTube 4K UHD, Shorts/Reels 9:16, Audio-Only MP3 320k, Audio-Only Lossless WAV, Animated GIF with 2-pass palette, and Transparent Overlay VP9 WebM with Alpha) plus a Quality slider with live CRF, bitrate, and estimated output file size.

---

## SliCut 3.9.0 — Kit Builder Studio, Community Kits Browser & 3 New Kit Asset Types

### New Kit Asset Types (13 Total in `.slicutpack`)
- **Editor UI Themes (`themes.json`):** Kits can ship custom SliCut editor color palettes (`bg_main`, `bg_panel`, `accent`, `waveform`, etc.) applied in one click and persisted across restarts.
- **Color Grading Presets (`color_presets.json`):** Slider-based color grade recipes (Exposure, Contrast, Saturation, Temperature, Gamma) without needing a `.cube` LUT file.
- **Export / Project Templates (`project_templates.json`):** One-click resolution, FPS, and starter timeline layouts (intros, hooks, watermarks, adjustment layers).
- **Upgraded Starter Kits (v2.1):** All 3 official Starter Kits now include custom Editor UI Themes (*Crimson Obsidian AMOLED*, *Creator Carbon & Ember*, *Amber Studio Dark*), 6 Color Grading Presets, and 3 Project Templates (16:9 60fps Montage, 9:16 60fps Shorts, 21:9 24fps Cinema).

### Step 3 — Built-In Visual Kit Builder Studio (`ui/kit_builder.py`)
- **Zero-JSON `.slicutpack` Builder:** Open **Kits → Build / Export Creator Kit...** to set kit metadata, accent color, cover banner (browse or capture current preview frame), check presets/themes/grades/templates to include, attach `.cube` LUTs, SFX, overlays, and fonts, and export or install immediately.
- **Right-Click → "Save to Kit..." (`ui/timeline.py`, `main.py`, `kit_manager.py`):** Save any timeline clip's Video FX Stack, Audio FX Chain, Keyframe Motion, Color Grade, or Text Style straight into an installed kit (or create a new personal kit on the fly).
- **One-Click `catalog.json` Entry Copy:** Automatically computes the exported archive's SHA-256 checksum and byte size for instant publishing to a GitHub Community Kits catalog.

### Step 4 — Zero-Backend Community Kits Browser (`ui/community_kits.py`)
- **Browse & Download Community Kits:** Click **Browse** in the Kits tab to fetch a `catalog.json` index (configurable URL, works with GitHub raw JSON + GitHub Releases), search/filter by tag, see **Install / Installed / Update** badges, verify SHA-256 checksums, and install atomically.
- **Direct `.slicutpack` URL Installer:** Paste any direct `.slicutpack` link (such as a GitHub Release asset) to download, verify, and install in one click.

---

## SliCut 3.8.0 — Kits 2.0 (Schema v2, Motion Presets, Bundled Fonts & Previews) + UI Fixes

### UI Fixes
- **Eliminated Black Bottom Status Bar (`main.py`, `project_io.py`, `config.py`):** Moved transient status notifications into a non-clipping label inside the TopBar (`show_status()`), so Qt's bottom `QStatusBar` never spawns over the OpenGL viewport or clips track `A1`. Also added an explicit theme rule for `QStatusBar`.
- **Fixed `&` Underscore Mnemonic Bug (`ui/kits_panel.py`, `main.py`, `ui/inspector.py`, `ui/settings_dialog.py`):** Escaped `&` as `&&` in Kit card titles (`Cinema & Documentary Kit`, `Gaming & Phonk Montage Kit`), `Tools & SFX`, and Inspector/Settings labels so Qt no longer renders underscores.

### Kits 2.0 (Schema v2)
- **Kit Schema v2 Spec (`kit_manager.py`, `config.py`):** Added `schema_version`, `min_slicut_version` compatibility checking (`compare_versions`), `tags`, `license`, `motion_presets.json`, and `fonts/` (`.ttf`/`.otf`/`.woff2`) support.
- **Keyframe Motion Presets (`kit_manager.py`, `ui/kits_panel.py`, `main.py`):** Reusable relative keyframe curves (`mul`/`add`/`abs` modes with Bezier easing) that apply onto any selected visual clip at the playhead in one click.
- **Bundled Kit Fonts (`kit_manager.py`, `ui/inspector.py`, `ui/kits_panel.py`):** Automatically registers bundled fonts from enabled kits via `QFontDatabase.addApplicationFont()` and adds them to the Text Inspector's font dropdown.
- **Motion Graphics, Audio Audition & Overlay Thumbnails (`ui/kits_panel.py`, `main.py`):** Wired `mograph_templates.json` into the Kits detail view, added `▶` audition buttons next to every Kit SFX and Audio FX Chain, and added visual thumbnails for Kit Overlays.
- **Upgraded Starter Kits (`starter_kits/*.slicutpack`):** Upgraded all 3 built-in Starter Kits to Schema v2 with 7 built-in Keyframe Motion Presets and a sample Shorts Motion Graphic template.

---

## SliCut 3.7.0 — Safety Hardening, Hardware Encoder Fallbacks, Modular Refactor & KDE Launcher

## Pass 1 — Safety, Cache Hardening & Project Schema Versioning
- **Atomic Creator Kit Imports (`kit_manager.py`, `ui/kits_panel.py`):** Archives extract into a temporary staging folder, enforce uncompressed size (`250 MB`) and file count (`500`) caps, skip symlinks, block path traversal, validate before replacing, and prompt before overwriting an installed kit.
- **Direct-Download Guardrails (`ui/web_downloader.py`, `config.py`):** Validates `http`/`https` schemes, extension + `Content-Type` allowlist, configurable max size (`MAX_DIRECT_DOWNLOAD_MB = 250`), cleans up partial files on any failure/cancel, and shows a one-time dismissible Terms of Service notice.
- **Bounded LRU Media Caches (`media_engine.py`):** Converted `_THUMB_CACHE`, `_THUMB_LATEST_KEY`, and `_WAVEFORM_CACHE` to bounded `OrderedDict` LRU caches (`256` thumbs / `128` waveforms).
- **Project Schema Versioning & Backup Recovery (`project_migrations.py`, `main.py`):** Adds integer `schema_version` (`2`), step-by-step non-destructive `migrate()`, structure validation, and one-click `.bak` restore on damaged project files.
- **Error-Handling Cleanup (`media_engine.py`, `exporter.py`):** Replaced remaining silent `except Exception: pass` blocks with narrower exception types and structured debug logging.

## Pass 2 — Hardware Encoder Probing, Modular Refactor & Fedora KDE Integration
- **Auto-Detect `/dev/dri/renderD*` + Real Encoder Probing (`exporter.py`, `config.py`, `ui/settings_dialog.py`, `ui/export_dialog.py`):** Automatically probes working VAAPI (`/dev/dri/renderD*`), NVIDIA NVENC (`h264_nvenc`), and software `libx264` encoders, exposes an Encoder selector + detected DRM device dropdown in Settings, preserves the pure-GPU VAAPI Smart-Segment pipeline, and automatically falls back to `libx264` if a hardware encoder fails at runtime.
- **Modular `main.py` Extraction (`project_io.py`, `playback_controller.py`, `main.py`):** Extracted project save/load/autosave/recovery into `ProjectIOController` and playback/shuttle/clock control into `PlaybackController` while keeping thin delegating methods on `SliCutWindow` (trimmed `main.py` by 300+ lines with zero broken signatures).
- **Python 3.13 Auto-Selection & KDE Desktop Icon (`run.sh`, `install_desktop_icon.sh`, `main.py`):** `run.sh` now prefers `python3.13` when creating `.venv` (for smooth Faster-Whisper/PySide6 wheel installs) and forwards `.slicut.json` file arguments to `main.py`. Added `install_desktop_icon.sh` to register SliCut + its icon in the KDE Plasma Application Launcher in one click.
### Pass 3 — End-to-End Smoke Test, CI & Release Packaging
- **End-to-End FFmpeg Smoke Test (`tests/test_slicut.py`):** Generates a 2-second synthetic clip, exports it through SliCut's direct segment & audio premix pipelines, and validates resolution, duration, and audio streams with `ffprobe` (auto-skips if `ffmpeg` is not installed).
- **CI Workflow (`.github/workflows/tests.yml`):** Automatically runs `python -m unittest discover -s tests` on push and pull requests with Python 3.13 and `ffmpeg`.
- **Clean Packaging & Docs (`README.md`, `CHANGELOG.md`, `.gitignore`, `requirements.txt`):** Merged all historical release notes into `CHANGELOG.md`, added a full `README.md` with install steps, troubleshooting, and keyboard shortcuts, added `.gitignore`, and pinned lower/upper dependency bounds in `requirements.txt`.

---

## SliCut 3.6.0 — Smooth Audio Clock, Sharp Preview, Media Bin Persistence & Relink

## Preview & Playback Fixes
- **Eliminated "ch-ch-ch" Audio Seek Stutter (`media_engine.py`, `main.py`):** Slaved live playback to PipeWire/`libmpv`'s hardware audio clock (`get_master_clock_sec()`), raised the emergency drift resync threshold from `0.14s` to `0.45s` (with a `1.20s` cooldown), and cached `volume`/`speed` properties to avoid redundant IPC calls.
- **Fixed 160px Preview Clarity Drop (`media_engine.py`, `fx_library.py`, `ui/preview_canvas.py`):** Removed the 160px timeline-thumbnail fallback from `extract_video_frame()` and `get_transition_frame()`, raised transition decode resolution from `640px` to `960px`, and allowed native `libmpv` `lavfi` FX (`MPV_NATIVE_FX_IDS`) to stay on the hardware OpenGL `MpvGLWidget` instead of dropping to software preview.

## Project Reliability & Export Safety
- **Media Bin Persistence (`main.py`):** `.slicut.json` now saves and restores Project Bin folders and unused media imports alongside timeline clips.
- **Missing-Media Relink Dialog (`ui/relink_dialog.py`, `main.py`):** Opening a project with moved or renamed files automatically opens a Relink dialog with one-click **Locate Folder (Auto-Match)** and per-file manual relinking.
- **Export Pre-Flight Checks (`ui/export_dialog.py`):** Validates missing timeline media, output directory writability, free disk space headroom, and >35s legacy reversed clips before FFmpeg starts.

---

## SliCut 3.5.0 — Hybrid Pure-GPU VAAPI Smart-Segment Export

## Export Performance Upgrade
- **Hybrid Pure-GPU Smart-Segment Export (`exporter.py`):** Automatically analyzes the timeline in exact integer-frame intervals and splits plain full-frame video segments from composited segments (overlays, text, FX, transitions, keyframes, crop, grading, or aspect-ratio letterboxing).
- **Zero-Python VAAPI Pipeline:** Plain video segments decode, scale (`scale_vaapi`), and encode (`h264_vaapi`) 100% inside Intel GPU memory via `-hwaccel vaapi -hwaccel_output_format vaapi`—eliminating Python frame piping and CPU `rgb24 -> nv12` conversion on unmodified footage.
- **Seamless Lossless Concat + Audio Mux:** All segments use identical H.264 parameters (`-g fps*2`, `-bf 0`, `-video_track_timescale 90000`) and are joined losslessly with `-f concat -c:v copy` alongside the pre-mixed 48 kHz stereo audio track.
- **Automatic Fallbacks:** If a codec is not supported by VAAPI hardware decode, that segment automatically retries with CPU decode -> VAAPI encode (and falls back to `UnifiedCompositor` if needed).

## Fixes Included
- **Media Cache Deadlock Fix (`media_engine.py`):** Uses `threading.RLock()` for `_CACHE_LOCK` so opening saved projects and background media imports never deadlock.
- **Version & Smart-Segment Regression Tests (`tests/test_slicut.py`):** Updated `APP_VERSION` check to `3.5.0` and added unit tests for smart-segment planning, aspect-ratio protection, global grading fallback, and pure-GPU VAAPI command generation.
- **Executable `run.sh` in ZIP:** Preserves `+x` (`0755`) permission on `run.sh` inside the release archive.

---

## SliCut 3.4.0 — Export Acceleration, Audio/Timeline Reliability & Full Audit Fixes

## Export Speed & Hardware Acceleration
- **VAAPI Hardware Decoding (`exporter.py`):** `_SequentialVideoReader` now enables Intel VAAPI hardware decode (`-hwaccel vaapi`) with automatic CPU fallback for unsupported codecs.
- **RGB24 Export Pipe + Fast-Path Bypass (`exporter.py`, `compositor.py`):** Switched the rawvideo export pipe from RGBA to RGB24 (25% less memory bandwidth), reused a single pre-allocated canvas buffer across export frames, and added a zero-`QPainter` fast path for plain full-frame video clips.
- **Overlapped Producer/Consumer Pipeline (`exporter.py`):** Added a bounded 4-frame queue between the compositor and FFmpeg `stdin` writer thread so Intel VAAPI encodes frame N while the CPU prepares frame N+1.
- **Partial Export Cleanup (`exporter.py`):** Cancelling or failing an export now removes the partial `.mp4` and adds a `kill()` fallback in `ExportWorker.cancel()`.

## Audio, Reverse & Rigging Fixes
- **Reliable Video Audio Export (`exporter.py`):** Video audio inclusion now uses cached `probe_media()["has_audio"]` instead of UI waveform length, preventing silent drops when exporting before background waveforms finish.
- **Detached Audio from Reversed Clips (`main.py`):** Copies `orig_filepath`, `orig_source_offset`, and `reversed_filepath` onto detached audio clips so pre-rendered reversed clips are never double-reversed.
- **Consistent Pitch FX (`audio_fx.py`):** Prepended `aresample=48000` before `asetrate` for pitch effects so preview and export match regardless of source sample rate.
- **Safe Reverse Cap & Race Guard (`main.py`, `exporter.py`):** Warns the user before capping clips over 35s and validates clip existence/duration/offset before applying `ReverseClipWorker` results.
- **Bone-Rigging Keyframe & Cache Fix (`ui/rigging.py`, `compositor.py`):** Deleting a bone joint now re-indexes `limb_{i}_angle/tx/ty` keyframes cleanly, and `_WARP_CACHE` is bypassed/cleared during full-res export.

## Timeline, Project Safety & Media Import
- **Atomic File Saves & Dirty Tracking (`config.py`, `main.py`):** Project saves, autosaves, and settings now write atomically (`temp -> fsync -> os.replace` with `.bak` backups), auto-append `.slicut.json`, prompt on unsaved changes when closing, delete autosave on clean exit, and clear undo history on project open.
- **Split Keyframe Interpolation & Reversed Split Math (`ui/timeline.py`):** Splitting an animated clip inserts exact interpolated keyframes at the cut boundary; splitting a reversed clip updates forward/reversed offsets accurately for both halves; undo snapshots strip waveforms to save RAM.
- **Playback End Stop & Shortcut Conflict Detection (`main.py`, `ui/settings_dialog.py`):** Playback stops cleanly at the end of the last clip; Settings detects and warns on duplicate keyboard shortcuts.
- **Strict Media Probing & Fresh Caches (`media_engine.py`):** Corrupted/unreadable files return `valid=False` and are skipped individually during batch imports without aborting the batch; thumbnail and waveform caches auto-invalidate when source files change on disk.

---

## SliCut 3.2.1 — Dock Resize, Clickable Kits & Performance Fix

## Fixes
- **Left Dock Resize & Collapse Fix (`main.py`, `ui/kits_panel.py`):** Fixed `KitsPanel` thumbnail labels (`QSizePolicy.Ignored`) and replaced the wide 7-button filter bar with a compact dropdown so the left dock shrinks smoothly down to `190px` instead of snapping shut. Disabled `QSplitter` auto-collapse (`setChildrenCollapsible(False)`).
- **Direct-Click Kit Cards (`ui/kits_panel.py`):** Clicking anywhere on a Kit Card now opens the kit immediately (removed the separate `Open Kit ->` button while keeping enable/delete controls independent).
- **Major FX Cache & Preview Performance Fix (`compositor.py`):** Fixed a critical cache bug where `apply_clip_fx_qimage` rescaled large PNGs/videos *before* computing `_FX_IMG_CACHE`'s key, causing a 0% cache hit rate on every frame and slider drag. Added `_SCALED_IMG_CACHE` and dynamic preview resolution scaling so stacked Kit FX and multi-layer previews run smoothly on 8 GB RAM / i3 hardware.
- **Smooth 60fps Right-Dock Sliders (`ui/inspector.py`, `ui/color_grading.py`, `main.py`):** Added 16ms coalescing `preview_repaint_only` for Transform & Crop sliders (skipping unnecessary `libmpv` re-seeks), 30ms coalescing for Color/LUT sliders, and a non-reentrant playback tick guard so sliders never stick or freeze.

---

## SliCut 3.2.0 — Creator Kits, 3D LUTs & Audio Polish

## Fixes & Polish
- **Zero-Lag Right-Dock Audio Sliders (`ui/inspector.py`, `main.py`):** Decoupled Volume, Fade In, and Fade Out sliders from full video preview repainting so dragging fade curves on the timeline is instant and smooth.
- **Cleaner Audio Inspector:** Removed the redundant red Preview Clip Audio button from the right dock (individual `▶` audition buttons remain in the left Audio FX drawer).

## New: Creator Kits & Expansion Packs
- **Dedicated `Kits` Tab on Left Dock (`ui/kits_panel.py`, `kit_manager.py`):** Import `.slicutpack` / `.zip` kits with **+ Add Kit**, remove them with **Delete**, toggle kits on/off, browse visual thumbnail & accent-colored Kit Cards, and 1-click apply FX Stacks, Wipe Transitions, Text/Caption Presets, `.cube` 3D LUTs, Audio FX Chains, and SFX straight from the Kits tab or across SliCut's drawers.
- **3 Built-In Offline Starter Kits (`starter_kits/`):**
  1. **YouTube & Shorts Creator Kit** — Viral caption presets, vlog FX stacks, brush wipe transitions, voiceover chains & SFX.
  2. **Gaming & Phonk Montage Kit** — Phonk beat-drop FX chains, diagonal slash/diamond/glitch wipe transitions, crimson titles & bass audio chains.
  3. **Cinema & Documentary Kit** — 4 real `.cube` 3D film LUTs, 35mm cinema FX stacks, soft iris/curtain wipes & docu titles.
- **`.cube` 3D LUT Engine (`kit_manager.py`, `compositor.py`, `ui/color_grading.py`):** Native NumPy trilinear 3D LUT grading in both live Preview and full-res Export, with a LUT selector, Browse `.cube` button, and Strength slider in the Color tab.
- **Custom Luma-Matte Wipe Transitions (`compositor.py`):** Kits can ship grayscale PNG wipe maps that render identically in Preview and Export.
- **Export Custom Kit:** Package your own saved Custom Text Styles & Custom Motion Graphics into a shareable `.slicutpack` file.

---

## SliCut 3.1.1 — Multi-Track Audio, Live Audio FX & Fade Patch

## Fixes
- **True Multi-Track Audio Playback (`media_engine.py`, `main.py`):** Replaced single-clip audio playback with a multi-track `MpvAudioPlayer` mixer supporting up to 6 simultaneous audio tracks (`A1`, `A2`, `A3+`, plus unmuted video audio) so audio on A1 no longer silences other tracks.
- **Live Audio FX & Real-Time Fades in Preview:** Every stacked Audio FX now applies live via libmpv `lavfi` filters during playback, and Fade In / Fade Out smoothly ramps live volume every frame in sync with FFmpeg export.
- **Visible Fade Curves & Audio FX Badges (`ui/timeline.py`):** Fade In and Fade Out now visibly taper the clip's waveform peaks and draw bright `#F59E0B` diagonal fade curves + handles, and clips with Audio FX display an `AFX:N` badge.

## New
- **28 Studio Audio FX (`audio_fx.py`):** Expanded from 14 to 28 effects (added Clean Studio Echo, Stadium Reverb, Underwater/Muffled, Robot/Metallic, Chipmunk, Deep Monster, Bass Overdrive, Stereo Chorus, Space Phaser, Tremolo Pulse, Vibrato Wobble, Vintage Megaphone, Stereo Extra-Wide, and Crisp Vocal Air).
- **Audio FX Live Preview (`▶`):** Added a search bar and `▶` audition button next to every Audio FX in the Audio drawer, plus a **▶ Preview Clip Audio & FX (2.8s)** button inside the Inspector's Audio tab.

---

## SliCut 3.1.0 — Creator & Motion Upgrade

## 100% Unified Compositor + Export Parity
Every new 3.1 feature renders inside `compositor.py` and pipes directly into `CompositorExportWorker`, so live Preview and exported MP4s match 100%.

## What's New
- **Compact Media Bin URL Downloader:** Removed the cramped embedded Web tab and replaced it with a compact **URL** download button right in the Media Bin toolbar. Auto-reads clipboard links, keeps the one-click `yt-dlp` installer, and downloads MP4/MP3/direct files to both your device folder and SliCut Media Bin.
- **Box-Bounded Particle Rain / Flowing FX:** `Particle Rain / Multiply` now spawns and clips strictly inside the clip's own transformed bounding box (move, rotate, or resize with the amber edge handles to control the exact spawn zone).
- **Keyframeable FX (`♦`):** Added keyframe diamonds to every video FX intensity slider and Particle Rain Count/Speed/Size sliders, evaluated with SliCut's Bezier easing curves in both preview and export.
- **Unified Text & Auto-Caption Preset Engine (14 Built-in Presets + Custom Styles):** Added Shorts Word-Pop, Active Word Pill (Karaoke Box), Hormozi Punch, Crimson Gaming Impact, Typewriter Terminal, Glitch RGB Title, Neon Glow Sign, Minimal Documentary, Alert Breaking Bar, Comic Outline, Kinetic Stomp, Gradient Metallic, Clean Lower Third, and Chapter Card. Any built-in or custom saved text style can be applied to Whisper STT or `.SRT` captions, with one-click **Apply Style to All Captions**.
- **10 Built-in Motion Graphics + Custom Template Builder:** Added Flying-Line Character Intro, Subscribe/Follow Pill, Audio Beat Visualizer, Animated Countdown, and Red-Box Focus Callout, plus **Save Selection as Motion Graphic** to bundle any multi-layer selection of shapes, text, FX, and keyframes into a reusable template.
- **Blend Modes & Preview Quality Toggle:** Added per-clip Blend Modes (`Normal`, `Screen`, `Add`, `Multiply`, `Overlay`, `Darken`, `Lighten`) and a `Full / 1/2 / 1/4` preview resolution switch in the Transport Bar (Export always renders at full resolution).

---

## SliCut 3.0.0 — Unified Single-Engine Release

## Core Architecture
- **Unified Single-Engine Compositor (`compositor.py`):** Live Preview and full-resolution Export now render through the exact same `QPainter` + NumPy frame pipeline, guaranteeing 100% preview/export parity for shapes, character bone animations, per-clip stacked FX, crop, background removal, and Adjustment/Canvas layers.
- **Per-Clip FX Isolation:** Every FX (including Beat Strobe Flash, Vignette, CRT Retro Monitor, Fog Haze, Fisheye, Center Punch Bulge, Wave Ripple, Kaleidoscope, RGB Split) applies strictly within its own clip's bounds and alpha mask.
- **Full Canvas / Adjustment Layer Support:** Adjustment Layers and Empty Canvases now support all 62 video FX and all 58 transitions across the entire stage.

## New & Improved Features
- **Particle Rain / Multiply FX:** Multiply any clip, PNG, or shape across the screen with Rain Down, Float Up, Burst/Explode, and Grid Tile modes (count, speed, and size sliders).
- **Shape Controls:** Dedicated Inspector controls for Shape Type, Fill Color, Stroke Color, Border Width, Outline-only mode, and one-click Fit to Full Screen.
- **Normal Aspect-Ratio Imports + One-Sided Resize + Crop + Remove Background:** Clips and images import at their native aspect ratio without stretching. Drag the 4 amber edge handles on the Preview (or use Width Scale X / Height Scale Y) for one-sided resizing, trim edges with 4-sided Crop, or remove solid/studio backdrops with one click.
- **Web & Built-in Media Downloader Tab:** Save website bookmarks, browse/open links, and download videos, audio, or direct files via `yt-dlp` or direct HTTP straight to both your device folder and SliCut Media Bin.
- **Workflow Upgrades:** `Shift + Scroll` scrolls the timeline vertically across tracks, Video/Audio auto-separation is enabled by default, Character Bone Rigging dock is enlarged for easier joint selection, and the custom SliCut logo is embedded as the app/window/header icon.

---

## SliCut 2.9.0 — maintenance update

## Fixes
- Bone animation now treats the first keyframe (or stored bone angle when no track exists) as the rig's rest pose. This prevents an already-posed character from being deformed a second time at the start of playback.
- Increased the adaptive skinning control-grid density to reduce visible mesh stepping on larger artwork.
- Fixed the invalid escape-sequence warning in the pixelate FFmpeg filter string.
- Improved launcher dependency repair so an existing virtual environment is checked for PySide6, python-mpv, and NumPy, not only a subset of dependencies.

## New
- Added an **Apply to every clip** toggle to Color Grading.
- With the toggle enabled, grading remains timeline-wide.
- With it disabled, grading is stored on the selected clip, restored when selecting that clip, included in project saves, shown in software preview, and inserted into that clip's FFmpeg filter chain during export.

## Validation
- Python compilation and AST parsing passed.
- Shell syntax check passed.
- 8 unit tests passed (6 existing + 2 new regression tests).
- Full GUI playback/export testing was not possible in the build environment because PySide6 and libmpv are not installed. FFmpeg is present.
