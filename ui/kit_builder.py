# slicut/ui/kit_builder.py
"""Visual Creator Kit Builder Studio (Zero-JSON .slicutpack creation, editing existing kits & catalog generator)."""
import json
import tempfile
from pathlib import Path
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QColorDialog, QComboBox, QDialog, QFileDialog, QFormLayout,
    QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMessageBox, QPushButton, QScrollArea, QTabWidget, QTextEdit, QVBoxLayout,
    QWidget,
)
from config import CONFIG
from kit_manager import KIT_SCHEMA_VERSION, compute_file_sha256, extract_clip_motion_preset


class KitBuilderDialog(QDialog):
    """Visual studio dialog to assemble, edit existing kits, and export a Schema v2 .slicutpack archive."""
    kit_built_and_installed = Signal(str)

    def __init__(self, main_window, parent=None, edit_kit_id: str | None = None):
        super().__init__(parent or main_window)
        self.win = main_window
        self.km = main_window.kit_manager
        self._accent_color = "#E53935"
        self._thumb_path = ""
        self._temp_thumb: Path | None = None
        self._last_exported_path = ""
        self._last_catalog_entry = ""
        self._loaded_transitions: list[dict] = []

        self._lut_files: list[str] = []
        self._sfx_files: list[str] = []
        self._overlay_files: list[str] = []
        self._font_files: list[str] = []
        self._file_widgets: dict[str, tuple[QLabel, QListWidget, list[str], str]] = {}

        self.setWindowTitle("SliCut — Creator Kit Builder Studio")
        self.resize(800, 650)
        self._build_ui()

        if edit_kit_id:
            idx = self.combo_edit_kit.findData(edit_kit_id)
            if idx >= 0:
                self.combo_edit_kit.setCurrentIndex(idx)
            else:
                self._populate_presets(existing_kit=None)
        else:
            self._populate_presets(existing_kit=None)

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        hdr = QLabel("Creator Kit Builder Studio (Schema v2)")
        hdr.setStyleSheet("font-size: 16px; font-weight: 800;")
        sub = QLabel("Create a new kit or load any installed local kit to add/remove presets, tweak colors, bump version, and export a .slicutpack file.")
        sub.setWordWrap(True)
        sub.setStyleSheet("color: #8A909E; font-size: 12px;")
        root.addWidget(hdr)
        root.addWidget(sub)

        # Edit Existing Kit selector bar
        edit_row = QHBoxLayout()
        edit_row.addWidget(QLabel("Mode:"))
        self.combo_edit_kit = QComboBox()
        self.combo_edit_kit.addItem("+ Create New Kit", "")
        for k in self.km.kits:
            self.combo_edit_kit.addItem(f"Edit Existing: {k['name']} (v{k.get('version', '1.0')})", k["id"])
        self.combo_edit_kit.currentIndexChanged.connect(self._on_edit_kit_changed)
        edit_row.addWidget(self.combo_edit_kit, 1)
        root.addLayout(edit_row)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_info_tab(), "1. Kit Info && Cover")
        self.tabs.addTab(self._build_presets_tab(), "2. Presets, Themes && Templates")
        self.tabs.addTab(self._build_files_tab(), "3. Media, LUTs && Fonts")
        root.addWidget(self.tabs, 1)

        self.chk_install_now = QCheckBox("Also install this kit into my SliCut Kits tab immediately")
        self.chk_install_now.setChecked(True)
        root.addWidget(self.chk_install_now)

        foot = QHBoxLayout()
        self.btn_copy_catalog = QPushButton("Copy catalog.json Entry")
        self.btn_copy_catalog.setEnabled(False)
        self.btn_copy_catalog.setToolTip("Copies a ready-to-paste JSON block with SHA-256 checksum for your GitHub Community Kits catalog")
        self.btn_copy_catalog.clicked.connect(self._copy_catalog_entry)

        btn_cancel = QPushButton("Close")
        btn_cancel.clicked.connect(self.reject)

        self.btn_export = QPushButton("Build && Export .slicutpack...")
        self.btn_export.setObjectName("PrimaryBtn")
        self.btn_export.clicked.connect(self._build_and_export)

        foot.addWidget(self.btn_copy_catalog)
        foot.addStretch()
        foot.addWidget(btn_cancel)
        foot.addWidget(self.btn_export)
        root.addLayout(foot)

    def _build_info_tab(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        form.setContentsMargins(14, 14, 14, 14)
        form.setSpacing(10)

        self.edit_name = QLineEdit("My Creator Kit")
        self.edit_author = QLineEdit("SliCut Creator")
        self.edit_version = QLineEdit("1.0")
        self.edit_license = QLineEdit("CC-BY-4.0")
        self.edit_tags = QLineEdit("custom, creator")
        self.edit_desc = QTextEdit()
        self.edit_desc.setMaximumHeight(74)
        self.edit_desc.setPlaceholderText("Short description of what this kit includes...")

        self.btn_accent = QPushButton(self._accent_color)
        self.btn_accent.setMaximumWidth(160)
        self.btn_accent.setStyleSheet(f"background-color: {self._accent_color}; color: #FFFFFF; font-weight: 700;")
        self.btn_accent.clicked.connect(self._pick_accent)

        thumb_row = QHBoxLayout()
        self.lbl_thumb_preview = QLabel("No cover image")
        self.lbl_thumb_preview.setFixedSize(160, 72)
        self.lbl_thumb_preview.setAlignment(Qt.AlignCenter)
        self.lbl_thumb_preview.setStyleSheet("background-color: #0D0E12; border: 1px solid #2C303A; border-radius: 5px; color: #8A909E; font-size: 11px;")
        btn_browse_th = QPushButton("Browse Image...")
        btn_browse_th.clicked.connect(self._browse_thumb)
        btn_grab_pv = QPushButton("Capture Preview Frame")
        btn_grab_pv.clicked.connect(self._capture_preview_thumb)
        th_btns = QVBoxLayout()
        th_btns.addWidget(btn_browse_th)
        th_btns.addWidget(btn_grab_pv)
        th_btns.addStretch()
        thumb_row.addWidget(self.lbl_thumb_preview)
        thumb_row.addLayout(th_btns)
        thumb_row.addStretch()

        form.addRow("Kit Name:", self.edit_name)
        form.addRow("Author:", self.edit_author)
        form.addRow("Version:", self.edit_version)
        form.addRow("License:", self.edit_license)
        form.addRow("Tags (comma-separated):", self.edit_tags)
        form.addRow("Accent Color:", self.btn_accent)
        form.addRow("Description:", self.edit_desc)
        form.addRow("Cover Banner:", thumb_row)
        return w

    def _build_presets_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        host = QWidget()
        lay = QVBoxLayout(host)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(10)

        lay.addWidget(QLabel("Check which presets, themes, color grades, and timeline templates to bundle:"))

        self.preset_list = QListWidget()
        self.preset_list.setMinimumHeight(300)
        lay.addWidget(self.preset_list, 1)

        hint = QLabel("Tip: Select a clip on your timeline before opening Kit Builder to also bundle its Video FX stack, Audio FX chain, or Keyframe Motion!")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #8A909E; font-size: 11px;")
        lay.addWidget(hint)

        scroll.setWidget(host)
        return scroll

    def _build_files_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        host = QWidget()
        lay = QVBoxLayout(host)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(10)

        def make_file_section(key: str, title: str, target_list: list[str], filt: str):
            card = QFrame()
            card.setObjectName("SubCard")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(10, 8, 10, 8)
            cl.setSpacing(6)
            top = QHBoxLayout()
            lbl = QLabel(f"{title} (0)")
            lbl.setStyleSheet("font-weight: 700;")
            btn_add = QPushButton("+ Add Files")
            btn_rem = QPushButton("Remove")
            btn_clr = QPushButton("Clear")
            top.addWidget(lbl, 1)
            top.addWidget(btn_add)
            top.addWidget(btn_rem)
            top.addWidget(btn_clr)
            cl.addLayout(top)

            lw = QListWidget()
            lw.setMaximumHeight(82)
            cl.addWidget(lw)

            def sync_lbl():
                lbl.setText(f"{title} ({len(target_list)})")

            def add_files():
                files, _ = QFileDialog.getOpenFileNames(self, f"Select {title}", str(Path.home()), filt)
                for fp in files:
                    if fp not in target_list:
                        target_list.append(fp)
                        lw.addItem(Path(fp).name)
                sync_lbl()

            def rem_selected():
                row = lw.currentRow()
                if 0 <= row < len(target_list):
                    target_list.pop(row)
                    lw.takeItem(row)
                    sync_lbl()

            def clr_files():
                target_list.clear()
                lw.clear()
                sync_lbl()

            btn_add.clicked.connect(add_files)
            btn_rem.clicked.connect(rem_selected)
            btn_clr.clicked.connect(clr_files)
            self._file_widgets[key] = (lbl, lw, target_list, title)
            lay.addWidget(card)

        make_file_section("luts", "3D Color LUTs (.cube)", self._lut_files, "3D LUTs (*.cube)")
        make_file_section("sfx", "Sound Effects (SFX)", self._sfx_files, "Audio (*.wav *.mp3 *.ogg *.flac *.m4a)")
        make_file_section("overlays", "Visual Overlays", self._overlay_files, "Media (*.png *.jpg *.jpeg *.webp *.mp4 *.webm *.mov)")
        make_file_section("fonts", "Bundled Fonts", self._font_files, "Fonts (*.ttf *.otf *.woff2)")
        lay.addStretch()
        scroll.setWidget(host)
        return scroll

    def _set_file_list(self, key: str, paths: list[str]):
        if key not in self._file_widgets:
            return
        lbl, lw, target_list, title = self._file_widgets[key]
        target_list.clear()
        lw.clear()
        for fp in paths:
            if fp and Path(fp).is_file() and fp not in target_list:
                target_list.append(fp)
                lw.addItem(Path(fp).name)
        lbl.setText(f"{title} ({len(target_list)})")

    def _on_edit_kit_changed(self):
        kid = str(self.combo_edit_kit.currentData() or "")
        if not kid:
            self._loaded_transitions = []
            self.edit_name.setText("My Creator Kit")
            self.edit_author.setText("SliCut Creator")
            self.edit_version.setText("1.0")
            self.edit_license.setText("CC-BY-4.0")
            self.edit_tags.setText("custom, creator")
            self.edit_desc.setPlainText("")
            self._apply_accent_color("#E53935")
            self._thumb_path = ""
            self.lbl_thumb_preview.setPixmap(QPixmap())
            self.lbl_thumb_preview.setText("No cover image")
            for k in ("luts", "sfx", "overlays", "fonts"):
                self._set_file_list(k, [])
            self._populate_presets(existing_kit=None)
            return

        kit = next((k for k in self.km.kits if k["id"] == kid), None)
        if not kit:
            return
        self._loaded_transitions = list(kit.get("transitions", []))
        self.edit_name.setText(kit.get("name", "My Kit"))
        self.edit_author.setText(kit.get("author", "SliCut Creator"))
        self.edit_version.setText(str(kit.get("version", "1.0")))
        self.edit_license.setText(kit.get("license", "CC-BY-4.0"))
        self.edit_tags.setText(", ".join(kit.get("tags", [])))
        self.edit_desc.setPlainText(kit.get("description", ""))
        self._apply_accent_color(kit.get("color", "#E53935"))

        if kit.get("thumbnail") and Path(kit["thumbnail"]).is_file():
            self._set_thumb(kit["thumbnail"])
        else:
            self._thumb_path = ""
            self.lbl_thumb_preview.setPixmap(QPixmap())
            self.lbl_thumb_preview.setText("No cover image")

        self._set_file_list("luts", [x["path"] for x in kit.get("luts", []) if x.get("path")])
        self._set_file_list("sfx", [x["path"] for x in kit.get("sfx", []) if x.get("path")])
        self._set_file_list("overlays", [x["path"] for x in kit.get("overlays", []) if x.get("path")])
        self._set_file_list("fonts", [x["path"] for x in kit.get("fonts", []) if x.get("path")])
        self._populate_presets(existing_kit=kit)

    def _add_check_item(self, category: str, label: str, payload: dict, checked: bool = True):
        it = QListWidgetItem(f"[{category}]  {label}")
        it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
        it.setCheckState(Qt.Checked if checked else Qt.Unchecked)
        it.setData(Qt.UserRole, category)
        it.setData(Qt.UserRole + 1, payload)
        self.preset_list.addItem(it)

    def _populate_presets(self, existing_kit: dict | None = None):
        self.preset_list.clear()
        w = self.win
        is_edit = existing_kit is not None

        # A. If editing an existing kit, load all its current presets checked by default
        if existing_kit:
            for fx in existing_kit.get("fx_presets", []):
                self._add_check_item("FX", f"(In Kit) {fx.get('name', 'FX')}", dict(fx), checked=True)
            for mp in existing_kit.get("motion_presets", []):
                self._add_check_item("Motion", f"(In Kit) {mp.get('name', 'Motion')}", dict(mp), checked=True)
            for mg in existing_kit.get("mograph_templates", []):
                self._add_check_item("MoGraph", f"(In Kit) {mg.get('name', 'MoGraph')}", dict(mg), checked=True)
            for tp in existing_kit.get("text_presets", []):
                self._add_check_item("Text", f"(In Kit) {tp.get('name', 'Text')}", dict(tp), checked=True)
            for ap in existing_kit.get("audio_presets", []):
                self._add_check_item("Audio", f"(In Kit) {ap.get('name', 'Audio')}", dict(ap), checked=True)
            for cp in existing_kit.get("color_presets", []):
                self._add_check_item("Color", f"(In Kit) {cp.get('name', 'Grade')}", dict(cp), checked=True)
            for th in existing_kit.get("themes", []):
                self._add_check_item("Theme", f"(In Kit) {th.get('name', 'Theme')}", dict(th), checked=True)
            for pt in existing_kit.get("project_templates", []):
                self._add_check_item("Template", f"(In Kit) {pt.get('name', 'Template')}", dict(pt), checked=True)

        # B. Add current workspace / timeline assets (checked by default for new kits, unchecked when editing)
        def_chk = not is_edit
        for tp in getattr(w, "custom_text_presets", []):
            self._add_check_item("Text", tp.get("name", "Text Preset"), dict(tp), checked=def_chk)

        for mg in getattr(w, "custom_mograph_presets", []):
            self._add_check_item("MoGraph", f"{mg.get('name', 'MoGraph')} ({len(mg.get('clips', []))} layers)", dict(mg), checked=def_chk)

        sel = w.timeline.canvas.selected_clip
        if sel is not None:
            vfx = [dict(f) for f in getattr(sel, "fx_stack", []) if f.get("enabled", True)]
            if vfx:
                self._add_check_item(
                    "FX",
                    f"{sel.name} — Video FX Stack ({len(vfx)} effects)",
                    {"name": f"{Path(sel.name).stem} FX", "description": f"{len(vfx)} stacked video effects", "fx": vfx},
                    checked=def_chk,
                )
            afx = [dict(f) for f in getattr(sel, "audio_fx_stack", []) if f.get("enabled", True)]
            if afx:
                self._add_check_item(
                    "Audio",
                    f"{sel.name} — Audio FX Chain ({len(afx)} effects)",
                    {"name": f"{Path(sel.name).stem} Audio", "fx": afx},
                    checked=def_chk,
                )
            motion = extract_clip_motion_preset(sel, f"{Path(sel.name).stem} Motion")
            if motion:
                self._add_check_item("Motion", f"{sel.name} — Keyframe Motion", motion, checked=def_chk)

        cg = w.color_grading.get_values()
        if any(int(cg.get(k, 0) or 0) != 0 for k in ("exposure", "contrast", "saturation", "temperature", "gamma")):
            self._add_check_item(
                "Color",
                "Current Color Grading Sliders",
                {
                    "name": "Custom Color Grade",
                    "description": "Captured from SliCut Color Grading sliders",
                    "values": {
                        "exposure": int(cg.get("exposure", 0) or 0),
                        "contrast": int(cg.get("contrast", 0) or 0),
                        "saturation": int(cg.get("saturation", 0) or 0),
                        "temperature": int(cg.get("temperature", 0) or 0),
                        "gamma": int(cg.get("gamma", 0) or 0),
                    },
                },
                checked=def_chk,
            )

        pal = w.settings.get_active_palette()
        self._add_check_item(
            "Theme",
            f"Current Editor UI Theme ({pal.get('label', 'Active Palette')})",
            {
                "name": f"{self.edit_name.text().strip() or 'Custom'} UI Theme",
                "description": "Custom SliCut Editor UI color palette",
                "palette": dict(pal),
            },
            checked=False,
        )

        tpl_clips = [c.to_dict() for c in w.timeline.canvas.clips if not c.filepath]
        res_lbl = f"{w.settings.data['width']}x{w.settings.data['height']} @ {w.settings.data['fps']} FPS"
        self._add_check_item(
            "Template",
            f"Current Project & Export Layout ({res_lbl}, {len(tpl_clips)} overlay/text/shape layers)",
            {
                "name": f"Template ({res_lbl})",
                "description": f"Resolution {res_lbl} with {len(tpl_clips)} reusable non-file timeline layers",
                "width": int(w.settings.data["width"]),
                "height": int(w.settings.data["height"]),
                "fps": int(w.settings.data["fps"]),
                "resolution_preset": str(w.settings.data.get("resolution_preset", "Custom")),
                "tracks": list(w.timeline.canvas.tracks),
                "clips": tpl_clips,
                "color_grading": w.color_grading.get_global_values(),
            },
            checked=False,
        )

    def _apply_accent_color(self, hex_col: str):
        self._accent_color = hex_col or "#E53935"
        self.btn_accent.setText(self._accent_color)
        self.btn_accent.setStyleSheet(f"background-color: {self._accent_color}; color: #FFFFFF; font-weight: 700;")

    def _pick_accent(self):
        c = QColorDialog.getColor(QColor(self._accent_color), self)
        if c.isValid():
            self._apply_accent_color(c.name())

    def _set_thumb(self, path: str):
        pm = QPixmap(path)
        if pm.isNull():
            return
        self._thumb_path = path
        self.lbl_thumb_preview.setPixmap(pm.scaled(160, 72, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation))

    def _browse_thumb(self):
        path, _ = QFileDialog.getOpenFileName(self, "Choose Kit Cover Image", str(Path.home()), "Images (*.png *.jpg *.jpeg *.webp)")
        if path:
            self._set_thumb(path)

    def _capture_preview_thumb(self):
        pm = self.win.preview.grab()
        if pm.isNull():
            return
        tmp = Path(tempfile.gettempdir()) / "slicut_kit_cover_capture.png"
        pm.scaled(320, 140, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation).save(str(tmp), "PNG")
        self._temp_thumb = tmp
        self._set_thumb(str(tmp))

    def _build_and_export(self):
        name = self.edit_name.text().strip()
        if not name:
            QMessageBox.warning(self, "Kit Name Required", "Enter a name for your Creator Kit first.")
            self.tabs.setCurrentIndex(0)
            return

        buckets = {
            "Text": [], "MoGraph": [], "FX": [], "Audio": [],
            "Motion": [], "Color": [], "Theme": [], "Template": [],
        }
        for i in range(self.preset_list.count()):
            it = self.preset_list.item(i)
            if it.checkState() == Qt.Checked:
                cat = it.data(Qt.UserRole)
                payload = it.data(Qt.UserRole + 1)
                if cat in buckets and isinstance(payload, dict):
                    buckets[cat].append(dict(payload))

        total_items = (
            sum(len(v) for v in buckets.values())
            + len(self._loaded_transitions)
            + len(self._lut_files) + len(self._sfx_files)
            + len(self._overlay_files) + len(self._font_files)
        )
        if total_items == 0:
            QMessageBox.information(
                self,
                "Nothing Selected",
                "Check at least one preset/theme/template in Tab 2 or add a LUT/SFX/Overlay/Font file in Tab 3.",
            )
            return

        slug = name.replace(" ", "_").lower()
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Export SliCut Creator Kit",
            str(Path.home() / "Videos" / f"{slug}.slicutpack"),
            "SliCut Kit (*.slicutpack);;ZIP Archive (*.zip)",
        )
        if not out_path:
            return

        tags = [t.strip() for t in self.edit_tags.text().split(",") if t.strip()]
        try:
            saved = self.km.export_custom_kit(
                out_path,
                name=name,
                color=self._accent_color,
                description=self.edit_desc.toPlainText().strip() or f"{name} — SliCut Creator Kit",
                text_presets=buckets["Text"],
                mograph_templates=buckets["MoGraph"],
                fx_presets=buckets["FX"],
                motion_presets=buckets["Motion"],
                audio_presets=buckets["Audio"],
                themes=buckets["Theme"],
                color_presets=buckets["Color"],
                project_templates=buckets["Template"],
                transitions=self._loaded_transitions,
                lut_files=self._lut_files,
                sfx_files=self._sfx_files,
                overlay_files=self._overlay_files,
                font_files=self._font_files,
                thumb_path=self._thumb_path,
                author=self.edit_author.text().strip() or "SliCut Creator",
                version=self.edit_version.text().strip() or "1.0",
                tags=tags or ["custom"],
                license_name=self.edit_license.text().strip() or "CC-BY-4.0",
            )
            sha = compute_file_sha256(saved)
            size_b = Path(saved).stat().st_size
            self._last_exported_path = saved
            entry = {
                "id": Path(saved).stem.lower(),
                "name": name,
                "author": self.edit_author.text().strip() or "SliCut Creator",
                "version": self.edit_version.text().strip() or "1.0",
                "min_slicut_version": CONFIG.get("APP_VERSION", "4.0.0"),
                "schema_version": KIT_SCHEMA_VERSION,
                "license": self.edit_license.text().strip() or "CC-BY-4.0",
                "color": self._accent_color,
                "tags": tags or ["custom"],
                "description": self.edit_desc.toPlainText().strip() or f"{name} — SliCut Creator Kit",
                "download_url": f"https://github.com/YOUR_USER/slicut-kits/releases/download/v{self.edit_version.text().strip() or '1.0'}/{Path(saved).name}",
                "sha256": sha,
                "size_bytes": size_b,
            }
            self._last_catalog_entry = json.dumps(entry, indent=2)
            self.btn_copy_catalog.setEnabled(True)

            if self.chk_install_now.isChecked():
                self.km.import_kit_archive(saved, allow_overwrite=True)
                self.kit_built_and_installed.emit(saved)

            QMessageBox.information(
                self,
                "Creator Kit Built!",
                f"Saved Creator Kit:\n{saved}\n\nSHA-256:\n{sha[:32]}...\n\n"
                "You can click 'Copy catalog.json Entry' below if you want to publish this kit to a GitHub Community Kits catalog.",
            )
        except Exception as exc:
            QMessageBox.critical(self, "Kit Build Failed", f"Could not build kit:\n{exc}")

    def _copy_catalog_entry(self):
        if not self._last_catalog_entry:
            return
        QApplication.clipboard().setText(self._last_catalog_entry)
        QMessageBox.information(self, "Copied", "Copied catalog.json entry (with SHA-256 checksum) to clipboard!")
