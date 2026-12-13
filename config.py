from logger import get_logger
_log = get_logger('slicut.config')

# slicut/config.py
import json
import os
import shutil
import tempfile
from pathlib import Path


def atomic_write_text(path: str | Path, text: str, keep_backup: bool = False):
    """Atomically writes text to path via temp file + fsync + os.replace, with optional .bak backup."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if keep_backup and target.exists():
        try:
            shutil.copy2(str(target), str(target) + ".bak")
        except Exception as exc:
            _log.warning("Could not write backup for %s: %s", target, exc)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, str(target))
    except Exception:
        try:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
        except Exception:
            pass
        raise



def detect_vaapi_devices(dev_dir: str = "/dev/dri") -> list[str]:
    """Detects available DRM render nodes (/dev/dri/renderD*), sorted numerically."""
    base = Path(dev_dir)
    if not base.exists():
        return []
    nodes = [str(p) for p in sorted(base.glob("renderD*"))]
    return nodes


def get_default_vaapi_device(dev_dir: str = "/dev/dri") -> str:
    """Returns the first detected /dev/dri/renderD* device, falling back to /dev/dri/renderD128."""
    nodes = detect_vaapi_devices(dev_dir)
    return nodes[0] if nodes else "/dev/dri/renderD128"

# ============================================================================
# TOP CONFIGURATION BLOCK
# ============================================================================
CONFIG = {
    "APP_NAME": "SliCut",
    "APP_VERSION": "4.3.0",
    "KIT_SCHEMA_VERSION": 2,
    "PROJECT_SCHEMA_VERSION": 2,
    "MAX_DIRECT_DOWNLOAD_MB": 250,
    "MAX_KIT_UNCOMPRESSED_MB": 250,
    "MAX_KIT_FILE_COUNT": 500,
    "SETTINGS_PATH": str(Path.home() / ".config" / "slicut" / "settings.json"),
    "AUTOSAVE_PATH": str(Path.home() / ".config" / "slicut" / "autosave.slicut.json"),
    "TEXT_PRESETS_PATH": str(Path.home() / ".config" / "slicut" / "text_presets.json"),
    "MOGRAPH_PRESETS_PATH": str(Path.home() / ".config" / "slicut" / "mograph_presets.json"),
    "KITS_DIR": str(Path.home() / ".config" / "slicut" / "kits"),
    "STARTER_KITS_DIR": str(Path(__file__).resolve().parent / "starter_kits"),
    "COMMUNITY_KITS_CATALOG_URL": "https://raw.githubusercontent.com/itsslikko/slicut-kits/main/catalog.json",
    "BOOKMARKS_PATH": str(Path.home() / ".config" / "slicut" / "web_bookmarks.json"),
    "DOWNLOADS_DIR": str(Path.home() / "Videos" / "SliCut Downloads"),
    "LOGO_PATH": str(Path(__file__).resolve().parent / "assets" / "logo.png"),
    "GENERATED_DIR": str(Path.home() / ".config" / "slicut" / "generated"),
    "PROXIES_DIR": str(Path.home() / ".config" / "slicut" / "proxies"),
    "VOICES_DIR": str(Path.home() / "Voices"),
    "DEFAULT_THEME": "default",
    "DEFAULT_FPS": 30,
    "DEFAULT_RESOLUTION": "16:9 — 1080p Full HD",
    "DEFAULT_VAAPI_DEVICE": get_default_vaapi_device(),
    "DEFAULT_VIDEO_ENCODER": "auto",
    "KOKORO_MODEL_DIR": str(Path.home() / ".local" / "share" / "slicut" / "models" / "kokoro"),
    "DEFAULT_PIPER_BIN": "piper",
    "DEFAULT_PIPER_MODEL": str(Path.home() / "Voices" / "en_US-ryan-medium.onnx"),
    "DEFAULT_WHISPER_MODEL": "base.en",
    "AUTO_SPLIT_AUDIO": True,
    "WAVEFORM_SAMPLE_RATE": 4000,
    "WAVEFORM_PEAKS_PER_SEC": 40,
}

PLAYBACK_CONFIG = {
    "BACKEND": "mpv",
    "VO": "libmpv",
    "HWDEC": "auto-copy",
    "AO": "pipewire",
    "HR_SEEK": "yes",
    "SCRUB_THROTTLE_MS": 40,
    "FALLBACK_TO_FFMPEG": True,
}

CLIP_COLOR_PALETTE = [
    ("Crimson Slate", "#3D2024"),
    ("Forest Teal", "#1E352F"),
    ("Warm Amber", "#3E2F1B"),
    ("Rust Terracotta", "#41261E"),
    ("Olive Moss", "#2B3520"),
    ("Charcoal Gold", "#38331E"),
    ("Burgundy Dark", "#3A1C22"),
    ("Smoked Bronze", "#342A24"),
]

SHORTCUT_ACTIONS = [
    ("play_pause", "Play / Pause"),
    ("stop", "Stop Playback"),
    ("shuttle_back", "Shuttle Back (J)"),
    ("shuttle_pause", "Shuttle Pause (K)"),
    ("shuttle_fwd", "Shuttle Forward (L)"),
    ("step_back", "Step Back 1 Frame"),
    ("step_fwd", "Step Forward 1 Frame"),
    ("split", "Split Clip at Playhead"),
    ("delete", "Delete Selected Item / Clip"),
    ("ripple_delete", "Ripple Delete Clip"),
    ("undo", "Undo"),
    ("redo", "Redo"),
    ("copy", "Copy Clip"),
    ("paste", "Paste Clip at Playhead"),
    ("zoom_in", "Timeline Zoom In"),
    ("zoom_out", "Timeline Zoom Out"),
    ("zoom_fit", "Fit Timeline to Screen"),
    ("snap_toggle", "Toggle Magnetic Snapping"),
    ("marker", "Add Beat Marker"),
    ("add_keyframe", "Add Keyframe at Playhead"),
    ("detach_audio", "Detach Audio to Timeline"),
    ("freeze_frame", "Insert Freeze Frame"),
    ("save_clip", "Save Selected Clip as Video"),
    ("save_project", "Save Project"),
    ("open_project", "Open Project"),
    ("export", "Export Video"),
    # Power-user actions (unbound by default — bind freely in Settings -> Keyboard Shortcuts)
    ("next_marker", "Jump to Next Marker"),
    ("prev_marker", "Jump to Previous Marker"),
    ("clear_markers", "Clear All Markers"),
    ("jump_start", "Jump to Timeline Start"),
    ("jump_end", "Jump to Timeline End"),
    ("duplicate_clip", "Duplicate Selected Clip"),
    ("group_clips", "Group Selected Clips"),
    ("ungroup_clips", "Ungroup Selected Clips"),
    ("toggle_mute", "Toggle Mute Selected Clip"),
    ("toggle_reverse", "Toggle Reverse Selected Clip"),
    ("toggle_gapless", "Toggle Gapless / Ripple Mode"),
    ("add_video_track", "Add Video Track"),
    ("add_audio_track", "Add Audio Track"),
    ("add_text_clip", "Quick Add Text Clip"),
    ("add_shape_clip", "Quick Add Shape Clip"),
    ("add_adjustment_layer", "Add Adjustment Layer"),
    ("toggle_proxy", "Toggle Proxy Playback"),
    ("cycle_preview_quality", "Cycle Preview Quality"),
]

SHORTCUT_PRESETS = {
    "SliCut Default": {
        "play_pause": "Space",
        "stop": "Escape",
        "shuttle_back": "J",
        "shuttle_pause": "K",
        "shuttle_fwd": "L",
        "step_back": "Left",
        "step_fwd": "Right",
        "split": "S",
        "delete": "Delete",
        "ripple_delete": "Shift+Delete",
        "undo": "Ctrl+Z",
        "redo": "Ctrl+Y",
        "copy": "Ctrl+C",
        "paste": "Ctrl+V",
        "zoom_in": "Ctrl+=",
        "zoom_out": "Ctrl+-",
        "zoom_fit": "Shift+Z",
        "snap_toggle": "N",
        "marker": "M",
        "add_keyframe": "I",
        "detach_audio": "Ctrl+Shift+A",
        "freeze_frame": "F",
        "save_clip": "Ctrl+Shift+S",
        "save_project": "Ctrl+S",
        "open_project": "Ctrl+O",
        "export": "Ctrl+E",
    },
    "Premiere Pro": {
        "play_pause": "Space",
        "stop": "Escape",
        "shuttle_back": "J",
        "shuttle_pause": "K",
        "shuttle_fwd": "L",
        "step_back": "Left",
        "step_fwd": "Right",
        "split": "Ctrl+K",
        "delete": "Delete",
        "ripple_delete": "Shift+Delete",
        "undo": "Ctrl+Z",
        "redo": "Ctrl+Shift+Z",
        "copy": "Ctrl+C",
        "paste": "Ctrl+V",
        "zoom_in": "=",
        "zoom_out": "-",
        "zoom_fit": "\\",
        "snap_toggle": "S",
        "marker": "M",
        "add_keyframe": "Shift+K",
        "detach_audio": "Ctrl+L",
        "freeze_frame": "Shift+H",
        "save_clip": "Ctrl+Shift+M",
        "save_project": "Ctrl+S",
        "open_project": "Ctrl+O",
        "export": "Ctrl+M",
    },
    "DaVinci Resolve": {
        "play_pause": "Space",
        "stop": "Escape",
        "shuttle_back": "J",
        "shuttle_pause": "K",
        "shuttle_fwd": "L",
        "step_back": "Left",
        "step_fwd": "Right",
        "split": "Ctrl+B",
        "delete": "Backspace",
        "ripple_delete": "Delete",
        "undo": "Ctrl+Z",
        "redo": "Ctrl+Shift+Z",
        "copy": "Ctrl+C",
        "paste": "Ctrl+V",
        "zoom_in": "Ctrl+=",
        "zoom_out": "Ctrl+-",
        "zoom_fit": "Shift+Z",
        "snap_toggle": "N",
        "marker": "M",
        "add_keyframe": "Alt+K",
        "detach_audio": "Ctrl+Alt+L",
        "freeze_frame": "Shift+R",
        "save_clip": "Ctrl+Shift+S",
        "save_project": "Ctrl+S",
        "open_project": "Ctrl+O",
        "export": "Ctrl+E",
    },
    "Kdenlive": {
        "play_pause": "Space",
        "stop": "Escape",
        "shuttle_back": "J",
        "shuttle_pause": "K",
        "shuttle_fwd": "L",
        "step_back": "Left",
        "step_fwd": "Right",
        "split": "Shift+R",
        "delete": "Delete",
        "ripple_delete": "Shift+Delete",
        "undo": "Ctrl+Z",
        "redo": "Ctrl+Shift+Z",
        "copy": "Ctrl+C",
        "paste": "Ctrl+V",
        "zoom_in": "Ctrl+=",
        "zoom_out": "Ctrl+-",
        "zoom_fit": "Ctrl+0",
        "snap_toggle": "S",
        "marker": "G",
        "add_keyframe": "I",
        "detach_audio": "Ctrl+Shift+A",
        "freeze_frame": "F",
        "save_clip": "Ctrl+Shift+S",
        "save_project": "Ctrl+S",
        "open_project": "Ctrl+O",
        "export": "Ctrl+Return",
    },
    "CapCut": {
        "play_pause": "Space",
        "stop": "Escape",
        "shuttle_back": "J",
        "shuttle_pause": "K",
        "shuttle_fwd": "L",
        "step_back": "Left",
        "step_fwd": "Right",
        "split": "Ctrl+B",
        "delete": "Delete",
        "ripple_delete": "Backspace",
        "undo": "Ctrl+Z",
        "redo": "Ctrl+Shift+Z",
        "copy": "Ctrl+C",
        "paste": "Ctrl+V",
        "zoom_in": "Ctrl+=",
        "zoom_out": "Ctrl+-",
        "zoom_fit": "Shift+Z",
        "snap_toggle": "N",
        "marker": "M",
        "add_keyframe": "Alt+K",
        "detach_audio": "Ctrl+Shift+S",
        "freeze_frame": "F",
        "save_clip": "Ctrl+Alt+S",
        "save_project": "Ctrl+S",
        "open_project": "Ctrl+O",
        "export": "Ctrl+E",
    },
}

RESOLUTION_PRESETS = {
    "16:9 — 1080p Full HD": (1920, 1080),
    "16:9 — 1440p QHD": (2560, 1440),
    "16:9 — 4K UHD": (3840, 2160),
    "16:9 — 720p HD": (1280, 720),
    "9:16 — Shorts / Reels (1080x1920)": (1080, 1920),
    "1:1 — Square (1080x1080)": (1080, 1080),
    "4:5 — Portrait (1080x1350)": (1080, 1350),
    "4:3 — Classic (1440x1080)": (1440, 1080),
    "21:9 — Cinema (2560x1080)": (2560, 1080),
    "Custom": (1920, 1080),
}

THEMES = {
    "default": {
        "label": "Studio Charcoal (Default)",
        "bg_main": "#111215",
        "bg_panel": "#181A1F",
        "bg_elevated": "#22252C",
        "border": "#2C303A",
        "text": "#ECEEF2",
        "text_dim": "#8A909E",
        "accent": "#E53935",
        "accent_hover": "#FF4D49",
        "clip_video": "#2A2E37",
        "clip_audio": "#1B332E",
        "clip_overlay": "#382628",
        "clip_adjust": "#3A311D",
        "clip_compound": "#332924",
        "clip_marker": "#3D1F22",
        "clip_light": "#3E3219",
        "clip_placeholder": "#25262B",
        "clip_mograph": "#3A2226",
        "waveform": "#34D399",
    },
    "gaming": {
        "label": "AMOLED Pure Black & Crimson",
        "bg_main": "#000000",
        "bg_panel": "#090909",
        "bg_elevated": "#141414",
        "border": "#242424",
        "text": "#F5F5F5",
        "text_dim": "#858585",
        "accent": "#FF1E1E",
        "accent_hover": "#FF4242",
        "clip_video": "#191112",
        "clip_audio": "#141A18",
        "clip_overlay": "#241012",
        "clip_adjust": "#241D0E",
        "clip_compound": "#1F1412",
        "clip_marker": "#2B0E11",
        "clip_light": "#29200C",
        "clip_placeholder": "#171717",
        "clip_mograph": "#281014",
        "waveform": "#FF3B3B",
    },
    "custom": {
        "label": "Custom",
        "bg_main": "#111215",
        "bg_panel": "#181A1F",
        "bg_elevated": "#22252C",
        "border": "#2C303A",
        "text": "#ECEEF2",
        "text_dim": "#8A909E",
        "accent": "#E53935",
        "accent_hover": "#FF4D49",
        "clip_video": "#2A2E37",
        "clip_audio": "#1B332E",
        "clip_overlay": "#382628",
        "clip_adjust": "#3A311D",
        "clip_compound": "#332924",
        "clip_marker": "#3D1F22",
        "clip_light": "#3E3219",
        "clip_placeholder": "#25262B",
        "clip_mograph": "#3A2226",
        "waveform": "#34D399",
    },
}


def load_custom_text_presets() -> list[dict]:
    p = Path(CONFIG["TEXT_PRESETS_PATH"])
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
        except Exception:
            pass
    return []


def save_custom_text_presets(presets: list[dict]):
    p = Path(CONFIG["TEXT_PRESETS_PATH"])
    atomic_write_text(p, json.dumps(presets, indent=2), keep_backup=False)


def load_custom_mograph_presets() -> list[dict]:
    p = Path(CONFIG["MOGRAPH_PRESETS_PATH"])
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
        except Exception:
            pass
    return []


def save_custom_mograph_presets(presets: list[dict]):
    p = Path(CONFIG["MOGRAPH_PRESETS_PATH"])
    atomic_write_text(p, json.dumps(presets, indent=2), keep_backup=False)


TRACK_HEIGHT_MODES = {
    "compact": 42,
    "normal": 54,
    "tall": 68,
}

UI_FONT_SCALES = {
    "small": 12,
    "normal": 13,
    "large": 14,
}


def get_track_height_px(mode: str) -> int:
    """Returns timeline track row height in pixels for compact / normal / tall density."""
    return TRACK_HEIGHT_MODES.get(str(mode or "normal").lower(), 54)


def _dir_size_and_count(path: Path) -> tuple[int, int]:
    if not path.exists():
        return 0, 0
    total_bytes = 0
    count = 0
    for p in path.rglob("*"):
        if p.is_file():
            try:
                total_bytes += p.stat().st_size
                count += 1
            except OSError:
                pass
    return total_bytes, count


def get_cache_stats() -> dict:
    """Returns disk usage statistics (bytes and file counts) for SliCut's cache directories."""
    px_bytes, px_count = _dir_size_and_count(Path(CONFIG["PROXIES_DIR"]))
    gen_bytes, gen_count = _dir_size_and_count(Path(CONFIG["GENERATED_DIR"]))
    return {
        "proxies_bytes": px_bytes,
        "proxies_files": px_count,
        "generated_bytes": gen_bytes,
        "generated_files": gen_count,
        "total_bytes": px_bytes + gen_bytes,
        "total_files": px_count + gen_count,
    }


