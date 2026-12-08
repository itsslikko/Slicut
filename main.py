# slicut/main.py
import json
import locale
import sys
import time
import uuid
from pathlib import Path
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QIcon, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDoubleSpinBox, QFileDialog, QFrame, QHBoxLayout,
    QInputDialog, QLabel, QLineEdit, QMainWindow, QMessageBox, QPushButton, QScrollArea, QSplitter,
    QStackedWidget, QTabWidget, QTextEdit, QVBoxLayout, QWidget,
)
from ai_engine import (
    KOKORO_VOICE_PRESETS,
    KokoroTTSWorker,
    PiperTTSWorker,
    WhisperSTTWorker,
    check_ai_environment,
    parse_srt_file,
)
from auto_edit import BeatDetectWorker, SilenceDetectWorker, compute_ducking_keyframes
from proxy_manager import ProxyManager
from audio_fx import AUDIO_FX_CATALOG, AUDIO_FX_CATEGORIES, build_audio_filter_chain, single_audio_fx_to_ffmpeg
from config import (
    CONFIG, SettingsManager, atomic_write_text,
    load_custom_mograph_presets, load_custom_text_presets,
    save_custom_mograph_presets, save_custom_text_presets,
)
from exporter import ExportWorker, MAX_SAFE_REVERSE_SEC, ReverseClipWorker, build_single_clip_export_command
from fx_library import FX_CATEGORIES, VIDEO_FX_CATALOG
from icons import get_icon
from keyframes import set_keyframe
from logger import get_logger
from media_engine import (
    ASYNC_DECODER,
    AudioFxPreviewWorker,
    MediaImportWorker,
    MpvAudioPlayer,
    WaveformBatchWorker,
    extract_video_frame,
    extract_waveform_peaks, format_vfr_warning,
    get_cached_thumbnail,
    get_cached_waveform,
    is_mpv_available,
)
from motion_graphics import MOGRAPH_TEMPLATES
from playback_controller import PlaybackController
from project_io import ProjectIOController
from sfx_generator import SFX_PRESETS, generate_sfx_wav
from text_presets import BUILTIN_TEXT_PRESETS, apply_text_preset_to_clip, extract_text_preset_from_clip
from kit_manager import KitManager, apply_motion_preset_to_clip, extract_clip_motion_preset
from transitions_library import TRANSITION_BY_NAME, TRANSITION_CATEGORIES, TRANSITION_NAMES, TRANSITIONS_CATALOG
from ui.auto_edit_dialogs import AutoDuckDialog, BeatDetectDialog, SilenceRemoverDialog
from ui.color_grading import ColorGradingPanel
from ui.export_dialog import ExportDialog
from ui.inspector import InspectorPanel
from ui.community_kits import CommunityKitsDialog
from ui.kit_builder import KitBuilderDialog
from ui.kits_panel import KitsPanel
from ui.media_bin import KdenliveMediaBin
from ui.relink_dialog import MissingMediaDialog, apply_relink_map, collect_missing_media
from ui.preview_canvas import PreviewCanvas
from ui.preview_cards import SearchableCardLibrary
from ui.settings_dialog import SettingsDialog
from ui.timeline import TimelineClip, TimelineWidget
from ui.web_downloader import UrlDownloadDialog

_log = get_logger('slicut.main')

TEXT_PRESETS = [
    ("Bold Main Title", "MAIN TITLE", 44, "#FFFFFF", "none", "None"),
    ("Pop-In Kinetic Caption", "KEY MOMENT", 42, "#FFD54F", "#000000", "Pop-In Bounce"),
    ("Alert Banner", "IMPORTANT NOTICE", 34, "#FFFFFF", "#B71C1C", "None"),
    ("Clean Lower Third", "Title  |  Subtitle", 28, "#F5F5F5", "#1C1E24", "None"),
    ("Minimal Subtitle", "Subtitle text here", 26, "#FFD54F", "#000000", "None"),
    ("Chapter Card", "CHAPTER 01", 40, "#FFFFFF", "#141519", "None"),
]

SHAPE_PRESETS = ["Rounded Box", "Rectangle", "Circle", "Triangle", "Star", "Arrow"]


class SliCutWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.settings = SettingsManager()
        self.media_library = {}
        self.custom_text_presets = load_custom_text_presets()
        self.custom_mograph_presets = load_custom_mograph_presets()
        self.kit_manager = KitManager()
        self.is_playing = False
        self.shuttle_rate = 1.0
        self._project_path = None
        self._dirty = False
        self._ai_worker = None
        self._import_workers = []
        self._clip_export_worker = None
        self._afx_preview_worker = None
        self._wf_worker = None
        self._rev_worker = None
        self._last_tick_mono = 0.0
        self._in_play_tick = False
        self._active_rail_idx = 0
        self._shortcuts: list[QShortcut] = []

        self.audio_player = MpvAudioPlayer()
        self.proxy_manager = ProxyManager(self.settings)
        self.proxy_manager.status_update.connect(lambda msg: self.show_status(msg, 3500))
        self.proxy_manager.proxy_ready.connect(lambda _orig, _px: self._sync_preview(force=True) if self.proxy_manager.is_proxy_playback_enabled() else None)
        self._auto_edit_worker = None
        self.project_io = ProjectIOController(self)
        self.playback = PlaybackController(self)

        self.setWindowTitle(f"{CONFIG['APP_NAME']} {CONFIG['APP_VERSION']}")
        logo_path = Path(CONFIG.get("LOGO_PATH", ""))
        if logo_path.exists():
            self.setWindowIcon(QIcon(str(logo_path)))
        self.resize(1460, 890)

        self.play_timer = QTimer(self)
        _init_fps = max(1, int(self.settings.data.get("fps", 30)))
        self.play_timer.setInterval(max(12, int(round(1000.0 / _init_fps))))
        self.play_timer.timeout.connect(self._on_play_tick)

        self._status_timer = QTimer(self)
        self._status_timer.setSingleShot(True)
        self._status_timer.timeout.connect(self._clear_status)

        self.autosave_timer = QTimer(self)
        self.autosave_timer.timeout.connect(self._autosave_project)

        self._build_ui()
        self._apply_theme()
        self._restart_autosave_timer()
        self._bind_shortcuts()
        self._check_autosave_recovery()
        self._refresh_ai_tab_banner()
        self._sync_ai_rail_visibility()
        self._on_kits_changed()

    def _build_ui(self):
        central = QWidget()
        central.setObjectName("CentralHost")
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 1. CLEAN STUDIO TOP HEADER
        topbar_frame = QFrame()
        topbar_frame.setObjectName("TopBar")
        topbar_frame.setFixedHeight(46)
        topbar = QHBoxLayout(topbar_frame)
        topbar.setContentsMargins(14, 0, 14, 0)
        topbar.setSpacing(8)

        self.lbl_logo_img = QLabel()
        self.lbl_logo_img.setFixedSize(26, 26)
        _lp = Path(CONFIG.get("LOGO_PATH", ""))
        if _lp.exists():
            self.lbl_logo_img.setPixmap(QPixmap(str(_lp)).scaled(24, 24, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        self.lbl_brand = QLabel("SLICUT")
        self.lbl_brand.setStyleSheet("font-size: 15px; font-weight: 900; letter-spacing: 2.5px; color: #E53935;")

        self.btn_res_badge = QPushButton()
        self.btn_res_badge.setObjectName("PillBtn")
        self.btn_res_badge.setToolTip("Click to change Resolution / FPS")
        self.btn_res_badge.clicked.connect(lambda: self._open_settings(1))

        self.btn_undo_top = QPushButton()
        self.btn_undo_top.setFixedSize(30, 30)
        self.btn_undo_top.setToolTip("Undo")
        self.btn_redo_top = QPushButton()
        self.btn_redo_top.setFixedSize(30, 30)
        self.btn_redo_top.setToolTip("Redo")

        self.btn_open = QPushButton("Open")
        self.btn_open.clicked.connect(self._open_project_dialog)
        self.btn_save = QPushButton("Save")
        self.btn_save.clicked.connect(self._save_project_dialog)
        self.btn_settings = QPushButton("Settings")
        self.btn_settings.clicked.connect(lambda: self._open_settings(0))
        self.btn_export = QPushButton("Export")
        self.btn_export.setObjectName("PrimaryBtn")
        self.btn_export.clicked.connect(self._open_export_dialog)

        topbar.addWidget(self.lbl_logo_img)
        topbar.addWidget(self.lbl_brand)
        topbar.addSpacing(8)
        topbar.addWidget(self.btn_res_badge)
        topbar.addSpacing(12)
        topbar.addWidget(self.btn_undo_top)
        topbar.addWidget(self.btn_redo_top)
        topbar.addSpacing(10)
        self.lbl_status_msg = QLabel("")
        self.lbl_status_msg.setStyleSheet("color: #8A909E; font-size: 11px; font-weight: 600;")
        self.lbl_status_msg.setMaximumWidth(520)
        topbar.addWidget(self.lbl_status_msg)
        topbar.addStretch()
        topbar.addWidget(self.btn_open)
        topbar.addWidget(self.btn_save)
        topbar.addWidget(self.btn_settings)
        topbar.addWidget(self.btn_export)
        root.addWidget(topbar_frame)

        # Core Components
        self.timeline = TimelineWidget(self.settings)
        self.color_grading = ColorGradingPanel()
        self.inspector = InspectorPanel(self.settings, self.timeline.canvas, self.color_grading)
        self.preview = PreviewCanvas(self.settings, self.timeline.canvas, self.color_grading, proxy_manager=self.proxy_manager)

        self.btn_undo_top.clicked.connect(self.timeline.canvas.undo)
        self.btn_redo_top.clicked.connect(self.timeline.canvas.redo)
        self.timeline.btn_adjust.clicked.connect(self._add_adjustment_layer)
        self.timeline.btn_detach_audio.clicked.connect(lambda: self._detach_audio_to_timeline(self.timeline.canvas.selected_clip))
        self.timeline.btn_freeze.clicked.connect(self._insert_freeze_frame)
        self.timeline.btn_save_clip.clicked.connect(lambda: self._save_clip_as_video(self.timeline.canvas.selected_clip))
        self.timeline.canvas.request_detach_audio.connect(self._detach_audio_to_timeline)
        self.timeline.canvas.request_save_clip.connect(self._save_clip_as_video)
        self.timeline.canvas.request_reverse_toggle.connect(self._on_toggle_reverse_clip)
        self.timeline.canvas.request_save_clip_to_kit.connect(self._save_clip_to_kit)
        self.timeline.canvas.request_auto_edit.connect(self._on_auto_edit_request)
        self.timeline.canvas.clip_selected.connect(self._on_clip_selected)
        self.timeline.canvas.playhead_changed.connect(self._on_playhead_scrub)
        self.timeline.canvas.media_dropped_on_timeline.connect(self._on_media_dropped_on_timeline)
        self.timeline.canvas.state_changed.connect(self._on_timeline_state_changed)
        self.timeline.canvas.external_files_dropped_on_timeline.connect(self._on_external_dropped_on_timeline)

        self.preview.clip_selected.connect(self._on_clip_selected)
        self.preview.clip_transformed.connect(self._on_preview_clip_transformed)
        self.preview.color_picked.connect(self.inspector.set_chroma_key_color)
        self.preview.mpv_ready.connect(self._on_mpv_ready)

        self.inspector.clip_updated.connect(self._on_inspector_clip_updated)
        self.inspector.request_detach_audio.connect(self._detach_audio_to_timeline)
        self.inspector.request_save_clip.connect(self._save_clip_as_video)
        self.inspector.request_eyedropper.connect(self.preview.set_eyedropper_mode)
        self.inspector.request_jump_playhead.connect(self._jump_playhead)
        self.inspector.request_speed_ramp.connect(self._apply_speed_ramp_preset)
        self.inspector.request_reverse_toggle.connect(self._on_toggle_reverse_clip)
        self.inspector.custom_text_saved.connect(self._on_custom_text_saved)
        self.inspector.apply_style_to_all_captions.connect(self._apply_style_to_all_captions)
        self.inspector.audio_params_changed.connect(self._sync_audio_only)
        self.inspector.preview_repaint_only.connect(self._repaint_preview_only)
        self.inspector.visual_fx_changed.connect(self._on_inspector_visual_fx_changed)
        self.inspector.interactive_drag_changed.connect(self.preview.set_interactive_preview)
        self.inspector.marker_style_changed.connect(lambda col, w, a: self.preview.set_marker_style(col, w, a))
        self.inspector.draw_mode_toggled.connect(self.preview.set_draw_mode)
        self.inspector.rig_edit_mode_toggled.connect(self.preview.set_rig_edit_mode)
        self.color_grading.grading_changed.connect(self._on_color_grading_changed)
        self.color_grading.interactive_drag_changed.connect(self.preview.set_interactive_preview)

        # 2. WORKSPACE BODY
        workspace_wrap = QWidget()
        ws_lay = QVBoxLayout(workspace_wrap)
        ws_lay.setContentsMargins(8, 8, 8, 8)
        ws_lay.setSpacing(8)

        vsplit = QSplitter(Qt.Vertical)
        top_row = QWidget()
        top_hbox = QHBoxLayout(top_row)
        top_hbox.setContentsMargins(0, 0, 0, 0)
        top_hbox.setSpacing(8)

        # Left Vertical Icon Rail
        rail = QFrame()
        rail.setObjectName("IconRail")
        rail.setFixedWidth(64)
        rail_lay = QVBoxLayout(rail)
        rail_lay.setContentsMargins(4, 8, 4, 8)
        rail_lay.setSpacing(6)

        self.rail_buttons = []
        rail_specs = [
            ("media", "Media"),
            ("audio_track", "Audio"),
            ("text", "Overlay"),
            ("fx", "FX (62)"),
            ("transition", "Trans"),
            ("kit", "Kits"),
            ("ai", "AI"),
        ]
        for idx, (ic_name, label) in enumerate(rail_specs):
            btn = QPushButton(label)
            btn.setObjectName("RailBtn")
            btn.setCheckable(True)
            btn.setFixedHeight(50)
            btn.setProperty("icon_name", ic_name)
            btn.clicked.connect(lambda _, i=idx: self._on_rail_clicked(i))
            rail_lay.addWidget(btn)
            self.rail_buttons.append(btn)
        rail_lay.addStretch()
        self.rail_buttons[0].setChecked(True)
        top_hbox.addWidget(rail)

        top_split = QSplitter(Qt.Horizontal)
        top_split.setChildrenCollapsible(False)

        self.drawer_frame = QFrame()
        self.drawer_frame.setMinimumWidth(190)
        self.drawer_frame.setObjectName("DrawerPanel")
        dl = QVBoxLayout(self.drawer_frame)
        dl.setContentsMargins(6, 6, 6, 6)
        self.drawer_stack = QStackedWidget()
        self.drawer_stack.setMinimumWidth(175)

        self.media_bin = KdenliveMediaBin()
        self.media_bin.import_requested.connect(self._import_media)
        self.media_bin.entries_dropped.connect(self._import_entries)
        self.media_bin.media_activated.connect(lambda fp: self._place_media_path(fp))
        self.media_bin.media_double_clicked.connect(self._on_media_bin_double_clicked)
        self.media_bin.placeholder_requested.connect(self._add_placeholder_clip)
        self.media_bin.url_download_requested.connect(self._open_url_downloader)
        self.media_bin.media_deleted.connect(lambda fp: self.media_library.pop(fp, None))

        self.drawer_stack.addWidget(self.media_bin)
        self.drawer_stack.addWidget(self._build_audio_drawer())
        self.drawer_stack.addWidget(self._build_overlay_drawer())
        self.drawer_stack.addWidget(self._build_fx_drawer())
        self.drawer_stack.addWidget(self._build_transitions_drawer())
        self.kits_panel = KitsPanel(self.kit_manager)
        self.kits_panel.kits_changed.connect(self._on_kits_changed)
        self.kits_panel.apply_fx_recipe.connect(self._apply_kit_fx_recipe)
        self.kits_panel.apply_motion_preset.connect(self._apply_kit_motion_preset)
        self.kits_panel.spawn_mograph_template.connect(self._spawn_custom_mograph)
        self.kits_panel.apply_transition.connect(self._apply_transition_smart)
        self.kits_panel.apply_text_preset.connect(self._add_text_clip_from_preset)
        self.kits_panel.apply_audio_recipe.connect(self._apply_kit_audio_recipe)
        self.kits_panel.preview_audio_recipe.connect(self._preview_kit_audio_recipe)
        self.kits_panel.apply_lut.connect(self._apply_kit_lut)
        self.kits_panel.insert_sfx.connect(self._insert_kit_media)
        self.kits_panel.preview_sfx.connect(self._preview_kit_sfx)
        self.kits_panel.insert_overlay.connect(self._insert_kit_media)
        self.kits_panel.apply_font.connect(self._apply_kit_font)
        self.kits_panel.apply_theme_preset.connect(self._apply_kit_theme)
        self.kits_panel.apply_color_preset.connect(self._apply_kit_color_preset)
        self.kits_panel.apply_project_template.connect(self._apply_kit_project_template)
        self.kits_panel.browse_community_kits_requested.connect(self._open_community_kits_dialog)
        self.kits_panel.export_custom_kit_requested.connect(self._export_custom_kit_dialog)
        self.kits_panel.edit_kit_requested.connect(self._edit_existing_kit_dialog)
        self.kits_panel.reset_theme_requested.connect(self._reset_kit_theme)
        self.drawer_stack.addWidget(self.kits_panel)
        self.drawer_stack.addWidget(self._build_ai_drawer())
        dl.addWidget(self.drawer_stack)
        top_split.addWidget(self.drawer_frame)

        # Center Preview + Transport Bar
        preview_frame = QFrame()
        preview_frame.setObjectName("Panel")
        pv_layout = QVBoxLayout(preview_frame)
        pv_layout.setContentsMargins(0, 0, 0, 0)
        pv_layout.setSpacing(0)
        pv_layout.addWidget(self.preview, 1)

        transport_bar = QFrame()
        transport_bar.setObjectName("TransportBar")
        transport_bar.setFixedHeight(48)
        tb = QHBoxLayout(transport_bar)
        tb.setContentsMargins(14, 4, 14, 4)

        self.lbl_timecode = QLabel("00:00.00")
        self.lbl_timecode.setStyleSheet("font-family: monospace; font-size: 13px; font-weight: 700;")

        self.btn_skip_start = QPushButton()
        self.btn_skip_start.setFixedSize(32, 32)
        self.btn_skip_start.clicked.connect(lambda: self._jump_playhead(0.0))

        self.btn_step_back = QPushButton()
        self.btn_step_back.setFixedSize(32, 32)
        self.btn_step_back.clicked.connect(lambda: self._step_frames(-1))

        self.btn_play = QPushButton()
        self.btn_play.setObjectName("TransportPlayBtn")
        self.btn_play.setFixedSize(40, 36)
        self.btn_play.clicked.connect(self._toggle_play)

        self.btn_step_fwd = QPushButton()
        self.btn_step_fwd.setFixedSize(32, 32)
        self.btn_step_fwd.clicked.connect(lambda: self._step_frames(1))

        self.btn_stop = QPushButton()
        self.btn_stop.setFixedSize(32, 32)
        self.btn_stop.clicked.connect(self._stop_playback)

        self.combo_preview_q = QComboBox()
        self.combo_preview_q.setToolTip("Preview Resolution (Export always renders at Full Resolution)")
        self.combo_preview_q.addItem("Full", 1.0)
        self.combo_preview_q.addItem("1/2", 0.5)
        self.combo_preview_q.addItem("1/4", 0.25)
        self.combo_preview_q.setFixedWidth(64)
        saved_q = float(self.settings.data.get("preview_quality", 1.0))
        q_idx = self.combo_preview_q.findData(saved_q)
        if q_idx >= 0:
            self.combo_preview_q.setCurrentIndex(q_idx)
        self.combo_preview_q.currentIndexChanged.connect(self._on_preview_quality_changed)

        self.lbl_backend = QLabel("MPV GPU" if is_mpv_available() else "FFmpeg")
        self.lbl_backend.setStyleSheet("color: #8A909E; font-size: 11px; font-weight: 700;")

        tb.addWidget(self.lbl_timecode)
        tb.addStretch()
        tb.addWidget(self.btn_skip_start)
        tb.addWidget(self.btn_step_back)
        tb.addSpacing(4)
        tb.addWidget(self.btn_play)
        tb.addSpacing(4)
        tb.addWidget(self.btn_step_fwd)
        tb.addWidget(self.btn_stop)
        tb.addStretch()
        self.btn_proxy_toggle = QPushButton("Proxy")
        self.btn_proxy_toggle.setObjectName("PillBtn")
        self.btn_proxy_toggle.setCheckable(True)
        self.btn_proxy_toggle.setChecked(bool(self.settings.data.get("use_proxy_playback", False)))
        self.btn_proxy_toggle.setToolTip("Toggle Proxy Playback for smooth scrubbing (Exports ALWAYS use original full-res files)")
        self.btn_proxy_toggle.toggled.connect(self._on_proxy_playback_toggled)

        tb.addWidget(self.btn_proxy_toggle)
        tb.addSpacing(4)
        tb.addWidget(self.combo_preview_q)
        tb.addSpacing(6)
        tb.addWidget(self.lbl_backend)

        pv_layout.addWidget(transport_bar)
        top_split.addWidget(preview_frame)

        # Right Context-Aware Inspector
        inspector_frame = QFrame()
        inspector_frame.setObjectName("Panel")
        inspector_frame.setMinimumWidth(240)
        il = QVBoxLayout(inspector_frame)
        il.setContentsMargins(0, 0, 0, 0)
        il.addWidget(self.inspector)
        top_split.addWidget(inspector_frame)

        top_split.setSizes([270, 740, 340])
        top_hbox.addWidget(top_split, 1)

        vsplit.addWidget(top_row)
        vsplit.addWidget(self.timeline)
        vsplit.setSizes([540, 290])
        ws_lay.addWidget(vsplit, 1)
        root.addWidget(workspace_wrap, 1)

    def _on_rail_clicked(self, idx: int):
        if idx == self._active_rail_idx and self.drawer_frame.isVisible():
            self.drawer_frame.setVisible(False)
            self.rail_buttons[idx].setChecked(False)
            return
        self._active_rail_idx = idx
        self.drawer_frame.setVisible(True)
        self.drawer_stack.setCurrentIndex(idx)
        for i, b in enumerate(self.rail_buttons):
            b.setChecked(i == idx)

    def _on_mpv_ready(self, ok: bool):
        self.lbl_backend.setText("MPV GPU" if ok else "FFmpeg")
        self.lbl_backend.setStyleSheet(
            "color: #10B981; font-size: 11px; font-weight: 700;" if ok else "color: #8A909E; font-size: 11px; font-weight: 700;"
        )

    def show_status(self, msg: str, timeout_ms: int = 4000):
        """Displays transient status feedback in the top bar without spawning a bottom QStatusBar."""
        if hasattr(self, "lbl_status_msg"):
            self.lbl_status_msg.setText(str(msg or ""))
            self.lbl_status_msg.setToolTip(str(msg or ""))
            if timeout_ms and timeout_ms > 0:
                self._status_timer.start(int(timeout_ms))
            else:
                self._status_timer.stop()

    def _clear_status(self):
        if hasattr(self, "lbl_status_msg"):
            self.lbl_status_msg.setText("")

    # ------------------------------------------------------------------------
    # DRAWER 1: CLEAN 2-TAB AUDIO DRAWER (Audio FX | Tools & SFX)
    # ------------------------------------------------------------------------
    def _build_audio_drawer(self) -> QWidget:
        tabs = QTabWidget()
        tabs.setObjectName("SubTabs")

        # Sub-Tab 1: Audio FX
        fx_tab = QWidget()
        fl = QVBoxLayout(fx_tab)
        fl.setContentsMargins(6, 8, 6, 6)
        fl.setSpacing(8)
        afx_filter_row = QHBoxLayout()
        afx_filter_row.setContentsMargins(0, 0, 0, 0)
        afx_filter_row.setSpacing(6)

        self.afx_search_edit = QLineEdit()
        self.afx_search_edit.setPlaceholderText(f"Search ({len(AUDIO_FX_CATALOG)})...")
        self.afx_search_edit.textChanged.connect(self._rebuild_audio_fx_list)

        self.afx_cat_combo = QComboBox()
        self.afx_cat_combo.addItems(AUDIO_FX_CATEGORIES)
        self.afx_cat_combo.setMinimumWidth(86)
        self.afx_cat_combo.setMaximumWidth(120)
        self.afx_cat_combo.currentTextChanged.connect(self._rebuild_audio_fx_list)

        afx_filter_row.addWidget(self.afx_search_edit, 1)
        afx_filter_row.addWidget(self.afx_cat_combo)
        fl.addLayout(afx_filter_row)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        self.afx_list_host = QWidget()
        self.afx_list_lay = QVBoxLayout(self.afx_list_host)
        self.afx_list_lay.setContentsMargins(2, 2, 2, 2)
        self.afx_list_lay.setSpacing(5)
        scroll.setWidget(self.afx_list_host)
        fl.addWidget(scroll, 1)
        self._rebuild_audio_fx_list()

        # Sub-Tab 2: Tools & Offline SFX
        tools_tab = QWidget()
        tl = QVBoxLayout(tools_tab)
        tl.setContentsMargins(6, 8, 6, 6)
        tl.setSpacing(10)

        qcard = QFrame()
        qcard.setObjectName("SubCard")
        ql = QVBoxLayout(qcard)
        ql.setContentsMargins(10, 10, 10, 10)
        ql.setSpacing(8)
        ql.addWidget(QLabel("Clip Audio Tools"))
        self.btn_drawer_detach = QPushButton("Detach Audio to Timeline")
        self.btn_drawer_detach.setObjectName("PrimaryBtn")
        self.btn_drawer_detach.clicked.connect(lambda: self._detach_audio_to_timeline(self.timeline.canvas.selected_clip))
        ql.addWidget(self.btn_drawer_detach)

        frow = QHBoxLayout()
        btn_fi = QPushButton("Fade In (1s)")
        btn_fi.clicked.connect(lambda: self._quick_audio_fade(fade_in=1.0))
        btn_fo = QPushButton("Fade Out (1.5s)")
        btn_fo.clicked.connect(lambda: self._quick_audio_fade(fade_out=1.5))
        frow.addWidget(btn_fi)
        frow.addWidget(btn_fo)
        ql.addLayout(frow)
        tl.addWidget(qcard)

        sfx_card = QFrame()
        sfx_card.setObjectName("SubCard")
        sl = QVBoxLayout(sfx_card)
        sl.setContentsMargins(10, 10, 10, 10)
        sl.setSpacing(6)
        sl.addWidget(QLabel("Offline SFX Generator"))
        sgrid = QHBoxLayout()
        col1, col2 = QVBoxLayout(), QVBoxLayout()
        for idx, (sid, slbl) in enumerate(SFX_PRESETS):
            b = QPushButton(slbl.split(" (")[0])
            b.setToolTip(f"Insert {slbl} at playhead")
            b.clicked.connect(lambda _, k=sid: self._insert_procedural_sfx(k))
            (col1 if idx % 2 == 0 else col2).addWidget(b)
        sgrid.addLayout(col1)
        sgrid.addLayout(col2)
        sl.addLayout(sgrid)
        tl.addWidget(sfx_card)

        ae_card = QFrame()
        ae_card.setObjectName("SubCard")
        ael = QVBoxLayout(ae_card)
        ael.setContentsMargins(10, 10, 10, 10)
        ael.setSpacing(6)
        ael.addWidget(QLabel("Auto Edit Tools (Offline)"))
        b_beats = QPushButton("Auto Beat-Markers...")
        b_beats.setToolTip("Analyze selected music clip with NumPy onset detection and drop Beat Markers")
        b_beats.clicked.connect(lambda: self._on_auto_edit_request(self.timeline.canvas.selected_clip, "beats"))
        b_sil = QPushButton("Remove Silence (Jump-Cut)...")
        b_sil.setToolTip("Audio-only FFmpeg silencedetect pass to slice out dead air from voiceovers/tutorials")
        b_sil.clicked.connect(lambda: self._on_auto_edit_request(self.timeline.canvas.selected_clip, "silence"))
        b_duck = QPushButton("Auto-Duck Music Under Voice...")
        b_duck.setToolTip("Write smooth volume keyframes to lower music whenever voice clips are active")
        b_duck.clicked.connect(lambda: self._on_auto_edit_request(self.timeline.canvas.selected_clip, "duck"))
        ael.addWidget(b_beats)
        ael.addWidget(b_sil)
        ael.addWidget(b_duck)
        tl.addWidget(ae_card)
        tl.addStretch()

        tabs.addTab(fx_tab, "Audio FX")
        tabs.addTab(tools_tab, "Tools && SFX")
        return tabs

    def _insert_procedural_sfx(self, kind: str):
        wav_path = generate_sfx_wav(kind)
        self._import_file_list([wav_path], folder="", auto_place=True)
        self.show_status(f"Generated offline SFX '{kind}' onto timeline.", 3000)

    def _rebuild_audio_fx_list(self):
        while self.afx_list_lay.count():
            it = self.afx_list_lay.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        cat = self.afx_cat_combo.currentText()
        q = self.afx_search_edit.text().strip().lower() if hasattr(self, "afx_search_edit") else ""
        for item in AUDIO_FX_CATALOG:
            if cat != "All" and item["category"] != cat:
                continue
            if q and q not in item["name"].lower() and q not in item["category"].lower():
                continue
            row_w = QWidget()
            rl = QHBoxLayout(row_w)
            rl.setContentsMargins(0, 0, 0, 0)
            rl.setSpacing(4)
            btn_prev = QPushButton("▶")
            btn_prev.setFixedSize(28, 30)
            btn_prev.setToolTip(f"Preview '{item['name']}'")
            btn_prev.clicked.connect(lambda _, x=item: self._preview_single_audio_fx(x))
            btn = QPushButton(item["name"])
            btn.setStyleSheet("text-align: left; padding: 6px 9px;")
            btn.setToolTip("Click to stack onto selected Audio/Video clip")
            btn.clicked.connect(lambda _, x=item: self._stack_audio_fx(x["id"], x["name"], x.get("default", 55)))
            rl.addWidget(btn_prev)
            rl.addWidget(btn, 1)
            self.afx_list_lay.addWidget(row_w)
        self.afx_list_lay.addStretch()

    def _run_audio_preview(self, src_path: str, start_sec: float, filter_str: str, label: str):
        if self._afx_preview_worker and self._afx_preview_worker.isRunning():
            return
        self.show_status(f"Previewing audio FX: {label}...", 3000)
        self._afx_preview_worker = AudioFxPreviewWorker(src_path, start_sec, filter_str)
        self._afx_preview_worker.ready_wav.connect(self.audio_player.play_preview_wav)
        self._afx_preview_worker.failed.connect(lambda err: self.show_status(f"Audio preview note: {err}", 4000))
        self._afx_preview_worker.start()

    def _preview_single_audio_fx(self, item: dict):
        clip = self.timeline.canvas.selected_clip
        src_path = ""
        src_t = 0.0
        if clip and clip.media_type in ("audio", "video") and clip.filepath:
            src_path = clip.filepath
            t = self.timeline.canvas.playhead_sec
            if clip.start_sec <= t <= clip.start_sec + clip.duration_sec:
                src_t = clip.source_offset + max(0.0, t - clip.start_sec) * max(0.25, clip.speed)
            else:
                src_t = clip.source_offset
        flt = single_audio_fx_to_ffmpeg({"id": item["id"], "enabled": True, "intensity": item.get("default", 55)})
        self._run_audio_preview(src_path, src_t, flt, item["name"])

    def _preview_clip_audio_stack(self, clip):
        if not clip or not clip.filepath:
            self._run_audio_preview("", 0.0, "anull", "Demo Tone")
            return
        t = self.timeline.canvas.playhead_sec
        if clip.start_sec <= t <= clip.start_sec + clip.duration_sec:
            src_t = clip.source_offset + max(0.0, t - clip.start_sec) * max(0.25, clip.speed)
        else:
            src_t = clip.source_offset
        flt = build_audio_filter_chain(clip)
        self._run_audio_preview(clip.filepath, src_t, flt, f"{clip.name} (Full Stack)")

    def _quick_audio_fade(self, fade_in: float = None, fade_out: float = None):
        clip = self.timeline.canvas.selected_clip
        if not clip or clip.media_type not in ("audio", "video"):
            QMessageBox.information(self, "Select Audio/Video Clip", "Select an audio or video clip on the timeline first.")
            return
        self.timeline.canvas.push_undo()
        if fade_in is not None:
            clip.fade_in_sec = fade_in
        if fade_out is not None:
            clip.fade_out_sec = fade_out
        self.inspector.set_clip(clip)
        self.timeline.canvas.update()
        self._sync_preview(force=True)

    # ------------------------------------------------------------------------
    # DRAWER 2: CLEAN 3-TAB OVERLAY DRAWER (Text | Graphics | Layers)
    # ------------------------------------------------------------------------
    def _build_overlay_drawer(self) -> QWidget:
        tabs = QTabWidget()
        tabs.setObjectName("SubTabs")

        # Sub-Tab 1: Text (Custom Styles + Built-in Presets)
        txt_scroll = QScrollArea()
        txt_scroll.setWidgetResizable(True)
        tw = QWidget()
        tl = QVBoxLayout(tw)
        tl.setContentsMargins(6, 8, 6, 6)
        tl.setSpacing(8)

        tl.addWidget(QLabel("My Custom Text Styles:"))
        self.custom_text_container = QVBoxLayout()
        self.custom_text_container.setSpacing(4)
        tl.addLayout(self.custom_text_container)
        self._rebuild_custom_text_buttons()

        tl.addSpacing(4)
        tl.addWidget(QLabel("Text & Caption Presets (14):"))
        for pr in BUILTIN_TEXT_PRESETS:
            btn = QPushButton(pr["name"])
            btn.setToolTip(f"Animation: {pr['anim']}")
            btn.setStyleSheet("text-align: left; padding: 7px 10px;")
            btn.clicked.connect(lambda _, p=pr: self._add_text_clip_from_preset(p))
            tl.addWidget(btn)
        tl.addStretch()
        txt_scroll.setWidget(tw)

        # Sub-Tab 2: Graphics (Motion Graphics + Vector Shapes)
        gfx_scroll = QScrollArea()
        gfx_scroll.setWidgetResizable(True)
        gw = QWidget()
        gl = QVBoxLayout(gw)
        gl.setContentsMargins(6, 8, 6, 6)
        gl.setSpacing(8)

        self.btn_save_custom_mg = QPushButton("+ Save Selection as Motion Graphic")
        self.btn_save_custom_mg.setObjectName("PrimaryBtn")
        self.btn_save_custom_mg.setToolTip("Select clips (shapes/text/FX/keyframes) on timeline and save as a reusable template")
        self.btn_save_custom_mg.clicked.connect(self._save_selection_as_custom_mograph)
        gl.addWidget(self.btn_save_custom_mg)

        gl.addWidget(QLabel("My Custom Motion Graphics:"))
        self.custom_mg_container = QVBoxLayout()
        self.custom_mg_container.setSpacing(4)
        gl.addLayout(self.custom_mg_container)
        self._rebuild_custom_mograph_buttons()

        gl.addSpacing(4)
        gl.addWidget(QLabel("Built-in Motion Graphics (10):"))
        for tpl_id, tpl_name, def_title, def_sub, def_acc, def_bg in MOGRAPH_TEMPLATES:
            b = QPushButton(f"+ {tpl_name}")
            b.setStyleSheet("text-align: left; padding: 7px 10px;")
            b.clicked.connect(
                lambda _, tid=tpl_id, tn=tpl_name, dt=def_title, ds=def_sub, da=def_acc, db=def_bg:
                self._add_mograph_clip(tid, tn, dt, ds, da, db)
            )
            gl.addWidget(b)

        gl.addSpacing(6)
        gl.addWidget(QLabel("Vector Shapes:"))
        for skind in SHAPE_PRESETS:
            btn = QPushButton(f"+ {skind}")
            btn.setStyleSheet("text-align: left; padding: 7px 10px;")
            btn.clicked.connect(lambda _, sk=skind: self._add_shape_clip(sk))
            gl.addWidget(btn)
        gl.addStretch()
        gfx_scroll.setWidget(gw)

        # Sub-Tab 3: Layers (Light Layer, Empty Canvas, Screen Marker, Quick Punch-Zoom)
        lay_scroll = QScrollArea()
        lay_scroll.setWidgetResizable(True)
        lw = QWidget()
        ll_root = QVBoxLayout(lw)
        ll_root.setContentsMargins(6, 8, 6, 6)
        ll_root.setSpacing(10)

        lcard = QFrame()
        lcard.setObjectName("SubCard")
        ll = QVBoxLayout(lcard)
        ll.setContentsMargins(10, 10, 10, 10)
        ll.setSpacing(7)
        ll.addWidget(QLabel("Standalone Layers:"))
        self.btn_add_light_layer = QPushButton("+ 2D Scene Light Layer")
        self.btn_add_light_layer.setObjectName("PrimaryBtn")
        self.btn_add_light_layer.clicked.connect(self._add_light_layer_clip)
        ll.addWidget(self.btn_add_light_layer)
        self.btn_add_placeholder = QPushButton("+ Empty Canvas / Placeholder")
        self.btn_add_placeholder.clicked.connect(self._add_placeholder_clip)
        ll.addWidget(self.btn_add_placeholder)
        self.btn_add_marker_layer = QPushButton("+ Screen Marker (Draw)")
        self.btn_add_marker_layer.clicked.connect(self._add_screen_marker_clip)
        ll.addWidget(self.btn_add_marker_layer)
        ll_root.addWidget(lcard)

        bcard = QFrame()
        bcard.setObjectName("SubCard")
        bl = QVBoxLayout(bcard)
        bl.setContentsMargins(10, 10, 10, 10)
        bl.setSpacing(6)
        bl.addWidget(QLabel("Quick Punch-Zoom (at Playhead):"))
        brow = QHBoxLayout()
        b1 = QPushButton("Punch 112%")
        b1.clicked.connect(lambda: self._apply_punch_zoom(1.12))
        b2 = QPushButton("Punch 122%")
        b2.clicked.connect(lambda: self._apply_punch_zoom(1.22))
        brow.addWidget(b1)
        brow.addWidget(b2)
        bl.addLayout(brow)
        ll_root.addWidget(bcard)
        ll_root.addStretch()
        lay_scroll.setWidget(lw)

        tabs.addTab(txt_scroll, "Text")
        tabs.addTab(gfx_scroll, "Graphics")
        tabs.addTab(lay_scroll, "Layers")
        return tabs

    def _rebuild_custom_text_buttons(self):
        while self.custom_text_container.count():
            it = self.custom_text_container.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        if not self.custom_text_presets:
            lbl = QLabel("None saved yet. Edit any Text clip and click 'Save as Custom Text Style'.")
            lbl.setWordWrap(True)
            lbl.setStyleSheet("color: #8A909E; font-size: 11px;")
            self.custom_text_container.addWidget(lbl)
            return
        for idx, pr in enumerate(self.custom_text_presets):
            row_w = QWidget()
            rl = QHBoxLayout(row_w)
            rl.setContentsMargins(0, 0, 0, 0)
            rl.setSpacing(4)
            b = QPushButton(pr["name"])
            b.setStyleSheet("text-align: left; padding: 5px 8px;")
            b.clicked.connect(lambda _, p=pr: self._add_text_clip_from_preset(p))
            bd = QPushButton("×")
            bd.setFixedWidth(24)
            bd.clicked.connect(lambda _, i=idx: self._delete_custom_text_preset(i))
            rl.addWidget(b, 1)
            rl.addWidget(bd)
            self.custom_text_container.addWidget(row_w)

    def _on_custom_text_saved(self, preset: dict):
        self.custom_text_presets.append(preset)
        save_custom_text_presets(self.custom_text_presets)
        self._rebuild_custom_text_buttons()
        self._refresh_caption_style_combo()
        self.show_status(f"Saved custom text style '{preset['name']}'.", 3000)

    def _delete_custom_text_preset(self, idx: int):
        if 0 <= idx < len(self.custom_text_presets):
            self.custom_text_presets.pop(idx)
            save_custom_text_presets(self.custom_text_presets)
            self._rebuild_custom_text_buttons()

    def _apply_punch_zoom(self, target_scale: float):
        clip = self.timeline.canvas.selected_clip
        if not clip or clip.media_type not in ("video", "image"):
            QMessageBox.information(self, "Select Video/Image Clip", "Select a video or image clip on the timeline first.")
            return
        lt = max(0.0, self.timeline.canvas.playhead_sec - clip.start_sec)
        self.timeline.canvas.push_undo()
        kfs = clip.keyframes.setdefault("scale", [])
        set_keyframe(kfs, max(0.0, lt - 0.02), clip.scale, "Punch (Fast Out)")
        set_keyframe(kfs, lt + 0.14, round(clip.scale * target_scale, 3), "Smooth (Ease In-Out)")
        set_keyframe(kfs, lt + 0.45, clip.scale, "Smooth (Ease In-Out)")
        self.timeline.canvas.update()
        self._sync_preview(force=True)
        self.show_status(f"Added Punch-Zoom ({int(target_scale*100)}%) at playhead.", 3000)

    def _apply_speed_ramp_preset(self, kind: str):
        clip = self.timeline.canvas.selected_clip
        if not clip or clip.media_type != "video":
            QMessageBox.information(self, "Select Video Clip", "Select a video clip on the timeline first.")
            return
        self.timeline.canvas.push_undo()
        if kind == "slow_reverse":
            clip.speed = 0.5
            clip.reversed = True
            clip.duration_sec = round(clip.orig_duration_sec / 0.5, 3)
            self.inspector.set_clip(clip)
            self.timeline.canvas.update()
            self._sync_preview(force=True)
            return

        # Multi-segment speed ramp (splits clip into 2 or 3 velocity parts)
        if clip.duration_sec < 1.2:
            clip.speed = 0.5 if kind == "beat_snap" else 2.0
            clip.duration_sec = round(clip.orig_duration_sec / clip.speed, 3)
            self.inspector.set_clip(clip)
            self.timeline.canvas.update()
            return

        orig_t = self.timeline.canvas.playhead_sec
        if kind == "car_velocity":
            t1 = round(clip.start_sec + clip.duration_sec * 0.30, 3)
            t2 = round(clip.start_sec + clip.duration_sec * 0.70, 3)
            self.timeline.canvas.playhead_sec = t1
            mid = self.timeline.canvas.split_selected_at_playhead()
            if mid:
                clip.speed = 2.0
                clip.duration_sec = round(clip.orig_duration_sec / 2.0, 3)
                mid.start_sec = round(clip.start_sec + clip.duration_sec, 3)
                self.timeline.canvas.playhead_sec = round(mid.start_sec + mid.duration_sec * 0.5, 3)
                tail = self.timeline.canvas.split_selected_at_playhead()
                mid.speed = 0.45
                mid.duration_sec = round(mid.orig_duration_sec / 0.45, 3)
                if tail:
                    tail.speed = 2.0
                    tail.duration_sec = round(tail.orig_duration_sec / 2.0, 3)
                    tail.start_sec = round(mid.start_sec + mid.duration_sec, 3)
        elif kind == "beat_snap":
            t1 = round(clip.start_sec + clip.duration_sec * 0.5, 3)
            self.timeline.canvas.playhead_sec = t1
            right = self.timeline.canvas.split_selected_at_playhead()
            clip.speed = 0.5
            clip.duration_sec = round(clip.orig_duration_sec / 0.5, 3)
            if right:
                right.speed = 2.0
                right.duration_sec = round(right.orig_duration_sec / 2.0, 3)
                right.start_sec = round(clip.start_sec + clip.duration_sec, 3)

        self.timeline.canvas.playhead_sec = orig_t
        self.inspector.set_clip(self.timeline.canvas.selected_clip)
        self.timeline.canvas.update()
        self._sync_preview(force=True)
        self.show_status("Applied Velocity speed ramp.", 3500)

    def _add_mograph_clip(self, tpl_id: str, name: str, title: str, subtitle: str, accent: str, bg: str):
        v_indices = [i for i, t in enumerate(self.timeline.canvas.tracks) if t["type"] == "video"]
        top_v = v_indices[0] if v_indices else 0
        clip = TimelineClip(
            clip_id=str(uuid.uuid4())[:8],
            name=name,
            filepath="",
            track_index=top_v,
            start_sec=self.timeline.canvas.playhead_sec,
            duration_sec=4.5,
            media_type="mograph",
            text_content=title,
            mograph_template=tpl_id,
            mograph_subtitle=subtitle,
            mograph_speed=1.0,
            stroke_color=accent,
            bg_color=bg,
            fill_color="#FFFFFF",
        )
        self.timeline.canvas.add_clip(clip)
        self.inspector.tabs.setCurrentIndex(0)
        self.preview.update()

    def _on_external_dropped_on_timeline(self, paths: list[str], track_idx: int, start_sec: float):
        for fp in paths:
            if fp in self.media_library:
                self._place_media_path(fp, target_track=track_idx, start_sec=start_sec)
            else:
                self._import_file_list([fp], folder=self.media_bin.current_folder, auto_place=True)

    def _add_light_layer_clip(self):
        v_indices = [i for i, t in enumerate(self.timeline.canvas.tracks) if t["type"] == "video"]
        top_v = v_indices[0] if v_indices else 0
        clip = TimelineClip(
            clip_id=str(uuid.uuid4())[:8],
            name="2D Scene Light",
            filepath="",
            track_index=top_v,
            start_sec=self.timeline.canvas.playhead_sec,
            duration_sec=5.0,
            media_type="light",
            light_color="#FBBF24",
            light_intensity=75,
            light_radius=0.55,
        )
        self.timeline.canvas.add_clip(clip)
        self.inspector.tabs.setCurrentIndex(0)
        self.preview.update()

    def _add_placeholder_clip(self):
        v_indices = [i for i, t in enumerate(self.timeline.canvas.tracks) if t["type"] == "video"]
        v_idx = v_indices[-1] if v_indices else 0
        clip = TimelineClip(
            clip_id=str(uuid.uuid4())[:8],
            name="Empty Canvas",
            filepath="",
            track_index=v_idx,
            start_sec=self.timeline.canvas.playhead_sec,
            duration_sec=5.0,
            media_type="placeholder",
            placeholder_mode="Grid",
        )
        self.timeline.canvas.add_clip(clip)
        self.inspector.tabs.setCurrentIndex(0)
        self.preview.update()

    def _add_screen_marker_clip(self):
        v_indices = [i for i, t in enumerate(self.timeline.canvas.tracks) if t["type"] == "video"]
        top_v = v_indices[0] if v_indices else 0
        clip = TimelineClip(
            clip_id=str(uuid.uuid4())[:8],
            name="Screen Marker",
            filepath="",
            track_index=top_v,
            start_sec=self.timeline.canvas.playhead_sec,
            duration_sec=5.0,
            media_type="marker",
            strokes=[],
        )
        self.timeline.canvas.add_clip(clip)
        self.inspector.tabs.setCurrentIndex(0)
        self.preview.set_draw_mode(True)
        self.preview.update()

    # ------------------------------------------------------------------------
    # DRAWER 3: FX (61)
    # ------------------------------------------------------------------------
    def _build_fx_drawer(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(6)

        self.fx_library_widget = SearchableCardLibrary(
            VIDEO_FX_CATALOG,
            FX_CATEGORIES,
            mode="fx",
            hint="Hover any card to preview • Click to stack",
        )
        self.fx_library_widget.item_clicked.connect(self._stack_video_fx)
        lay.addWidget(self.fx_library_widget, 1)
        return w

    # ------------------------------------------------------------------------
    # DRAWER 4: REMODELED TRANSITIONS DRAWER (58)
    # ------------------------------------------------------------------------
    def _build_transitions_drawer(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(6)

        mode_row = QHBoxLayout()
        mode_row.addWidget(QLabel("Apply To:"))
        self.trans_target_combo = QComboBox()
        self.trans_target_combo.addItems(["Auto (Join Cut / Playhead)", "Transition In (Start)", "Transition Out (End)"])
        mode_row.addWidget(self.trans_target_combo, 1)
        lay.addLayout(mode_row)

        self.trans_library_widget = SearchableCardLibrary(
            TRANSITIONS_CATALOG,
            TRANSITION_CATEGORIES,
            mode="transition",
            hint="Hover to preview • Click joins touching clips or applies solo",
        )
        self.trans_library_widget.item_clicked.connect(lambda item: self._apply_transition_smart(item["name"]))
        lay.addWidget(self.trans_library_widget, 1)
        return w

    # ------------------------------------------------------------------------
    # DRAWER 5: OFFLINE AI
    # ------------------------------------------------------------------------
    def _build_ai_drawer(self) -> QWidget:
        root_w = QWidget()
        root_lay = QVBoxLayout(root_w)
        root_lay.setContentsMargins(0, 0, 0, 0)
        root_lay.setSpacing(6)

        self.ai_banner = QFrame()
        self.ai_banner.setObjectName("SubCard")
        bl = QVBoxLayout(self.ai_banner)
        bl.setContentsMargins(10, 8, 10, 8)
        bl.setSpacing(6)
        self.lbl_ai_banner = QLabel()
        self.lbl_ai_banner.setWordWrap(True)
        self.btn_open_ai_settings = QPushButton("Install / Configure AI in Settings")
        self.btn_open_ai_settings.setObjectName("PrimaryBtn")
        self.btn_open_ai_settings.clicked.connect(lambda: self._open_settings(3))
        bl.addWidget(self.lbl_ai_banner)
        bl.addWidget(self.btn_open_ai_settings)
        root_lay.addWidget(self.ai_banner)

        tabs = QTabWidget()
        tabs.setObjectName("SubTabs")

        # Sub-Tab 1: Voiceover (Kokoro / Piper) with large expanding script box
        voice_tab = QWidget()
        vl = QVBoxLayout(voice_tab)
        vl.setContentsMargins(6, 8, 6, 6)
        vl.setSpacing(8)

        eng_row = QHBoxLayout()
        eng_row.addWidget(QLabel("Engine:"))
        self.combo_tts_engine = QComboBox()
        self.combo_tts_engine.addItems(["Kokoro (Natural)", "Piper"])
        env_init = check_ai_environment(self.settings.data)
        if not (env_init.get("kokoro_installed") and env_init.get("kokoro_model_ready")) and env_init.get("piper_installed"):
            self.combo_tts_engine.setCurrentIndex(1)
        self.combo_tts_engine.currentIndexChanged.connect(self._on_tts_engine_changed)
        eng_row.addWidget(self.combo_tts_engine, 1)
        vl.addLayout(eng_row)

        self.kokoro_voice_row_widget = QWidget()
        kv_row = QHBoxLayout(self.kokoro_voice_row_widget)
        kv_row.setContentsMargins(0, 0, 0, 0)
        kv_row.addWidget(QLabel("Voice:"))
        self.combo_kokoro_voice = QComboBox()
        self.combo_kokoro_voice.addItems(list(KOKORO_VOICE_PRESETS.keys()))
        kv_row.addWidget(self.combo_kokoro_voice, 1)
        vl.addWidget(self.kokoro_voice_row_widget)

        self.tts_input = QTextEdit()
        self.tts_input.setPlaceholderText("Type or paste your voiceover script here...")
        self.tts_input.setMinimumHeight(180)
        vl.addWidget(self.tts_input, 1)

        spd_row = QHBoxLayout()
        self.lbl_tts_pace = QLabel("Voice Speed:")
        spd_row.addWidget(self.lbl_tts_pace)
        self.spin_tts_pace = QDoubleSpinBox()
        self.spin_tts_pace.setRange(0.6, 1.6)
        self.spin_tts_pace.setSingleStep(0.05)
        self.spin_tts_pace.setValue(1.0)
        spd_row.addWidget(self.spin_tts_pace)
        vl.addLayout(spd_row)

        self.btn_run_piper = QPushButton("Generate Voice Clip (.wav)")
        self.btn_run_piper.setObjectName("PrimaryBtn")
        self.btn_run_piper.clicked.connect(self._run_piper_tts)
        vl.addWidget(self.btn_run_piper)
        self._on_tts_engine_changed()

        # Sub-Tab 2: Captions (Whisper / SRT)
        cap_tab = QWidget()
        cl = QVBoxLayout(cap_tab)
        cl.setContentsMargins(6, 8, 6, 6)
        cl.setSpacing(10)

        cap_card = QFrame()
        cap_card.setObjectName("SubCard")
        ccl = QVBoxLayout(cap_card)
        ccl.setContentsMargins(10, 10, 10, 10)
        ccl.setSpacing(8)
        ccl.addWidget(QLabel("Auto-Styled Captions"))

        cc_row = QHBoxLayout()
        cc_row.addWidget(QLabel("Style:"))
        self.combo_caption_style = QComboBox()
        cc_row.addWidget(self.combo_caption_style, 1)
        ccl.addLayout(cc_row)
        self._refresh_caption_style_combo()

        self.btn_run_whisper = QPushButton("Transcribe Selected Clip")
        self.btn_run_whisper.setObjectName("PrimaryBtn")
        self.btn_run_whisper.clicked.connect(self._run_whisper_stt)
        ccl.addWidget(self.btn_run_whisper)

        self.btn_import_srt = QPushButton("Import .SRT Subtitles")
        self.btn_import_srt.clicked.connect(self._import_srt_captions)
        ccl.addWidget(self.btn_import_srt)
        cl.addWidget(cap_card)
        cl.addStretch()

        tabs.addTab(voice_tab, "Voiceover")
        tabs.addTab(cap_tab, "Captions")
        root_lay.addWidget(tabs, 1)

        self.lbl_ai_status = QLabel("Ready.")
        self.lbl_ai_status.setWordWrap(True)
        self.lbl_ai_status.setStyleSheet("color: #8A909E; font-size: 11px; padding: 2px 6px;")
        root_lay.addWidget(self.lbl_ai_status)

        return root_w

    def _on_tts_engine_changed(self):
        is_kokoro = hasattr(self, "combo_tts_engine") and self.combo_tts_engine.currentIndex() == 0
        if hasattr(self, "kokoro_voice_row_widget"):
            self.kokoro_voice_row_widget.setVisible(is_kokoro)
        if hasattr(self, "lbl_tts_pace"):
            self.lbl_tts_pace.setText("Voice Speed:" if is_kokoro else "Voice Pace:")

    def _refresh_ai_tab_banner(self):
        env = check_ai_environment(self.settings.data)
        kokoro_ready = env.get("kokoro_installed") and env.get("kokoro_model_ready")
        missing = []
        if not kokoro_ready:
            if not env["piper_installed"]:
                missing.append("Kokoro/Piper TTS")
            elif not env["piper_model_ready"]:
                missing.append("Voice Model (.onnx)")
        if not env["whisper_installed"]:
            missing.append("Faster-Whisper STT")

        if missing:
            self.lbl_ai_banner.setText(
                "Optional AI tools not installed: " + ", ".join(missing) + " (Manual .SRT import still works)"
            )
            self.ai_banner.setVisible(True)
        else:
            self.ai_banner.setVisible(False)

    # ------------------------------------------------------------------------
    # SMART PLAYHEAD TRANSITIONS, FREEZE FRAME, DETACH AUDIO & SAVE CLIP
    # ------------------------------------------------------------------------
    def _apply_transition_smart(self, tr_name: str):
        clip = self.timeline.canvas.selected_clip
        if not clip or clip.media_type in ("audio", "compound", "marker", "light"):
            QMessageBox.information(self, "Select Visual Clip", "Select a video, image, text, or shape clip first.")
            return

        mode = self.trans_target_combo.currentIndex() if hasattr(self, "trans_target_combo") else 0
        prev_c, next_c = self.inspector._find_adjacent_clips(clip)
        t = self.timeline.canvas.playhead_sec
        start = clip.start_sec
        end = clip.start_sec + clip.duration_sec

        def_tr_dur = max(0.1, float(self.settings.data.get("default_transition_duration", 0.6)))

        def apply_in():
            self.timeline.canvas.push_undo()
            clip.transition_in = tr_name
            clip.transition_in_dur = def_tr_dur
            if prev_c:
                prev_c.transition_out = tr_name
                prev_c.transition_out_dur = clip.transition_in_dur
                self.show_status(f"Joined '{prev_c.name}' -> '{clip.name}' with {tr_name}.", 3500)
            else:
                self.show_status(f"Applied '{tr_name}' to clip start (Solo In).", 3000)

        def apply_out():
            self.timeline.canvas.push_undo()
            clip.transition_out = tr_name
            clip.transition_out_dur = def_tr_dur
            if next_c:
                next_c.transition_in = tr_name
                next_c.transition_in_dur = clip.transition_out_dur
                self.show_status(f"Joined '{clip.name}' -> '{next_c.name}' with {tr_name}.", 3500)
            else:
                self.show_status(f"Applied '{tr_name}' to clip end (Solo Out).", 3000)

        if mode == 1:
            apply_in()
        elif mode == 2:
            apply_out()
        else:
            if start + 0.15 < t < end - 0.15:
                rel = (t - start) / max(0.01, clip.duration_sec)
                if rel <= 0.25:
                    apply_in()
                elif rel >= 0.75:
                    apply_out()
                else:
                    right_clip = self.timeline.canvas.split_selected_at_playhead()
                    if right_clip:
                        clip.transition_out = tr_name
                        right_clip.transition_in = tr_name
                        right_clip.transition_in_dur = clip.transition_out_dur
                        self.show_status(f"Split clip & joined cut with '{tr_name}'.", 3500)
            elif t >= end - 0.15:
                apply_out()
            else:
                apply_in()

        self.inspector.set_clip(self.timeline.canvas.selected_clip)
        self.inspector.tabs.setCurrentIndex(4)  # Jump to remodeled Trans tab
        self.timeline.canvas.update()
        self._sync_preview(force=True)

    def _insert_freeze_frame(self):
        clip = self.timeline.canvas.selected_clip
        if not clip or clip.media_type != "video" or not clip.filepath:
            QMessageBox.information(self, "Select Video Clip", "Select a video clip at the playhead to create a Freeze Frame.")
            return
        t = self.timeline.canvas.playhead_sec
        src_t = clip.source_offset + max(0.0, (t - clip.start_sec) * max(0.25, clip.speed))
        img = extract_video_frame(clip.filepath, src_t)
        if not img or img.isNull():
            return
        out_dir = Path(CONFIG["GENERATED_DIR"]) / "freeze"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_png = out_dir / f"freeze_{clip.clip_id}_{int(src_t*100)}.png"
        img.save(str(out_png), "PNG")
        fr_clip = TimelineClip(
            clip_id=str(uuid.uuid4())[:8],
            name=f"Freeze ({Path(clip.name).stem[:10]})",
            filepath=str(out_png),
            track_index=max(0, clip.track_index - 1),
            start_sec=t,
            duration_sec=2.0,
            media_type="image",
        )
        self.timeline.canvas.add_clip(fr_clip)
        self.preview.update()
        self.show_status("Inserted 2.0s Freeze Frame at playhead.", 3000)

    def _detach_audio_to_timeline(self, clip):
        if not clip or clip.media_type != "video" or not clip.filepath:
            QMessageBox.information(self, "Select Video Clip", "Select a video clip on the timeline to detach its audio.")
            return
        wf = list(clip.waveform) if clip.waveform else extract_waveform_peaks(clip.filepath)
        if not wf:
            QMessageBox.information(self, "No Audio Stream", "This video clip does not contain an audio track.")
            return

        a_indices = [i for i, t in enumerate(self.timeline.canvas.tracks) if t["type"] == "audio"]
        if not a_indices:
            self.timeline.canvas.add_track("audio")
            a_indices = [i for i, t in enumerate(self.timeline.canvas.tracks) if t["type"] == "audio"]

        target_track = a_indices[0]
        for idx in a_indices:
            collides = any(
                c.track_index == idx and not (c.start_sec + c.duration_sec <= clip.start_sec + 0.01 or c.start_sec >= clip.start_sec + clip.duration_sec - 0.01)
                for c in self.timeline.canvas.clips
            )
            if not collides:
                target_track = idx
                break

        self.timeline.canvas.push_undo()
        clip.muted = True
        gid = clip.group_id or ("grp_" + str(uuid.uuid4())[:6])
        clip.group_id = gid
        audio_clip = TimelineClip(
            clip_id=str(uuid.uuid4())[:8],
            name=f"{Path(clip.name).stem} (Audio)",
            filepath=clip.filepath,
            track_index=target_track,
            start_sec=clip.start_sec,
            duration_sec=clip.duration_sec,
            media_type="audio",
            source_offset=clip.source_offset,
            orig_duration_sec=clip.orig_duration_sec,
            orig_filepath=getattr(clip, "orig_filepath", ""),
            orig_source_offset=float(getattr(clip, "orig_source_offset", clip.source_offset)),
            reversed_filepath=getattr(clip, "reversed_filepath", ""),
            waveform=wf,
            group_id=gid,
            speed=clip.speed,
            reversed=clip.reversed,
            volume=clip.volume,
            fade_in_sec=clip.fade_in_sec,
            fade_out_sec=clip.fade_out_sec,
        )
        self.timeline.canvas.clips.append(audio_clip)
        self.timeline.canvas.selected_clip = clip
        self.timeline.canvas.selected_clips = [clip, audio_clip]
        self.inspector.set_clip(clip)
        self.timeline.canvas.update()
        self.show_status(f"Detached audio onto {self.timeline.canvas.tracks[target_track]['name']} (grouped — right-click to Ungroup).", 4500)

    def _on_toggle_reverse_clip(self, clip, want_reverse: bool):
        if not clip:
            return
        if clip.media_type != "video" or not clip.filepath:
            self.timeline.canvas.push_undo()
            clip.reversed = bool(want_reverse)
            self.inspector.set_clip(clip)
            self.timeline.canvas.update()
            self._sync_preview(force=True)
            return

        if want_reverse:
            # Ensure original clip is remembered and kept in the Media Bin
            if not getattr(clip, "orig_filepath", ""):
                clip.orig_filepath = clip.filepath
                clip.orig_source_offset = clip.source_offset
            if clip.orig_filepath and clip.orig_filepath not in self.media_library and Path(clip.orig_filepath).exists():
                self._import_file_list([clip.orig_filepath], folder=self.media_bin.current_folder, auto_place=False)

            rev_fp = getattr(clip, "reversed_filepath", "")
            if rev_fp and Path(rev_fp).exists():
                self.timeline.canvas.push_undo()
                clip.filepath = rev_fp
                clip.source_offset = 0.0
                clip.reversed = True
                self.inspector.set_clip(clip)
                self.timeline.canvas.update()
                self._sync_preview(force=True)
                self.show_status(f"Switched '{clip.name}' to pre-rendered reversed clip.", 3000)
                return

            if self._rev_worker and self._rev_worker.isRunning():
                self.show_status("Already reversing a clip — please wait a moment...", 3000)
                self.inspector.set_clip(clip)
                return

            spd = max(0.25, min(4.0, float(getattr(clip, "speed", 1.0))))
            src_dur = float(clip.duration_sec) * spd
            if src_dur > MAX_SAFE_REVERSE_SEC:
                reply = QMessageBox.question(
                    self,
                    "Long Clip Reverse Cap",
                    f"'{clip.name}' is {src_dur:.1f}s long, which exceeds the {MAX_SAFE_REVERSE_SEC:.0f}s safe RAM cap.\n\n"
                    f"Only the first {MAX_SAFE_REVERSE_SEC:.0f}s will be pre-rendered in reverse. "
                    "Split or trim the clip first if you want a different section reversed.\n\nContinue anyway?",
                    QMessageBox.Yes | QMessageBox.No,
                )
                if reply != QMessageBox.Yes:
                    self.inspector.set_clip(clip)
                    return

            fps = int(self.settings.data.get("fps", 30))
            self.show_status(f"Pre-rendering reversed video for '{clip.name}' (full quality)...")
            self._rev_worker = ReverseClipWorker(clip, fps=fps)
            self._rev_worker.status_update.connect(lambda msg: self.show_status(msg, 5000))
            self._rev_worker.finished_rev.connect(self._on_reverse_clip_ready)
            self._rev_worker.failed.connect(self._on_reverse_clip_failed)
            self._rev_worker.start()
        else:
            self.timeline.canvas.push_undo()
            orig_fp = getattr(clip, "orig_filepath", "")
            if orig_fp and Path(orig_fp).exists():
                clip.filepath = orig_fp
                clip.source_offset = float(getattr(clip, "orig_source_offset", 0.0))
            clip.reversed = False
            self.inspector.set_clip(clip)
            self.timeline.canvas.update()
            self._sync_preview(force=True)
            self.show_status(f"Switched '{clip.name}' back to original forward clip.", 3000)

    def _on_reverse_clip_ready(self, clip, rev_path: str, snapshot: tuple):
        # Always add the pre-rendered reversed clip to the Media Bin
        self._import_file_list([rev_path], folder=self.media_bin.current_folder, auto_place=False)
        # Guard against race conditions if clip was deleted, split, or trimmed while reversing
        snap_id, snap_dur, snap_off = snapshot
        if clip not in self.timeline.canvas.clips or clip.clip_id != snap_id:
            self.show_status("Reversed clip saved to Media Bin (timeline clip was removed).", 4500)
            return
        if abs(float(clip.duration_sec) - snap_dur) > 0.05 or abs(float(clip.source_offset) - snap_off) > 0.05:
            self.show_status("Reversed clip saved to Media Bin (timeline clip was edited during render).", 4500)
            return
        self.timeline.canvas.push_undo()
        if not getattr(clip, "orig_filepath", ""):
            clip.orig_filepath = clip.filepath
            clip.orig_source_offset = clip.source_offset
        clip.reversed_filepath = rev_path
        clip.filepath = rev_path
        clip.source_offset = 0.0
        clip.reversed = True
        self._mark_dirty()
        if self.timeline.canvas.selected_clip is clip:
            self.inspector.set_clip(clip)
        self.timeline.canvas.update()
        self._sync_preview(force=True)
        self.show_status(f"Reversed clip ready & saved to Media Bin: {Path(rev_path).name}", 5000)

    def _on_reverse_clip_failed(self, clip, err: str):
        if self.timeline.canvas.selected_clip is clip:
            self.inspector.set_clip(clip)
        QMessageBox.warning(self, "Reverse Clip Failed", err)

    def _save_clip_as_video(self, clip):
        if not clip or clip.media_type != "video" or not clip.filepath:
            QMessageBox.information(self, "Select Video Clip", "Select a video clip on the timeline to save it as a standalone video.")
            return
        default_name = f"{Path(clip.name).stem}_clip.mp4"
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Save Clip as Standalone Video",
            str(Path.home() / "Videos" / default_name),
            "MP4 Video (*.mp4)",
        )
        if not out_path:
            return
        if not out_path.lower().endswith(".mp4"):
            out_path += ".mp4"

        cmd, est_dur = build_single_clip_export_command(clip, self.settings.data, out_path)
        self.show_status(f"Saving clip to {Path(out_path).name}...")
        self._clip_export_worker = ExportWorker(cmd, est_dur, out_path)
        self._clip_export_worker.finished_ok.connect(self._on_clip_saved_ok)
        self._clip_export_worker.failed.connect(lambda err: QMessageBox.warning(self, "Save Clip Failed", err))
        self._clip_export_worker.start()

    def _on_clip_saved_ok(self, out_path: str):
        self.show_status(f"Saved clip: {out_path}", 5000)
        reply = QMessageBox.question(
            self,
            "Clip Saved",
            f"Clip saved to:\n{out_path}\n\nAdd this new video to your Media Bin?",
            QMessageBox.Yes | QMessageBox.No,
        )
        if reply == QMessageBox.Yes:
            self._import_file_list([out_path], folder=self.media_bin.current_folder, auto_place=False)

    # ------------------------------------------------------------------------
    # FX, AI & EXPORT HANDLERS
    # ------------------------------------------------------------------------
    def _default_clip_dur(self) -> float:
        return max(0.5, float(self.settings.data.get("default_clip_duration", 4.0)))

    def _add_adjustment_layer(self):
        clip = TimelineClip(
            clip_id=str(uuid.uuid4())[:8],
            name="Adjustment Layer",
            filepath="",
            track_index=0,
            start_sec=self.timeline.canvas.playhead_sec,
            duration_sec=self._default_clip_dur(),
            media_type="adjustment",
        )
        self.timeline.canvas.add_clip(clip)
        self.preview.update()

    def _stack_video_fx(self, fx_item: dict):
        clip = self.timeline.canvas.selected_clip
        if not clip or clip.media_type not in ("video", "image", "text", "shape", "placeholder", "adjustment"):
            QMessageBox.information(self, "Select Visual Clip", "Select a visual clip or Adjustment Layer on the timeline first.")
            return
        self.timeline.canvas.push_undo()
        fx_uid = str(uuid.uuid4())[:6]
        if fx_item["id"] == "chroma_green":
            existing_ck = sum(1 for f in clip.fx_stack if f.get("id") == "chroma_green")
            default_col = "#00FF00" if existing_ck == 0 else ("#FFFFFF" if existing_ck == 1 else "#000000")
            default_mode = "yuv" if existing_ck == 0 else "rgb"
            clip.fx_stack.append({
                "id": "chroma_green",
                "name": "Chroma Key (Any Color)",
                "enabled": True,
                "color": default_col,
                "mode": default_mode,
                "similarity": 0.28,
                "blend": 0.10,
                "spill": 0.35 if default_mode == "yuv" else 0.0,
                "invert": False,
            })
        else:
            clip.fx_stack.append({
                "uid": fx_uid,
                "id": fx_item["id"],
                "name": fx_item["name"],
                "enabled": True,
                "intensity": fx_item.get("default", 55),
            })
        self.inspector.set_clip(clip)
        self.inspector.tabs.setCurrentIndex(3)
        self.timeline.canvas.update()
        self._sync_preview(force=True)

    def _stack_audio_fx(self, fx_id: str, fx_name: str, default_val: int = 55):
        clip = self.timeline.canvas.selected_clip
        if not clip or clip.media_type not in ("audio", "video"):
            QMessageBox.information(self, "Select Audio/Video Clip", "Select an audio or video clip on the timeline first.")
            return
        self.timeline.canvas.push_undo()
        clip.audio_fx_stack.append({"id": fx_id, "name": fx_name, "enabled": True, "intensity": default_val})
        self.inspector.set_clip(clip)
        self.inspector.tabs.setCurrentIndex(2)
        self.timeline.canvas.update()
        self._sync_preview(force=True)
        self.show_status(f"Applied Audio FX '{fx_name}' to {clip.name}.", 3000)

    def _prompt_missing_ai(self, title: str, msg: str):
        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setText(msg)
        btn_open = box.addButton("Open AI Settings", QMessageBox.AcceptRole)
        box.addButton("Cancel", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() == btn_open:
            self._open_settings(3)

    def _run_piper_tts(self):
        env = check_ai_environment(self.settings.data)
        text = self.tts_input.toPlainText().strip()
        if not text:
            QMessageBox.information(self, "Enter Script", "Type your voiceover script first.")
            return

        use_kokoro = hasattr(self, "combo_tts_engine") and self.combo_tts_engine.currentIndex() == 0
        if use_kokoro:
            if not env.get("kokoro_installed") or not env.get("kokoro_model_ready"):
                self._prompt_missing_ai(
                    "Kokoro TTS Not Ready",
                    "Kokoro TTS or its model files are not installed yet.\n"
                    "Open Settings -> AI Tools to install Kokoro and download the models in one click.",
                )
                return

            voice_label = self.combo_kokoro_voice.currentText()
            voice_id, lang = KOKORO_VOICE_PRESETS.get(voice_label, ("am_michael", "en-us"))
            self.lbl_ai_status.setText(f"Synthesizing audio with Kokoro ({voice_label})...")
            self.btn_run_piper.setEnabled(False)
            self._ai_worker = KokoroTTSWorker(
                text=text,
                voice_id=voice_id,
                lang=lang,
                speed=self.spin_tts_pace.value(),
                model_dir=env.get("kokoro_model_dir", ""),
            )
            self._ai_worker.finished_wav.connect(self._on_piper_done)
            self._ai_worker.failed.connect(self._on_ai_fail)
            self._ai_worker.start()
            return

        if not env["piper_installed"] or not env["piper_model_ready"]:
            self._prompt_missing_ai(
                "Piper TTS Not Ready",
                "Piper TTS or its .onnx voice model is not installed yet.\nOpen Settings -> AI Tools to install Piper and download a voice in one click.",
            )
            return
        self.lbl_ai_status.setText("Synthesizing audio with Piper TTS...")
        self.btn_run_piper.setEnabled(False)
        self._ai_worker = PiperTTSWorker(
            text=text,
            piper_bin=self.settings.data["piper_bin"],
            model_path=self.settings.data["piper_model"],
            length_scale=self.spin_tts_pace.value(),
        )
        self._ai_worker.finished_wav.connect(self._on_piper_done)
        self._ai_worker.failed.connect(self._on_ai_fail)
        self._ai_worker.start()

    def _on_piper_done(self, wav_path: str):
        self.btn_run_piper.setEnabled(True)
        self.lbl_ai_status.setText(f"Generated: {Path(wav_path).name}")
        self._import_file_list([wav_path], folder="", auto_place=True)

    def _run_whisper_stt(self):
        env = check_ai_environment(self.settings.data)
        if not env["whisper_installed"]:
            self._prompt_missing_ai(
                "Whisper STT Not Installed",
                "Offline Whisper (faster-whisper) is not installed yet.\nOpen Settings -> AI Tools to install it in one click.",
            )
            return
        clip = self.timeline.canvas.selected_clip
        if not clip or not clip.filepath:
            QMessageBox.information(self, "Select Audio/Video Clip", "Select an audio or video clip on the timeline to transcribe.")
            return
        self.lbl_ai_status.setText("Starting offline Whisper transcription...")
        self.btn_run_whisper.setEnabled(False)
        self._ai_worker = WhisperSTTWorker(
            media_path=clip.filepath,
            model_name=self.settings.data["whisper_model"],
            base_offset_sec=clip.start_sec,
        )
        self._ai_worker.status_update.connect(self.lbl_ai_status.setText)
        self._ai_worker.finished_segments.connect(self._on_whisper_done)
        self._ai_worker.failed.connect(self._on_ai_fail)
        self._ai_worker.start()

    def _on_whisper_done(self, segments: list):
        self.btn_run_whisper.setEnabled(True)
        if not segments:
            self.lbl_ai_status.setText("No speech detected in clip.")
            return
        self._add_caption_segments(segments)
        self.lbl_ai_status.setText(f"Added {len(segments)} timed caption clips to track V3.")

    def _import_srt_captions(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import .SRT Subtitles", "", "Subtitles (*.srt)")
        if not path:
            return
        segments = parse_srt_file(path)
        self._add_caption_segments(segments)
        self.lbl_ai_status.setText(f"Imported {len(segments)} caption clips from {Path(path).name}.")

    def _all_text_presets(self) -> list[dict]:
        kit_tp = self.kit_manager.get_all_enabled_text_presets() if hasattr(self, "kit_manager") else []
        return list(BUILTIN_TEXT_PRESETS) + list(self.custom_text_presets) + list(kit_tp)

    def _refresh_caption_style_combo(self):
        if not hasattr(self, "combo_caption_style"):
            return
        cur = self.combo_caption_style.currentText()
        self.combo_caption_style.clear()
        for pr in self._all_text_presets():
            self.combo_caption_style.addItem(pr["name"])
        idx = self.combo_caption_style.findText(cur)
        self.combo_caption_style.setCurrentIndex(idx if idx >= 0 else 0)

    def _selected_caption_preset(self) -> dict:
        all_p = self._all_text_presets()
        if hasattr(self, "combo_caption_style"):
            name = self.combo_caption_style.currentText()
            for pr in all_p:
                if pr["name"] == name:
                    return pr
        return BUILTIN_TEXT_PRESETS[0]

    def _add_caption_segments(self, segments: list):
        preset = self._selected_caption_preset()
        for seg in segments:
            dur = max(0.3, round(seg["end"] - seg["start"], 2))
            clip = TimelineClip(
                clip_id=str(uuid.uuid4())[:8],
                name=f"CC: {seg['text'][:16]}",
                filepath="",
                track_index=0,
                start_sec=seg["start"],
                duration_sec=dur,
                media_type="text",
                pos_x=0.5,
                pos_y=0.82,
                text_content=seg["text"],
                is_caption=True,
            )
            apply_text_preset_to_clip(clip, preset, keep_text=True)
            self.timeline.canvas.add_clip(clip)
        self.preview.update()

    def _apply_style_to_all_captions(self, src_clip):
        if not src_clip or src_clip.media_type != "text":
            return
        preset = extract_text_preset_from_clip(src_clip, "BatchStyle")
        targets = [
            c for c in self.timeline.canvas.clips
            if c.media_type == "text" and (getattr(c, "is_caption", False) or c.name.startswith("CC:") or c.track_index == src_clip.track_index)
        ]
        if not targets:
            return
        self.timeline.canvas.push_undo()
        for c in targets:
            apply_text_preset_to_clip(c, preset, keep_text=True)
        self.timeline.canvas.update()
        self._sync_preview(force=True)
        self.show_status(f"Applied text style to {len(targets)} caption clip(s).", 3500)

    def _on_ai_fail(self, err: str):
        self.btn_run_piper.setEnabled(True)
        self.btn_run_whisper.setEnabled(True)
        self.lbl_ai_status.setText("AI task failed.")
        QMessageBox.warning(self, "AI Engine", err)

    def _open_export_dialog(self):
        dlg = ExportDialog(
            self.timeline.canvas.clips,
            self.settings,
            self.color_grading.to_ffmpeg_filter(),
            self,
            color_values=self.color_grading.get_values(),
            apply_to_all=self.color_grading.apply_to_all,
            tracks=self.timeline.canvas.tracks,
        )
        dlg.exec()

    # ------------------------------------------------------------------------
    # PROJECT SAVE / OPEN / AUTO-SAVE RECOVERY (delegated to project_io.py)
    # ------------------------------------------------------------------------
    def _serialize_project(self) -> dict:
        return self.project_io.serialize_project()

    def _mark_dirty(self):
        if not self._dirty:
            self._dirty = True
            self._update_window_title()

    def _clear_dirty(self):
        self._dirty = False
        self._update_window_title()

    def _update_window_title(self):
        base_title = f"{CONFIG['APP_NAME']} {CONFIG['APP_VERSION']}"
        if self._project_path:
            base_title += f" — {Path(self._project_path).name}"
        if self._dirty:
            base_title += " *"
        self.setWindowTitle(base_title)

    def _on_timeline_state_changed(self):
        self._mark_dirty()
        self._sync_preview(force=True)

    def _restart_autosave_timer(self):
        self.project_io.restart_autosave_timer()

    def _rebuild_clip(self, cd: dict) -> TimelineClip:
        return self.project_io.rebuild_clip(cd)

    def _on_bg_waveform_ready(self, fp: str, peaks: list):
        self.project_io.on_bg_waveform_ready(fp, peaks)

    def _on_bg_thumb_ready(self, fp: str):
        self.project_io.on_bg_thumb_ready(fp)

    def _load_project_data(self, data: dict):
        self.project_io.load_project_data(data)

    def open_project_path(self, path: str) -> bool:
        return self.project_io.open_project_path(path)

    def _save_project_dialog(self) -> bool:
        return self.project_io.save_project_dialog()

    def _open_project_dialog(self):
        self.project_io.open_project_dialog()

    def _remove_autosave_file(self):
        self.project_io.remove_autosave_file()

    def _autosave_project(self):
        self.project_io.autosave_project()

    def _check_autosave_recovery(self):
        self.project_io.check_autosave_recovery()

    # ------------------------------------------------------------------------
    # ASYNC MEDIA IMPORT & BIN -> TIMELINE PLACEMENT
    # ------------------------------------------------------------------------
    def _add_text_clip(self, label: str, txt: str, fsize: int, fill: str, bg: str, font_family: str = "Inter", overflow: str = "Auto-Expand", anim: str = "None"):
        clip = TimelineClip(
            clip_id=str(uuid.uuid4())[:8],
            name=label,
            filepath="",
            track_index=0,
            start_sec=self.timeline.canvas.playhead_sec,
            duration_sec=self._default_clip_dur(),
            media_type="text",
            text_content=txt,
            font_family=font_family,
            font_size=fsize,
            fill_color=fill,
            bg_color=bg,
            text_overflow=overflow,
            text_anim=anim,
        )
        self.timeline.canvas.add_clip(clip)
        self.preview.update()

    def _add_shape_clip(self, shape_kind: str):
        clip = TimelineClip(
            clip_id=str(uuid.uuid4())[:8],
            name=shape_kind,
            filepath="",
            track_index=0,
            start_sec=self.timeline.canvas.playhead_sec,
            duration_sec=self._default_clip_dur(),
            media_type="shape",
            fill_color="#E53935",
            stroke_color="#FFFFFF",
            shape_kind=shape_kind,
        )
        self.timeline.canvas.add_clip(clip)
        self.preview.update()

    def _on_preview_quality_changed(self):
        q = float(self.combo_preview_q.currentData() or 1.0)
        self.settings.data["preview_quality"] = q
        self.settings.save()
        self.preview.set_preview_quality(q)
        self.show_status(f"Preview quality set to {self.combo_preview_q.currentText()} (Export stays Full Res).", 3000)

    def _open_url_downloader(self):
        dlg = UrlDownloadDialog(self.settings, self)
        dlg.media_downloaded.connect(self._on_web_media_downloaded)
        dlg.exec()

    def _add_text_clip_from_preset(self, preset: dict):
        clip = TimelineClip(
            clip_id=str(uuid.uuid4())[:8],
            name=preset.get("name", "Text"),
            filepath="",
            track_index=0,
            start_sec=self.timeline.canvas.playhead_sec,
            duration_sec=self._default_clip_dur(),
            media_type="text",
            text_content=preset.get("text", "TITLE"),
        )
        apply_text_preset_to_clip(clip, preset, keep_text=False)
        self.timeline.canvas.add_clip(clip)
        self.inspector.tabs.setCurrentIndex(0)
        self.preview.update()

    def _rebuild_custom_mograph_buttons(self):
        if not hasattr(self, "custom_mg_container"):
            return
        while self.custom_mg_container.count():
            it = self.custom_mg_container.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        if not self.custom_mograph_presets:
            lbl = QLabel("None saved yet. Select shapes/text/FX on the timeline and click Save Selection above.")
            lbl.setWordWrap(True)
            lbl.setStyleSheet("color: #8A909E; font-size: 11px;")
            self.custom_mg_container.addWidget(lbl)
            return
        for idx, mg in enumerate(self.custom_mograph_presets):
            row_w = QWidget()
            rl = QHBoxLayout(row_w)
            rl.setContentsMargins(0, 0, 0, 0)
            rl.setSpacing(4)
            b = QPushButton(f"+ {mg['name']} ({len(mg.get('clips', []))} layers)")
            b.setStyleSheet("text-align: left; padding: 5px 8px;")
            b.clicked.connect(lambda _, m=mg: self._spawn_custom_mograph(m))
            bd = QPushButton("×")
            bd.setFixedWidth(24)
            bd.clicked.connect(lambda _, i=idx: self._delete_custom_mograph(i))
            rl.addWidget(b, 1)
            rl.addWidget(bd)
            self.custom_mg_container.addWidget(row_w)

    def _save_selection_as_custom_mograph(self):
        sel = list(self.timeline.canvas.selected_clips)
        if not sel and self.timeline.canvas.selected_clip:
            sel = [self.timeline.canvas.selected_clip]
        if not sel:
            QMessageBox.information(self, "Select Clips", "Select one or more clips (Shapes, Text, FX, Keyframes) on the timeline first. Hold Shift to select multiple.")
            return
        name, ok = QInputDialog.getText(self, "Save Custom Motion Graphic", "Template Name:")
        if not ok or not name.strip():
            return
        base_start = min(c.start_sec for c in sel)
        base_track = min(c.track_index for c in sel)
        bundled = []
        for c in sel:
            d = c.to_dict()
            d["rel_start"] = round(c.start_sec - base_start, 3)
            d["rel_track"] = c.track_index - base_track
            bundled.append(d)
        self.custom_mograph_presets.append({"name": name.strip(), "clips": bundled})
        save_custom_mograph_presets(self.custom_mograph_presets)
        self._rebuild_custom_mograph_buttons()
        self.show_status(f"Saved custom motion graphic '{name.strip()}' ({len(bundled)} layer(s)).", 4000)

    def _spawn_custom_mograph(self, template: dict):
        items = template.get("clips", [])
        if not items:
            return
        t0 = self.timeline.canvas.playhead_sec
        gid = "grp_" + str(uuid.uuid4())[:6]
        spawned = []
        self.timeline.canvas.push_undo()
        for raw in items:
            cd = dict(raw)
            rel_s = float(cd.pop("rel_start", 0.0))
            rel_t = int(cd.pop("rel_track", 0))
            cd["clip_id"] = str(uuid.uuid4())[:8]
            cd["start_sec"] = round(t0 + rel_s, 3)
            cd["track_index"] = max(0, min(len(self.timeline.canvas.tracks) - 1, rel_t))
            cd["group_id"] = gid if len(items) > 1 else ""
            clip = self._rebuild_clip(cd)
            self.timeline.canvas.clips.append(clip)
            spawned.append(clip)
        if spawned:
            self.timeline.canvas.selected_clip = spawned[0]
            self.timeline.canvas.selected_clips = spawned
            self.inspector.set_clip(spawned[0])
        self.timeline.canvas.viewport_changed.emit()
        self.timeline.canvas.update()
        self._sync_preview(force=True)
        self.show_status(f"Inserted custom motion graphic '{template['name']}'.", 3500)

    def _delete_custom_mograph(self, idx: int):
        if 0 <= idx < len(self.custom_mograph_presets):
            self.custom_mograph_presets.pop(idx)
            save_custom_mograph_presets(self.custom_mograph_presets)
            self._rebuild_custom_mograph_buttons()

    def _on_web_media_downloaded(self, filepath: str):
        self._import_file_list([filepath], folder=self.media_bin.current_folder, auto_place=False)
        self.show_status(f"Downloaded & added to Media Bin: {Path(filepath).name}", 5000)

    def _import_media(self):
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Import Video, Audio, or Image",
            "",
            "Media Files (*.mp4 *.mkv *.mov *.webm *.wav *.mp3 *.flac *.ogg *.m4a *.png *.jpg *.jpeg *.webp)",
        )
        if files:
            self._import_file_list(files, folder=self.media_bin.current_folder, auto_place=False)

    def _import_entries(self, entries: list[tuple[str, str]], auto_place: bool = False):
        new_entries = [(fp, fld) for fp, fld in entries if fp not in self.media_library]
        if not new_entries:
            if auto_place and entries:
                self._place_media_path(entries[0][0])
            return
        self.show_status(f"Importing {len(new_entries)} media file(s) in background...")
        worker = MediaImportWorker(new_entries, auto_place=auto_place)
        worker.item_ready.connect(self._on_media_imported)
        worker.item_failed.connect(lambda fp, err: self.show_status(f'Skipped invalid media {Path(fp).name}: {err}', 6000))
        worker.finished.connect(lambda w=worker: self._import_workers.remove(w) if w in self._import_workers else None)
        self._import_workers.append(worker)
        worker.start()

    def _import_file_list(self, paths: list[str], folder: str = "", auto_place: bool = False):
        self._import_entries([(fp, folder) for fp in paths], auto_place=auto_place)

    def _on_media_imported(self, meta: dict, thumb):
        fp = meta["path"]
        self.media_library[fp] = meta
        self.media_bin.add_media_item(meta, thumb)
        if meta.get("media_type") == "video":
            self.proxy_manager.enqueue_video(fp)
        vfr_msg = format_vfr_warning(meta)
        if vfr_msg:
            _log.warning(vfr_msg)
        self.show_status(vfr_msg or f"Imported: {meta['name']}", 8000 if vfr_msg else 3000)
        if meta.get("auto_place"):
            self._place_media_path(fp)

    def _on_media_dropped_on_timeline(self, fp: str, track_idx: int, start_sec: float):
        self._place_media_path(fp, target_track=track_idx, start_sec=start_sec)

    def _on_media_bin_double_clicked(self, fp: str):
        if bool(self.settings.data.get("media_bin_double_click_to_timeline", False)):
            self._place_media_path(fp)

    def _place_media_path(self, fp: str, target_track: int = None, start_sec: float = None):
        if fp not in self.media_library:
            return
        meta = self.media_library[fp]
        canvas = self.timeline.canvas
        need_type = "audio" if meta["media_type"] == "audio" else "video"
        pos = max(0.0, round(canvas.playhead_sec if start_sec is None else float(start_sec), 3))
        dur = float(meta["duration"])

        valid_tracks = [i for i, t in enumerate(canvas.tracks) if t["type"] == need_type]
        if target_track is not None and target_track in valid_tracks:
            desired_track = target_track
        elif valid_tracks:
            desired_track = valid_tracks[0] if meta["media_type"] == "image" else valid_tracks[-1]
        else:
            desired_track = None

        canvas.push_undo()
        track_idx = canvas.find_or_create_free_track(need_type, desired_track, pos, dur)

        auto_split = bool(self.settings.data.get("auto_split_audio", True))
        do_split = auto_split and meta["media_type"] == "video" and meta.get("has_audio", False)

        clip = TimelineClip(
            clip_id=str(uuid.uuid4())[:8],
            name=meta["name"],
            filepath=fp,
            track_index=track_idx,
            start_sec=pos,
            duration_sec=dur,
            media_type=meta["media_type"],
            waveform=[] if do_split else meta["waveform"],
            muted=do_split,
        )
        canvas.clips.append(clip)
        canvas.selected_clip = clip
        canvas.selected_clips = [clip]

        if do_split:
            a_track_idx = canvas.find_or_create_free_track("audio", None, clip.start_sec, clip.duration_sec)
            gid = "grp_" + str(uuid.uuid4())[:6]
            clip.group_id = gid
            aclip = TimelineClip(
                clip_id=str(uuid.uuid4())[:8],
                name=f"{Path(meta['name']).stem} (Audio)",
                filepath=fp,
                track_index=a_track_idx,
                start_sec=clip.start_sec,
                duration_sec=clip.duration_sec,
                media_type="audio",
                waveform=meta["waveform"],
                group_id=gid,
            )
            canvas.clips.append(aclip)
            canvas.selected_clips = [clip, aclip]

        canvas.clip_selected.emit(clip)
        canvas.viewport_changed.emit()
        canvas.state_changed.emit()
        canvas.update()
        self._sync_preview(force=True)

    # ------------------------------------------------------------------------
    # PLAYBACK, J/K/L SHUTTLE & LIBMPV SYNC (delegated to playback_controller.py)
    # ------------------------------------------------------------------------
    def _format_tc(self, sec: float) -> str:
        return self.playback.format_tc(sec)

    def _find_primary_video_at(self, t: float):
        return self.playback.find_primary_video_at(t)

    def _find_active_audio_clips_at(self, t: float) -> list:
        return self.playback.find_active_audio_clips_at(t)

    def _repaint_preview_only(self):
        """Fast 60fps preview repaint for transform/light/shape sliders without re-seeking libmpv."""
        self._mark_dirty()
        self.preview.overlay.update()

    def _on_inspector_visual_fx_changed(self):
        """Updates visual FX / Chroma Key / Crop / Bone sliders without re-seeking audio or video."""
        self._mark_dirty()
        clip = self.timeline.canvas.selected_clip
        if not self.preview.refresh_mpv_vf_only(clip):
            self.preview.overlay.update()

    def _on_color_grading_changed(self, vals: dict):
        self._mark_dirty()
        self.preview.apply_color_grading(vals)

    def _sync_audio_only(self):
        self.playback.sync_audio_only()

    def _on_kits_changed(self):
        """Merges enabled Creator Kits' transitions, 3D LUTs, and text presets across the whole editor."""
        # 1. Sync Transitions catalog + Inspector combos
        kit_trs = self.kit_manager.get_all_enabled_transitions()
        for k in list(TRANSITION_BY_NAME.keys()):
            if TRANSITION_BY_NAME[k].get("kit_id"):
                TRANSITION_BY_NAME.pop(k, None)
        merged_tr_catalog = list(TRANSITIONS_CATALOG)
        for tr in kit_trs:
            TRANSITION_BY_NAME[tr["name"]] = tr
            merged_tr_catalog.append(tr)
        new_names = ["None"] + [t["name"] for t in merged_tr_catalog]
        TRANSITION_NAMES[:] = new_names

        cats = list(TRANSITION_CATEGORIES)
        if kit_trs and "Creator Kits" not in cats:
            cats.append("Creator Kits")
        if hasattr(self, "trans_library_widget"):
            self.trans_library_widget.update_catalog(merged_tr_catalog, cats)

        for cb in (self.inspector.combo_tr_in, self.inspector.combo_tr_out):
            cur = cb.currentText()
            cb.blockSignals(True)
            cb.clear()
            cb.addItems(new_names)
            idx = cb.findText(cur)
            cb.setCurrentIndex(idx if idx >= 0 else 0)
            cb.blockSignals(False)

        # 2. Sync .cube 3D LUTs into Color Grading panel
        self.color_grading.set_kit_luts(self.kit_manager.get_all_enabled_luts())

        # 3. Sync Kit Text Presets into AI Caption Style dropdown
        self._refresh_caption_style_combo()

        # 4. Load & register bundled Kit fonts into Qt and Inspector
        loaded_fonts = self.kit_manager.load_enabled_fonts()
        self.inspector.set_extra_fonts(loaded_fonts)

    def _apply_kit_fx_recipe(self, recipe: dict):
        clip = self.timeline.canvas.selected_clip
        if not clip or clip.media_type not in ("video", "image", "text", "shape", "placeholder", "adjustment"):
            QMessageBox.information(self, "Select Visual Clip", "Select a visual clip or Adjustment Layer on the timeline first.")
            return
        self.timeline.canvas.push_undo()
        for fx in recipe.get("fx", []):
            clip.fx_stack.append({
                "uid": str(uuid.uuid4())[:6],
                "id": fx["id"],
                "name": fx.get("name", fx["id"]),
                "enabled": True,
                "intensity": int(fx.get("intensity", 55)),
            })
        self.inspector.set_clip(clip)
        self.inspector.tabs.setCurrentIndex(3)
        self.timeline.canvas.update()
        self._sync_preview(force=True)
        self.show_status(f"Applied Kit FX Stack '{recipe.get('name', 'FX')}'.", 3500)

    def _apply_kit_audio_recipe(self, recipe: dict):
        clip = self.timeline.canvas.selected_clip
        if not clip or clip.media_type not in ("audio", "video"):
            QMessageBox.information(self, "Select Audio/Video Clip", "Select an audio or video clip on the timeline first.")
            return
        self.timeline.canvas.push_undo()
        for fx in recipe.get("fx", []):
            clip.audio_fx_stack.append({
                "id": fx["id"],
                "name": fx.get("name", fx["id"]),
                "enabled": True,
                "intensity": int(fx.get("intensity", 55)),
            })
        self.inspector.set_clip(clip)
        self.inspector.tabs.setCurrentIndex(2)
        self.timeline.canvas.update()
        self._sync_audio_only()
        self.show_status(f"Applied Kit Audio Chain '{recipe.get('name', 'Audio')}'.", 3500)

    def _apply_kit_lut(self, lut: dict):
        self.color_grading.apply_lut_path(lut.get("path", ""), 100)
        self.inspector.tabs.setCurrentIndex(5)
        self.show_status(f"Applied 3D LUT '{lut.get('name', 'LUT')}'.", 3500)

    def _insert_kit_media(self, filepath: str, name: str):
        if not filepath or not Path(filepath).exists():
            return
        self._import_file_list([filepath], folder="", auto_place=True)
        self.show_status(f"Inserted kit asset '{name}' onto timeline.", 3000)

    def _apply_kit_motion_preset(self, preset: dict):
        clip = self.timeline.canvas.selected_clip
        if not clip or clip.media_type not in ("video", "image", "text", "shape", "placeholder", "adjustment"):
            QMessageBox.information(self, "Select Visual Clip", "Select a visual clip on the timeline first to apply a Keyframe Motion Preset.")
            return
        self.timeline.canvas.push_undo()
        n_written = apply_motion_preset_to_clip(clip, preset, self.timeline.canvas.playhead_sec)
        self.inspector.set_clip(clip)
        self.timeline.canvas.update()
        self._sync_preview(force=True)
        self.show_status(f"Applied Motion '{preset.get('name', 'Motion')}' ({n_written} keyframes).", 3500)

    def _preview_kit_audio_recipe(self, recipe: dict):
        clip = self.timeline.canvas.selected_clip
        src_path = ""
        src_t = 0.0
        if clip and clip.media_type in ("audio", "video") and clip.filepath:
            src_path = clip.filepath
            t = self.timeline.canvas.playhead_sec
            if clip.start_sec <= t <= clip.start_sec + clip.duration_sec:
                src_t = clip.source_offset + max(0.0, t - clip.start_sec) * max(0.25, clip.speed)
            else:
                src_t = clip.source_offset
        parts = [
            single_audio_fx_to_ffmpeg({"id": fx["id"], "enabled": True, "intensity": int(fx.get("intensity", 55))})
            for fx in recipe.get("fx", [])
        ]
        flt = ",".join([p for p in parts if p]) or "anull"
        self._run_audio_preview(src_path, src_t, flt, recipe.get("name", "Kit Audio"))

    def _preview_kit_sfx(self, filepath: str, name: str):
        if not filepath or not Path(filepath).exists():
            return
        self.audio_player.play_preview_wav(filepath)
        self.show_status(f"Previewing SFX: {name}", 2500)

    def _apply_kit_font(self, family: str):
        clip = self.timeline.canvas.selected_clip
        if not clip or clip.media_type != "text":
            QMessageBox.information(self, "Select Text Clip", f"Font '{family}' is loaded. Select a Text clip on the timeline to apply it.")
            return
        self.timeline.canvas.push_undo()
        clip.font_family = family
        self.inspector.set_clip(clip)
        self._sync_preview(force=True)
        self.show_status(f"Applied kit font '{family}' to {clip.name}.", 3000)

    def _apply_kit_theme(self, theme_item: dict):
        pal = theme_item.get("palette")
        if not isinstance(pal, dict) or not pal:
            return
        self.settings.data["theme"] = "kit"
        self.settings.data["kit_theme_name"] = str(theme_item.get("name", "Kit Theme"))
        self.settings.data["kit_theme_palette"] = dict(pal)
        self.settings.save()
        self._apply_theme()
        self.show_status(f"Applied Editor UI Theme '{theme_item.get('name', 'Theme')}'.", 3500)

    def _apply_kit_color_preset(self, preset: dict):
        vals = preset.get("values")
        if not isinstance(vals, dict):
            return
        cur = self.color_grading.get_values()
        merged = dict(cur)
        for k in ("exposure", "contrast", "saturation", "temperature", "gamma"):
            if k in vals:
                merged[k] = int(vals[k])
        if "lut_intensity" in vals:
            merged["lut_intensity"] = int(vals["lut_intensity"])
        self.color_grading.set_values(merged, emit=True)
        self.inspector.tabs.setCurrentIndex(5)
        self.show_status(f"Applied Color Preset '{preset.get('name', 'Grade')}'.", 3500)

    def _apply_kit_project_template(self, tpl: dict):
        if self.timeline.canvas.clips:
            reply = QMessageBox.question(
                self,
                "Apply Project Template",
                f"Apply '{tpl.get('name', 'Template')}'?\n\n"
                "This updates your project resolution/FPS and adds the template's intro/overlay layers at the playhead.",
                QMessageBox.Yes | QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                return

        if tpl.get("width") and tpl.get("height"):
            self.settings.data["width"] = int(tpl["width"])
            self.settings.data["height"] = int(tpl["height"])
        if tpl.get("fps"):
            self.settings.data["fps"] = int(tpl["fps"])
        if tpl.get("resolution_preset"):
            self.settings.data["resolution_preset"] = str(tpl["resolution_preset"])
        self.settings.save()
        self._apply_theme()

        if isinstance(tpl.get("color_grading"), dict) and tpl["color_grading"]:
            self.color_grading.set_values(tpl["color_grading"], emit=True)

        tpl_clips = tpl.get("clips") or []
        if tpl_clips:
            self.timeline.canvas.push_undo()
            base_t = self.timeline.canvas.playhead_sec if self.timeline.canvas.clips else 0.0
            for raw in tpl_clips:
                cd = dict(raw)
                cd["clip_id"] = str(uuid.uuid4())[:8]
                cd["start_sec"] = round(base_t + float(cd.get("start_sec", 0.0)), 3)
                cd["track_index"] = max(0, min(len(self.timeline.canvas.tracks) - 1, int(cd.get("track_index", 0))))
                clip = self._rebuild_clip(cd)
                self.timeline.canvas.clips.append(clip)
            self._mark_dirty()
            self.timeline.canvas.viewport_changed.emit()
            self.timeline.canvas.update()
            self._sync_preview(force=True)
        self.show_status(f"Applied Project Template '{tpl.get('name', 'Template')}'.", 4000)

    def _save_clip_to_kit(self, clip, kind: str):
        if not clip:
            return
        kits = list(self.kit_manager.kits)
        choices = ["+ Create New Personal Kit..."] + [f"{k['name']} ({k['id']})" for k in kits]
        chosen, ok = QInputDialog.getItem(self, "Save to Creator Kit", "Target Kit:", choices, 0, False)
        if not ok or not chosen:
            return

        if chosen == choices[0]:
            kname, ok_n = QInputDialog.getText(self, "New Personal Kit", "Kit Name:", text="My Personal Kit")
            if not ok_n or not kname.strip():
                return
            target_kit = self.kit_manager.create_local_kit(kname.strip())
        else:
            idx = choices.index(chosen) - 1
            target_kit = kits[idx]

        preset_name, ok_p = QInputDialog.getText(self, "Preset Name", "Name for this saved preset:", text=f"{Path(clip.name).stem} {kind.title()}")
        if not ok_p or not preset_name.strip():
            return
        pname = preset_name.strip()

        if kind == "fx":
            item = {"name": pname, "fx": [dict(f) for f in clip.fx_stack if f.get("enabled", True)]}
            asset_file = "fx_presets.json"
        elif kind == "audio":
            item = {"name": pname, "fx": [dict(f) for f in clip.audio_fx_stack if f.get("enabled", True)]}
            asset_file = "audio_presets.json"
        elif kind == "motion":
            item = extract_clip_motion_preset(clip, pname)
            if not item:
                QMessageBox.information(self, "No Keyframes", "This clip has no transform keyframes to save.")
                return
            asset_file = "motion_presets.json"
        elif kind == "text":
            item = extract_text_preset_from_clip(clip, pname)
            asset_file = "text_presets.json"
        elif kind == "color":
            item = {"name": pname, "values": dict(clip.color_grading)}
            asset_file = "color_presets.json"
        else:
            return

        self.kit_manager.append_asset_to_local_kit(target_kit["id"], asset_file, item)
        self.kits_panel.refresh()
        self._on_kits_changed()
        self.show_status(f"Saved '{pname}' into kit '{target_kit['name']}'.", 4000)

    def _open_community_kits_dialog(self):
        if CommunityKitsDialog is None:
            return
        dlg = CommunityKitsDialog(self.kit_manager, self.settings, self)
        dlg.kit_installed.connect(lambda: (self.kits_panel.refresh(), self._on_kits_changed()))
        dlg.exec()

    def _reset_kit_theme(self):
        self.settings.data["theme"] = "default"
        self.settings.data["kit_theme_name"] = ""
        self.settings.data["kit_theme_palette"] = {}
        self.settings.save()
        self._apply_theme()
        self.show_status("Reset Editor UI Theme to Studio Charcoal (Default).", 3500)

    def _edit_existing_kit_dialog(self, kit_id: str):
        dlg = KitBuilderDialog(self, self, edit_kit_id=kit_id)
        dlg.kit_built_and_installed.connect(lambda _: (self.kits_panel.refresh(), self._on_kits_changed()))
        dlg.exec()

    def _export_custom_kit_dialog(self):
        dlg = KitBuilderDialog(self, self)
        dlg.kit_built_and_installed.connect(lambda _: (self.kits_panel.refresh(), self._on_kits_changed()))
        dlg.exec()

    def _on_proxy_playback_toggled(self, checked: bool):
        self.settings.data["use_proxy_playback"] = bool(checked)
        self.settings.save()
        if checked:
            for c in self.timeline.canvas.clips:
                if c.media_type == "video" and c.filepath:
                    self.proxy_manager.enqueue_video(c.filepath)
            self.show_status("Proxy Playback ON (using fast proxies where ready; Export stays Full Res).", 4000)
        else:
            self.show_status("Proxy Playback OFF (Full-resolution source preview).", 3000)
        self._sync_preview(force=True)

    def _on_auto_edit_request(self, clip, mode: str):
        if clip is None or clip.media_type not in ("audio", "video") or not clip.filepath:
            QMessageBox.information(self, "Select Audio/Video Clip", "Select an audio or video clip on the timeline first.")
            return
        if mode == "beats":
            dlg = BeatDetectDialog(clip.name, self)
            if not dlg.exec():
                return
            sens, min_gap, clear_old = dlg.values()
            if self._auto_edit_worker and self._auto_edit_worker.isRunning():
                return
            self.show_status(f"Analyzing beats in '{clip.name}'...")
            self._auto_edit_worker = BeatDetectWorker(clip, sensitivity=sens, min_gap_sec=min_gap)
            self._auto_edit_worker.finished_beats.connect(lambda c, beats, clr=clear_old: self._on_beats_detected(c, beats, clr))
            self._auto_edit_worker.failed.connect(lambda err: QMessageBox.warning(self, "Beat Detection Failed", err))
            self._auto_edit_worker.start()
        elif mode == "silence":
            dlg = SilenceRemoverDialog(clip.name, self)
            if not dlg.exec():
                return
            noise_db, min_sil, pad_sec, close_gaps = dlg.values()
            if self._auto_edit_worker and self._auto_edit_worker.isRunning():
                return
            self.show_status(f"Scanning silence in '{clip.name}' (audio-only FFmpeg pass)...")
            self._auto_edit_worker = SilenceDetectWorker(clip, noise_db=noise_db, min_silence_sec=min_sil, pad_sec=pad_sec)
            self._auto_edit_worker.finished_segments.connect(lambda c, segs, n_sil, cg=close_gaps: self._on_silences_detected(c, segs, n_sil, cg))
            self._auto_edit_worker.failed.connect(lambda err: QMessageBox.warning(self, "Silence Remover Failed", err))
            self._auto_edit_worker.start()
        elif mode == "duck":
            dlg = AutoDuckDialog(clip.name, self.timeline.canvas.tracks, clip.track_index, self)
            if not dlg.exec():
                return
            v_track_idx, duck_vol, ramp_sec = dlg.values()
            voice_clips = [
                c for c in self.timeline.canvas.clips
                if c is not clip and not getattr(c, "muted", False)
                and c.media_type in ("audio", "video")
                and (
                    (v_track_idx >= 0 and c.track_index == v_track_idx)
                    or (v_track_idx < 0 and c.track_index != clip.track_index and (c.media_type == "audio" or len(getattr(c, "waveform", [])) > 0))
                )
            ]
            kfs = compute_ducking_keyframes(clip, voice_clips, duck_volume=duck_vol, ramp_sec=ramp_sec)
            if not kfs:
                QMessageBox.information(self, "No Overlapping Voice", "No overlapping unmuted voice clips were found on the selected track(s).")
                return
            self.timeline.canvas.push_undo()
            clip.keyframes["volume"] = kfs
            self._mark_dirty()
            self.inspector.set_clip(clip)
            self.timeline.canvas.update()
            self._sync_audio_only()
            self.show_status(f"Applied Auto-Ducking ({len(kfs)} volume keyframes) to '{clip.name}'.", 4500)

    def _on_beats_detected(self, clip, beats: list, clear_old: bool):
        if not beats:
            self.show_status("No clear beats detected. Try increasing sensitivity.", 4000)
            return
        self.timeline.canvas.push_undo()
        if clear_old:
            self.timeline.canvas.markers.clear()
        existing = set(round(m, 2) for m in self.timeline.canvas.markers)
        added = 0
        for b in beats:
            if round(b, 2) not in existing:
                self.timeline.canvas.markers.append(b)
                existing.add(round(b, 2))
                added += 1
        self.timeline.canvas.markers.sort()
        self._mark_dirty()
        self.timeline.canvas.update()
        self.show_status(f"Added {added} Beat Marker(s) from '{clip.name}'.", 4500)

    def _on_silences_detected(self, clip, keep_segments: list, n_silences: int, close_gaps: bool):
        import copy as _copy
        if clip not in self.timeline.canvas.clips:
            return
        if n_silences == 0 or len(keep_segments) <= 1:
            self.show_status("No removable silences found at the current threshold.", 4000)
            return

        members = self.timeline.canvas.get_group_members(clip)
        self.timeline.canvas.push_undo()
        for m in members:
            if m in self.timeline.canvas.clips:
                self.timeline.canvas.clips.remove(m)

        new_clips = []
        cursor = float(clip.start_sec)
        for seg_idx, (s0, s1) in enumerate(keep_segments):
            seg_dur = round(max(0.08, s1 - s0), 3)
            seg_start = round(cursor, 3) if close_gaps else round(float(clip.start_sec) + s0, 3)
            seg_gid = ("grp_" + str(uuid.uuid4())[:6]) if len(members) > 1 else ""
            for m in members:
                nc = _copy.deepcopy(m)
                nc.clip_id = str(uuid.uuid4())[:8]
                nc.start_sec = seg_start
                nc.duration_sec = seg_dur
                spd = max(0.25, float(m.speed))
                nc.source_offset = round(float(m.source_offset) + s0 * spd, 3)
                nc.orig_duration_sec = round(seg_dur * spd, 3)
                nc.group_id = seg_gid
                if m.waveform and m.duration_sec > 0.05:
                    i0 = max(0, int((s0 / m.duration_sec) * len(m.waveform)))
                    i1 = min(len(m.waveform), max(i0 + 1, int((s1 / m.duration_sec) * len(m.waveform))))
                    nc.waveform = list(m.waveform[i0:i1])
                self.timeline.canvas.clips.append(nc)
                new_clips.append(nc)
            cursor += seg_dur

        if new_clips:
            self.timeline.canvas.selected_clip = new_clips[0]
            self.timeline.canvas.selected_clips = [new_clips[0]]
            self.inspector.set_clip(new_clips[0])
        self._mark_dirty()
        self.timeline.canvas.viewport_changed.emit()
        self.timeline.canvas.update()
        self._sync_preview(force=True)
        self.show_status(f"Removed {n_silences} silent pause(s) -> {len(keep_segments)} jump-cut segment(s).", 5000)

    def _sync_preview(self, force: bool = False, fast_scrub: bool = False):
        self.playback.sync_preview(force=force, fast_scrub=fast_scrub)

    def _jump_playhead(self, sec: float):
        self.playback.jump_playhead(sec)

    def _step_frames(self, frames: int):
        self.playback.step_frames(frames)

    def _shuttle(self, direction: int):
        self.playback.shuttle(direction)

    def _on_clip_selected(self, clip):
        self.inspector.set_clip(clip)
        self.preview.overlay.update()

    def _on_preview_clip_transformed(self, clip):
        if self.inspector.auto_key:
            self.inspector.add_all_transform_keyframes()
        self.inspector.set_clip(clip)

    def _on_inspector_clip_updated(self):
        self._mark_dirty()
        self._sync_preview(force=True)

    def _on_playhead_scrub(self, sec: float, is_scrubbing: bool):
        self.playback.on_playhead_scrub(sec, is_scrubbing)

    def _toggle_play(self):
        self.playback.toggle_play()

    def _stop_playback(self):
        self.playback.stop_playback()

    def _on_play_tick(self):
        self.playback.on_play_tick()

    def _do_play_tick(self):
        self.playback.do_play_tick()

    def _open_settings(self, initial_tab: int = 0):
        dlg = SettingsDialog(self.settings, self._on_settings_applied, initial_tab=initial_tab, parent=self)
        dlg.exec()

    def _sync_ai_rail_visibility(self):
        show_ai = bool(self.settings.data.get("show_ai_tab", True))
        for idx, btn in enumerate(self.rail_buttons):
            if btn.property("icon_name") == "ai":
                btn.setVisible(show_ai)
                if not show_ai and self._active_rail_idx == idx:
                    self._active_rail_idx = 0
                    self.drawer_stack.setCurrentIndex(0)
                    for i, b in enumerate(self.rail_buttons):
                        b.setChecked(i == 0 and self.drawer_frame.isVisible())
                break

    def _on_settings_applied(self):
        self._apply_theme()
        self._restart_autosave_timer()
        self._bind_shortcuts()
        self._refresh_ai_tab_banner()
        self._sync_ai_rail_visibility()
        q = float(self.settings.data.get("preview_quality", 1.0))
        q_idx = self.combo_preview_q.findData(q)
        if q_idx >= 0 and self.combo_preview_q.currentIndex() != q_idx:
            self.combo_preview_q.blockSignals(True)
            self.combo_preview_q.setCurrentIndex(q_idx)
            self.combo_preview_q.blockSignals(False)
        _fps_now = max(1, int(self.settings.data.get("fps", 30)))
        self.play_timer.setInterval(max(12, int(round(1000.0 / _fps_now))))
        self.preview.set_preview_quality(q)
        self.preview.sync_stage_geometry()
        self.timeline.canvas.viewport_changed.emit()
        self.timeline.canvas.update()

    def _apply_theme(self):
        self.setStyleSheet(self.settings.build_stylesheet())
        p = self.settings.get_active_palette()
        ic = p["text"]

        self.btn_undo_top.setIcon(get_icon("undo", ic, 15))
        self.btn_redo_top.setIcon(get_icon("redo", ic, 15))
        self.btn_open.setIcon(get_icon("open", ic))
        self.btn_save.setIcon(get_icon("save", ic))
        self.btn_settings.setIcon(get_icon("settings", ic))
        self.btn_export.setIcon(get_icon("export", "#FFFFFF"))

        for btn in self.rail_buttons:
            btn.setIcon(get_icon(btn.property("icon_name"), ic, 18))

        self.media_bin.apply_icons(ic)
        self.btn_add_light_layer.setIcon(get_icon("light", "#FFFFFF"))
        self.btn_add_placeholder.setIcon(get_icon("canvas", ic))
        self.btn_add_marker_layer.setIcon(get_icon("pen", ic))
        self.btn_drawer_detach.setIcon(get_icon("detach", "#FFFFFF"))

        self.btn_skip_start.setIcon(get_icon("skip_start", ic, 16))
        self.btn_step_back.setIcon(get_icon("step_back", ic, 16))
        self.btn_play.setIcon(get_icon("pause" if self.is_playing else "play", "#FFFFFF", 18))
        self.btn_step_fwd.setIcon(get_icon("step_fwd", ic, 16))
        self.btn_stop.setIcon(get_icon("stop", ic, 14))

        self.timeline.btn_add_video.setIcon(get_icon("video_track", ic))
        self.timeline.btn_add_audio.setIcon(get_icon("audio_track", ic))
        self.timeline.btn_split.setIcon(get_icon("cut", ic))
        self.timeline.btn_delete.setIcon(get_icon("trash", ic))
        self.timeline.btn_snap.setIcon(get_icon("snap", ic))
        self.timeline.btn_detach_audio.setIcon(get_icon("detach", ic))
        self.timeline.btn_freeze.setIcon(get_icon("freeze", ic))
        self.timeline.btn_save_clip.setIcon(get_icon("save_clip", ic))
        self.timeline.btn_adjust.setIcon(get_icon("layers", ic))
        self.timeline.btn_marker.setIcon(get_icon("marker", ic))
        self.timeline.btn_clear_markers.setIcon(get_icon("trash", ic))
        self.timeline.btn_zoom_in.setIcon(get_icon("zoom_in", ic, 15))
        self.timeline.btn_zoom_out.setIcon(get_icon("zoom_out", ic, 15))
        self.timeline.btn_zoom_fit.setIcon(get_icon("fit", ic, 15))

        self.btn_run_piper.setIcon(get_icon("mic", "#FFFFFF"))
        self.btn_run_whisper.setIcon(get_icon("captions", "#FFFFFF"))

        w = self.settings.data["width"]
        h = self.settings.data["height"]
        fps = self.settings.data["fps"]
        self.btn_res_badge.setText(f"{w}x{h}  •  {fps} FPS")
        self.preview.sync_stage_geometry()
        self.timeline.canvas.update()
        self.preview.update()

    def _handle_context_delete(self):
        bin_active = (
            self.drawer_frame.isVisible()
            and self.drawer_stack.currentWidget() is self.media_bin
            and self.media_bin.list_widget.hasFocus()
        )
        if bin_active:
            self.media_bin.delete_selected()
        else:
            self.timeline.canvas.delete_selected_clip(self.timeline.btn_ripple.isChecked())

    def _bind_shortcuts(self):
        for sc in self._shortcuts:
            sc.setEnabled(False)
            sc.deleteLater()
        self._shortcuts.clear()

        bindings = {
            "play_pause": self._toggle_play,
            "stop": self._stop_playback,
            "shuttle_back": lambda: self._shuttle(-1),
            "shuttle_pause": lambda: self._shuttle(0),
            "shuttle_fwd": lambda: self._shuttle(1),
            "step_back": lambda: self._step_frames(-1),
            "step_fwd": lambda: self._step_frames(1),
            "split": self.timeline.canvas.split_selected_at_playhead,
            "delete": self._handle_context_delete,
            "ripple_delete": lambda: self.timeline.canvas.delete_selected_clip(True),
            "undo": self.timeline.canvas.undo,
            "redo": self.timeline.canvas.redo,
            "copy": self.timeline.canvas.copy_selected_clip,
            "paste": self.timeline.canvas.paste_clip_at_playhead,
            "zoom_in": lambda: self.timeline.canvas.zoom(1.25),
            "zoom_out": lambda: self.timeline.canvas.zoom(0.8),
            "zoom_fit": self.timeline.canvas.fit_to_screen,
            "snap_toggle": self.timeline.btn_snap.toggle,
            "marker": self.timeline.canvas.add_marker_at_playhead,
            "add_keyframe": self.inspector.add_all_transform_keyframes,
            "detach_audio": lambda: self._detach_audio_to_timeline(self.timeline.canvas.selected_clip),
            "freeze_frame": self._insert_freeze_frame,
            "save_clip": lambda: self._save_clip_as_video(self.timeline.canvas.selected_clip),
            "save_project": self._save_project_dialog,
            "open_project": self._open_project_dialog,
            "export": self._open_export_dialog,
            # Unbound-by-default power-user actions
            "next_marker": self._shortcut_next_marker,
            "prev_marker": self._shortcut_prev_marker,
            "clear_markers": self.timeline.canvas.clear_all_markers,
            "jump_start": lambda: self._jump_playhead(0.0),
            "jump_end": self._shortcut_jump_end,
            "duplicate_clip": self.timeline.canvas.duplicate_selected_clip,
            "group_clips": self.timeline.canvas.group_selected_clips,
            "ungroup_clips": self.timeline.canvas.ungroup_selected_clips,
            "toggle_mute": self._shortcut_toggle_mute,
            "toggle_reverse": self._shortcut_toggle_reverse,
            "toggle_gapless": self.timeline.btn_ripple.toggle,
            "add_video_track": lambda: self.timeline.canvas.add_track("video"),
            "add_audio_track": lambda: self.timeline.canvas.add_track("audio"),
            "add_text_clip": lambda: self._add_text_clip_from_preset(BUILTIN_TEXT_PRESETS[0]),
            "add_shape_clip": lambda: self._add_shape_clip("Rounded Box"),
            "add_adjustment_layer": self._add_adjustment_layer,
            "toggle_proxy": self.btn_proxy_toggle.toggle,
            "cycle_preview_quality": self._shortcut_cycle_preview_quality,
        }
        for act_id, fn in bindings.items():
            seq = self.settings.get_shortcut(act_id)
            if seq:
                sc = QShortcut(QKeySequence(seq), self)
                sc.activated.connect(fn)
                self._shortcuts.append(sc)

    def _shortcut_next_marker(self):
        t = self.timeline.canvas.next_marker_sec()
        if t is not None:
            self._jump_playhead(t)

    def _shortcut_prev_marker(self):
        t = self.timeline.canvas.prev_marker_sec()
        if t is not None:
            self._jump_playhead(t)

    def _shortcut_jump_end(self):
        end_t = max([c.start_sec + c.duration_sec for c in self.timeline.canvas.clips], default=0.0)
        self._jump_playhead(end_t)

    def _shortcut_toggle_mute(self):
        c = self.timeline.canvas.selected_clip
        if c and c.media_type in ("audio", "video"):
            self.timeline.canvas.push_undo()
            c.muted = not bool(c.muted)
            self.inspector.set_clip(c)
            self.timeline.canvas.update()
            self._sync_audio_only()

    def _shortcut_toggle_reverse(self):
        c = self.timeline.canvas.selected_clip
        if c and c.media_type in ("video", "audio"):
            self._on_toggle_reverse_clip(c, not bool(c.reversed))

    def _shortcut_cycle_preview_quality(self):
        cnt = self.combo_preview_q.count()
        if cnt > 0:
            self.combo_preview_q.setCurrentIndex((self.combo_preview_q.currentIndex() + 1) % cnt)

    def closeEvent(self, event):
        if self._dirty and self.timeline.canvas.clips:
            reply = QMessageBox.question(
                self,
                "Unsaved Changes",
                "You have unsaved changes in your project. Save before closing?",
                QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
                QMessageBox.Save,
            )
            if reply == QMessageBox.Cancel:
                event.ignore()
                return
            if reply == QMessageBox.Save:
                if not self._save_project_dialog():
                    event.ignore()
                    return
        self.play_timer.stop()
        self.autosave_timer.stop()
        self._remove_autosave_file()
        if self._wf_worker and self._wf_worker.isRunning():
            self._wf_worker.stop()
            self._wf_worker.wait(500)
        self.preview.shutdown()
        self.audio_player.shutdown()
        self.proxy_manager.shutdown()
        ASYNC_DECODER.shutdown()
        super().closeEvent(event)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    locale.setlocale(locale.LC_NUMERIC, "C")
    _app_logo = Path(CONFIG.get("LOGO_PATH", ""))
    if _app_logo.exists():
        app.setWindowIcon(QIcon(str(_app_logo)))
    win = SliCutWindow()
    win.show()
    if len(sys.argv) > 1 and Path(sys.argv[1]).is_file():
        win.open_project_path(sys.argv[1])
    sys.exit(app.exec())
