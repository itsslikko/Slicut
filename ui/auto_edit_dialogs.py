# slicut/ui/auto_edit_dialogs.py
"""Clean dialogs for Auto Beat-Marker Detection, Auto Silence Remover, and Auto-Duck Music."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFormLayout, QHBoxLayout,
    QLabel, QPushButton, QSlider, QVBoxLayout,
)


class BeatDetectDialog(QDialog):
    def __init__(self, clip_name: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("SliCut — Auto Beat-Marker Detection")
        self.resize(420, 210)
        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        hdr = QLabel(f"Analyze Beats for: {clip_name}")
        hdr.setStyleSheet("font-weight: 700; font-size: 13px;")
        lay.addWidget(hdr)

        form = QFormLayout()
        self.lbl_sens = QLabel("55%")
        self.sl_sens = QSlider(Qt.Horizontal)
        self.sl_sens.setRange(10, 95)
        self.sl_sens.setValue(55)
        self.sl_sens.valueChanged.connect(lambda v: self.lbl_sens.setText(f"{v}%"))
        s_row = QHBoxLayout()
        s_row.addWidget(self.sl_sens, 1)
        s_row.addWidget(self.lbl_sens)

        self.spin_gap = QDoubleSpinBox()
        self.spin_gap.setRange(0.10, 2.00)
        self.spin_gap.setSingleStep(0.05)
        self.spin_gap.setSuffix(" s")
        self.spin_gap.setValue(0.25)

        self.chk_clear_old = QCheckBox("Clear existing beat markers first")
        self.chk_clear_old.setChecked(False)

        form.addRow("Beat Sensitivity:", s_row)
        form.addRow("Min Gap Between Beats:", self.spin_gap)
        form.addRow("", self.chk_clear_old)
        lay.addLayout(form)

        foot = QHBoxLayout()
        foot.addStretch()
        btn_c = QPushButton("Cancel")
        btn_c.clicked.connect(self.reject)
        btn_ok = QPushButton("Detect && Drop Markers")
        btn_ok.setObjectName("PrimaryBtn")
        btn_ok.clicked.connect(self.accept)
        foot.addWidget(btn_c)
        foot.addWidget(btn_ok)
        lay.addLayout(foot)

    def values(self) -> tuple[float, float, bool]:
        return self.sl_sens.value() / 100.0, float(self.spin_gap.value()), self.chk_clear_old.isChecked()


class SilenceRemoverDialog(QDialog):
    def __init__(self, clip_name: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("SliCut — Auto Silence Remover (Jump-Cut)")
        self.resize(440, 240)
        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        hdr = QLabel(f"Remove Silence from: {clip_name}")
        hdr.setStyleSheet("font-weight: 700; font-size: 13px;")
        sub = QLabel("Runs an ultra-fast audio-only FFmpeg pass (-vn) and slices out dead air automatically.")
        sub.setWordWrap(True)
        sub.setStyleSheet("color: #8A909E; font-size: 11px;")
        lay.addWidget(hdr)
        lay.addWidget(sub)

        form = QFormLayout()
        self.lbl_db = QLabel("-35 dB")
        self.sl_db = QSlider(Qt.Horizontal)
        self.sl_db.setRange(-55, -15)
        self.sl_db.setValue(-35)
        self.sl_db.valueChanged.connect(lambda v: self.lbl_db.setText(f"{v} dB"))
        db_row = QHBoxLayout()
        db_row.addWidget(self.sl_db, 1)
        db_row.addWidget(self.lbl_db)

        self.spin_min_sil = QDoubleSpinBox()
        self.spin_min_sil.setRange(0.15, 3.0)
        self.spin_min_sil.setSingleStep(0.05)
        self.spin_min_sil.setSuffix(" s")
        self.spin_min_sil.setValue(0.45)

        self.spin_pad = QDoubleSpinBox()
        self.spin_pad.setRange(0.0, 0.40)
        self.spin_pad.setSingleStep(0.02)
        self.spin_pad.setSuffix(" s")
        self.spin_pad.setValue(0.08)

        self.chk_close_gaps = QCheckBox("Close gaps (ripple jump-cuts together)")
        self.chk_close_gaps.setChecked(True)

        form.addRow("Silence Threshold:", db_row)
        form.addRow("Min Pause Length:", self.spin_min_sil)
        form.addRow("Breathing Padding:", self.spin_pad)
        form.addRow("", self.chk_close_gaps)
        lay.addLayout(form)

        foot = QHBoxLayout()
        foot.addStretch()
        btn_c = QPushButton("Cancel")
        btn_c.clicked.connect(self.reject)
        btn_ok = QPushButton("Analyze && Cut Silence")
        btn_ok.setObjectName("PrimaryBtn")
        btn_ok.clicked.connect(self.accept)
        foot.addWidget(btn_c)
        foot.addWidget(btn_ok)
        lay.addLayout(foot)

    def values(self) -> tuple[float, float, float, bool]:
        return (
            float(self.sl_db.value()),
            float(self.spin_min_sil.value()),
            float(self.spin_pad.value()),
            self.chk_close_gaps.isChecked(),
        )


class AutoDuckDialog(QDialog):
    def __init__(self, music_clip_name: str, tracks: list[dict], music_track_idx: int, parent=None):
        super().__init__(parent)
        self.setWindowTitle("SliCut — Auto-Duck Music Under Voice")
        self.resize(430, 230)
        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        hdr = QLabel(f"Auto-Duck Target: {music_clip_name}")
        hdr.setStyleSheet("font-weight: 700; font-size: 13px;")
        sub = QLabel("Automatically writes smooth volume keyframes to lower this track whenever voice clips are active.")
        sub.setWordWrap(True)
        sub.setStyleSheet("color: #8A909E; font-size: 11px;")
        lay.addWidget(hdr)
        lay.addWidget(sub)

        form = QFormLayout()
        self.combo_voice_track = QComboBox()
        self.combo_voice_track.addItem("All Other Audio Tracks", -1)
        for idx, tr in enumerate(tracks):
            if idx != music_track_idx and tr.get("type") == "audio":
                self.combo_voice_track.addItem(f"Track {tr['name']} only", idx)

        self.lbl_duck = QLabel("25%")
        self.sl_duck = QSlider(Qt.Horizontal)
        self.sl_duck.setRange(5, 80)
        self.sl_duck.setValue(25)
        self.sl_duck.valueChanged.connect(lambda v: self.lbl_duck.setText(f"{v}%"))
        d_row = QHBoxLayout()
        d_row.addWidget(self.sl_duck, 1)
        d_row.addWidget(self.lbl_duck)

        self.spin_ramp = QDoubleSpinBox()
        self.spin_ramp.setRange(0.05, 1.0)
        self.spin_ramp.setSingleStep(0.05)
        self.spin_ramp.setSuffix(" s")
        self.spin_ramp.setValue(0.25)

        form.addRow("Trigger Voice Track:", self.combo_voice_track)
        form.addRow("Ducked Volume:", d_row)
        form.addRow("Fade Ramp Time:", self.spin_ramp)
        lay.addLayout(form)

        foot = QHBoxLayout()
        foot.addStretch()
        btn_c = QPushButton("Cancel")
        btn_c.clicked.connect(self.reject)
        btn_ok = QPushButton("Apply Auto-Duck Keyframes")
        btn_ok.setObjectName("PrimaryBtn")
        btn_ok.clicked.connect(self.accept)
        foot.addWidget(btn_c)
        foot.addWidget(btn_ok)
        lay.addLayout(foot)

    def values(self) -> tuple[int, float, float]:
        return (
            int(self.combo_voice_track.currentData()),
            float(self.sl_duck.value()),
            float(self.spin_ramp.value()),
        )
