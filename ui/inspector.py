# slicut/ui/inspector.py
from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QComboBox, QDoubleSpinBox, QFileDialog, QFrame,
    QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QPushButton,
    QScrollArea, QSlider, QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)
from chroma_key import CHROMA_DEFAULTS
from icons import get_icon
from keyframes import EASING_MODES, evaluate_property, set_keyframe
from compositor import BLEND_MODES, eval_fx_param
from exporter import FFMPEG_SAFE_NATIVE_FX_IDS
from fx_library import MPV_NATIVE_FX_IDS

from text_presets import TEXT_ANIMATIONS, extract_text_preset_from_clip
from transitions_library import TRANSITION_NAMES
from ui.graph_editor import BezierGraphEditor
from ui.rigging import add_bone_joint, build_default_puppet, delete_bone_joint, keyframe_bone_pose, reset_bone_pose


_HEAVY_CPU_FX_IDS = {"vignette", "velocity_vignette", "letterbox", "pillarbox", "film_grain", "crt_tv", "gaussian_blur", "dir_blur", "motion_blur"}


def describe_fx_stack_performance(fx_stack: list[dict] | None) -> str:
    """Returns a concise UI warning when an active Video FX stack forces CPU/Python export or may lag preview."""
    enabled = [fx for fx in (fx_stack or []) if fx and fx.get("enabled", True)]
    if not enabled:
        return ""
    ids = [str(fx.get("id", "")) for fx in enabled]
    py_only = [fid for fid in ids if fid not in FFMPEG_SAFE_NATIVE_FX_IDS]
    non_mpv = [fid for fid in ids if fid not in MPV_NATIVE_FX_IDS]
    heavy_cpu = [fid for fid in ids if fid in _HEAVY_CPU_FX_IDS]

    parts = []
    if py_only:
        parts.append(f"Python compositor export ({', '.join(py_only)}) — slower render.")
    elif not (len(ids) == 1 and ids[0] == "sharpen"):
        parts.append(f"CPU FFmpeg filter export ({', '.join(ids)}) — bypasses zero-copy GPU VRAM.")

    if non_mpv or len(ids) >= 2 or heavy_cpu:
        parts.append("Tip: set Preview to 1/2 or 1/4 if playback lags.")
    return " ".join(parts)


class NoWheelFilter(QObject):
    """Prevents sliders, comboboxes, and spinboxes from hijacking scroll-wheel events."""
    def eventFilter(self, obj, event):
        if event.type() == QEvent.Wheel:
            event.ignore()
            return True
        return super().eventFilter(obj, event)


