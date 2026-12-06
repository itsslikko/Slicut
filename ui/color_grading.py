# slicut/ui/color_grading.py
from pathlib import Path
from PySide6.QtCore import QEvent, QObject, QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel,
    QPushButton, QScrollArea, QSlider, QVBoxLayout, QWidget,
)


class _NoWheelFilter(QObject):
    def eventFilter(self, obj, event):
        if event.type() == QEvent.Wheel:
            event.ignore()
            return True
        return super().eventFilter(obj, event)


class ColorGradingPanel(QWidget):
    grading_changed = Signal(dict)
    interactive_drag_changed = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._wheel_guard = _NoWheelFilter(self)
        self._values = {
            "exposure": 0,
            "contrast": 0,
            "saturation": 0,
            "temperature": 0,
            "gamma": 0,
            "lut_path": "",
            "lut_intensity": 100,
        }
        self._sliders = {}
        self._labels = {}
        self._kit_luts: list[dict] = []
        self.apply_to_all = True
        self.target_clip = None
        self._global_values = dict(self._values)
        self._emit_timer = QTimer(self)
        self._emit_timer.setSingleShot(True)
        self._emit_timer.setInterval(30)
        self._emit_timer.timeout.connect(lambda: self.grading_changed.emit(self.get_values()))
        self._build_ui()

    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(12)

        hdr = QHBoxLayout()
        t = QLabel("Color Grading & 3D LUTs")
        t.setStyleSheet("font-weight: 700; font-size: 13px;")
        btn_reset = QPushButton("Reset")
        btn_reset.setObjectName("PillBtn")
        btn_reset.clicked.connect(self.reset_all)
        hdr.addWidget(t)
        hdr.addStretch()
        hdr.addWidget(btn_reset)
        lay.addLayout(hdr)

        self.chk_apply_all = QCheckBox("Apply to every clip")
        self.chk_apply_all.setChecked(True)
        self.chk_apply_all.setToolTip("When enabled, grading affects the complete timeline. When disabled, it affects only the selected clip.")
        self.chk_apply_all.toggled.connect(self._on_apply_all_toggled)
        lay.addWidget(self.chk_apply_all)
        self.lbl_scope = QLabel("Scope: All clips")
        self.lbl_scope.setStyleSheet("color: #8A909E; font-size: 11px;")
        lay.addWidget(self.lbl_scope)

        # 3D LUT (.cube) Card
        lut_card = QFrame()
        lut_card.setObjectName("SubCard")
        ll = QVBoxLayout(lut_card)
        ll.setContentsMargins(10, 8, 10, 8)
        ll.setSpacing(6)
        lut_hdr = QHBoxLayout()
        lut_hdr.addWidget(QLabel("3D LUT (.cube):"))
        btn_browse_lut = QPushButton("Browse...")
        btn_browse_lut.setObjectName("PillBtn")
        btn_browse_lut.clicked.connect(self._browse_lut)
        lut_hdr.addStretch()
        lut_hdr.addWidget(btn_browse_lut)
        ll.addLayout(lut_hdr)

        self.combo_lut = QComboBox()
        self.combo_lut.setFocusPolicy(Qt.StrongFocus)
        self.combo_lut.installEventFilter(self._wheel_guard)
        self.combo_lut.addItem("None", "")
        self.combo_lut.currentIndexChanged.connect(self._on_lut_combo_changed)
        ll.addWidget(self.combo_lut)

        li_row = QHBoxLayout()
        li_row.addWidget(QLabel("LUT Strength:"))
        self.lbl_lut_int = QLabel("100%")
        self.lbl_lut_int.setStyleSheet("color: #8A909E; font-family: monospace; font-size: 11px;")
        li_row.addStretch()
        li_row.addWidget(self.lbl_lut_int)
        ll.addLayout(li_row)

        self.sl_lut_int = QSlider(Qt.Horizontal)
        self.sl_lut_int.setRange(0, 100)
        self.sl_lut_int.setValue(100)
        self.sl_lut_int.setFocusPolicy(Qt.StrongFocus)
        self.sl_lut_int.installEventFilter(self._wheel_guard)
        self.sl_lut_int.sliderPressed.connect(lambda: self.interactive_drag_changed.emit(True))
        self.sl_lut_int.sliderReleased.connect(lambda: self.interactive_drag_changed.emit(False))
        self.sl_lut_int.valueChanged.connect(self._on_lut_int_changed)
        ll.addWidget(self.sl_lut_int)
        lay.addWidget(lut_card)

        specs = [
            ("exposure", "Exposure / Brightness", -100, 100),
            ("contrast", "Contrast", -100, 100),
            ("saturation", "Saturation", -100, 100),
            ("temperature", "Warmth / Temperature", -100, 100),
            ("gamma", "Midtones / Gamma", -100, 100),
        ]
        for key, label, mn, mx in specs:
            row = QVBoxLayout()
            row.setSpacing(4)
            rh = QHBoxLayout()
            rh.addWidget(QLabel(label))
            vl = QLabel("0")
            vl.setStyleSheet("color: #8A909E; font-family: monospace;")
            rh.addStretch()
            rh.addWidget(vl)
            row.addLayout(rh)

            sl = QSlider(Qt.Horizontal)
            sl.setRange(mn, mx)
            sl.setValue(0)
            sl.setFocusPolicy(Qt.StrongFocus)
            sl.installEventFilter(self._wheel_guard)
            sl.sliderPressed.connect(lambda: self.interactive_drag_changed.emit(True))
            sl.sliderReleased.connect(lambda: self.interactive_drag_changed.emit(False))
            sl.valueChanged.connect(lambda v, k=key: self._on_slider(k, v))
            row.addWidget(sl)

            self._sliders[key] = sl
            self._labels[key] = vl
            lay.addLayout(row)

        lay.addStretch()
        scroll.setWidget(body)
        outer.addWidget(scroll)

    def set_kit_luts(self, luts: list[dict]):
        self._kit_luts = list(luts or [])
        cur_path = str(self._values.get("lut_path", "") or "")
        self.combo_lut.blockSignals(True)
        self.combo_lut.clear()
        self.combo_lut.addItem("None", "")
        for item in self._kit_luts:
            self.combo_lut.addItem(item["name"], item["path"])
        if cur_path and self.combo_lut.findData(cur_path) < 0:
            self.combo_lut.addItem(Path(cur_path).stem, cur_path)
        idx = self.combo_lut.findData(cur_path)
        self.combo_lut.setCurrentIndex(idx if idx >= 0 else 0)
        self.combo_lut.blockSignals(False)

    def apply_lut_path(self, path: str, strength: int = 100):
        path = str(path or "")
        self.combo_lut.blockSignals(True)
        if path and self.combo_lut.findData(path) < 0:
            self.combo_lut.addItem(Path(path).stem.replace("_", " ").title(), path)
        idx = self.combo_lut.findData(path)
        self.combo_lut.setCurrentIndex(idx if idx >= 0 else 0)
        self.combo_lut.blockSignals(False)

        self.sl_lut_int.blockSignals(True)
        self.sl_lut_int.setValue(int(strength))
        self.sl_lut_int.blockSignals(False)
        self.lbl_lut_int.setText(f"{int(strength)}%")

        self._values["lut_path"] = path
        self._values["lut_intensity"] = int(strength)
        self._commit_values()

    def _browse_lut(self):
        path, _ = QFileDialog.getOpenFileName(self, "Select 3D LUT (.cube)", "", "3D LUT (*.cube)")
        if path:
            self.apply_lut_path(path, int(self.sl_lut_int.value()))

    def _on_lut_combo_changed(self):
        self._values["lut_path"] = str(self.combo_lut.currentData() or "")
        self._commit_values()

    def _on_lut_int_changed(self, val: int):
        self.lbl_lut_int.setText(f"{val}%")
        self._values["lut_intensity"] = int(val)
        self._commit_values()

    def _commit_values(self):
        if self.apply_to_all:
            self._global_values = self.get_values()
        elif self.target_clip is not None:
            self.target_clip.color_grading = self.get_values()
        self._emit_timer.start()

    def _on_apply_all_toggled(self, checked: bool):
        self.apply_to_all = bool(checked)
        if checked:
            self.set_values(self._global_values, emit=False)
        else:
            values = getattr(self.target_clip, "color_grading", {}) if self.target_clip is not None else {}
            self.set_values(values or {}, emit=False)
        self.lbl_scope.setText("Scope: All clips" if checked else ("Scope: Selected clip" if self.target_clip else "Scope: Select a clip"))
        self.grading_changed.emit(self.get_values())

    def set_target_clip(self, clip):
        self.target_clip = clip
        if not self.apply_to_all:
            values = getattr(clip, "color_grading", {}) if clip is not None else {}
            self.set_values(values or {}, emit=False)
        self.lbl_scope.setText("Scope: All clips" if self.apply_to_all else (f"Scope: {clip.name[:24]}" if clip else "Scope: Select a clip"))

    def _on_slider(self, key: str, val: int):
        self._values[key] = int(val)
        self._labels[key].setText(f"{val:+d}" if val != 0 else "0")
        self._commit_values()

    def reset_all(self):
        for k, sl in self._sliders.items():
            sl.blockSignals(True)
            sl.setValue(0)
            sl.blockSignals(False)
            self._values[k] = 0
            self._labels[k].setText("0")
        self._values["lut_path"] = ""
        self._values["lut_intensity"] = 100
        self.combo_lut.blockSignals(True)
        self.combo_lut.setCurrentIndex(0)
        self.combo_lut.blockSignals(False)
        self.sl_lut_int.blockSignals(True)
        self.sl_lut_int.setValue(100)
        self.sl_lut_int.blockSignals(False)
        self.lbl_lut_int.setText("100%")
        self._commit_values()

    def get_values(self) -> dict:
        return dict(self._values)

    def get_global_values(self) -> dict:
        return dict(self._global_values)

    def set_values(self, vals: dict, emit: bool = True):
        if not vals:
            vals = {"exposure": 0, "contrast": 0, "saturation": 0, "temperature": 0, "gamma": 0, "lut_path": "", "lut_intensity": 100}
        for k, sl in self._sliders.items():
            v = int(vals.get(k, 0))
            sl.blockSignals(True)
            sl.setValue(v)
            sl.blockSignals(False)
            self._values[k] = v
            self._labels[k].setText(f"{v:+d}" if v != 0 else "0")

        lut_p = str(vals.get("lut_path", "") or "")
        lut_i = int(vals.get("lut_intensity", 100))
        self._values["lut_path"] = lut_p
        self._values["lut_intensity"] = lut_i
        self.combo_lut.blockSignals(True)
        if lut_p and self.combo_lut.findData(lut_p) < 0:
            self.combo_lut.addItem(Path(lut_p).stem.replace("_", " ").title(), lut_p)
        idx = self.combo_lut.findData(lut_p)
        self.combo_lut.setCurrentIndex(idx if idx >= 0 else 0)
        self.combo_lut.blockSignals(False)
        self.sl_lut_int.blockSignals(True)
        self.sl_lut_int.setValue(lut_i)
        self.sl_lut_int.blockSignals(False)
        self.lbl_lut_int.setText(f"{lut_i}%")

        if self.apply_to_all:
            self._global_values = self.get_values()
        elif self.target_clip is not None:
            self.target_clip.color_grading = self.get_values()
        if emit:
            self.grading_changed.emit(self.get_values())

    def to_ffmpeg_filter(self) -> str:
        exp = self._values["exposure"]
        con = self._values["contrast"]
        sat = self._values["saturation"]
        tmp = self._values["temperature"]
        gam = self._values["gamma"]
        lut_p = str(self._values.get("lut_path", "") or "")
        parts = []
        if lut_p and Path(lut_p).exists():
            safe_p = lut_p.replace("\\", "/").replace(":", "\\:")
            parts.append(f"lut3d='{safe_p}'")
        eq_parts = []
        if exp != 0:
            eq_parts.append(f"brightness={exp / 200.0:.3f}")
        if con != 0:
            eq_parts.append(f"contrast={max(0.2, 1.0 + con / 100.0):.3f}")
        if sat != 0:
            eq_parts.append(f"saturation={max(0.0, 1.0 + sat / 100.0):.3f}")
        if gam != 0:
            eq_parts.append(f"gamma={max(0.2, 1.0 + gam / 100.0):.3f}")
        if eq_parts:
            parts.append("eq=" + ":".join(eq_parts))
        if tmp != 0:
            rs = round(tmp / 350.0, 3)
            bs = round(-tmp / 350.0, 3)
            parts.append(f"colorbalance=rs={rs}:bs={bs}")
        return ",".join(parts)
