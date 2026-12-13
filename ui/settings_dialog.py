# slicut/ui/settings_dialog.py
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QKeySequence
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QComboBox, QDialog, QDoubleSpinBox, QFileDialog,
    QFormLayout, QFrame, QHBoxLayout, QKeySequenceEdit, QLabel, QLineEdit,
    QListWidget, QMessageBox, QPushButton, QScrollArea, QSpinBox,
    QStackedWidget, QTextEdit, QVBoxLayout, QWidget,
)
from ai_engine import (
    KOKORO_MODEL_URLS,
    OPTIONAL_PACKAGE_PINS,
    PIPER_VOICE_PRESETS,
    KokoroModelDownloadWorker,
    PackageInstallWorker,
    PiperVoiceDownloadWorker,
    check_ai_environment,
    resolve_pinned_packages,
)
from config import (
    CONFIG,
    RESOLUTION_PRESETS,
    SHORTCUT_ACTIONS,
    SHORTCUT_PRESETS,
    THEMES,
    clear_cache_dir,
    detect_vaapi_devices,
    get_cache_stats,
    get_default_vaapi_device,
)
from media_engine import is_mpv_available


def _fmt_bytes(num_bytes: int) -> str:
    val = float(max(0, num_bytes))
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024.0 or unit == "GB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{val:.1f} GB"