class InspectorPanel(QWidget):
    clip_updated = Signal()
    request_detach_audio = Signal(object)
    request_save_clip = Signal(object)
    request_eyedropper = Signal(bool)
    request_jump_playhead = Signal(float)
    request_speed_ramp = Signal(str)
    request_reverse_toggle = Signal(object, bool)
    custom_text_saved = Signal(dict)
    apply_style_to_all_captions = Signal(object)
    audio_params_changed = Signal()
    preview_repaint_only = Signal()
    visual_fx_changed = Signal()
    interactive_drag_changed = Signal(bool)
    marker_style_changed = Signal(str, int, float)
    draw_mode_toggled = Signal(bool)
    rig_edit_mode_toggled = Signal(bool)

    def __init__(self, settings_mgr, timeline_canvas, color_grading_panel, parent=None):
        super().__init__(parent)
        self.settings = settings_mgr
        self.timeline = timeline_canvas
        self.color_grading = color_grading_panel
        self.current_clip = None
        self._building = False
        self._wheel_guard = NoWheelFilter(self)
        self._marker_color = "#FF1E1E"
        self._eyedropper_fx_idx = -1
        self.auto_key = False

        # Debounce timers for right-dock sliders -> zero UI lag & no redundant A/V seeks
        self._fx_debounce = QTimer(self)
        self._fx_debounce.setSingleShot(True)
        self._fx_debounce.setInterval(35)
        self._fx_debounce.timeout.connect(self.visual_fx_changed.emit)
        self._audio_debounce = QTimer(self)
        self._audio_debounce.setSingleShot(True)
        self._audio_debounce.setInterval(25)
        self._audio_debounce.timeout.connect(self.audio_params_changed.emit)
        self._transform_debounce = QTimer(self)
        self._transform_debounce.setSingleShot(True)
        self._transform_debounce.setInterval(16)
        self._transform_debounce.timeout.connect(self.preview_repaint_only.emit)
        self._speed_debounce = QTimer(self)
        self._speed_debounce.setSingleShot(True)
        self._speed_debounce.setInterval(45)
        self._speed_debounce.timeout.connect(self.clip_updated.emit)

        self._build_ui()

    def _protect(self, widget):
        widget.setFocusPolicy(Qt.StrongFocus)
        widget.installEventFilter(self._wheel_guard)
        return widget

    def _bind_interactive_slider(self, slider: QSlider) -> QSlider:
        slider.sliderPressed.connect(lambda: self.interactive_drag_changed.emit(True))
        slider.sliderReleased.connect(lambda: self.interactive_drag_changed.emit(False))
        return slider

    def _wrap_scroll(self, inner: QWidget) -> QScrollArea:
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setWidget(inner)
        return sc

    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        hdr_frame = QFrame()
        hdr_frame.setObjectName("TopBar")
        hl = QHBoxLayout(hdr_frame)
        hl.setContentsMargins(12, 8, 12, 8)
        self.lbl_title = QLabel("No Clip Selected")
        self.lbl_title.setStyleSheet("font-weight: 700; font-size: 13px;")
        self.lbl_type_pill = QLabel("")
        self.lbl_type_pill.setStyleSheet("color: #8A909E; font-size: 10px; font-weight: 700;")
        hl.addWidget(self.lbl_title, 1)
        hl.addWidget(self.lbl_type_pill)
        outer.addWidget(hdr_frame)

        self.tabs = QTabWidget()
        self.tabs.setObjectName("InspectorTabs")
        self.tabs.addTab(self._wrap_scroll(self._build_basic_tab()), "Basic")
        self.tabs.addTab(self._wrap_scroll(self._build_speed_tab()), "Speed")
        self.tabs.addTab(self._wrap_scroll(self._build_audio_tab()), "Audio")
        self.tabs.addTab(self._wrap_scroll(self._build_fx_tab()), "FX")
        self.tabs.addTab(self._wrap_scroll(self._build_trans_tab()), "Trans")
        self.tabs.addTab(self.color_grading, "Color")
        outer.addWidget(self.tabs, 1)

        self.set_clip(None)

    # ------------------------------------------------------------------------
    # TAB 1: BASIC
    # ------------------------------------------------------------------------
    def _build_basic_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(12, 10, 12, 12)
        lay.setSpacing(10)

        self.lbl_empty_basic = QLabel("Click any clip on the timeline or preview to edit its properties.")
        self.lbl_empty_basic.setWordWrap(True)
        self.lbl_empty_basic.setStyleSheet("color: #8A909E; font-size: 12px;")
        lay.addWidget(self.lbl_empty_basic)

        # Dedicated Keyframe Toolbar
        self.kf_bar = QFrame()
        self.kf_bar.setObjectName("SubCard")
        kfl = QHBoxLayout(self.kf_bar)
        kfl.setContentsMargins(6, 5, 6, 5)
        kfl.setSpacing(4)
        self.btn_kf_prev = QPushButton("<")
        self.btn_kf_prev.setFixedWidth(26)
        self.btn_kf_prev.setToolTip("Jump to Previous Keyframe")
        self.btn_kf_prev.clicked.connect(lambda: self._jump_keyframe(-1))
        self.btn_kf_add = QPushButton("+ Key")
        self.btn_kf_add.setObjectName("PrimaryBtn")
        self.btn_kf_add.setToolTip("Add Keyframe for Transform at Playhead")
        self.btn_kf_add.clicked.connect(self.add_all_transform_keyframes)
        self.btn_kf_del = QPushButton("- Key")
        self.btn_kf_del.setToolTip("Remove Keyframe at Playhead")
        self.btn_kf_del.clicked.connect(self._remove_keyframes_at_playhead)
        self.btn_kf_next = QPushButton(">")
        self.btn_kf_next.setFixedWidth(26)
        self.btn_kf_next.setToolTip("Jump to Next Keyframe")
        self.btn_kf_next.clicked.connect(lambda: self._jump_keyframe(1))
        self.btn_auto_key = QPushButton("Auto")
        self.btn_auto_key.setObjectName("PillBtn")
        self.btn_auto_key.setCheckable(True)
        self.btn_auto_key.setToolTip("Auto-Key: automatically record keyframes on edit")
        self.btn_auto_key.toggled.connect(lambda s: setattr(self, "auto_key", s))
        for b in (self.btn_kf_prev, self.btn_kf_add, self.btn_kf_del, self.btn_kf_next, self.btn_auto_key):
            kfl.addWidget(b)
        lay.addWidget(self.kf_bar)

        # Quick Clip Actions (Save Clip as Video)
        self.clip_action_box = QWidget()
        ca = QHBoxLayout(self.clip_action_box)
        ca.setContentsMargins(0, 0, 0, 0)
        self.btn_save_clip = QPushButton("Save Clip as Video...")
        self.btn_save_clip.clicked.connect(lambda: self.current_clip and self.request_save_clip.emit(self.current_clip))
        ca.addWidget(self.btn_save_clip)
        lay.addWidget(self.clip_action_box)

        # Independent 2D Light Layer Controls
        self.light_layer_box = QFrame()
        self.light_layer_box.setObjectName("SubCard")
        ll = QVBoxLayout(self.light_layer_box)
        ll.setContentsMargins(10, 8, 10, 8)
        ll.setSpacing(6)
        ll.addWidget(QLabel("2D Scene Light Layer (Drag on Preview):"))
        lrow1 = QHBoxLayout()
        self.btn_light_col = QPushButton("Light Color")
        self.btn_light_col.clicked.connect(self._pick_light_color)
        self.combo_light_style = self._protect(QComboBox())
        self.combo_light_style.addItems(["Point Glow", "Spotlight"])
        self.combo_light_style.currentTextChanged.connect(self._on_light_style)
        lrow1.addWidget(self.btn_light_col)
        lrow1.addWidget(self.combo_light_style, 1)
        ll.addLayout(lrow1)

        ll.addWidget(QLabel("Intensity:"))
        self.sl_lint = self._bind_interactive_slider(self._protect(QSlider(Qt.Horizontal)))
        self.sl_lint.setRange(10, 100)
        self.sl_lint.setValue(75)
        self.sl_lint.valueChanged.connect(self._on_light_int)
        ll.addWidget(self.sl_lint)

        ll.addWidget(QLabel("Radius:"))
        self.sl_lrad = self._bind_interactive_slider(self._protect(QSlider(Qt.Horizontal)))
        self.sl_lrad.setRange(15, 130)
        self.sl_lrad.setValue(55)
        self.sl_lrad.valueChanged.connect(self._on_light_rad)
        ll.addWidget(self.sl_lrad)
        lay.addWidget(self.light_layer_box)

        # Placeholder / Empty Canvas Controls
        self.placeholder_box = QFrame()
        self.placeholder_box.setObjectName("SubCard")
        pl = QVBoxLayout(self.placeholder_box)
        pl.setContentsMargins(10, 8, 10, 8)
        pl.setSpacing(6)
        pl.addWidget(QLabel("Empty Canvas / Placeholder Mode:"))
        self.combo_ph_mode = self._protect(QComboBox())
        self.combo_ph_mode.addItems(["Grid", "Solid Black", "Transparent", "Custom Color"])
        self.combo_ph_mode.currentTextChanged.connect(self._on_ph_mode)
        pl.addWidget(self.combo_ph_mode)
        self.btn_ph_col = QPushButton("Canvas Fill Color")
        self.btn_ph_col.clicked.connect(self._pick_bg_color)
        pl.addWidget(self.btn_ph_col)
        lay.addWidget(self.placeholder_box)

        # Motion Graphics Inspector Controls
        self.mograph_box = QFrame()
        self.mograph_box.setObjectName("SubCard")
        mgl = QVBoxLayout(self.mograph_box)
        mgl.setContentsMargins(10, 8, 10, 8)
        mgl.setSpacing(6)
        mgl.addWidget(QLabel("Motion Graphic Properties:"))
        self.mg_title_edit = QLineEdit()
        self.mg_title_edit.setPlaceholderText("Title...")
        self.mg_title_edit.textChanged.connect(self._on_mg_title)
        self.mg_sub_edit = QLineEdit()
        self.mg_sub_edit.setPlaceholderText("Subtitle / Value...")
        self.mg_sub_edit.textChanged.connect(self._on_mg_sub)
        mgl.addWidget(QLabel("Title:"))
        mgl.addWidget(self.mg_title_edit)
        mgl.addWidget(QLabel("Subtitle / Value:"))
        mgl.addWidget(self.mg_sub_edit)

        mg_spd_row = QHBoxLayout()
        mg_spd_row.addWidget(QLabel("Anim Speed:"))
        self.spin_mg_spd = self._protect(QDoubleSpinBox())
        self.spin_mg_spd.setRange(0.3, 3.0)
        self.spin_mg_spd.setSingleStep(0.1)
        self.spin_mg_spd.setSuffix("x")
        self.spin_mg_spd.setValue(1.0)
        self.spin_mg_spd.valueChanged.connect(self._on_mg_spd)
        mg_spd_row.addWidget(self.spin_mg_spd)
        mgl.addLayout(mg_spd_row)

        mg_cols = QHBoxLayout()
        btn_mg_acc = QPushButton("Accent")
        btn_mg_acc.clicked.connect(self._pick_stroke_color)
        btn_mg_txt = QPushButton("Text")
        btn_mg_txt.clicked.connect(self._pick_fill_color)
        btn_mg_bg = QPushButton("BG")
        btn_mg_bg.clicked.connect(self._pick_bg_color)
        mg_cols.addWidget(btn_mg_acc)
        mg_cols.addWidget(btn_mg_txt)
        mg_cols.addWidget(btn_mg_bg)
        mgl.addLayout(mg_cols)
        lay.addWidget(self.mograph_box)

        # Freehand Screen Marker Controls
        self.marker_box = QFrame()
        self.marker_box.setObjectName("SubCard")
        ml = QVBoxLayout(self.marker_box)
        ml.setContentsMargins(10, 10, 10, 10)
        ml.setSpacing(8)
        ml.addWidget(QLabel("Screen Marker Drawing:"))
        self.btn_draw_toggle = QPushButton("Draw on Screen (Active)")
        self.btn_draw_toggle.setCheckable(True)
        self.btn_draw_toggle.setChecked(True)
        self.btn_draw_toggle.toggled.connect(self._on_draw_mode_toggled)
        ml.addWidget(self.btn_draw_toggle)

        m_row = QHBoxLayout()
        self.btn_marker_col = QPushButton("Pen Color")
        self.btn_marker_col.clicked.connect(self._pick_marker_color)
        self.chk_highlighter = QCheckBox("Highlighter")
        self.chk_highlighter.toggled.connect(self._emit_marker_style)
        m_row.addWidget(self.btn_marker_col)
        m_row.addWidget(self.chk_highlighter)
        ml.addLayout(m_row)

        sz_row = QHBoxLayout()
        sz_row.addWidget(QLabel("Size:"))
        self.sl_marker_size = self._protect(QSlider(Qt.Horizontal))
        self.sl_marker_size.setRange(2, 26)
        self.sl_marker_size.setValue(6)
        self.sl_marker_size.valueChanged.connect(self._emit_marker_style)
        sz_row.addWidget(self.sl_marker_size, 1)
        ml.addLayout(sz_row)

        m_btns = QHBoxLayout()
        btn_undo_stroke = QPushButton("Undo Stroke")
        btn_undo_stroke.clicked.connect(self._undo_marker_stroke)
        btn_clr_strokes = QPushButton("Clear All")
        btn_clr_strokes.clicked.connect(self._clear_marker_strokes)
        m_btns.addWidget(btn_undo_stroke)
        m_btns.addWidget(btn_clr_strokes)
        ml.addLayout(m_btns)
        lay.addWidget(self.marker_box)

        # Text / Shape Content
        self.content_box = QFrame()
        self.content_box.setObjectName("SubCard")
        c_lay = QVBoxLayout(self.content_box)
        c_lay.setContentsMargins(10, 10, 10, 10)
        c_lay.setSpacing(6)
        self.txt_edit = QLineEdit()
        self.txt_edit.setPlaceholderText("Overlay text...")
        self.txt_edit.textChanged.connect(self._on_text_changed)
        c_lay.addWidget(QLabel("Text Content:"))
        c_lay.addWidget(self.txt_edit)

        self.text_style_wrap = QWidget()
        tsl = QVBoxLayout(self.text_style_wrap)
        tsl.setContentsMargins(0, 0, 0, 0)
        tsl.setSpacing(6)

        frow = QHBoxLayout()
        self.combo_font = self._protect(QComboBox())
        self._base_fonts = ["Inter", "Noto Sans", "DejaVu Sans", "Liberation Sans", "Monospace", "Serif"]
        self.combo_font.addItems(self._base_fonts)
        self.combo_font.currentTextChanged.connect(self._on_font_changed)
        self.spin_fsize = self._protect(QSpinBox())
        self.spin_fsize.setRange(12, 120)
        self.spin_fsize.setValue(38)
        self.spin_fsize.setSuffix(" px")
        self.spin_fsize.valueChanged.connect(self._on_fsize_changed)
        frow.addWidget(self.combo_font, 1)
        frow.addWidget(self.spin_fsize)
        tsl.addLayout(frow)

        ov_row = QHBoxLayout()
        ov_row.addWidget(QLabel("Overflow:"))
        self.combo_overflow = self._protect(QComboBox())
        self.combo_overflow.addItems(["Auto-Expand", "Auto-Wrap", "Auto-Fit"])
        self.combo_overflow.currentTextChanged.connect(self._on_overflow_changed)
        ov_row.addWidget(self.combo_overflow, 1)
        tsl.addLayout(ov_row)

        an_row = QHBoxLayout()
        an_row.addWidget(QLabel("Anim:"))
        self.combo_text_anim = self._protect(QComboBox())
        self.combo_text_anim.addItems(TEXT_ANIMATIONS)
        self.combo_text_anim.currentTextChanged.connect(self._on_text_anim_changed)
        an_row.addWidget(self.combo_text_anim, 1)
        tsl.addLayout(an_row)

        st_row = QHBoxLayout()
        self.btn_txt_stroke_col = QPushButton("Outline")
        self.btn_txt_stroke_col.clicked.connect(self._pick_text_stroke_color)
        self.spin_txt_stroke_w = self._protect(QSpinBox())
        self.spin_txt_stroke_w.setRange(0, 16)
        self.spin_txt_stroke_w.setSuffix(" px")
        self.spin_txt_stroke_w.valueChanged.connect(self._on_txt_stroke_w)
        self.btn_txt_glow_col = QPushButton("Glow")
        self.btn_txt_glow_col.clicked.connect(self._pick_text_glow_color)
        self.spin_txt_glow_r = self._protect(QSpinBox())
        self.spin_txt_glow_r.setRange(0, 28)
        self.spin_txt_glow_r.setSuffix(" r")
        self.spin_txt_glow_r.valueChanged.connect(self._on_txt_glow_r)
        st_row.addWidget(self.btn_txt_stroke_col)
        st_row.addWidget(self.spin_txt_stroke_w)
        st_row.addWidget(self.btn_txt_glow_col)
        st_row.addWidget(self.spin_txt_glow_r)
        tsl.addLayout(st_row)

        hl_row = QHBoxLayout()
        self.btn_txt_hl_col = QPushButton("Highlight / Pill Color")
        self.btn_txt_hl_col.clicked.connect(self._pick_text_hl_color)
        self.btn_txt_bg_clear = QPushButton("No BG")
        self.btn_txt_bg_clear.setObjectName("PillBtn")
        self.btn_txt_bg_clear.clicked.connect(self._clear_bg_color)
        hl_row.addWidget(self.btn_txt_hl_col, 1)
        hl_row.addWidget(self.btn_txt_bg_clear)
        tsl.addLayout(hl_row)

        self.btn_save_text_style = QPushButton("Save as Custom Text Style...")
        self.btn_save_text_style.clicked.connect(self._save_custom_text_style)
        tsl.addWidget(self.btn_save_text_style)

        self.btn_apply_all_cc = QPushButton("Apply Style to All Captions")
        self.btn_apply_all_cc.setObjectName("PrimaryBtn")
        self.btn_apply_all_cc.setToolTip("Applies this text clip's font, colors, outline, glow, and animation to every caption clip")
        self.btn_apply_all_cc.clicked.connect(lambda: self.current_clip and self.apply_style_to_all_captions.emit(self.current_clip))
        tsl.addWidget(self.btn_apply_all_cc)
        c_lay.addWidget(self.text_style_wrap)

        color_row = QHBoxLayout()
        self.btn_fill_col = QPushButton("Fill Color")
        self.btn_fill_col.clicked.connect(self._pick_fill_color)
        self.btn_bg_col = QPushButton("BG Color")
        self.btn_bg_col.clicked.connect(self._pick_bg_color)
        color_row.addWidget(self.btn_fill_col)
        color_row.addWidget(self.btn_bg_col)
        c_lay.addLayout(color_row)
        lay.addWidget(self.content_box)

        # Dedicated Shape Controls (Fill, Stroke, Width, Full Screen)
        self.shape_box = QFrame()
        self.shape_box.setObjectName("SubCard")
        shl = QVBoxLayout(self.shape_box)
        shl.setContentsMargins(10, 10, 10, 10)
        shl.setSpacing(7)
        shl.addWidget(QLabel("Shape Controls:"))

        sk_row = QHBoxLayout()
        sk_row.addWidget(QLabel("Type:"))
        self.combo_shape_kind = self._protect(QComboBox())
        self.combo_shape_kind.addItems(["Rounded Box", "Rectangle", "Circle", "Triangle", "Star", "Arrow"])
        self.combo_shape_kind.currentTextChanged.connect(self._on_shape_kind_changed)
        sk_row.addWidget(self.combo_shape_kind, 1)
        shl.addLayout(sk_row)

        sh_col_row = QHBoxLayout()
        self.btn_shape_fill = QPushButton("Fill Color")
        self.btn_shape_fill.clicked.connect(self._pick_fill_color)
        self.btn_shape_stroke = QPushButton("Stroke Color")
        self.btn_shape_stroke.clicked.connect(self._pick_stroke_color)
        sh_col_row.addWidget(self.btn_shape_fill)
        sh_col_row.addWidget(self.btn_shape_stroke)
        shl.addLayout(sh_col_row)

        sw_row = QHBoxLayout()
        sw_row.addWidget(QLabel("Border Width:"))
        self.lbl_shape_sw = QLabel("3 px")
        self.lbl_shape_sw.setStyleSheet("color: #8A909E; font-family: monospace;")
        sw_row.addStretch()
        sw_row.addWidget(self.lbl_shape_sw)
        shl.addLayout(sw_row)

        self.sl_shape_sw = self._bind_interactive_slider(self._protect(QSlider(Qt.Horizontal)))
        self.sl_shape_sw.setRange(0, 24)
        self.sl_shape_sw.setValue(3)
        self.sl_shape_sw.valueChanged.connect(self._on_shape_sw_changed)
        shl.addWidget(self.sl_shape_sw)

        sh_opts = QHBoxLayout()
        self.chk_shape_nofill = QCheckBox("No Fill (Outline)")
        self.chk_shape_nofill.toggled.connect(self._on_shape_nofill_toggled)
        self.chk_shape_full = QCheckBox("Full Screen")
        self.chk_shape_full.toggled.connect(self._on_shape_full_toggled)
        sh_opts.addWidget(self.chk_shape_nofill)
        sh_opts.addWidget(self.chk_shape_full)
        shl.addLayout(sh_opts)

        self.btn_shape_fit_full = QPushButton("Fit Shape to Full Screen")
        self.btn_shape_fit_full.setObjectName("PrimaryBtn")
        self.btn_shape_fit_full.clicked.connect(self._fit_shape_fullscreen)
        shl.addWidget(self.btn_shape_fit_full)
        lay.addWidget(self.shape_box)

        # Transform Sliders
        self.transform_box = QWidget()
        t_lay = QVBoxLayout(self.transform_box)
        t_lay.setContentsMargins(0, 0, 0, 0)
        t_lay.setSpacing(8)

        self.sl_x = self._add_kf_slider(t_lay, "Position X", "pos_x", -50, 150, 50, 0.01)
        self.sl_y = self._add_kf_slider(t_lay, "Position Y", "pos_y", -50, 150, 50, 0.01)
        self.sl_scale = self._add_kf_slider(t_lay, "Scale (%)", "scale", 10, 400, 100, 0.01)
        self.sl_scale_x = self._add_kf_slider(t_lay, "Width Scale X (%)", "scale_x", 10, 400, 100, 0.01)
        self.sl_scale_y = self._add_kf_slider(t_lay, "Height Scale Y (%)", "scale_y", 10, 400, 100, 0.01)
        self.sl_rot = self._add_kf_slider(t_lay, "Rotation (deg)", "rotation", -180, 180, 0, 1.0)
        self.sl_op = self._add_kf_slider(t_lay, "Opacity (%)", "opacity", 0, 100, 100, 1.0)

        bm_row = QHBoxLayout()
        bm_row.addWidget(QLabel("Blend Mode:"))
        self.combo_blend = self._protect(QComboBox())
        self.combo_blend.addItems(BLEND_MODES)
        self.combo_blend.currentTextChanged.connect(self._on_blend_mode_changed)
        bm_row.addWidget(self.combo_blend, 1)
        t_lay.addLayout(bm_row)

        # Crop & Remove Background Controls (for Video / Image)
        self.crop_bg_box = QFrame()
        self.crop_bg_box.setObjectName("SubCard")
        cbl = QVBoxLayout(self.crop_bg_box)
        cbl.setContentsMargins(10, 8, 10, 8)
        cbl.setSpacing(6)
        cb_hdr = QHBoxLayout()
        cb_hdr.addWidget(QLabel("Crop & Background:"))
        btn_rst_crop = QPushButton("Reset Crop")
        btn_rst_crop.setObjectName("PillBtn")
        btn_rst_crop.clicked.connect(self._reset_crop)
        cb_hdr.addStretch()
        cb_hdr.addWidget(btn_rst_crop)
        cbl.addLayout(cb_hdr)

        def make_crop_sl(lbl_txt: str, field: str):
            r = QHBoxLayout()
            r.addWidget(QLabel(lbl_txt))
            vl = QLabel("0%")
            vl.setStyleSheet("color: #8A909E; font-family: monospace; font-size: 11px;")
            r.addStretch()
            r.addWidget(vl)
            cbl.addLayout(r)
            sl = self._bind_interactive_slider(self._protect(QSlider(Qt.Horizontal)))
            sl.setRange(0, 45)
            sl.setValue(0)
            sl.valueChanged.connect(lambda v, f=field, lb=vl: self._on_crop_changed(f, v, lb))
            cbl.addWidget(sl)
            return sl, vl

        self.sl_crop_l, self.lbl_crop_l = make_crop_sl("Crop Left:", "crop_left")
        self.sl_crop_r, self.lbl_crop_r = make_crop_sl("Crop Right:", "crop_right")
        self.sl_crop_t, self.lbl_crop_t = make_crop_sl("Crop Top:", "crop_top")
        self.sl_crop_b, self.lbl_crop_b = make_crop_sl("Crop Bottom:", "crop_bottom")

        bg_row = QHBoxLayout()
        self.chk_bg_remove = QCheckBox("Remove Background")
        self.chk_bg_remove.toggled.connect(self._on_bg_remove_toggled)
        self.lbl_bg_tol = QLabel("Tol: 32")
        self.lbl_bg_tol.setStyleSheet("color: #8A909E; font-family: monospace; font-size: 11px;")
        bg_row.addWidget(self.chk_bg_remove, 1)
        bg_row.addWidget(self.lbl_bg_tol)
        cbl.addLayout(bg_row)

        self.sl_bg_tol = self._bind_interactive_slider(self._protect(QSlider(Qt.Horizontal)))
        self.sl_bg_tol.setRange(5, 90)
        self.sl_bg_tol.setValue(32)
        self.sl_bg_tol.valueChanged.connect(self._on_bg_tol_changed)
        cbl.addWidget(self.sl_bg_tol)
        t_lay.addWidget(self.crop_bg_box)

        self.btn_toggle_curve = QPushButton("▸ Keyframe Easing && Bezier Graph")
        self.btn_toggle_curve.setObjectName("SectionToggle")
        self.btn_toggle_curve.setCheckable(True)
        self.btn_toggle_curve.toggled.connect(self._toggle_curve_section)
        t_lay.addWidget(self.btn_toggle_curve)

        self.curve_section = QFrame()
        self.curve_section.setObjectName("SubCard")
        self.curve_section.setVisible(False)
        cs_lay = QVBoxLayout(self.curve_section)
        cs_lay.setContentsMargins(8, 8, 8, 8)
        ease_row = QHBoxLayout()
        ease_row.addWidget(QLabel("Easing:"))
        self.ease_combo = self._protect(QComboBox())
        self.ease_combo.addItems(EASING_MODES)
        ease_row.addWidget(self.ease_combo, 1)
        cs_lay.addLayout(ease_row)
        self.graph_editor = BezierGraphEditor()
        self.graph_editor.curve_changed.connect(lambda _: self.ease_combo.setCurrentText("Custom Bezier"))
        cs_lay.addWidget(self.graph_editor)
        t_lay.addWidget(self.curve_section)
        lay.addWidget(self.transform_box)

        # Unified Limb Puppet Rigging
        self.btn_toggle_rig = QPushButton("▸ Character Bone Rigging")
        self.btn_toggle_rig.setObjectName("SectionToggle")
        self.btn_toggle_rig.setCheckable(True)
        self.btn_toggle_rig.toggled.connect(self._toggle_rig_section)
        lay.addWidget(self.btn_toggle_rig)

        self.rig_box = QFrame()
        self.rig_box.setObjectName("SubCard")
        self.rig_box.setVisible(False)
        r_lay = QVBoxLayout(self.rig_box)
        r_lay.setContentsMargins(8, 8, 8, 8)
        r_lay.setSpacing(6)
        mode_row = QHBoxLayout()
        self.btn_rig_edit = QPushButton("Edit Rig (Click to Place)")
        self.btn_rig_edit.setCheckable(True)
        self.btn_rig_edit.toggled.connect(self._on_rig_edit_toggled)
        btn_build_puppet = QPushButton("Auto-Rig Humanoid")
        btn_build_puppet.setObjectName("PrimaryBtn")
        btn_build_puppet.clicked.connect(self._build_6part_puppet)
        mode_row.addWidget(self.btn_rig_edit)
        mode_row.addWidget(btn_build_puppet)
        r_lay.addLayout(mode_row)

        r_btns = QHBoxLayout()
        btn_add_bone = QPushButton("+ Bone")
        btn_add_bone.clicked.connect(self._add_bone)
        btn_kf_pose = QPushButton("Key Pose")
        btn_kf_pose.clicked.connect(self._kf_pose)
        btn_rst_pose = QPushButton("Reset")
        btn_rst_pose.clicked.connect(self._reset_pose)
        btn_clr_rig = QPushButton("Clear")
        btn_clr_rig.clicked.connect(self._clear_rig)
        r_btns.addWidget(btn_add_bone)
        r_btns.addWidget(btn_kf_pose)
        r_btns.addWidget(btn_rst_pose)
        r_btns.addWidget(btn_clr_rig)
        r_lay.addLayout(r_btns)

        self.bone_list = QListWidget()
        self.bone_list.setMinimumHeight(210)
        self.bone_list.setMaximumHeight(320)
        self.bone_list.setStyleSheet("QListWidget::item { padding: 7px 8px; font-size: 13px; }")
        self.bone_list.currentRowChanged.connect(self._on_bone_selected)
        r_lay.addWidget(self.bone_list)

        ang_row = QHBoxLayout()
        ang_row.addWidget(QLabel("Limb Angle:"))
        self.lbl_limb_ang = QLabel("0°")
        self.lbl_limb_ang.setStyleSheet("color: #8A909E; font-family: monospace;")
        ang_row.addStretch()
        ang_row.addWidget(self.lbl_limb_ang)
        r_lay.addLayout(ang_row)

        self.sl_limb_ang = self._bind_interactive_slider(self._protect(QSlider(Qt.Horizontal)))
        self.sl_limb_ang.setRange(-180, 180)
        self.sl_limb_ang.setValue(0)
        self.sl_limb_ang.valueChanged.connect(self._on_limb_angle_slider)
        r_lay.addWidget(self.sl_limb_ang)

        rad_row = QHBoxLayout()
        rad_row.addWidget(QLabel("Influence:"))
        self.sl_bone_rad = self._bind_interactive_slider(self._protect(QSlider(Qt.Horizontal)))
        self.sl_bone_rad.setRange(8, 55)
        self.sl_bone_rad.setValue(22)
        self.sl_bone_rad.valueChanged.connect(self._on_bone_radius_slider)
        rad_row.addWidget(self.sl_bone_rad, 1)
        r_lay.addLayout(rad_row)

        b_act = QHBoxLayout()
        btn_ren_bone = QPushButton("Rename")
        btn_ren_bone.clicked.connect(self._rename_bone)
        btn_del_bone = QPushButton("Delete Bone")
        btn_del_bone.clicked.connect(self._delete_selected_bone)
        b_act.addWidget(btn_ren_bone)
        b_act.addWidget(btn_del_bone)
        r_lay.addLayout(b_act)
        lay.addWidget(self.rig_box)

        lay.addStretch()
        return w

    # ------------------------------------------------------------------------
    # TAB 2: SPEED & VELOCITY RAMPS
    # ------------------------------------------------------------------------
    def _build_speed_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(12)

        self.lbl_speed_hint = QLabel("Select a Video or Audio clip to adjust speed, velocity ramps, or reverse.")
        self.lbl_speed_hint.setWordWrap(True)
        self.lbl_speed_hint.setStyleSheet("color: #8A909E; font-size: 12px;")
        lay.addWidget(self.lbl_speed_hint)

        self.speed_panel = QWidget()
        sp = QVBoxLayout(self.speed_panel)
        sp.setContentsMargins(0, 0, 0, 0)
        sp.setSpacing(12)

        top = QHBoxLayout()
        top.addWidget(QLabel("Playback Speed:"))
        self.spin_speed = self._protect(QDoubleSpinBox())
        self.spin_speed.setRange(0.25, 4.0)
        self.spin_speed.setSingleStep(0.05)
        self.spin_speed.setSuffix("x")
        self.spin_speed.valueChanged.connect(self._on_speed_spin)
        top.addStretch()
        top.addWidget(self.spin_speed)
        sp.addLayout(top)

        self.sl_speed = self._protect(QSlider(Qt.Horizontal))
        self.sl_speed.setRange(25, 400)
        self.sl_speed.setValue(100)
        self.sl_speed.valueChanged.connect(self._on_speed_slider)
        sp.addWidget(self.sl_speed)

        prow = QHBoxLayout()
        prow.setSpacing(4)
        for val in (0.25, 0.5, 1.0, 1.5, 2.0, 4.0):
            b = QPushButton(f"{val:g}x")
            b.setObjectName("PillBtn")
            b.clicked.connect(lambda _, v=val: self._apply_speed(v))
            prow.addWidget(b)
        sp.addLayout(prow)

        rev_card = QFrame()
        rev_card.setObjectName("SubCard")
        rl = QVBoxLayout(rev_card)
        rl.setContentsMargins(10, 10, 10, 10)
        self.chk_reverse = QCheckBox("Reverse Clip Playback (Video && Audio)")
        self.chk_reverse.toggled.connect(self._on_reverse_toggled)
        rl.addWidget(self.chk_reverse)
        sp.addWidget(rev_card)

        ramp_card = QFrame()
        ramp_card.setObjectName("SubCard")
        rml = QVBoxLayout(ramp_card)
        rml.setContentsMargins(10, 10, 10, 10)
        rml.setSpacing(6)
        rml.addWidget(QLabel("Velocity Speed Ramps:"))
        for rid, rlbl in [
            ("car_velocity", "Fast-In -> Slow-Mo Hit -> Fast-Out"),
            ("beat_snap", "Beat Slow-Mo -> 2x Snap"),
            ("slow_reverse", "Smooth 0.5x Slow-Mo Reverse"),
        ]:
            b = QPushButton(rlbl)
            b.clicked.connect(lambda _, k=rid: self.request_speed_ramp.emit(k))
            rml.addWidget(b)
        sp.addWidget(ramp_card)

        lay.addWidget(self.speed_panel)
        lay.addStretch()
        return w

    # ------------------------------------------------------------------------
    # TAB 3: AUDIO
    # ------------------------------------------------------------------------
    def _build_audio_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(10)

        self.lbl_audio_hint = QLabel("Select a Video or Audio clip to edit volume, fades, and Audio FX.")
        self.lbl_audio_hint.setWordWrap(True)
        self.lbl_audio_hint.setStyleSheet("color: #8A909E; font-size: 12px;")
        lay.addWidget(self.lbl_audio_hint)

        self.audio_box = QWidget()
        a_lay = QVBoxLayout(self.audio_box)
        a_lay.setContentsMargins(0, 0, 0, 0)
        a_lay.setSpacing(10)

        vol_hdr = QHBoxLayout()
        vol_hdr.addWidget(QLabel("Volume:"))
        self.lbl_vol = QLabel("100%")
        self.lbl_vol.setStyleSheet("font-family: monospace; color: #8A909E;")
        self.btn_vol_kf = QPushButton()
        self.btn_vol_kf.setFixedSize(24, 22)
        self.btn_vol_kf.setToolTip("Add/Update Volume Keyframe at Playhead")
        self.btn_vol_kf.setIcon(get_icon("keyframe", "#E53935", 13))
        self.btn_vol_kf.clicked.connect(self._add_volume_keyframe)
        self.btn_vol_kf_clr = QPushButton("Clear Keys")
        self.btn_vol_kf_clr.setObjectName("PillBtn")
        self.btn_vol_kf_clr.setToolTip("Clear all Volume Keyframes on this clip")
        self.btn_vol_kf_clr.clicked.connect(self._clear_volume_keyframes)
        vol_hdr.addStretch()
        vol_hdr.addWidget(self.lbl_vol)
        vol_hdr.addWidget(self.btn_vol_kf)
        vol_hdr.addWidget(self.btn_vol_kf_clr)
        a_lay.addLayout(vol_hdr)

        self.sl_vol = self._protect(QSlider(Qt.Horizontal))
        self.sl_vol.setRange(0, 200)
        self.sl_vol.setValue(100)
        self.sl_vol.valueChanged.connect(self._on_vol_changed)
        a_lay.addWidget(self.sl_vol)

        self.chk_mute = QCheckBox("Mute Clip Audio")
        self.chk_mute.toggled.connect(self._on_mute_toggled)
        a_lay.addWidget(self.chk_mute)

        fade_card = QFrame()
        fade_card.setObjectName("SubCard")
        fl = QVBoxLayout(fade_card)
        fl.setContentsMargins(10, 8, 10, 8)
        fl.setSpacing(6)

        fi_h = QHBoxLayout()
        fi_h.addWidget(QLabel("Fade In:"))
        self.lbl_fi = QLabel("0.0s")
        fi_h.addStretch()
        fi_h.addWidget(self.lbl_fi)
        fl.addLayout(fi_h)
        self.sl_fade_in = self._protect(QSlider(Qt.Horizontal))
        self.sl_fade_in.setRange(0, 50)
        self.sl_fade_in.valueChanged.connect(self._on_fade_in)
        fl.addWidget(self.sl_fade_in)

        fo_h = QHBoxLayout()
        fo_h.addWidget(QLabel("Fade Out:"))
        self.lbl_fo = QLabel("0.0s")
        fo_h.addStretch()
        fo_h.addWidget(self.lbl_fo)
        fl.addLayout(fo_h)
        self.sl_fade_out = self._protect(QSlider(Qt.Horizontal))
        self.sl_fade_out.setRange(0, 50)
        self.sl_fade_out.valueChanged.connect(self._on_fade_out)
        fl.addWidget(self.sl_fade_out)
        a_lay.addWidget(fade_card)

        self.btn_detach_audio = QPushButton("Detach Audio to Timeline")
        self.btn_detach_audio.clicked.connect(lambda: self.current_clip and self.request_detach_audio.emit(self.current_clip))
        a_lay.addWidget(self.btn_detach_audio)

        a_lay.addWidget(QLabel("Applied Audio FX Stack:"))
        self.afx_container = QVBoxLayout()
        self.afx_container.setSpacing(6)
        a_lay.addLayout(self.afx_container)

        lay.addWidget(self.audio_box)
        lay.addStretch()
        return w

    # ------------------------------------------------------------------------
    # TAB 4: APPLIED VIDEO FX STACK (Chroma Key ONLY appears when added from FX!)
    # ------------------------------------------------------------------------
    def _build_fx_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(12, 10, 12, 12)
        lay.setSpacing(8)
        lay.addWidget(QLabel("Applied Video FX Stack:"))
        self.lbl_fx_perf_warn = QLabel("")
        self.lbl_fx_perf_warn.setWordWrap(True)
        self.lbl_fx_perf_warn.setStyleSheet(
            "background-color: #2B2112; color: #F59E0B; border: 1px solid #6B4E16; "
            "border-radius: 5px; padding: 6px 8px; font-size: 11px;"
        )
        self.lbl_fx_perf_warn.setVisible(False)
        lay.addWidget(self.lbl_fx_perf_warn)
        self.fx_container = QVBoxLayout()
        self.fx_container.setSpacing(8)
        lay.addLayout(self.fx_container)
        lay.addStretch()
        return w

    def _update_fx_perf_warning(self):
        if not hasattr(self, "lbl_fx_perf_warn"):
            return
        if not self.current_clip or self.current_clip.media_type not in ("video", "image", "text", "shape", "placeholder", "adjustment"):
            self.lbl_fx_perf_warn.setVisible(False)
            return
        msg = describe_fx_stack_performance(getattr(self.current_clip, "fx_stack", []))
        self.lbl_fx_perf_warn.setText(msg)
        self.lbl_fx_perf_warn.setVisible(bool(msg))

    # ------------------------------------------------------------------------
    # TAB 5: REMODELED TRANSITIONS TAB (Independent In & Out Durations + Join Status)
    # ------------------------------------------------------------------------
    def _build_trans_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(12)

        self.lbl_trans_hint = QLabel("Select a visual clip to configure its In and Out transitions.")
        self.lbl_trans_hint.setWordWrap(True)
        self.lbl_trans_hint.setStyleSheet("color: #8A909E; font-size: 12px;")
        lay.addWidget(self.lbl_trans_hint)

        self.trans_panel = QWidget()
        tpl = QVBoxLayout(self.trans_panel)
        tpl.setContentsMargins(0, 0, 0, 0)
        tpl.setSpacing(12)

        # Transition IN Card
        in_card = QFrame()
        in_card.setObjectName("SubCard")
        il = QVBoxLayout(in_card)
        il.setContentsMargins(10, 10, 10, 10)
        il.setSpacing(7)

        in_hdr = QHBoxLayout()
        in_hdr.addWidget(QLabel("Transition In (Start)"))
        self.lbl_in_mode = QLabel("")
        self.lbl_in_mode.setStyleSheet("color: #F59E0B; font-size: 10px; font-weight: 700;")
        btn_clr_in = QPushButton("Clear")
        btn_clr_in.setObjectName("PillBtn")
        btn_clr_in.clicked.connect(lambda: self.combo_tr_in.setCurrentText("None"))
        in_hdr.addStretch()
        in_hdr.addWidget(self.lbl_in_mode)
        in_hdr.addWidget(btn_clr_in)
        il.addLayout(in_hdr)

        self.combo_tr_in = self._protect(QComboBox())
        self.combo_tr_in.addItems(TRANSITION_NAMES)
        self.combo_tr_in.currentTextChanged.connect(self._on_transition_changed)
        il.addWidget(self.combo_tr_in)

        in_drow = QHBoxLayout()
        in_drow.addWidget(QLabel("In Duration:"))
        self.spin_tr_in_dur = self._protect(QDoubleSpinBox())
        self.spin_tr_in_dur.setRange(0.1, 3.0)
        self.spin_tr_in_dur.setSingleStep(0.1)
        self.spin_tr_in_dur.setSuffix(" s")
        self.spin_tr_in_dur.setValue(0.6)
        self.spin_tr_in_dur.valueChanged.connect(self._on_tr_in_dur_spin)
        in_drow.addStretch()
        in_drow.addWidget(self.spin_tr_in_dur)
        il.addLayout(in_drow)

        self.sl_tr_in_dur = self._protect(QSlider(Qt.Horizontal))
        self.sl_tr_in_dur.setRange(10, 300)
        self.sl_tr_in_dur.setValue(60)
        self.sl_tr_in_dur.valueChanged.connect(self._on_tr_in_dur_sl)
        il.addWidget(self.sl_tr_in_dur)
        tpl.addWidget(in_card)

        # Transition OUT Card
        out_card = QFrame()
        out_card.setObjectName("SubCard")
        ol = QVBoxLayout(out_card)
        ol.setContentsMargins(10, 10, 10, 10)
        ol.setSpacing(7)

        out_hdr = QHBoxLayout()
        out_hdr.addWidget(QLabel("Transition Out (End)"))
        self.lbl_out_mode = QLabel("")
        self.lbl_out_mode.setStyleSheet("color: #F59E0B; font-size: 10px; font-weight: 700;")
        btn_clr_out = QPushButton("Clear")
        btn_clr_out.setObjectName("PillBtn")
        btn_clr_out.clicked.connect(lambda: self.combo_tr_out.setCurrentText("None"))
        out_hdr.addStretch()
        out_hdr.addWidget(self.lbl_out_mode)
        out_hdr.addWidget(btn_clr_out)
        ol.addLayout(out_hdr)

        self.combo_tr_out = self._protect(QComboBox())
        self.combo_tr_out.addItems(TRANSITION_NAMES)
        self.combo_tr_out.currentTextChanged.connect(self._on_transition_changed)
        ol.addWidget(self.combo_tr_out)

        out_drow = QHBoxLayout()
        out_drow.addWidget(QLabel("Out Duration:"))
        self.spin_tr_out_dur = self._protect(QDoubleSpinBox())
        self.spin_tr_out_dur.setRange(0.1, 3.0)
        self.spin_tr_out_dur.setSingleStep(0.1)
        self.spin_tr_out_dur.setSuffix(" s")
        self.spin_tr_out_dur.setValue(0.6)
        self.spin_tr_out_dur.valueChanged.connect(self._on_tr_out_dur_spin)
        out_drow.addStretch()
        out_drow.addWidget(self.spin_tr_out_dur)
        ol.addLayout(out_drow)

        self.sl_tr_out_dur = self._protect(QSlider(Qt.Horizontal))
        self.sl_tr_out_dur.setRange(10, 300)
        self.sl_tr_out_dur.setValue(60)
        self.sl_tr_out_dur.valueChanged.connect(self._on_tr_out_dur_sl)
        ol.addWidget(self.sl_tr_out_dur)
        tpl.addWidget(out_card)

        tip = QLabel("Adjacent clips on the same track automatically join smoothly across the cut.")
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #8A909E; font-size: 11px;")
        tpl.addWidget(tip)

        lay.addWidget(self.trans_panel)
        lay.addStretch()
        return w

    # ------------------------------------------------------------------------
    # KEYFRAME TOOLBAR LOGIC
    # ------------------------------------------------------------------------
    def add_all_transform_keyframes(self):
        if not self.current_clip:
            return
        lt = max(0.0, self.timeline.playhead_sec - self.current_clip.start_sec)
        ease = self.ease_combo.currentText()
        bz = self.graph_editor.get_bezier()
        for prop in ("pos_x", "pos_y", "scale", "scale_x", "scale_y", "rotation", "opacity"):
            set_keyframe(self.current_clip.keyframes.setdefault(prop, []), lt, getattr(self.current_clip, prop), ease, bz)
        self.timeline.update()
        self.clip_updated.emit()

    def _remove_keyframes_at_playhead(self):
        if not self.current_clip:
            return
        lt = max(0.0, self.timeline.playhead_sec - self.current_clip.start_sec)
        for klist in self.current_clip.keyframes.values():
            klist[:] = [k for k in klist if abs(k["t"] - lt) > 0.08]
        self.timeline.update()
        self.clip_updated.emit()

    def _jump_keyframe(self, direction: int):
        if not self.current_clip:
            return
        lt = max(0.0, self.timeline.playhead_sec - self.current_clip.start_sec)
        times = sorted({round(k["t"], 3) for kl in self.current_clip.keyframes.values() for k in kl})
        if not times:
            return
        if direction > 0:
            nxt = [t for t in times if t > lt + 0.02]
            if nxt:
                self.request_jump_playhead.emit(self.current_clip.start_sec + nxt[0])
        else:
            prv = [t for t in times if t < lt - 0.02]
            if prv:
                self.request_jump_playhead.emit(self.current_clip.start_sec + prv[-1])

    # ------------------------------------------------------------------------
    # EYEDROPPER CALLBACK FOR STACKED CHROMA KEY CARDS
    # ------------------------------------------------------------------------
    def set_chroma_key_color(self, hex_col: str):
        if not self.current_clip:
            return
        idx = self._eyedropper_fx_idx
        self._eyedropper_fx_idx = -1
        if 0 <= idx < len(self.current_clip.fx_stack) and self.current_clip.fx_stack[idx]["id"] == "chroma_green":
            self.current_clip.fx_stack[idx]["color"] = hex_col
            self.set_clip(self.current_clip)
            self.clip_updated.emit()

    # ------------------------------------------------------------------------
    # TRANSITION HANDLERS (SEPARATE IN & OUT DURATIONS + NEIGHBOR SYNC)
    # ------------------------------------------------------------------------
    def _find_adjacent_clips(self, clip):
        prev_c, next_c = None, None
        if not clip:
            return None, None
        for other in self.timeline.clips:
            if other is clip or other.track_index != clip.track_index:
                continue
            if abs((other.start_sec + other.duration_sec) - clip.start_sec) <= 0.15:
                prev_c = other
            if abs(other.start_sec - (clip.start_sec + clip.duration_sec)) <= 0.15:
                next_c = other
        return prev_c, next_c

    def _on_tr_in_dur_spin(self, val: float):
        if self._building or not self.current_clip:
            return
        self._building = True
        self.sl_tr_in_dur.setValue(int(round(val * 100)))
        self._building = False
        self.current_clip.transition_in_dur = round(val, 2)
        prev_c, _ = self._find_adjacent_clips(self.current_clip)
        if prev_c and prev_c.transition_out != "None":
            prev_c.transition_out_dur = round(val, 2)
        self.timeline.update()
        self._transform_debounce.start()

    def _on_tr_in_dur_sl(self, raw: int):
        if self._building:
            return
        self.spin_tr_in_dur.setValue(round(raw / 100.0, 2))

    def _on_tr_out_dur_spin(self, val: float):
        if self._building or not self.current_clip:
            return
        self._building = True
        self.sl_tr_out_dur.setValue(int(round(val * 100)))
        self._building = False
        self.current_clip.transition_out_dur = round(val, 2)
        _, next_c = self._find_adjacent_clips(self.current_clip)
        if next_c and next_c.transition_in != "None":
            next_c.transition_in_dur = round(val, 2)
        self.timeline.update()
        self._transform_debounce.start()

    def _on_tr_out_dur_sl(self, raw: int):
        if self._building:
            return
        self.spin_tr_out_dur.setValue(round(raw / 100.0, 2))

    def _on_transition_changed(self):
        if self._building or not self.current_clip:
            return
        tr_in = self.combo_tr_in.currentText()
        tr_out = self.combo_tr_out.currentText()
        self.current_clip.transition_in = tr_in
        self.current_clip.transition_out = tr_out

        prev_c, next_c = self._find_adjacent_clips(self.current_clip)
        if prev_c:
            if tr_in != "None":
                prev_c.transition_out = tr_in
                prev_c.transition_out_dur = self.current_clip.transition_in_dur
            else:
                prev_c.transition_out = "None"
        if next_c:
            if tr_out != "None":
                next_c.transition_in = tr_out
                next_c.transition_in_dur = self.current_clip.transition_out_dur
            else:
                next_c.transition_in = "None"

        self._update_trans_badges()
        self.timeline.update()
        self.clip_updated.emit()

    def _update_trans_badges(self):
        if not self.current_clip:
            self.lbl_in_mode.setText("")
            self.lbl_out_mode.setText("")
            return
        prev_c, next_c = self._find_adjacent_clips(self.current_clip)
        if self.current_clip.transition_in != "None":
            self.lbl_in_mode.setText("JOINED CUT" if prev_c else "SOLO IN")
        else:
            self.lbl_in_mode.setText("")
        if self.current_clip.transition_out != "None":
            self.lbl_out_mode.setText("JOINED CUT" if next_c else "SOLO OUT")
        else:
            self.lbl_out_mode.setText("")

    # ------------------------------------------------------------------------
    # GENERAL HANDLERS
    # ------------------------------------------------------------------------
    def _toggle_curve_section(self, checked: bool):
        self.curve_section.setVisible(checked)
        self.btn_toggle_curve.setText(("▾ " if checked else "▸ ") + "Keyframe Easing && Bezier Graph")

    def _toggle_rig_section(self, checked: bool):
        self.rig_box.setVisible(checked)
        self.btn_toggle_rig.setText(("▾ " if checked else "▸ ") + "Character Bone Rigging")

    def _add_kf_slider(self, parent_lay, label: str, prop: str, mn: int, mx: int, default: int, mult: float):
        row = QVBoxLayout()
        row.setSpacing(2)
        hdr = QHBoxLayout()
        hdr.addWidget(QLabel(label))
        val_lbl = QLabel(str(default))
        val_lbl.setStyleSheet("color: #8A909E; font-family: monospace;")
        hdr.addStretch()
        hdr.addWidget(val_lbl)
        btn_kf = QPushButton()
        btn_kf.setFixedSize(24, 22)
        btn_kf.setToolTip(f"Keyframe {label} at Playhead")
        btn_kf.setIcon(get_icon("keyframe", "#E53935", 13))
        btn_kf.clicked.connect(lambda: self._add_keyframe_for(prop, slider.value() * mult))
        hdr.addWidget(btn_kf)
        row.addLayout(hdr)
        slider = self._bind_interactive_slider(self._protect(QSlider(Qt.Horizontal)))
        slider.setRange(mn, mx)
        slider.setValue(default)
        slider.valueChanged.connect(lambda v: self._on_transform_slider(prop, v, mult, val_lbl))
        row.addWidget(slider)
        parent_lay.addLayout(row)
        return slider

    def _on_transform_slider(self, prop: str, raw_val: int, mult: float, val_lbl: QLabel):
        val_lbl.setText(str(raw_val))
        if self._building or not self.current_clip:
            return
        val = round(raw_val * mult, 3)
        setattr(self.current_clip, prop, val)
        if self.auto_key or bool(self.current_clip.keyframes.get(prop)):
            lt = max(0.0, self.timeline.playhead_sec - self.current_clip.start_sec)
            kf_list = self.current_clip.keyframes.setdefault(prop, [])
            set_keyframe(kf_list, lt, val, self.ease_combo.currentText(), self.graph_editor.get_bezier())
            self.timeline.update()
        self._transform_debounce.start()

    def _apply_speed(self, spd: float):
        spd = max(0.25, min(4.0, round(float(spd), 2)))
        self._building = True
        self.spin_speed.setValue(spd)
        self.sl_speed.setValue(int(round(spd * 100)))
        self._building = False
        if not self.current_clip:
            return
        self.current_clip.speed = spd
        base_dur = getattr(self.current_clip, "orig_duration_sec", self.current_clip.duration_sec)
        self.current_clip.duration_sec = max(0.2, round(base_dur / spd, 3))
        self.timeline.update()
        self._speed_debounce.start()

    def _on_speed_spin(self, val: float):
        if not self._building:
            self._apply_speed(val)

    def _on_speed_slider(self, val: int):
        if not self._building:
            self._apply_speed(val / 100.0)

    def _on_reverse_toggled(self, state: bool):
        if self._building or not self.current_clip:
            return
        if self.current_clip.media_type == "video":
            self.request_reverse_toggle.emit(self.current_clip, bool(state))
            return
        self.current_clip.reversed = state
        self.timeline.update()
        self._transform_debounce.start()

    def _add_volume_keyframe(self):
        if not self.current_clip:
            return
        lt = max(0.0, self.timeline.playhead_sec - self.current_clip.start_sec)
        set_keyframe(
            self.current_clip.keyframes.setdefault("volume", []),
            lt,
            float(self.sl_vol.value()),
            self.ease_combo.currentText(),
            self.graph_editor.get_bezier(),
        )
        self.btn_vol_kf.setIcon(get_icon("keyframe", "#F59E0B", 13))
        self.timeline.update()
        self.audio_params_changed.emit()

    def _clear_volume_keyframes(self):
        if not self.current_clip:
            return
        self.current_clip.keyframes.pop("volume", None)
        self.btn_vol_kf.setIcon(get_icon("keyframe", "#E53935", 13))
        self.timeline.update()
        self.audio_params_changed.emit()

    def _on_vol_changed(self, val: int):
        self.lbl_vol.setText(f"{val}%")
        if self._building or not self.current_clip:
            return
        self.current_clip.volume = val
        if self.auto_key or bool(self.current_clip.keyframes.get("volume")):
            lt = max(0.0, self.timeline.playhead_sec - self.current_clip.start_sec)
            set_keyframe(
                self.current_clip.keyframes.setdefault("volume", []),
                lt,
                float(val),
                self.ease_combo.currentText(),
                self.graph_editor.get_bezier(),
            )
            self.timeline.update()
        self._audio_debounce.start()

    def _on_mute_toggled(self, state: bool):
        if self._building or not self.current_clip:
            return
        self.current_clip.muted = state
        self.timeline.update()
        self.audio_params_changed.emit()

    def _on_fade_in(self, raw: int):
        sec = round(raw / 10.0, 1)
        self.lbl_fi.setText(f"{sec:.1f}s")
        if self._building or not self.current_clip:
            return
        self.current_clip.fade_in_sec = sec
        self.timeline.update()
        self._audio_debounce.start()

    def _on_fade_out(self, raw: int):
        sec = round(raw / 10.0, 1)
        self.lbl_fo.setText(f"{sec:.1f}s")
        if self._building or not self.current_clip:
            return
        self.current_clip.fade_out_sec = sec
        self.timeline.update()
        self._audio_debounce.start()

    def _on_draw_mode_toggled(self, checked: bool):
        self.btn_draw_toggle.setText("Draw on Screen (Active)" if checked else "Enable Screen Drawing")
        self.draw_mode_toggled.emit(checked)

    def _pick_marker_color(self):
        c = QColorDialog.getColor(QColor(self._marker_color), self)
        if c.isValid():
            self._marker_color = c.name()
            self._emit_marker_style()

    def _emit_marker_style(self, *_):
        alpha = 0.42 if self.chk_highlighter.isChecked() else 1.0
        self.marker_style_changed.emit(self._marker_color, self.sl_marker_size.value(), alpha)

    def _undo_marker_stroke(self):
        if self.current_clip and self.current_clip.media_type == "marker" and self.current_clip.strokes:
            self.current_clip.strokes.pop()
            self._transform_debounce.start()

    def _clear_marker_strokes(self):
        if self.current_clip and self.current_clip.media_type == "marker":
            self.current_clip.strokes.clear()
            self._transform_debounce.start()

    def _add_keyframe_for(self, prop: str, value: float):
        if not self.current_clip:
            return
        lt = max(0.0, self.timeline.playhead_sec - self.current_clip.start_sec)
        kf_list = self.current_clip.keyframes.setdefault(prop, [])
        set_keyframe(kf_list, lt, value, self.ease_combo.currentText(), self.graph_editor.get_bezier())
        self.timeline.update()
        self.clip_updated.emit()

    def _refresh_bone_list(self):
        self.bone_list.clear()
        if not self.current_clip:
            return
        for i, b in enumerate(self.current_clip.bones):
            par = self.current_clip.bones[b["parent"]]["name"] if 0 <= b["parent"] < len(self.current_clip.bones) else "Root"
            self.bone_list.addItem(f"{i+1}. {b['name']}  ({par})")

    def _on_rig_edit_toggled(self, checked: bool):
        self.btn_rig_edit.setText("Edit Rig (Active)" if checked else "Edit Rig (Click to Place)")
        self.rig_edit_mode_toggled.emit(checked)

    def _reset_pose(self):
        if not self.current_clip:
            return
        reset_bone_pose(self.current_clip)
        self._on_bone_selected(self.bone_list.currentRow())
        self.clip_updated.emit()

    def _on_bone_radius_slider(self, val: int):
        row = self.bone_list.currentRow()
        if self._building or not self.current_clip or not (0 <= row < len(self.current_clip.bones)):
            return
        self.current_clip.bones[row]["radius"] = round(val / 100.0, 2)
        self._fx_debounce.start()

    def _build_6part_puppet(self):
        if not self.current_clip:
            return
        build_default_puppet(self.current_clip)
        self._refresh_bone_list()
        self.clip_updated.emit()

    def _on_bone_selected(self, row: int):
        if not self.current_clip or not (0 <= row < len(self.current_clip.bones)):
            return
        ang = int(round(float(self.current_clip.bones[row].get("angle", 0.0))))
        self.sl_limb_ang.blockSignals(True)
        self.sl_limb_ang.setValue(ang)
        self.sl_limb_ang.blockSignals(False)
        self.lbl_limb_ang.setText(f"{ang}°")
        rad = int(round(float(self.current_clip.bones[row].get("radius", 0.22)) * 100))
        self.sl_bone_rad.blockSignals(True)
        self.sl_bone_rad.setValue(rad)
        self.sl_bone_rad.blockSignals(False)

    def _on_limb_angle_slider(self, val: int):
        self.lbl_limb_ang.setText(f"{val}°")
        row = self.bone_list.currentRow()
        if self._building or not self.current_clip or not (0 <= row < len(self.current_clip.bones)):
            return
        self.current_clip.bones[row]["angle"] = float(val)
        kf_key = f"limb_{row}_angle"
        if self.auto_key or bool(self.current_clip.keyframes.get(kf_key)):
            lt = max(0.0, self.timeline.playhead_sec - self.current_clip.start_sec)
            set_keyframe(self.current_clip.keyframes.setdefault(kf_key, []), lt, float(val), self.ease_combo.currentText(), self.graph_editor.get_bezier())
            self.timeline.update()
        self._fx_debounce.start()

    def _attach_limb_png(self):
        row = self.bone_list.currentRow()
        if not self.current_clip or not (0 <= row < len(self.current_clip.bones)):
            return
        path, _ = QFileDialog.getOpenFileName(self, "Select Cutout Limb PNG", "", "Images (*.png *.webp *.jpg)")
        if path:
            self.current_clip.bones[row]["part_path"] = path
            self.clip_updated.emit()

    def _on_mg_title(self, txt: str):
        if not self._building and self.current_clip:
            self.current_clip.text_content = txt
            self.clip_updated.emit()

    def _on_mg_sub(self, txt: str):
        if not self._building and self.current_clip:
            self.current_clip.mograph_subtitle = txt
            self.clip_updated.emit()

    def _on_mg_spd(self, val: float):
        if not self._building and self.current_clip:
            self.current_clip.mograph_speed = round(val, 2)
            self.clip_updated.emit()

    def _pick_stroke_color(self):
        if not self.current_clip:
            return
        c = QColorDialog.getColor(QColor(self.current_clip.stroke_color), self)
        if c.isValid():
            self.current_clip.stroke_color = c.name()
            self.clip_updated.emit()

    def _add_bone(self):
        if not self.current_clip:
            return
        add_bone_joint(self.current_clip)
        self._refresh_bone_list()
        self.clip_updated.emit()

    def _rename_bone(self):
        row = self.bone_list.currentRow()
        if not self.current_clip or not (0 <= row < len(self.current_clip.bones)):
            return
        name, ok = QInputDialog.getText(self, "Rename Joint", "Joint name:", text=self.current_clip.bones[row]["name"])
        if ok and name.strip():
            self.current_clip.bones[row]["name"] = name.strip()
            self._refresh_bone_list()
            self.clip_updated.emit()

    def _delete_selected_bone(self):
        row = self.bone_list.currentRow()
        if not self.current_clip or not (0 <= row < len(self.current_clip.bones)):
            return
        delete_bone_joint(self.current_clip, row)
        self._refresh_bone_list()
        self.clip_updated.emit()

    def _kf_pose(self):
        if not self.current_clip or not self.current_clip.bones:
            return
        lt = max(0.0, self.timeline.playhead_sec - self.current_clip.start_sec)
        keyframe_bone_pose(self.current_clip, lt, self.ease_combo.currentText(), self.graph_editor.get_bezier())
        self.timeline.update()
        self.clip_updated.emit()

    def _clear_rig(self):
        if not self.current_clip:
            return
        self.current_clip.bones.clear()
        self._refresh_bone_list()
        self.clip_updated.emit()

    def _pick_light_color(self):
        if not self.current_clip:
            return
        c = QColorDialog.getColor(QColor(self.current_clip.light_color), self)
        if c.isValid():
            self.current_clip.light_color = c.name()
            self.btn_light_col.setStyleSheet(f"background-color: {c.name()}; color: #000000; font-weight: 700;")
            self.clip_updated.emit()

    def _on_light_style(self, st: str):
        if not self._building and self.current_clip:
            self.current_clip.light_style = st
            self.clip_updated.emit()

    def _on_light_int(self, val: int):
        if not self._building and self.current_clip:
            self.current_clip.light_intensity = val
            self._transform_debounce.start()

    def _on_light_rad(self, val: int):
        if not self._building and self.current_clip:
            self.current_clip.light_radius = round(val / 100.0, 2)
            self._transform_debounce.start()

    def _on_ph_mode(self, mode: str):
        if not self._building and self.current_clip:
            self.current_clip.placeholder_mode = mode
            self.clip_updated.emit()

    def _on_text_changed(self, text: str):
        if not self._building and self.current_clip:
            self.current_clip.text_content = text
            self.clip_updated.emit()

    def set_extra_fonts(self, font_families: list[str]):
        """Merges bundled Creator Kit font families into the Text Inspector's font dropdown."""
        if not hasattr(self, "combo_font"):
            return
        cur = self.combo_font.currentText()
        merged = list(self._base_fonts)
        for fam in (font_families or []):
            if fam and fam not in merged:
                merged.append(fam)
        self.combo_font.blockSignals(True)
        self.combo_font.clear()
        self.combo_font.addItems(merged)
        idx = self.combo_font.findText(cur)
        if idx >= 0:
            self.combo_font.setCurrentIndex(idx)
        self.combo_font.blockSignals(False)

    def _on_font_changed(self, fam: str):
        if not self._building and self.current_clip:
            self.current_clip.font_family = fam
            self.clip_updated.emit()

    def _on_fsize_changed(self, sz: int):
        if not self._building and self.current_clip:
            self.current_clip.font_size = sz
            self.clip_updated.emit()

    def _on_overflow_changed(self, mode: str):
        if not self._building and self.current_clip:
            self.current_clip.text_overflow = mode
            self.clip_updated.emit()

    def _on_text_anim_changed(self, anim: str):
        if not self._building and self.current_clip:
            self.current_clip.text_anim = anim
            self.clip_updated.emit()

    def _on_blend_mode_changed(self, mode: str):
        if not self._building and self.current_clip:
            self.current_clip.blend_mode = mode
            self.clip_updated.emit()

    def _pick_text_stroke_color(self):
        if not self.current_clip:
            return
        c = QColorDialog.getColor(QColor(getattr(self.current_clip, "text_stroke_color", "#000000")), self)
        if c.isValid():
            self.current_clip.text_stroke_color = c.name()
            self.clip_updated.emit()

    def _on_txt_stroke_w(self, val: int):
        if not self._building and self.current_clip:
            self.current_clip.text_stroke_width = int(val)
            self.clip_updated.emit()

    def _pick_text_glow_color(self):
        if not self.current_clip:
            return
        cur = getattr(self.current_clip, "text_glow_color", "none")
        c = QColorDialog.getColor(QColor(cur if cur != "none" else "#FF1E1E"), self)
        if c.isValid():
            self.current_clip.text_glow_color = c.name()
            if getattr(self.current_clip, "text_glow_radius", 0) == 0:
                self.current_clip.text_glow_radius = 12
                self.spin_txt_glow_r.setValue(12)
            self.clip_updated.emit()

    def _on_txt_glow_r(self, val: int):
        if not self._building and self.current_clip:
            self.current_clip.text_glow_radius = int(val)
            if val > 0 and getattr(self.current_clip, "text_glow_color", "none") == "none":
                self.current_clip.text_glow_color = "#FF1E1E"
            self.clip_updated.emit()

    def _pick_text_hl_color(self):
        if not self.current_clip:
            return
        c = QColorDialog.getColor(QColor(getattr(self.current_clip, "text_highlight_color", "#E53935")), self)
        if c.isValid():
            self.current_clip.text_highlight_color = c.name()
            self.clip_updated.emit()

    def _clear_bg_color(self):
        if self.current_clip:
            self.current_clip.bg_color = "none"
            self.clip_updated.emit()

    def _save_custom_text_style(self):
        if not self.current_clip or self.current_clip.media_type != "text":
            return
        name, ok = QInputDialog.getText(self, "Save Custom Text Style", "Preset Name:")
        if ok and name.strip():
            preset = extract_text_preset_from_clip(self.current_clip, name.strip())
            self.custom_text_saved.emit(preset)

    def _pick_fill_color(self):
        if not self.current_clip:
            return
        c = QColorDialog.getColor(QColor(self.current_clip.fill_color), self)
        if c.isValid():
            self.current_clip.fill_color = c.name()
            self.clip_updated.emit()

    def _pick_bg_color(self):
        if not self.current_clip:
            return
        cur = self.current_clip.bg_color if self.current_clip.bg_color != "none" else "#000000"
        c = QColorDialog.getColor(QColor(cur), self)
        if c.isValid():
            self.current_clip.bg_color = c.name()
            self.clip_updated.emit()

    def _on_shape_kind_changed(self, kind: str):
        if not self._building and self.current_clip:
            self.current_clip.shape_kind = kind
            self.current_clip.name = kind
            self.timeline.update()
            self.clip_updated.emit()

    def _on_shape_sw_changed(self, val: int):
        self.lbl_shape_sw.setText(f"{val} px")
        if not self._building and self.current_clip:
            self.current_clip.shape_stroke_width = int(val)
            self._transform_debounce.start()

    def _on_shape_nofill_toggled(self, state: bool):
        if not self._building and self.current_clip:
            self.current_clip.shape_no_fill = bool(state)
            self.clip_updated.emit()

    def _on_shape_full_toggled(self, state: bool):
        if not self._building and self.current_clip:
            self.current_clip.shape_fullscreen = bool(state)
            self.clip_updated.emit()

    def _fit_shape_fullscreen(self):
        if not self.current_clip or self.current_clip.media_type != "shape":
            return
        self.current_clip.shape_fullscreen = True
        self.current_clip.pos_x = 0.5
        self.current_clip.pos_y = 0.5
        self.current_clip.scale = 1.0
        self.current_clip.scale_x = 1.0
        self.current_clip.scale_y = 1.0
        self.current_clip.rotation = 0.0
        self.set_clip(self.current_clip)
        self.clip_updated.emit()

    def _on_crop_changed(self, field: str, val: int, lbl: QLabel):
        lbl.setText(f"{val}%")
        if self._building or not self.current_clip:
            return
        setattr(self.current_clip, field, round(val / 100.0, 3))
        self._fx_debounce.start()

    def _reset_crop(self):
        if not self.current_clip:
            return
        for k in ("crop_left", "crop_right", "crop_top", "crop_bottom"):
            setattr(self.current_clip, k, 0.0)
        self.set_clip(self.current_clip)
        self.clip_updated.emit()

    def _on_bg_remove_toggled(self, state: bool):
        if not self._building and self.current_clip:
            self.current_clip.bg_removed = bool(state)
            self.clip_updated.emit()

    def _on_bg_tol_changed(self, val: int):
        self.lbl_bg_tol.setText(f"Tol: {val}")
        if not self._building and self.current_clip:
            self.current_clip.bg_remove_tol = int(val)
            self._fx_debounce.start()

    # ------------------------------------------------------------------------
    # POPULATE INSPECTOR FOR SELECTED CLIP
    # ------------------------------------------------------------------------
    def set_clip(self, clip):
        self.current_clip = clip
        self._building = True
        self.color_grading.set_target_clip(clip)

        is_visual = clip is not None and clip.media_type in ("video", "image", "text", "shape", "placeholder")
        is_marker = clip is not None and clip.media_type == "marker"
        is_light = clip is not None and clip.media_type == "light"
        is_ph = clip is not None and clip.media_type == "placeholder"
        is_mg = clip is not None and clip.media_type == "mograph"
        is_adj = clip is not None and clip.media_type == "adjustment"
        has_vfx = is_visual or is_adj
        has_speed = clip is not None and clip.media_type in ("video", "audio")
        has_audio_ctrl = clip is not None and clip.media_type in ("audio", "video")

        self.lbl_empty_basic.setVisible(clip is None)
        self.kf_bar.setVisible(is_visual)
        self.clip_action_box.setVisible(clip is not None and clip.media_type == "video")
        self.light_layer_box.setVisible(is_light)
        self.placeholder_box.setVisible(is_ph)
        self.mograph_box.setVisible(is_mg)
        self.marker_box.setVisible(is_marker)
        is_shape = clip is not None and clip.media_type == "shape"
        is_media = clip is not None and clip.media_type in ("video", "image")
        is_trans_ok = is_visual or is_adj
        self.content_box.setVisible(clip is not None and clip.media_type == "text")
        self.text_style_wrap.setVisible(clip is not None and clip.media_type == "text")
        self.shape_box.setVisible(is_shape)
        self.transform_box.setVisible(is_visual or is_adj)
        self.crop_bg_box.setVisible(is_media)
        self.btn_toggle_rig.setVisible(is_media)
        if not self.btn_toggle_rig.isVisible():
            self.rig_box.setVisible(False)

        self.lbl_trans_hint.setVisible(not is_trans_ok)
        self.trans_panel.setVisible(is_trans_ok)
        self.lbl_speed_hint.setVisible(not has_speed)
        self.speed_panel.setVisible(has_speed)
        self.lbl_audio_hint.setVisible(not has_audio_ctrl)
        self.audio_box.setVisible(has_audio_ctrl)
        self.btn_detach_audio.setVisible(clip is not None and clip.media_type == "video")

        if not clip:
            self.lbl_title.setText("No Clip Selected")
            self.lbl_type_pill.setText("")
            self._rebuild_fx_cards(self.fx_container, [], False)
            self._rebuild_fx_cards(self.afx_container, [], True)
            self._building = False
            return

        self.lbl_title.setText(clip.name[:24])
        self.lbl_type_pill.setText(clip.media_type.upper())

        if clip.media_type == "text":
            self.txt_edit.setVisible(True)
            self.txt_edit.setText(clip.text_content)
            self.combo_font.setCurrentText(getattr(clip, "font_family", "Inter"))
            self.spin_fsize.setValue(int(clip.font_size))
            self.combo_overflow.setCurrentText(getattr(clip, "text_overflow", "Auto-Expand"))
            self.combo_text_anim.setCurrentText(getattr(clip, "text_anim", "None"))
            self.spin_txt_stroke_w.setValue(int(getattr(clip, "text_stroke_width", 0)))
            self.spin_txt_glow_r.setValue(int(getattr(clip, "text_glow_radius", 0)))
        elif clip.media_type == "shape":
            self.combo_shape_kind.setCurrentText(getattr(clip, "shape_kind", "Rounded Box"))
            sw = int(getattr(clip, "shape_stroke_width", 3))
            self.sl_shape_sw.setValue(sw)
            self.lbl_shape_sw.setText(f"{sw} px")
            self.chk_shape_nofill.setChecked(bool(getattr(clip, "shape_no_fill", False)))
            self.chk_shape_full.setChecked(bool(getattr(clip, "shape_fullscreen", False)))
            self.btn_shape_fill.setStyleSheet(f"background-color: {clip.fill_color}; color: #FFFFFF; font-weight: 700;")
            self.btn_shape_stroke.setStyleSheet(f"background-color: {clip.stroke_color}; color: #000000; font-weight: 700;")

        if is_light:
            self.btn_light_col.setStyleSheet(f"background-color: {clip.light_color}; color: #000000; font-weight: 700;")
            self.combo_light_style.setCurrentText(getattr(clip, "light_style", "Point Glow"))
            self.sl_lint.setValue(int(getattr(clip, "light_intensity", 75)))
            self.sl_lrad.setValue(int(round(clip.light_radius * 100)))

        if is_ph:
            self.combo_ph_mode.setCurrentText(getattr(clip, "placeholder_mode", "Grid"))

        if has_speed:
            self.spin_speed.setValue(clip.speed)
            self.sl_speed.setValue(int(round(clip.speed * 100)))
            self.chk_reverse.setChecked(clip.reversed)

        if is_mg:
            self.mg_title_edit.setText(clip.text_content)
            self.mg_sub_edit.setText(getattr(clip, "mograph_subtitle", ""))
            self.spin_mg_spd.setValue(float(getattr(clip, "mograph_speed", 1.0)))

        if is_visual or is_adj:
            lt = max(0.0, self.timeline.playhead_sec - clip.start_sec)
            ex = evaluate_property(clip.pos_x, clip.keyframes.get("pos_x", []), lt)
            ey = evaluate_property(clip.pos_y, clip.keyframes.get("pos_y", []), lt)
            esc = evaluate_property(clip.scale, clip.keyframes.get("scale", []), lt)
            esx = evaluate_property(getattr(clip, "scale_x", 1.0), clip.keyframes.get("scale_x", []), lt)
            esy = evaluate_property(getattr(clip, "scale_y", 1.0), clip.keyframes.get("scale_y", []), lt)
            erot = evaluate_property(clip.rotation, clip.keyframes.get("rotation", []), lt)
            eop = evaluate_property(clip.opacity, clip.keyframes.get("opacity", []), lt)
            self.sl_x.setValue(int(round(ex * 100)))
            self.sl_y.setValue(int(round(ey * 100)))
            self.sl_scale.setValue(int(round(esc * 100)))
            self.sl_scale_x.setValue(int(round(esx * 100)))
            self.sl_scale_y.setValue(int(round(esy * 100)))
            self.sl_rot.setValue(int(round(erot)))
            self.sl_op.setValue(int(round(eop)))
            self.combo_blend.setCurrentText(getattr(clip, "blend_mode", "Normal"))
            if is_media:
                for sl_c, lb_c, fk in [
                    (self.sl_crop_l, self.lbl_crop_l, "crop_left"),
                    (self.sl_crop_r, self.lbl_crop_r, "crop_right"),
                    (self.sl_crop_t, self.lbl_crop_t, "crop_top"),
                    (self.sl_crop_b, self.lbl_crop_b, "crop_bottom"),
                ]:
                    cv = int(round(float(getattr(clip, fk, 0.0)) * 100))
                    sl_c.setValue(cv)
                    lb_c.setText(f"{cv}%")
                self.chk_bg_remove.setChecked(bool(getattr(clip, "bg_removed", False)))
                tol_v = int(getattr(clip, "bg_remove_tol", 32))
                self.sl_bg_tol.setValue(tol_v)
                self.lbl_bg_tol.setText(f"Tol: {tol_v}")

            self.combo_tr_in.setCurrentText(clip.transition_in)
            self.combo_tr_out.setCurrentText(clip.transition_out)
            in_d = float(getattr(clip, "transition_in_dur", clip.transition_dur))
            out_d = float(getattr(clip, "transition_out_dur", clip.transition_dur))
            self.spin_tr_in_dur.setValue(in_d)
            self.sl_tr_in_dur.setValue(int(round(in_d * 100)))
            self.spin_tr_out_dur.setValue(out_d)
            self.sl_tr_out_dur.setValue(int(round(out_d * 100)))
            self._update_trans_badges()
            self._refresh_bone_list()

        if has_audio_ctrl:
            vol_kfs = clip.keyframes.get("volume", [])
            if vol_kfs:
                lt_a = max(0.0, self.timeline.playhead_sec - clip.start_sec)
                ev_vol = int(round(evaluate_property(float(clip.volume), vol_kfs, lt_a)))
            else:
                ev_vol = int(clip.volume)
            self.sl_vol.setValue(max(0, min(200, ev_vol)))
            self.lbl_vol.setText(f"{ev_vol}%")
            self.btn_vol_kf.setIcon(get_icon("keyframe", "#F59E0B" if vol_kfs else "#E53935", 13))
            self.btn_vol_kf_clr.setVisible(bool(vol_kfs))
            self.chk_mute.setChecked(bool(clip.muted))
            self.sl_fade_in.setValue(int(round(getattr(clip, "fade_in_sec", 0.0) * 10)))
            self.lbl_fi.setText(f"{getattr(clip, 'fade_in_sec', 0.0):.1f}s")
            self.sl_fade_out.setValue(int(round(getattr(clip, "fade_out_sec", 0.0) * 10)))
            self.lbl_fo.setText(f"{getattr(clip, 'fade_out_sec', 0.0):.1f}s")

        self.draw_mode_toggled.emit(is_marker and self.btn_draw_toggle.isChecked())
        self._rebuild_fx_cards(self.fx_container, clip.fx_stack if has_vfx else [], False)
        self._rebuild_fx_cards(self.afx_container, clip.audio_fx_stack if has_audio_ctrl else [], True)
        self._building = False

    # ------------------------------------------------------------------------
    # STACKABLE FX CARDS (INCLUDING MULTI-COLOR CHROMA KEY CARDS WITH DELETE)
    # ------------------------------------------------------------------------
    def _rebuild_fx_cards(self, container: QVBoxLayout, fx_list: list, is_audio: bool):
        while container.count():
            item = container.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        if not is_audio:
            self._update_fx_perf_warning()
        if not self.current_clip:
            return
        if is_audio and self.current_clip.media_type not in ("audio", "video"):
            return
        if not is_audio and self.current_clip.media_type not in ("video", "image", "text", "shape", "placeholder", "adjustment"):
            return

        if not fx_list:
            tab_name = "Audio" if is_audio else "FX"
            lbl = QLabel(f"No effects applied yet. Add any effect from the left {tab_name} panel.")
            lbl.setWordWrap(True)
            lbl.setStyleSheet("color: #8A909E; font-size: 12px;")
            container.addWidget(lbl)
            return

        for idx, fx in enumerate(fx_list):
            if not is_audio and fx.get("id") == "chroma_green":
                container.addWidget(self._make_chroma_fx_card(idx, fx))
            elif not is_audio and fx.get("id") == "particle_rain":
                container.addWidget(self._make_particle_rain_card(idx, fx))
            else:
                container.addWidget(self._make_standard_fx_card(idx, fx, is_audio))

    def _make_standard_fx_card(self, idx: int, fx: dict, is_audio: bool) -> QFrame:
        card = QFrame()
        card.setObjectName("SubCard")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(8, 6, 8, 6)
        cl.setSpacing(4)
        top = QHBoxLayout()
        chk = QCheckBox(fx["name"])
        chk.setChecked(fx.get("enabled", True))
        chk.toggled.connect(lambda state, f=fx: self._toggle_fx(f, state))
        btn_del = QPushButton()
        btn_del.setFixedSize(24, 24)
        btn_del.setToolTip("Remove Effect")
        btn_del.setIcon(get_icon("trash", "#E53935", 14))
        btn_del.clicked.connect(lambda _, i=idx, a=is_audio: self._remove_fx(i, a))
        top.addWidget(chk, 1)
        top.addWidget(btn_del)
        cl.addLayout(top)
        fx.setdefault("uid", f"{fx['id']}_{idx}")
        lt = max(0.0, self.timeline.playhead_sec - self.current_clip.start_sec) if self.current_clip else 0.0
        cur_int = int(round(eval_fx_param(self.current_clip, fx, "intensity", fx.get("intensity", 50), lt))) if (not is_audio and self.current_clip) else int(fx.get("intensity", 50))
        sl_row = QHBoxLayout()
        sl = self._bind_interactive_slider(self._protect(QSlider(Qt.Horizontal)))
        sl.setRange(0, 100)
        sl.setValue(cur_int)
        sl.valueChanged.connect(lambda v, f=fx, a=is_audio: self._set_fx_intensity(f, v, is_audio=a))
        sl_row.addWidget(sl, 1)
        if not is_audio:
            kf_key = f"fx_{fx['uid']}_intensity"
            has_kf = bool(self.current_clip and self.current_clip.keyframes.get(kf_key))
            btn_kf = QPushButton()
            btn_kf.setFixedSize(24, 22)
            btn_kf.setToolTip(f"Keyframe {fx['name']} Intensity at Playhead")
            btn_kf.setIcon(get_icon("keyframe", "#F59E0B" if has_kf else "#E53935", 13))
            btn_kf.clicked.connect(lambda _, f=fx, s=sl: self._add_fx_keyframe(f, "intensity", float(s.value())))
            sl_row.addWidget(btn_kf)
        cl.addLayout(sl_row)
        return card

    def _make_particle_rain_card(self, idx: int, fx: dict) -> QFrame:
        fx.setdefault("count", 28)
        fx.setdefault("rain_speed", 1.2)
        fx.setdefault("copy_scale", 0.30)
        fx.setdefault("pattern", "Rain Down")

        card = QFrame()
        card.setObjectName("SubCard")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(10, 8, 10, 8)
        cl.setSpacing(6)

        top = QHBoxLayout()
        chk = QCheckBox("Particle Rain / Multiply")
        chk.setStyleSheet("font-weight: 700;")
        chk.setChecked(fx.get("enabled", True))
        chk.toggled.connect(lambda state, f=fx: self._toggle_fx(f, state))
        btn_del = QPushButton()
        btn_del.setFixedSize(24, 24)
        btn_del.setToolTip("Remove Effect")
        btn_del.setIcon(get_icon("trash", "#E53935", 14))
        btn_del.clicked.connect(lambda _, i=idx: self._remove_fx(i, False))
        top.addWidget(chk, 1)
        top.addWidget(btn_del)
        cl.addLayout(top)

        pat_cb = self._protect(QComboBox())
        pat_cb.addItems(["Rain Down", "Float Up", "Burst / Explode", "Grid Tile"])
        pat_cb.setCurrentText(str(fx.get("pattern", "Rain Down")))
        pat_cb.currentTextChanged.connect(lambda txt, f=fx: self._update_ck_field(f, "pattern", txt, immediate=True))
        cl.addWidget(pat_cb)

        fx.setdefault("uid", f"{fx['id']}_{idx}")
        lt = max(0.0, self.timeline.playhead_sec - self.current_clip.start_sec) if self.current_clip else 0.0

        def add_pr_sl(label: str, key: str, mn: int, mx: int, mult: float = 1.0, suffix: str = ""):
            ev_v = eval_fx_param(self.current_clip, fx, key, float(fx.get(key, mn * mult)), lt) if self.current_clip else float(fx.get(key, mn * mult))
            cur = int(round(ev_v / mult))
            r = QHBoxLayout()
            r.addWidget(QLabel(label))
            vl = QLabel(f"{cur}{suffix}")
            vl.setStyleSheet("color: #8A909E; font-family: monospace; font-size: 11px;")
            r.addStretch()
            r.addWidget(vl)
            kf_key = f"fx_{fx['uid']}_{key}"
            has_kf = bool(self.current_clip and self.current_clip.keyframes.get(kf_key))
            btn_kf = QPushButton()
            btn_kf.setFixedSize(22, 20)
            btn_kf.setToolTip(f"Keyframe {label} at Playhead")
            btn_kf.setIcon(get_icon("keyframe", "#F59E0B" if has_kf else "#E53935", 12))
            r.addWidget(btn_kf)
            cl.addLayout(r)
            sl = self._bind_interactive_slider(self._protect(QSlider(Qt.Horizontal)))
            sl.setRange(mn, mx)
            sl.setValue(cur)
            btn_kf.clicked.connect(lambda _, f=fx, k=key, m=mult, s=sl: self._add_fx_keyframe(f, k, round(s.value() * m, 3) if m != 1.0 else float(s.value())))
            sl.valueChanged.connect(lambda v, f=fx, k=key, m=mult, lb=vl, sf=suffix: (lb.setText(f"{v}{sf}"), self._set_fx_param_val(f, k, round(v * m, 2) if m != 1.0 else int(v))))
            cl.addWidget(sl)

        add_pr_sl("Copies Count:", "count", 4, 80, 1.0, "")
        add_pr_sl("Fall Speed:", "rain_speed", 2, 35, 0.1, "x")
        add_pr_sl("Copy Size:", "copy_scale", 10, 75, 0.01, "%")
        return card

    def _make_chroma_fx_card(self, idx: int, fx: dict) -> QFrame:
        # Ensure all chroma keys exist on the fx dict
        for k, v in CHROMA_DEFAULTS.items():
            fx.setdefault(k, v)

        card = QFrame()
        card.setObjectName("SubCard")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(10, 8, 10, 8)
        cl.setSpacing(6)

        top = QHBoxLayout()
        chk = QCheckBox(f"Chroma Key #{idx + 1}")
        chk.setStyleSheet("font-weight: 700;")
        chk.setChecked(fx.get("enabled", True))
        chk.toggled.connect(lambda state, f=fx: self._toggle_fx(f, state))
        btn_del = QPushButton()
        btn_del.setFixedSize(24, 24)
        btn_del.setToolTip("Remove Chroma Key")
        btn_del.setIcon(get_icon("trash", "#E53935", 14))
        btn_del.clicked.connect(lambda _, i=idx: self._remove_fx(i, False))
        top.addWidget(chk, 1)
        top.addWidget(btn_del)
        cl.addLayout(top)

        col_row = QHBoxLayout()
        hx = fx.get("color", "#00FF00")
        btn_col = QPushButton(hx)
        btn_col.setStyleSheet(f"background-color: {hx}; color: #000000; font-weight: 700;")
        btn_col.clicked.connect(lambda _, i=idx, f=fx: self._pick_fx_chroma_color(i, f))
        btn_eye = QPushButton("Eyedropper")
        btn_eye.setToolTip("Sample exact color from the Preview")
        btn_eye.clicked.connect(lambda _, i=idx: self._start_fx_eyedropper(i))
        col_row.addWidget(btn_col, 1)
        col_row.addWidget(btn_eye)
        cl.addLayout(col_row)

        mode_cb = self._protect(QComboBox())
        mode_cb.addItem("YUV Chroma (Green/Blue Screen)", "yuv")
        mode_cb.addItem("RGB Color (White/Black/Flat)", "rgb")
        mi = mode_cb.findData(fx.get("mode", "yuv"))
        if mi >= 0:
            mode_cb.setCurrentIndex(mi)
        mode_cb.currentIndexChanged.connect(lambda _, f=fx, cb=mode_cb: self._update_ck_field(f, "mode", cb.currentData() or "yuv", immediate=True))
        cl.addWidget(mode_cb)

        def add_ck_sl(label: str, field: str, mn: int, mx: int):
            r = QHBoxLayout()
            r.addWidget(QLabel(label))
            vl = QLabel(f"{int(round(fx.get(field, 0.2) * 100))}%")
            vl.setStyleSheet("color: #8A909E; font-family: monospace; font-size: 11px;")
            r.addStretch()
            r.addWidget(vl)
            cl.addLayout(r)
            sl = self._bind_interactive_slider(self._protect(QSlider(Qt.Horizontal)))
            sl.setRange(mn, mx)
            sl.setValue(int(round(fx.get(field, 0.2) * 100)))
            sl.valueChanged.connect(lambda v, f=fx, k=field, lbl=vl: (lbl.setText(f"{v}%"), self._update_ck_field(f, k, round(v / 100.0, 2), immediate=False)))
            cl.addWidget(sl)

        add_ck_sl("Similarity:", "similarity", 1, 80)
        add_ck_sl("Smoothness:", "blend", 0, 50)
        add_ck_sl("Spill Removal:", "spill", 0, 100)

        chk_inv = QCheckBox("Invert Key Mask")
        chk_inv.setChecked(bool(fx.get("invert", False)))
        chk_inv.toggled.connect(lambda state, f=fx: self._update_ck_field(f, "invert", state, immediate=True))
        cl.addWidget(chk_inv)
        return card

    def _pick_fx_chroma_color(self, idx: int, fx: dict):
        c = QColorDialog.getColor(QColor(fx.get("color", "#00FF00")), self)
        if c.isValid():
            fx["color"] = c.name()
            self.set_clip(self.current_clip)
            self.clip_updated.emit()

    def _start_fx_eyedropper(self, idx: int):
        self._eyedropper_fx_idx = idx
        self.request_eyedropper.emit(True)

    def _update_ck_field(self, fx: dict, key: str, val, immediate: bool = False):
        fx[key] = val
        if immediate:
            self.clip_updated.emit()
        else:
            self._fx_debounce.start()

    def _toggle_fx(self, fx: dict, enabled: bool):
        fx["enabled"] = enabled
        self._update_fx_perf_warning()
        self.timeline.update()
        self.clip_updated.emit()

    def _add_fx_keyframe(self, fx: dict, param: str, val: float):
        if not self.current_clip:
            return
        uid = fx.get("uid") or fx.get("id", "fx")
        fx["uid"] = uid
        kf_key = f"fx_{uid}_{param}"
        lt = max(0.0, self.timeline.playhead_sec - self.current_clip.start_sec)
        set_keyframe(
            self.current_clip.keyframes.setdefault(kf_key, []),
            lt,
            float(val),
            self.ease_combo.currentText(),
            self.graph_editor.get_bezier(),
        )
        self.timeline.update()
        self.clip_updated.emit()

    def _set_fx_param_val(self, fx: dict, param: str, val):
        fx[param] = val
        uid = fx.get("uid") or fx.get("id", "fx")
        fx["uid"] = uid
        kf_key = f"fx_{uid}_{param}"
        if self.current_clip and (self.auto_key or bool(self.current_clip.keyframes.get(kf_key))):
            lt = max(0.0, self.timeline.playhead_sec - self.current_clip.start_sec)
            set_keyframe(
                self.current_clip.keyframes.setdefault(kf_key, []),
                lt,
                float(val),
                self.ease_combo.currentText(),
                self.graph_editor.get_bezier(),
            )
            self.timeline.update()
        self._fx_debounce.start()

    def _set_fx_intensity(self, fx: dict, val: int, is_audio: bool = False):
        fx["intensity"] = val
        if is_audio:
            self._audio_debounce.start()
            return
        if self.current_clip:
            uid = fx.get("uid") or fx.get("id", "fx")
            fx["uid"] = uid
            kf_key = f"fx_{uid}_intensity"
            if self.auto_key or bool(self.current_clip.keyframes.get(kf_key)):
                lt = max(0.0, self.timeline.playhead_sec - self.current_clip.start_sec)
                set_keyframe(
                    self.current_clip.keyframes.setdefault(kf_key, []),
                    lt,
                    float(val),
                    self.ease_combo.currentText(),
                    self.graph_editor.get_bezier(),
                )
                self.timeline.update()
        self._fx_debounce.start()

    def _remove_fx(self, idx: int, is_audio: bool):
        if not self.current_clip:
            return
        target = self.current_clip.audio_fx_stack if is_audio else self.current_clip.fx_stack
        if 0 <= idx < len(target):
            target.pop(idx)
            self.set_clip(self.current_clip)
            self.timeline.update()
            self.clip_updated.emit()