def clear_cache_dir(cache_key: str) -> int:
    """Safely removes cached files inside PROXIES_DIR or GENERATED_DIR. Returns deleted file count."""
    key_map = {
        "proxies": Path(CONFIG["PROXIES_DIR"]),
        "generated": Path(CONFIG["GENERATED_DIR"]),
    }
    target = key_map.get(cache_key)
    if target is None or not target.exists():
        return 0
    removed = 0
    for p in list(target.rglob("*")):
        if p.is_file():
            try:
                p.unlink()
                removed += 1
            except OSError:
                pass
    return removed


class SettingsManager:
    def __init__(self):
        self.path = Path(CONFIG["SETTINGS_PATH"])
        self.data = {
            "theme": CONFIG["DEFAULT_THEME"],
            "custom_bg": "#111215",
            "custom_panel": "#181A1F",
            "custom_accent": "#E53935",
            "resolution_preset": CONFIG["DEFAULT_RESOLUTION"],
            "width": 1920,
            "height": 1080,
            "fps": CONFIG["DEFAULT_FPS"],
            "auto_split_audio": CONFIG["AUTO_SPLIT_AUDIO"],
            "media_bin_double_click_to_timeline": False,
            "enable_proxies": True,
            "use_proxy_playback": False,
            "proxy_scale": 640,
            "use_vaapi": True,
            "use_gpu_compositor": True,
            "video_encoder": CONFIG["DEFAULT_VIDEO_ENCODER"],
            "vaapi_device": CONFIG["DEFAULT_VAAPI_DEVICE"],
            "playback_backend": PLAYBACK_CONFIG["BACKEND"],
            "mpv_hwdec": PLAYBACK_CONFIG["HWDEC"],
            "autosave_interval_sec": 60,
            "kokoro_model_dir": CONFIG["KOKORO_MODEL_DIR"],
            "piper_bin": CONFIG["DEFAULT_PIPER_BIN"],
            "piper_model": CONFIG["DEFAULT_PIPER_MODEL"],
            "whisper_model": CONFIG["DEFAULT_WHISPER_MODEL"],
            "downloads_dir": CONFIG["DOWNLOADS_DIR"],
            "preview_quality": 1.0,
            "show_ai_tab": True,
            "ui_font_scale": "normal",
            "track_height_mode": "normal",
            "default_clip_duration": 4.0,
            "default_transition_duration": 0.6,
            "undo_limit": 40,
            "web_tos_notice_dismissed": False,
            "kit_theme_name": "",
            "kit_theme_palette": {},
            "community_kits_url": CONFIG["COMMUNITY_KITS_CATALOG_URL"],
            "shortcut_preset": "SliCut Default",
            "shortcuts": dict(SHORTCUT_PRESETS["SliCut Default"]),
        }
        self.load()

    def _validate(self):
        try:
            self.data["width"] = max(320, min(7680, int(self.data.get("width", 1920))))
        except Exception:
            self.data["width"] = 1920
        try:
            self.data["height"] = max(240, min(4320, int(self.data.get("height", 1080))))
        except Exception:
            self.data["height"] = 1080
        try:
            self.data["fps"] = max(12, min(120, int(self.data.get("fps", 30))))
        except Exception:
            self.data["fps"] = 30
        try:
            self.data["autosave_interval_sec"] = max(15, min(600, int(self.data.get("autosave_interval_sec", 60))))
        except Exception:
            self.data["autosave_interval_sec"] = 60
        try:
            self.data["preview_quality"] = max(0.25, min(1.0, float(self.data.get("preview_quality", 1.0))))
        except Exception:
            self.data["preview_quality"] = 1.0
        if self.data.get("video_encoder") not in ("auto", "vaapi", "nvenc", "libx264"):
            self.data["video_encoder"] = "auto"
        self.data["show_ai_tab"] = bool(self.data.get("show_ai_tab", True))
        self.data["media_bin_double_click_to_timeline"] = bool(self.data.get("media_bin_double_click_to_timeline", False))
        if self.data.get("ui_font_scale") not in UI_FONT_SCALES:
            self.data["ui_font_scale"] = "normal"
        if self.data.get("track_height_mode") not in TRACK_HEIGHT_MODES:
            self.data["track_height_mode"] = "normal"
        try:
            self.data["default_clip_duration"] = max(0.5, min(60.0, round(float(self.data.get("default_clip_duration", 4.0)), 2)))
        except Exception:
            self.data["default_clip_duration"] = 4.0
        try:
            self.data["default_transition_duration"] = max(0.1, min(5.0, round(float(self.data.get("default_transition_duration", 0.6)), 2)))
        except Exception:
            self.data["default_transition_duration"] = 0.6
        try:
            self.data["undo_limit"] = max(10, min(200, int(self.data.get("undo_limit", 40))))
        except Exception:
            self.data["undo_limit"] = 40
        try:
            ps = int(self.data.get("proxy_scale", 640))
            if ps not in (360, 540, 640, 720):
                ps = 640
            self.data["proxy_scale"] = ps
        except Exception:
            self.data["proxy_scale"] = 640

    def load(self):
        if self.path.exists():
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    saved = json.load(f)
                if isinstance(saved, dict):
                    saved.pop("allow_clip_overlap", None)
                    sc = {aid: SHORTCUT_PRESETS["SliCut Default"].get(aid, "") for aid, _ in SHORTCUT_ACTIONS}
                    if isinstance(saved.get("shortcuts"), dict):
                        sc.update(saved["shortcuts"])
                    self.data.update(saved)
                    self.data["shortcuts"] = sc
            except Exception as exc:
                _log.warning('Config load warning: %s', exc)
        self._validate()

    def save(self):
        self.data.pop("allow_clip_overlap", None)
        self._validate()
        atomic_write_text(self.path, json.dumps(self.data, indent=2), keep_backup=True)

    def get_shortcut(self, action_id: str) -> str:
        return self.data.get("shortcuts", {}).get(action_id, SHORTCUT_PRESETS["SliCut Default"].get(action_id, ""))

    def get_active_palette(self) -> dict:
        key = self.data.get("theme", "default")
        if key == "kit" and isinstance(self.data.get("kit_theme_palette"), dict) and self.data["kit_theme_palette"]:
            palette = dict(THEMES["default"])
            for k, v in self.data["kit_theme_palette"].items():
                if k in palette and isinstance(v, str) and v.strip():
                    palette[k] = v.strip()
            return palette
        palette = dict(THEMES.get(key, THEMES["default"]))
        if key == "custom":
            palette["bg_main"] = self.data.get("custom_bg", palette["bg_main"])
            palette["bg_panel"] = self.data.get("custom_panel", palette["bg_panel"])
            palette["accent"] = self.data.get("custom_accent", palette["accent"])
            palette["accent_hover"] = palette["accent"]
        return palette

    def build_stylesheet(self) -> str:
        p = self.get_active_palette()
        base_fs = UI_FONT_SCALES.get(str(self.data.get("ui_font_scale", "normal")), 13)
        return f"""
        QMainWindow, QDialog {{
            background-color: {p['bg_main']};
            color: {p['text']};
            font-family: "Inter", "Noto Sans", sans-serif;
            font-size: {base_fs}px;
        }}
        QWidget {{
            background-color: transparent;
            color: {p['text']};
            font-family: "Inter", "Noto Sans", sans-serif;
            font-size: {base_fs}px;
        }}
        QWidget#CentralHost {{
            background-color: {p['bg_main']};
        }}
        QLabel, QCheckBox, QRadioButton, QSlider {{
            background-color: transparent;
            border: none;
        }}
        QCheckBox::indicator {{
            width: 15px;
            height: 15px;
            border-radius: 3px;
            border: 1.5px solid {p['border']};
            background-color: {p['bg_main']};
        }}
        QCheckBox::indicator:checked {{
            background-color: {p['accent']};
            border-color: {p['accent']};
        }}
        QSlider::groove:horizontal {{
            background: {p['border']};
            height: 4px;
            border-radius: 2px;
        }}
        QStatusBar {{
            background-color: {p['bg_panel']};
            color: {p['text_dim']};
            border-top: 1px solid {p['border']};
            font-size: 11px;
        }}
        QStatusBar::item {{
            border: none;
        }}
        QFrame#TopBar {{
            background-color: {p['bg_panel']};
            border-bottom: 1px solid {p['border']};
        }}
        QFrame#IconRail {{
            background-color: {p['bg_panel']};
            border-right: 1px solid {p['border']};
        }}
        QFrame#Panel, QFrame#DrawerPanel, QTabWidget::pane {{
            background-color: {p['bg_panel']};
            border: 1px solid {p['border']};
            border-radius: 8px;
        }}
        QFrame#SubCard {{
            background-color: {p['bg_elevated']};
            border: 1px solid {p['border']};
            border-radius: 6px;
        }}
        QFrame#SettingsCard {{
            background-color: {p['bg_panel']};
            border: 1px solid {p['border']};
            border-radius: 10px;
        }}
        QFrame#TransportBar {{
            background-color: {p['bg_panel']};
            border-top: 1px solid {p['border']};
            border-bottom-left-radius: 8px;
            border-bottom-right-radius: 8px;
        }}
        QPushButton#RailBtn {{
            background-color: transparent;
            color: {p['text_dim']};
            border: none;
            border-radius: 8px;
            padding: 6px 2px;
            font-size: 10px;
            font-weight: 600;
        }}
        QPushButton#RailBtn:hover {{
            background-color: {p['bg_elevated']};
            color: {p['text']};
        }}
        QPushButton#RailBtn:checked {{
            background-color: {p['bg_elevated']};
            color: {p['accent']};
            border-left: 3px solid {p['accent']};
            border-top-left-radius: 2px;
            border-bottom-left-radius: 2px;
        }}
        QPushButton#PillBtn {{
            background-color: {p['bg_elevated']};
            color: {p['text_dim']};
            border: 1px solid {p['border']};
            border-radius: 12px;
            padding: 3px 9px;
            font-size: 11px;
            font-weight: 600;
        }}
        QPushButton#PillBtn:hover {{
            color: {p['text']};
            border-color: {p['accent']};
        }}
        QPushButton#PillBtn:checked {{
            background-color: {p['accent']};
            color: #FFFFFF;
            border-color: {p['accent']};
        }}
        QPushButton#SectionToggle {{
            background-color: {p['bg_elevated']};
            color: {p['text']};
            border: 1px solid {p['border']};
            border-radius: 6px;
            padding: 6px 10px;
            text-align: left;
            font-weight: 600;
        }}
        QPushButton#SectionToggle:hover {{
            border-color: {p['accent']};
        }}
        QTabWidget#InspectorTabs::pane, QTabWidget#SubTabs::pane {{
            border: none;
            background-color: {p['bg_panel']};
        }}
        QTabBar::tab {{
            background-color: transparent;
            color: {p['text_dim']};
            padding: 7px 9px;
            border: none;
            border-bottom: 2px solid transparent;
            font-weight: 600;
            font-size: 12px;
        }}
        QTabBar::tab:hover {{
            color: {p['text']};
        }}
        QTabBar::tab:selected {{
            color: {p['text']};
            border-bottom: 2px solid {p['accent']};
        }}
        QPushButton {{
            background-color: {p['bg_elevated']};
            color: {p['text']};
            border: 1px solid {p['border']};
            border-radius: 6px;
            padding: 5px 10px;
        }}
        QPushButton:hover {{
            border-color: {p['accent']};
        }}
        QPushButton:checked {{
            background-color: {p['accent']};
            color: #FFFFFF;
            border-color: {p['accent']};
        }}
        QPushButton#PrimaryBtn {{
            background-color: {p['accent']};
            color: #FFFFFF;
            border: none;
            font-weight: 700;
            border-radius: 6px;
            padding: 6px 13px;
        }}
        QPushButton#PrimaryBtn:hover {{
            background-color: {p['accent_hover']};
        }}
        QPushButton#TransportPlayBtn {{
            background-color: {p['accent']};
            color: #FFFFFF;
            border: none;
            border-radius: 18px;
            font-weight: 700;
        }}
        QPushButton#TransportPlayBtn:hover {{
            background-color: {p['accent_hover']};
        }}
        QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QTreeWidget, QListWidget, QTextEdit {{
            background-color: {p['bg_main']};
            color: {p['text']};
            border: 1px solid {p['border']};
            border-radius: 6px;
            padding: 5px 8px;
        }}
        QListWidget#MediaBinList {{
            background-color: {p['bg_main']};
            border: 1px solid {p['border']};
            border-radius: 6px;
            padding: 6px;
        }}
        QListWidget#MediaBinList[dragActive="true"] {{
            border: 2px dashed {p['accent']};
            background-color: {p['bg_elevated']};
        }}
        QListWidget#MediaBinList::item {{
            border-radius: 6px;
            padding: 4px;
        }}
        QListWidget#MediaBinList::item:selected {{
            background-color: {p['accent']};
            color: #FFFFFF;
        }}
        QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{
            border-color: {p['accent']};
        }}
        QListWidget#SettingsSidebar {{
            background-color: {p['bg_panel']};
            border: 1px solid {p['border']};
            border-radius: 8px;
            padding: 8px;
            outline: none;
        }}
        QListWidget#SettingsSidebar::item {{
            padding: 12px 14px;
            margin: 3px 0;
            border-radius: 6px;
            font-size: 14px;
            font-weight: 500;
        }}
        QListWidget::item:selected, QTreeWidget::item:selected {{
            background-color: {p['accent']};
            color: #FFFFFF;
            border-radius: 4px;
        }}
        QSlider::groove:horizontal {{
            height: 4px;
            background: {p['border']};
            border-radius: 2px;
        }}
        QSlider::sub-page:horizontal {{
            background: {p['accent']};
            border-radius: 2px;
        }}
        QSlider::handle:horizontal {{
            background: {p['text']};
            border: 2px solid {p['accent']};
            width: 12px;
            height: 12px;
            margin: -5px 0;
            border-radius: 7px;
        }}
        QProgressBar {{
            background-color: {p['bg_main']};
            border: 1px solid {p['border']};
            border-radius: 5px;
            text-align: center;
            height: 20px;
        }}
        QProgressBar::chunk {{
            background-color: {p['accent']};
            border-radius: 4px;
        }}
        QSplitter::handle {{
            background-color: {p['border']};
        }}
        QScrollArea, QScrollArea > QWidget, QScrollArea > QWidget > QWidget {{
            border: none;
            background: transparent;
        }}
        QScrollBar:vertical, QScrollBar:horizontal {{
            background: transparent;
            width: 7px;
            height: 7px;
            margin: 2px;
        }}
        QScrollBar::handle:vertical, QScrollBar::handle:horizontal {{
            background: {p['border']};
            border-radius: 3px;
            min-height: 24px;
            min-width: 24px;
        }}
        QScrollBar::handle:vertical:hover, QScrollBar::handle:horizontal:hover {{
            background: {p['text_dim']};
        }}
        QScrollBar::add-line, QScrollBar::sub-line {{
            width: 0px;
            height: 0px;
        }}
        QMenu {{
            background-color: {p['bg_elevated']};
            color: {p['text']};
            border: 1px solid {p['border']};
            border-radius: 6px;
            padding: 4px;
        }}
        QMenu::item {{
            padding: 6px 18px;
            border-radius: 4px;
        }}
        QMenu::item:selected {{
            background-color: {p['accent']};
            color: #FFFFFF;
        }}
        """