class SettingsDialog(QDialog):
    TAB_APPEARANCE = 0
    TAB_VIDEO = 1
    TAB_PERFORMANCE = 2
    TAB_AI = 3
    TAB_SHORTCUTS = 4
    TAB_STORAGE = 5

    def __init__(self, settings_mgr, on_apply_callback, initial_tab: int = 0, parent=None):
        super().__init__(parent)
        self.settings = settings_mgr
        self.on_apply = on_apply_callback
        self._install_worker = None
        self._shortcut_edits: dict[str, QKeySequenceEdit] = {}
        self._shortcut_rows: list[tuple[str, str, QWidget]] = []
        self.setWindowTitle("SliCut — Settings")
        self.setWindowFlags(self.windowFlags() | Qt.WindowMaximizeButtonHint)
        self._build_ui()
        safe_tab = max(0, min(self.sidebar.count() - 1, int(initial_tab)))
        self.sidebar.setCurrentRow(safe_tab)
        self._refresh_ai_status()
        self._refresh_cache_stats()
        self.showMaximized()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(16)

        header = QHBoxLayout()
        title = QLabel("SliCut Settings")
        title.setStyleSheet("font-size: 22px; font-weight: 700;")
        subtitle = QLabel("Cleanly configure appearance, project defaults, hardware performance, optional AI, shortcuts, and cache")
        subtitle.setStyleSheet("color: #8A909E; font-size: 13px;")
        hcol = QVBoxLayout()
        hcol.setSpacing(2)
        hcol.addWidget(title)
        hcol.addWidget(subtitle)
        header.addLayout(hcol)
        header.addStretch()
        root.addLayout(header)

        body = QHBoxLayout()
        body.setSpacing(20)

        self.sidebar = QListWidget()
        self.sidebar.setObjectName("SettingsSidebar")
        self.sidebar.setFixedWidth(260)
        self.sidebar.addItems([
            "Appearance & Theme",
            "Video & Resolution",
            "Playback & Performance",
            "AI Tools (Optional)",
            "Keyboard Shortcuts",
            "Storage & Cache",
        ])
        body.addWidget(self.sidebar)

        self.pages = QStackedWidget()
        self.pages.addWidget(self._wrap_card("Appearance & Theme", self._page_appearance()))
        self.pages.addWidget(self._wrap_card("Video & Resolution", self._page_video()))
        self.pages.addWidget(self._wrap_card("Playback & Performance", self._page_performance()))
        self.pages.addWidget(self._wrap_card("AI Tools (Optional — Kokoro, Piper & Whisper)", self._page_ai()))
        self.pages.addWidget(self._wrap_card("Keyboard Shortcuts & App Presets", self._page_shortcuts()))
        self.pages.addWidget(self._wrap_card("Storage & Cache", self._page_storage()))
        body.addWidget(self.pages, 1)

        self.sidebar.currentRowChanged.connect(self.pages.setCurrentIndex)
        root.addLayout(body, 1)

        footer = QHBoxLayout()
        footer.addStretch()
        btn_cancel = QPushButton("Cancel")
        btn_cancel.setMinimumHeight(38)
        btn_cancel.setMinimumWidth(110)
        btn_cancel.clicked.connect(self.reject)

        btn_save = QPushButton("Save && Apply")
        btn_save.setObjectName("PrimaryBtn")
        btn_save.setMinimumHeight(38)
        btn_save.setMinimumWidth(140)
        btn_save.clicked.connect(self._save_and_apply)

        footer.addWidget(btn_cancel)
        footer.addSpacing(8)
        footer.addWidget(btn_save)
        root.addLayout(footer)

    def _wrap_card(self, heading: str, inner: QWidget) -> QWidget:
        card = QFrame()
        card.setObjectName("SettingsCard")
        v = QVBoxLayout(card)
        v.setContentsMargins(28, 22, 28, 22)
        v.setSpacing(14)

        lbl = QLabel(heading)
        lbl.setStyleSheet("font-size: 18px; font-weight: 700;")
        v.addWidget(lbl)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(inner)
        v.addWidget(scroll, 1)
        return card

    def _section_label(self, text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setStyleSheet("color: #8A909E; font-size: 11px; font-weight: 700; text-transform: uppercase; padding-top: 8px;")
        return lbl

    # ------------------------------------------------------------------
    # TAB 0: APPEARANCE & THEME
    # ------------------------------------------------------------------
    def _page_appearance(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        form.setSpacing(14)

        form.addRow(self._section_label("Theme & Colors"))

        theme_row = QHBoxLayout()
        self.theme_combo = QComboBox()
        self.theme_combo.setMinimumHeight(34)
        for key, val in THEMES.items():
            self.theme_combo.addItem(val["label"], key)
        idx = self.theme_combo.findData(self.settings.data["theme"])
        if idx >= 0:
            self.theme_combo.setCurrentIndex(idx)
        btn_reset_theme = QPushButton("Reset to Default")
        btn_reset_theme.setMinimumHeight(34)
        btn_reset_theme.clicked.connect(self._reset_theme_defaults)
        theme_row.addWidget(self.theme_combo, 1)
        theme_row.addWidget(btn_reset_theme)
        form.addRow("Theme Preset:", theme_row)

        self.custom_bg = self.settings.data["custom_bg"]
        self.custom_panel = self.settings.data["custom_panel"]
        self.custom_accent = self.settings.data["custom_accent"]

        self.btn_bg = self._make_color_btn(self.custom_bg, "custom_bg")
        self.btn_panel = self._make_color_btn(self.custom_panel, "custom_panel")
        self.btn_accent = self._make_color_btn(self.custom_accent, "custom_accent")

        form.addRow("Custom Main Background:", self.btn_bg)
        form.addRow("Custom Panel Surface:", self.btn_panel)
        form.addRow("Custom Accent Color:", self.btn_accent)

        form.addRow(self._section_label("Workspace Layout"))

        self.font_scale_combo = QComboBox()
        self.font_scale_combo.setMinimumHeight(34)
        self.font_scale_combo.addItem("Small (12px)", "small")
        self.font_scale_combo.addItem("Normal (13px — Default)", "normal")
        self.font_scale_combo.addItem("Large (14px)", "large")
        fidx = self.font_scale_combo.findData(self.settings.data.get("ui_font_scale", "normal"))
        if fidx >= 0:
            self.font_scale_combo.setCurrentIndex(fidx)
        form.addRow("UI Font Size:", self.font_scale_combo)

        self.track_height_combo = QComboBox()
        self.track_height_combo.setMinimumHeight(34)
        self.track_height_combo.addItem("Compact (42px)", "compact")
        self.track_height_combo.addItem("Normal (54px — Default)", "normal")
        self.track_height_combo.addItem("Tall (68px)", "tall")
        tidx = self.track_height_combo.findData(self.settings.data.get("track_height_mode", "normal"))
        if tidx >= 0:
            self.track_height_combo.setCurrentIndex(tidx)
        form.addRow("Timeline Track Height:", self.track_height_combo)

        self.chk_show_ai_tab = QCheckBox("Show AI Tools tab in the left sidebar rail")
        self.chk_show_ai_tab.setChecked(bool(self.settings.data.get("show_ai_tab", True)))
        form.addRow(self.chk_show_ai_tab)
        return w

    def _reset_theme_defaults(self):
        idx = self.theme_combo.findData(CONFIG["DEFAULT_THEME"])
        if idx >= 0:
            self.theme_combo.setCurrentIndex(idx)
        self.custom_bg = "#111215"
        self.custom_panel = "#181A1F"
        self.custom_accent = "#E53935"
        for btn, hx in ((self.btn_bg, self.custom_bg), (self.btn_panel, self.custom_panel), (self.btn_accent, self.custom_accent)):
            btn.setText(hx)
            btn.setStyleSheet(f"background-color: {hx}; color: #FFFFFF; font-weight: 600;")

    def _make_color_btn(self, hex_val: str, attr_name: str) -> QPushButton:
        btn = QPushButton(hex_val)
        btn.setMinimumHeight(34)
        btn.setMaximumWidth(220)
        btn.setStyleSheet(f"background-color: {hex_val}; color: #FFFFFF; font-weight: 600;")

        def pick():
            color = QColorDialog.getColor(QColor(getattr(self, attr_name)), self)
            if color.isValid():
                hx = color.name()
                setattr(self, attr_name, hx)
                btn.setText(hx)
                btn.setStyleSheet(f"background-color: {hx}; color: #FFFFFF; font-weight: 600;")
                self.theme_combo.setCurrentIndex(self.theme_combo.findData("custom"))

        btn.clicked.connect(pick)
        return btn

    # ------------------------------------------------------------------
    # TAB 1: VIDEO & RESOLUTION
    # ------------------------------------------------------------------
    def _page_video(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        form.setSpacing(14)

        form.addRow(self._section_label("Project Canvas"))

        self.res_combo = QComboBox()
        self.res_combo.setMinimumHeight(34)
        for name in RESOLUTION_PRESETS:
            self.res_combo.addItem(name)
        self.res_combo.setCurrentText(self.settings.data["resolution_preset"])
        self.res_combo.currentTextChanged.connect(self._on_res_preset_changed)

        self.spin_w = QSpinBox()
        self.spin_w.setMinimumHeight(34)
        self.spin_w.setRange(320, 7680)
        self.spin_w.setValue(self.settings.data["width"])

        self.spin_h = QSpinBox()
        self.spin_h.setMinimumHeight(34)
        self.spin_h.setRange(240, 4320)
        self.spin_h.setValue(self.settings.data["height"])

        self.fps_combo = QComboBox()
        self.fps_combo.setMinimumHeight(34)
        for fps in [24, 30, 60]:
            self.fps_combo.addItem(f"{fps} FPS", fps)
        fidx = self.fps_combo.findData(self.settings.data["fps"])
        if fidx >= 0:
            self.fps_combo.setCurrentIndex(fidx)

        form.addRow("Resolution && Aspect Preset:", self.res_combo)
        form.addRow("Custom Width (px):", self.spin_w)
        form.addRow("Custom Height (px):", self.spin_h)
        form.addRow("Timeline Frame Rate:", self.fps_combo)

        form.addRow(self._section_label("Timeline Defaults"))

        self.spin_clip_dur = QDoubleSpinBox()
        self.spin_clip_dur.setMinimumHeight(34)
        self.spin_clip_dur.setRange(0.5, 60.0)
        self.spin_clip_dur.setSingleStep(0.5)
        self.spin_clip_dur.setDecimals(1)
        self.spin_clip_dur.setSuffix(" sec")
        self.spin_clip_dur.setValue(float(self.settings.data.get("default_clip_duration", 4.0)))
        form.addRow("Default Overlay / Text Duration:", self.spin_clip_dur)

        self.spin_trans_dur = QDoubleSpinBox()
        self.spin_trans_dur.setMinimumHeight(34)
        self.spin_trans_dur.setRange(0.1, 5.0)
        self.spin_trans_dur.setSingleStep(0.1)
        self.spin_trans_dur.setDecimals(2)
        self.spin_trans_dur.setSuffix(" sec")
        self.spin_trans_dur.setValue(float(self.settings.data.get("default_transition_duration", 0.6)))
        form.addRow("Default Transition Duration:", self.spin_trans_dur)
        return w

    def _on_res_preset_changed(self, text: str):
        if text in RESOLUTION_PRESETS and text != "Custom":
            w, h = RESOLUTION_PRESETS[text]
            self.spin_w.setValue(w)
            self.spin_h.setValue(h)

    # ------------------------------------------------------------------
    # TAB 2: PLAYBACK & PERFORMANCE
    # ------------------------------------------------------------------
    def _page_performance(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        form.setSpacing(14)

        form.addRow(self._section_label("Preview Engine"))

        mpv_status = "Detected (libmpv OpenGL ready)" if is_mpv_available() else "Not found (install: sudo dnf install mpv-libs && pip install python-mpv)"
        lbl_mpv = QLabel(mpv_status)
        lbl_mpv.setStyleSheet("color: #10B981; font-weight: 600;" if is_mpv_available() else "color: #F59E0B; font-weight: 600;")
        form.addRow("libmpv Engine Status:", lbl_mpv)

        self.backend_combo = QComboBox()
        self.backend_combo.setMinimumHeight(34)
        self.backend_combo.addItem("libmpv Hardware OpenGL (Recommended)", "mpv")
        self.backend_combo.addItem("FFmpeg Frame Fallback", "ffmpeg")
        bidx = self.backend_combo.findData(self.settings.data.get("playback_backend", "mpv"))
        if bidx >= 0:
            self.backend_combo.setCurrentIndex(bidx)
        form.addRow("Preview Playback Backend:", self.backend_combo)

        self.hwdec_combo = QComboBox()
        self.hwdec_combo.setMinimumHeight(34)
        self.hwdec_combo.addItems(["auto-copy", "vaapi-copy", "auto", "no"])
        self.hwdec_combo.setCurrentText(self.settings.data.get("mpv_hwdec", "auto-copy"))
        form.addRow("libmpv Hardware Decode:", self.hwdec_combo)

        self.preview_q_combo = QComboBox()
        self.preview_q_combo.setMinimumHeight(34)
        self.preview_q_combo.addItem("Full Resolution (100%)", 1.0)
        self.preview_q_combo.addItem("Half Resolution (1/2)", 0.5)
        self.preview_q_combo.addItem("Quarter Resolution (1/4)", 0.25)
        pq_idx = self.preview_q_combo.findData(float(self.settings.data.get("preview_quality", 1.0)))
        if pq_idx >= 0:
            self.preview_q_combo.setCurrentIndex(pq_idx)
        form.addRow("Default Preview Quality:", self.preview_q_combo)

        form.addRow(self._section_label("Proxies & Timeline Behavior"))

        self.chk_auto_split = QCheckBox("Auto-split video && audio onto separate tracks when adding clips")
        self.chk_auto_split.setChecked(self.settings.data.get("auto_split_audio", True))
        form.addRow(self.chk_auto_split)

        self.chk_bin_dblclick = QCheckBox("Double-click Media Bin item to add to timeline (Off = drag to timeline)")
        self.chk_bin_dblclick.setChecked(bool(self.settings.data.get("media_bin_double_click_to_timeline", False)))
        form.addRow(self.chk_bin_dblclick)

        self.chk_proxy = QCheckBox("Auto-generate low-res Proxy Clips on import (recommended for 8 GB RAM)")
        self.chk_proxy.setChecked(self.settings.data["enable_proxies"])
        form.addRow(self.chk_proxy)

        self.proxy_scale_combo = QComboBox()
        self.proxy_scale_combo.setMinimumHeight(34)
        self.proxy_scale_combo.addItem("360p (Fastest / Lowest RAM)", 360)
        self.proxy_scale_combo.addItem("540p (Balanced)", 540)
        self.proxy_scale_combo.addItem("640p Height (Default)", 640)
        self.proxy_scale_combo.addItem("720p (Sharper Preview)", 720)
        ps_idx = self.proxy_scale_combo.findData(int(self.settings.data.get("proxy_scale", 640)))
        if ps_idx >= 0:
            self.proxy_scale_combo.setCurrentIndex(ps_idx)
        form.addRow("Proxy Resolution:", self.proxy_scale_combo)

        form.addRow(self._section_label("Hardware Export & Recovery"))

        self.chk_vaapi = QCheckBox("Enable Hardware Video Encoding (VAAPI / NVENC with Software Fallback)")
        self.chk_vaapi.setChecked(self.settings.data["use_vaapi"])
        form.addRow(self.chk_vaapi)

        try:
            from gpu_compositor import MODERNGL_AVAILABLE as _MGL_OK
        except Exception:
            _MGL_OK = False
        _gpu_suffix = " (ModernGL ready)" if _MGL_OK else " (install moderngl to enable)"
        self.chk_gpu_compositor = QCheckBox(
            f"Enable GPU Shader Compositor for multi-FX Preview && Export{_gpu_suffix}"
        )
        self.chk_gpu_compositor.setChecked(bool(self.settings.data.get("use_gpu_compositor", True)))
        form.addRow(self.chk_gpu_compositor)

        self.encoder_combo = QComboBox()
        self.encoder_combo.setMinimumHeight(34)
        self.encoder_combo.addItem("Auto (Best Available: VAAPI -> NVENC -> libx264)", "auto")
        self.encoder_combo.addItem("Intel / AMD VAAPI (h264_vaapi)", "vaapi")
        self.encoder_combo.addItem("NVIDIA NVENC (h264_nvenc)", "nvenc")
        self.encoder_combo.addItem("Software CPU (libx264)", "libx264")
        eidx = self.encoder_combo.findData(self.settings.data.get("video_encoder", "auto"))
        if eidx >= 0:
            self.encoder_combo.setCurrentIndex(eidx)

        self.vaapi_dev = QComboBox()
        self.vaapi_dev.setEditable(True)
        self.vaapi_dev.setMinimumHeight(34)
        detected_nodes = detect_vaapi_devices()
        cur_dev = self.settings.data.get("vaapi_device", get_default_vaapi_device())
        for node in detected_nodes:
            self.vaapi_dev.addItem(node)
        if cur_dev and self.vaapi_dev.findText(cur_dev) < 0:
            self.vaapi_dev.addItem(cur_dev)
        self.vaapi_dev.setCurrentText(cur_dev or get_default_vaapi_device())

        self.autosave_spin = QSpinBox()
        self.autosave_spin.setMinimumHeight(34)
        self.autosave_spin.setRange(15, 600)
        self.autosave_spin.setSuffix(" sec")
        self.autosave_spin.setValue(self.settings.data["autosave_interval_sec"])

        self.undo_limit_spin = QSpinBox()
        self.undo_limit_spin.setMinimumHeight(34)
        self.undo_limit_spin.setRange(10, 200)
        self.undo_limit_spin.setSuffix(" steps")
        self.undo_limit_spin.setValue(int(self.settings.data.get("undo_limit", 40)))

        form.addRow("Video Encoder:", self.encoder_combo)
        form.addRow("VAAPI Render Device:", self.vaapi_dev)
        form.addRow("Auto-Save Crash Recovery:", self.autosave_spin)
        form.addRow("Undo History Limit:", self.undo_limit_spin)
        return w

    # ------------------------------------------------------------------
    # TAB 3: AI TOOLS (OPTIONAL)
    # ------------------------------------------------------------------
    def _page_ai(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setSpacing(14)

        note = QLabel(
            "AI tools are completely optional. SliCut runs normally without Kokoro, Piper, or Faster-Whisper, "
            "and manual .SRT subtitle import is always available. Kokoro requires system 'espeak-ng'."
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: #8A909E; font-size: 12px;")
        v.addWidget(note)

        status_card = QFrame()
        status_card.setObjectName("Panel")
        sl = QVBoxLayout(status_card)
        sl.setContentsMargins(16, 14, 16, 14)
        sl.setSpacing(10)

        hdr = QHBoxLayout()
        hdr.addWidget(QLabel("Offline AI Components"))
        btn_rescan = QPushButton("Re-Scan")
        btn_rescan.clicked.connect(self._refresh_ai_status)
        hdr.addStretch()
        hdr.addWidget(btn_rescan)
        sl.addLayout(hdr)

        rk1 = QHBoxLayout()
        rk1.addWidget(QLabel("Kokoro TTS Engine (Natural Offline Voiceover):"), 1)
        self.lbl_kokoro_badge = QLabel("Checking...")
        self.btn_install_kokoro = QPushButton("Install Kokoro TTS")
        self.btn_install_kokoro.setObjectName("PrimaryBtn")
        self.btn_install_kokoro.clicked.connect(lambda: self._install_pkg(["kokoro-onnx", "soundfile"], "Kokoro TTS"))
        rk1.addWidget(self.lbl_kokoro_badge)
        rk1.addWidget(self.btn_install_kokoro)
        sl.addLayout(rk1)

        rk2 = QHBoxLayout()
        rk2.addWidget(QLabel("Kokoro Voice Models (kokoro-v1.0.onnx + voices-v1.0.bin):"), 1)
        self.lbl_kokoro_model_badge = QLabel("Checking...")
        self.btn_dl_kokoro_models = QPushButton("Download Models (~350 MB)")
        self.btn_dl_kokoro_models.clicked.connect(self._download_kokoro_models)
        rk2.addWidget(self.lbl_kokoro_model_badge)
        rk2.addWidget(self.btn_dl_kokoro_models)
        sl.addLayout(rk2)

        r1 = QHBoxLayout()
        r1.addWidget(QLabel("Piper TTS Engine (Optional Lightweight Voiceover):"), 1)
        self.lbl_piper_badge = QLabel("Checking...")
        self.btn_install_piper = QPushButton("Install Piper TTS")
        self.btn_install_piper.setObjectName("PrimaryBtn")
        self.btn_install_piper.clicked.connect(lambda: self._install_pkg(["piper-tts"], "Piper TTS"))
        r1.addWidget(self.lbl_piper_badge)
        r1.addWidget(self.btn_install_piper)
        sl.addLayout(r1)

        r2 = QHBoxLayout()
        r2.addWidget(QLabel("Piper Voice Model (.onnx):"), 1)
        self.lbl_model_badge = QLabel("Checking...")
        self.voice_dl_combo = QComboBox()
        self.voice_dl_combo.addItems(PIPER_VOICE_PRESETS)
        self.btn_dl_voice = QPushButton("Download Voice")
        self.btn_dl_voice.clicked.connect(self._download_piper_voice)
        r2.addWidget(self.lbl_model_badge)
        r2.addWidget(self.voice_dl_combo)
        r2.addWidget(self.btn_dl_voice)
        sl.addLayout(r2)

        r3 = QHBoxLayout()
        r3.addWidget(QLabel("Offline Whisper STT (Optional Auto-Captions):"), 1)
        self.lbl_whisper_badge = QLabel("Checking...")
        self.btn_install_whisper = QPushButton("Install Faster-Whisper")
        self.btn_install_whisper.setObjectName("PrimaryBtn")
        self.btn_install_whisper.clicked.connect(lambda: self._install_pkg(["faster-whisper", "av"], "Faster-Whisper"))
        r3.addWidget(self.lbl_whisper_badge)
        r3.addWidget(self.btn_install_whisper)
        sl.addLayout(r3)

        v.addWidget(status_card)

        form = QFormLayout()
        form.setSpacing(12)

        kokoro_row = QHBoxLayout()
        self.kokoro_dir_edit = QLineEdit(self.settings.data.get("kokoro_model_dir", CONFIG["KOKORO_MODEL_DIR"]))
        self.kokoro_dir_edit.setMinimumHeight(34)
        self.kokoro_dir_edit.textChanged.connect(lambda _: self._refresh_ai_status())
        btn_browse_kokoro = QPushButton("Browse Folder...")
        btn_browse_kokoro.setMinimumHeight(34)
        btn_browse_kokoro.clicked.connect(self._browse_kokoro_dir)
        kokoro_row.addWidget(self.kokoro_dir_edit, 1)
        kokoro_row.addWidget(btn_browse_kokoro)

        bin_row = QHBoxLayout()
        self.piper_bin = QLineEdit(self.settings.data["piper_bin"])
        self.piper_bin.setMinimumHeight(34)
        self.piper_bin.textChanged.connect(lambda _: self._refresh_ai_status())
        btn_browse_bin = QPushButton("Browse...")
        btn_browse_bin.setMinimumHeight(34)
        btn_browse_bin.clicked.connect(self._browse_piper_bin)
        btn_reset_ai = QPushButton("Reset Paths")
        btn_reset_ai.setMinimumHeight(34)
        btn_reset_ai.clicked.connect(self._reset_ai_paths)
        bin_row.addWidget(self.piper_bin, 1)
        bin_row.addWidget(btn_browse_bin)
        bin_row.addWidget(btn_reset_ai)

        model_row = QHBoxLayout()
        self.piper_model = QLineEdit(self.settings.data["piper_model"])
        self.piper_model.setMinimumHeight(34)
        self.piper_model.textChanged.connect(lambda _: self._refresh_ai_status())
        btn_browse = QPushButton("Browse .onnx")
        btn_browse.setMinimumHeight(34)
        btn_browse.clicked.connect(self._browse_piper_model)
        model_row.addWidget(self.piper_model, 1)
        model_row.addWidget(btn_browse)

        self.whisper_combo = QComboBox()
        self.whisper_combo.setMinimumHeight(34)
        self.whisper_combo.addItems(["tiny.en", "base.en", "small.en", "medium.en"])
        self.whisper_combo.setCurrentText(self.settings.data["whisper_model"])

        form.addRow("Kokoro Model Folder:", kokoro_row)
        form.addRow("Piper TTS Executable:", bin_row)
        form.addRow("Active Piper Model (.onnx):", model_row)
        form.addRow("Offline Whisper STT Model:", self.whisper_combo)
        v.addLayout(form)

        self.ai_log = QTextEdit()
        self.ai_log.setReadOnly(True)
        self.ai_log.setMaximumHeight(130)
        self.ai_log.setPlaceholderText("Installer progress & download logs will appear here when running an install...")
        v.addWidget(self.ai_log)
        v.addStretch()
        return w

    def _reset_ai_paths(self):
        self.kokoro_dir_edit.setText(CONFIG["KOKORO_MODEL_DIR"])
        self.piper_bin.setText(CONFIG["DEFAULT_PIPER_BIN"])
        self.piper_model.setText(CONFIG["DEFAULT_PIPER_MODEL"])
        self._refresh_ai_status()

    def _browse_kokoro_dir(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Kokoro Models Folder", self.kokoro_dir_edit.text())
        if folder:
            self.kokoro_dir_edit.setText(folder)

    def _browse_piper_bin(self):
        path, _ = QFileDialog.getOpenFileName(self, "Select Piper Executable", "", "All Files (*)")
        if path:
            self.piper_bin.setText(path)

    def _set_badge(self, lbl: QLabel, ok: bool, ok_text: str = "Installed", bad_text: str = "Not Installed (Optional)"):
        if ok:
            lbl.setText(ok_text)
            lbl.setStyleSheet("color: #10B981; font-weight: 700; padding: 2px 8px;")
        else:
            lbl.setText(bad_text)
            lbl.setStyleSheet("color: #8A909E; font-weight: 600; padding: 2px 8px;")

    def _refresh_ai_status(self):
        probe_data = dict(self.settings.data)
        probe_data["kokoro_model_dir"] = self.kokoro_dir_edit.text().strip() or CONFIG["KOKORO_MODEL_DIR"]
        probe_data["piper_bin"] = self.piper_bin.text().strip()
        probe_data["piper_model"] = self.piper_model.text().strip()
        env = check_ai_environment(probe_data)

        self._set_badge(self.lbl_kokoro_badge, env.get("kokoro_installed", False))
        self.btn_install_kokoro.setVisible(not env.get("kokoro_installed", False))
        self._set_badge(self.lbl_kokoro_model_badge, env.get("kokoro_model_ready", False), "Ready", "Not Downloaded")
        self.btn_dl_kokoro_models.setVisible(not env.get("kokoro_model_ready", False))

        self._set_badge(self.lbl_piper_badge, env["piper_installed"])
        self.btn_install_piper.setVisible(not env["piper_installed"])
        self._set_badge(self.lbl_model_badge, env["piper_model_ready"], "Ready", "Not Downloaded")
        self._set_badge(self.lbl_whisper_badge, env["whisper_installed"])
        self.btn_install_whisper.setVisible(not env["whisper_installed"])

    def _set_ai_buttons_enabled(self, enabled: bool):
        self.btn_install_kokoro.setEnabled(enabled)
        self.btn_dl_kokoro_models.setEnabled(enabled)
        self.btn_install_piper.setEnabled(enabled)
        self.btn_install_whisper.setEnabled(enabled)
        self.btn_dl_voice.setEnabled(enabled)

    def _install_pkg(self, pkgs: list[str], label: str):
        if self._install_worker and self._install_worker.isRunning():
            return
        pinned = resolve_pinned_packages(pkgs)
        reply = QMessageBox.question(
            self,
            f"Install {label}?",
            f"SliCut will run pip inside its Python environment to install:\n\n"
            f"  pip install --upgrade {' '.join(pinned)}\n\n"
            f"This downloads packages from PyPI over the internet. Continue?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return
        self.ai_log.clear()
        self.ai_log.append(f"Installing {label} ({', '.join(pinned)}) into SliCut's Python environment...")
        self._set_ai_buttons_enabled(False)

        self._install_worker = PackageInstallWorker(pinned, label)
        self._install_worker.log_line.connect(self.ai_log.append)
        self._install_worker.finished_ok.connect(self._on_install_done)
        self._install_worker.failed.connect(self._on_install_done)
        self._install_worker.start()

    def _download_piper_voice(self):
        if self._install_worker and self._install_worker.isRunning():
            return
        voice = self.voice_dl_combo.currentText()
        self.ai_log.clear()
        self._set_ai_buttons_enabled(False)
        self._install_worker = PiperVoiceDownloadWorker(voice, CONFIG["VOICES_DIR"])
        self._install_worker.log_line.connect(self.ai_log.append)
        self._install_worker.finished_model.connect(self._on_voice_downloaded)
        self._install_worker.failed.connect(self._on_install_done)
        self._install_worker.start()

    def _download_kokoro_models(self):
        if self._install_worker and self._install_worker.isRunning():
            return
        target_dir = self.kokoro_dir_edit.text().strip() or CONFIG["KOKORO_MODEL_DIR"]
        reply = QMessageBox.question(
            self,
            "Download Kokoro Voice Models?",
            f"SliCut will download kokoro-v1.0.onnx and voices-v1.0.bin (~350 MB total) into:\n\n"
            f"  {target_dir}\n\nContinue?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if reply != QMessageBox.Yes:
            return
        self.ai_log.clear()
        self.ai_log.append(f"Downloading Kokoro models to {target_dir}...")
        self._set_ai_buttons_enabled(False)
        self._install_worker = KokoroModelDownloadWorker(target_dir)
        self._install_worker.log_line.connect(self.ai_log.append)
        self._install_worker.finished_dir.connect(self._on_kokoro_models_downloaded)
        self._install_worker.failed.connect(self._on_install_done)
        self._install_worker.start()

    def _on_kokoro_models_downloaded(self, model_dir: str):
        self.kokoro_dir_edit.setText(model_dir)
        self._on_install_done(f"Kokoro models ready in {model_dir}")

    def _on_voice_downloaded(self, model_path: str):
        self.piper_model.setText(model_path)
        self.ai_log.append(f"Voice ready: {model_path}")
        self._on_install_done("Done.")

    def _on_install_done(self, msg: str):
        self.ai_log.append(msg)
        self._set_ai_buttons_enabled(True)
        self._refresh_ai_status()

    def _browse_piper_model(self):
        path, _ = QFileDialog.getOpenFileName(self, "Select Piper ONNX Voice Model", "", "ONNX Models (*.onnx)")
        if path:
            self.piper_model.setText(path)

    # ------------------------------------------------------------------
    # TAB 4: KEYBOARD SHORTCUTS (SEARCHABLE + UNBOUND POWER ACTIONS)
    # ------------------------------------------------------------------
    def _page_shortcuts(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setSpacing(12)

        top = QHBoxLayout()
        top.addWidget(QLabel("Editor Preset:"))
        self.sc_preset_combo = QComboBox()
        self.sc_preset_combo.setMinimumHeight(34)
        self.sc_preset_combo.addItems(list(SHORTCUT_PRESETS.keys()))
        self.sc_preset_combo.setCurrentText(self.settings.data.get("shortcut_preset", "SliCut Default"))
        btn_load = QPushButton("Apply Preset")
        btn_load.setObjectName("PrimaryBtn")
        btn_load.setMinimumHeight(34)
        btn_load.clicked.connect(self._apply_shortcut_preset)
        top.addWidget(self.sc_preset_combo, 1)
        top.addWidget(btn_load)
        v.addLayout(top)

        filter_row = QHBoxLayout()
        self.sc_search = QLineEdit()
        self.sc_search.setMinimumHeight(34)
        self.sc_search.setPlaceholderText("Search actions (e.g., marker, proxy, split, track)...")
        self.sc_search.setClearButtonEnabled(True)
        self.sc_search.textChanged.connect(self._filter_shortcuts)

        self.sc_filter_combo = QComboBox()
        self.sc_filter_combo.setMinimumHeight(34)
        self.sc_filter_combo.addItem("All Actions", "all")
        self.sc_filter_combo.addItem("Bound Only", "bound")
        self.sc_filter_combo.addItem("Unbound Only", "unbound")
        self.sc_filter_combo.currentIndexChanged.connect(self._filter_shortcuts)

        filter_row.addWidget(self.sc_search, 1)
        filter_row.addWidget(self.sc_filter_combo)
        v.addLayout(filter_row)

        hint = QLabel("Core actions are pre-bound. Advanced actions are left unbound by default — click any box to assign a key, or click × to clear.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #8A909E; font-size: 12px;")
        v.addWidget(hint)

        rows_wrap = QVBoxLayout()
        rows_wrap.setSpacing(6)
        cur_map = self.settings.data.get("shortcuts", SHORTCUT_PRESETS["SliCut Default"])
        self._shortcut_edits.clear()
        self._shortcut_rows.clear()

        for act_id, label in SHORTCUT_ACTIONS:
            row_w = QWidget()
            rl = QHBoxLayout(row_w)
            rl.setContentsMargins(2, 2, 2, 2)
            rl.setSpacing(8)

            lbl = QLabel(label)
            lbl.setMinimumWidth(240)
            edit = QKeySequenceEdit(QKeySequence(cur_map.get(act_id, "")))
            if hasattr(edit, "setClearButtonEnabled"):
                edit.setClearButtonEnabled(True)
            edit.setMaximumWidth(210)
            edit.setMinimumHeight(30)

            btn_clr = QPushButton("×")
            btn_clr.setToolTip(f"Clear shortcut for {label}")
            btn_clr.setFixedSize(28, 28)
            btn_clr.clicked.connect(lambda _=False, e=edit: (e.clear(), self._filter_shortcuts()))

            rl.addWidget(lbl, 1)
            rl.addWidget(edit)
            rl.addWidget(btn_clr)

            self._shortcut_edits[act_id] = edit
            self._shortcut_rows.append((act_id, label.lower(), row_w))
            rows_wrap.addWidget(row_w)

        v.addLayout(rows_wrap)
        v.addStretch()
        return w

    def _filter_shortcuts(self):
        q = self.sc_search.text().strip().lower()
        mode = self.sc_filter_combo.currentData() or "all"
        for act_id, label_l, row_w in self._shortcut_rows:
            seq = self._shortcut_edits[act_id].keySequence().toString().strip()
            match_text = (not q) or (q in label_l) or (q in act_id.lower()) or (q in seq.lower())
            if mode == "bound":
                match_mode = bool(seq)
            elif mode == "unbound":
                match_mode = not bool(seq)
            else:
                match_mode = True
            row_w.setVisible(match_text and match_mode)

    def _apply_shortcut_preset(self):
        name = self.sc_preset_combo.currentText()
        preset = SHORTCUT_PRESETS.get(name, SHORTCUT_PRESETS["SliCut Default"])
        for act_id, edit in self._shortcut_edits.items():
            edit.setKeySequence(QKeySequence(preset.get(act_id, "")))
        self._filter_shortcuts()

    # ------------------------------------------------------------------
    # TAB 5: STORAGE & CACHE
    # ------------------------------------------------------------------
    def _page_storage(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setSpacing(14)

        form = QFormLayout()
        form.setSpacing(12)
        dl_row = QHBoxLayout()
        self.downloads_dir_edit = QLineEdit(self.settings.data.get("downloads_dir", CONFIG["DOWNLOADS_DIR"]))
        self.downloads_dir_edit.setMinimumHeight(34)
        btn_dl_dir = QPushButton("Browse...")
        btn_dl_dir.setMinimumHeight(34)
        btn_dl_dir.clicked.connect(self._browse_downloads_dir)
        dl_row.addWidget(self.downloads_dir_edit, 1)
        dl_row.addWidget(btn_dl_dir)
        form.addRow("Web Downloads Folder:", dl_row)
        v.addLayout(form)

        cache_card = QFrame()
        cache_card.setObjectName("Panel")
        cl = QVBoxLayout(cache_card)
        cl.setContentsMargins(16, 14, 16, 14)
        cl.setSpacing(10)

        chdr = QHBoxLayout()
        chdr.addWidget(QLabel("Disk Cache Cleanup"))
        btn_ref = QPushButton("Refresh Sizes")
        btn_ref.clicked.connect(self._refresh_cache_stats)
        chdr.addStretch()
        chdr.addWidget(btn_ref)
        cl.addLayout(chdr)

        r_px = QHBoxLayout()
        self.lbl_proxy_cache = QLabel("Proxy Clips Cache: ...")
        btn_clr_px = QPushButton("Clear Proxies")
        btn_clr_px.clicked.connect(lambda: self._clear_cache("proxies", "Proxy Clips"))
        r_px.addWidget(self.lbl_proxy_cache, 1)
        r_px.addWidget(btn_clr_px)
        cl.addLayout(r_px)

        r_gen = QHBoxLayout()
        self.lbl_gen_cache = QLabel("Generated Media Cache (Reversed / SFX / Freeze): ...")
        btn_clr_gen = QPushButton("Clear Generated")
        btn_clr_gen.clicked.connect(lambda: self._clear_cache("generated", "Generated Media"))
        r_gen.addWidget(self.lbl_gen_cache, 1)
        r_gen.addWidget(btn_clr_gen)
        cl.addLayout(r_gen)

        self.lbl_total_cache = QLabel("")
        self.lbl_total_cache.setStyleSheet("color: #8A909E; font-size: 12px;")
        cl.addWidget(self.lbl_total_cache)

        v.addWidget(cache_card)
        v.addStretch()
        return w

    def _browse_downloads_dir(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Downloads Folder", self.downloads_dir_edit.text())
        if folder:
            self.downloads_dir_edit.setText(folder)

    def _refresh_cache_stats(self):
        stats = get_cache_stats()
        self.lbl_proxy_cache.setText(
            f"Proxy Clips Cache: {_fmt_bytes(stats['proxies_bytes'])} ({stats['proxies_files']} files)"
        )
        self.lbl_gen_cache.setText(
            f"Generated Media Cache: {_fmt_bytes(stats['generated_bytes'])} ({stats['generated_files']} files)"
        )
        self.lbl_total_cache.setText(
            f"Total Cache Footprint: {_fmt_bytes(stats['total_bytes'])} across {stats['total_files']} files. "
            "Clearing cache never deletes your original source videos or saved projects."
        )

    def _clear_cache(self, key: str, label: str):
        reply = QMessageBox.question(
            self,
            f"Clear {label} Cache",
            f"Delete all cached files in {label}? Original media and project files will not be touched.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return
        removed = clear_cache_dir(key)
        self._refresh_cache_stats()
        QMessageBox.information(self, "Cache Cleared", f"Removed {removed} cached file(s) from {label}.")

    # ------------------------------------------------------------------
    # SAVE & APPLY
    # ------------------------------------------------------------------
    def _save_and_apply(self):
        new_sc = {}
        seen_keys: dict[str, str] = {}
        conflicts: list[str] = []
        label_map = dict(SHORTCUT_ACTIONS)
        for act_id, edit in self._shortcut_edits.items():
            seq = edit.keySequence().toString().strip()
            new_sc[act_id] = seq
            if seq:
                norm = seq.lower()
                if norm in seen_keys:
                    conflicts.append(f"'{seq}': {label_map.get(seen_keys[norm], seen_keys[norm])} & {label_map.get(act_id, act_id)}")
                else:
                    seen_keys[norm] = act_id
        if conflicts:
            QMessageBox.warning(
                self,
                "Shortcut Conflict",
                "Duplicate keyboard shortcuts detected (ambiguous shortcuts will not fire in Qt):\n\n"
                + "\n".join(conflicts)
                + "\n\nPlease assign unique keys before saving.",
            )
            self.sidebar.setCurrentRow(self.TAB_SHORTCUTS)
            return

        self.settings.data.update({
            "theme": self.theme_combo.currentData(),
            "custom_bg": self.custom_bg,
            "custom_panel": self.custom_panel,
            "custom_accent": self.custom_accent,
            "ui_font_scale": self.font_scale_combo.currentData() or "normal",
            "track_height_mode": self.track_height_combo.currentData() or "normal",
            "show_ai_tab": self.chk_show_ai_tab.isChecked(),
            "resolution_preset": self.res_combo.currentText(),
            "width": self.spin_w.value(),
            "height": self.spin_h.value(),
            "fps": self.fps_combo.currentData(),
            "default_clip_duration": round(float(self.spin_clip_dur.value()), 2),
            "default_transition_duration": round(float(self.spin_trans_dur.value()), 2),
            "playback_backend": self.backend_combo.currentData(),
            "mpv_hwdec": self.hwdec_combo.currentText(),
            "preview_quality": float(self.preview_q_combo.currentData() or 1.0),
            "auto_split_audio": self.chk_auto_split.isChecked(),
            "media_bin_double_click_to_timeline": self.chk_bin_dblclick.isChecked(),
            "enable_proxies": self.chk_proxy.isChecked(),
            "proxy_scale": int(self.proxy_scale_combo.currentData() or 640),
            "use_vaapi": self.chk_vaapi.isChecked(),
            "use_gpu_compositor": self.chk_gpu_compositor.isChecked(),
            "video_encoder": self.encoder_combo.currentData() or "auto",
            "vaapi_device": self.vaapi_dev.currentText().strip() or get_default_vaapi_device(),
            "autosave_interval_sec": self.autosave_spin.value(),
            "undo_limit": int(self.undo_limit_spin.value()),
            "downloads_dir": self.downloads_dir_edit.text().strip() or CONFIG["DOWNLOADS_DIR"],
            "kokoro_model_dir": self.kokoro_dir_edit.text().strip() or CONFIG["KOKORO_MODEL_DIR"],
            "piper_bin": self.piper_bin.text().strip(),
            "piper_model": self.piper_model.text().strip(),
            "whisper_model": self.whisper_combo.currentText(),
            "shortcut_preset": self.sc_preset_combo.currentText(),
            "shortcuts": new_sc,
        })
        self.settings.save()
        self.on_apply()
        self.accept()
