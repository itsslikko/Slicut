# slicut/ui/kits_panel.py
from pathlib import Path
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QMenu, QMessageBox, QPushButton, QScrollArea, QSizePolicy, QStackedWidget,
    QVBoxLayout, QWidget,
)
from icons import get_icon
from media_engine import get_cached_thumbnail


def _esc_amp(text: str) -> str:
    """Escapes '&' to '&&' so Qt QCheckBox / QPushButton never render keyboard mnemonics as underscores."""
    return str(text or "").replace("&", "&&")


class _ClickableKitCard(QFrame):
    """Clickable Kit Card: clicking anywhere on the card opens the kit."""
    clicked = Signal(str)

    def __init__(self, kit_id: str, accent: str, parent=None):
        super().__init__(parent)
        self.kit_id = kit_id
        self.setObjectName("SubCard")
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Minimum)
        self.setMinimumWidth(140)
        self.setStyleSheet(
            f"QFrame#SubCard {{ border-left: 4px solid {accent}; }}"
            f"QFrame#SubCard:hover {{ border: 1px solid {accent}; border-left: 4px solid {accent}; }}"
        )

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            child = self.childAt(event.position().toPoint())
            if not isinstance(child, (QCheckBox, QPushButton)):
                self.clicked.emit(self.kit_id)
                event.accept()
                return
        super().mousePressEvent(event)


class KitsPanel(QWidget):
    """Dedicated Creator Kits & Packs tab (Kits 2.0 / Schema v2).
    Supports FX stacks, Keyframe Motion Presets, Motion Graphics, Wipe Transitions,
    Text Presets, 3D LUTs, Audio FX Chains (with audition), SFX (with audition),
    Overlays (with thumbnails), and Bundled Fonts."""
    kits_changed = Signal()
    apply_fx_recipe = Signal(dict)        # {"name": ..., "fx": [...]}
    apply_motion_preset = Signal(dict)    # {"name": ..., "keyframes": {...}}
    spawn_mograph_template = Signal(dict) # {"name": ..., "clips": [...]}
    apply_transition = Signal(str)        # transition name
    apply_text_preset = Signal(dict)      # text preset dict
    apply_audio_recipe = Signal(dict)     # {"name": ..., "fx": [...]}
    preview_audio_recipe = Signal(dict)   # {"name": ..., "fx": [...]}
    apply_lut = Signal(dict)              # {"name": ..., "path": ...}
    insert_sfx = Signal(str, str)         # filepath, name
    preview_sfx = Signal(str, str)        # filepath, name
    insert_overlay = Signal(str, str)     # filepath, name
    apply_font = Signal(str)              # font family name
    apply_theme_preset = Signal(dict)     # {"name": ..., "palette": {...}}
    apply_color_preset = Signal(dict)     # {"name": ..., "values": {...}}
    apply_project_template = Signal(dict) # {"name": ..., "width": ..., "clips": [...]}
    browse_community_kits_requested = Signal()
    export_custom_kit_requested = Signal()
    edit_kit_requested = Signal(str)
    reset_theme_requested = Signal()

    def __init__(self, kit_manager, parent=None):
        super().__init__(parent)
        self.km = kit_manager
        self._active_kit_id: str | None = None
        self._active_cat = "All"
        self.setMinimumWidth(170)
        self._build_ui()
        self.refresh()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(4, 4, 4, 4)
        root.setSpacing(6)

        self.stack = QStackedWidget()
        self.stack.setMinimumWidth(160)
        self.stack.addWidget(self._build_overview_page())
        self.stack.addWidget(self._build_detail_page())
        root.addWidget(self.stack, 1)

    def _build_overview_page(self) -> QWidget:
        page = QWidget()
        page.setMinimumWidth(150)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        hdr_row = QHBoxLayout()
        t = QLabel("Creator Kits & Packs")
        t.setStyleSheet("font-weight: 800; font-size: 13px;")
        self.btn_reset_theme = QPushButton("Reset Theme")
        self.btn_reset_theme.setObjectName("PillBtn")
        self.btn_reset_theme.setToolTip("Revert Editor UI Theme back to Studio Charcoal (Default)")
        self.btn_reset_theme.clicked.connect(self.reset_theme_requested.emit)
        hdr_row.addWidget(t, 1)
        hdr_row.addWidget(self.btn_reset_theme)
        lay.addLayout(hdr_row)

        bar = QHBoxLayout()
        bar.setSpacing(4)
        self.btn_browse_kits = QPushButton("Browse")
        self.btn_browse_kits.setObjectName("PrimaryBtn")
        self.btn_browse_kits.setMinimumWidth(0)
        self.btn_browse_kits.setToolTip("Browse & download Community Creator Kits or install from URL")
        self.btn_browse_kits.clicked.connect(self.browse_community_kits_requested.emit)

        self.btn_add_kit = QPushButton("+ File")
        self.btn_add_kit.setMinimumWidth(0)
        self.btn_add_kit.setToolTip("Import a local .slicutpack or .zip Creator Kit")
        self.btn_add_kit.clicked.connect(self._on_add_kit_clicked)

        self.btn_starters = QPushButton("Starters ▾")
        self.btn_starters.setMinimumWidth(0)
        self.btn_starters.setToolTip("Install bundled official SliCut Starter Kits (offline)")
        self.btn_starters.clicked.connect(self._open_starter_menu)

        bar.addWidget(self.btn_browse_kits, 1)
        bar.addWidget(self.btn_add_kit)
        bar.addWidget(self.btn_starters)
        lay.addLayout(bar)

        self.btn_export_kit = QPushButton("Build / Export Creator Kit...")
        self.btn_export_kit.setMinimumWidth(0)
        self.btn_export_kit.setToolTip("Open Visual Kit Builder Studio to package presets, themes, color grades & templates")
        self.btn_export_kit.clicked.connect(self.export_custom_kit_requested.emit)
        lay.addWidget(self.btn_export_kit)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search installed kits & tags...")
        self.search_edit.setMinimumWidth(0)
        self.search_edit.textChanged.connect(self.refresh)
        lay.addWidget(self.search_edit)

        self.cards_scroll = QScrollArea()
        self.cards_scroll.setWidgetResizable(True)
        self.cards_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.cards_host = QWidget()
        self.cards_host.setMinimumWidth(0)
        self.cards_lay = QVBoxLayout(self.cards_host)
        self.cards_lay.setContentsMargins(2, 2, 2, 2)
        self.cards_lay.setSpacing(8)
        self.cards_scroll.setWidget(self.cards_host)
        lay.addWidget(self.cards_scroll, 1)
        return page

    def _build_detail_page(self) -> QWidget:
        page = QWidget()
        page.setMinimumWidth(150)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        top = QHBoxLayout()
        btn_back = QPushButton("← Kits")
        btn_back.setObjectName("PillBtn")
        btn_back.clicked.connect(self._go_overview)
        self.lbl_detail_title = QLabel("Kit Name")
        self.lbl_detail_title.setStyleSheet("font-weight: 800; font-size: 12px;")
        self.lbl_detail_title.setMinimumWidth(0)
        self.btn_edit_this_kit = QPushButton("Edit")
        self.btn_edit_this_kit.setObjectName("PillBtn")
        self.btn_edit_this_kit.setToolTip("Load this kit into Kit Builder Studio to add/remove assets or bump version")
        self.btn_edit_this_kit.clicked.connect(lambda: self._active_kit_id and self.edit_kit_requested.emit(self._active_kit_id))
        top.addWidget(btn_back)
        top.addWidget(self.lbl_detail_title, 1)
        top.addWidget(self.btn_edit_this_kit)
        lay.addLayout(top)

        self.cat_combo = QComboBox()
        self.cat_combo.setMinimumWidth(0)
        self.cat_combo.addItem("All Assets", "All")
        self.cat_combo.addItem("Video FX Stacks", "FX")
        self.cat_combo.addItem("Keyframe Motions", "Motion")
        self.cat_combo.addItem("Motion Graphics", "MoGraph")
        self.cat_combo.addItem("Wipe Transitions", "Wipes")
        self.cat_combo.addItem("Text & Captions", "Text")
        self.cat_combo.addItem("Color Grading Presets", "Color")
        self.cat_combo.addItem("3D Color LUTs (.cube)", "LUT")
        self.cat_combo.addItem("Audio FX Chains", "Audio")
        self.cat_combo.addItem("SFX & Overlays", "SFX")
        self.cat_combo.addItem("Editor UI Themes", "Themes")
        self.cat_combo.addItem("Export / Project Templates", "Templates")
        self.cat_combo.addItem("Bundled Fonts", "Fonts")
        self.cat_combo.currentIndexChanged.connect(self._on_cat_combo_changed)
        lay.addWidget(self.cat_combo)

        self.detail_scroll = QScrollArea()
        self.detail_scroll.setWidgetResizable(True)
        self.detail_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.detail_host = QWidget()
        self.detail_host.setMinimumWidth(0)
        self.detail_lay = QVBoxLayout(self.detail_host)
        self.detail_lay.setContentsMargins(2, 2, 2, 2)
        self.detail_lay.setSpacing(6)
        self.detail_scroll.setWidget(self.detail_host)
        lay.addWidget(self.detail_scroll, 1)
        return page

    def _go_overview(self):
        self._active_kit_id = None
        self.stack.setCurrentIndex(0)

    def _on_cat_combo_changed(self):
        self._active_cat = str(self.cat_combo.currentData() or "All")
        self._rebuild_detail_items()

    def _open_starter_menu(self):
        packs = self.km.list_starter_packs()
        if not packs:
            QMessageBox.information(self, "Starter Kits", "No bundled starter kits were found in starter_kits/.")
            return
        menu = QMenu(self)
        act_all = menu.addAction(f"Install All Starter Kits ({len(packs)})")
        menu.addSeparator()
        pack_actions = {}
        for p in packs:
            nice = p.stem.replace("_", " ").title()
            pack_actions[menu.addAction(f"+ {nice}")] = p

        chosen = menu.exec(self.btn_starters.mapToGlobal(self.btn_starters.rect().bottomLeft()))
        if not chosen:
            return
        if chosen == act_all:
            for p in packs:
                try:
                    self.km.import_kit_archive(str(p))
                except Exception as exc:
                    QMessageBox.warning(self, "Kit Install Error", str(exc))
            self.refresh()
            self.kits_changed.emit()
        elif chosen in pack_actions:
            try:
                self.km.import_kit_archive(str(pack_actions[chosen]))
                self.refresh()
                self.kits_changed.emit()
            except Exception as exc:
                QMessageBox.warning(self, "Kit Install Error", str(exc))

    def _on_add_kit_clicked(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Import SliCut Creator Kit",
            str(Path.home() / "Downloads"),
            "SliCut Kits (*.slicutpack *.zip)",
        )
        if not path:
            return
        try:
            kid, manifest = self.km.peek_kit_archive(path)
            if self.km.has_kit(kid):
                kname = manifest.get("name", kid)
                reply = QMessageBox.question(
                    self,
                    "Overwrite Existing Kit?",
                    f"A Creator Kit named '{kname}' ({kid}) is already installed.\n\nReplace it with the new archive?",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                if reply != QMessageBox.Yes:
                    return
            kit = self.km.import_kit_archive(path, allow_overwrite=True)
            if not kit.get("compatible", True):
                QMessageBox.information(
                    self,
                    "Newer SliCut Recommended",
                    f"'{kit['name']}' targets SliCut {kit.get('min_slicut_version', '?')}+. "
                    "It was installed, but some newer preset types may require updating SliCut.",
                )
            self.refresh()
            self.kits_changed.emit()
            self._open_kit_detail(kit["id"])
        except Exception as exc:
            QMessageBox.warning(self, "Invalid Kit Archive", f"Could not import kit:\n{exc}")

    def _on_delete_kit(self, kit: dict):
        reply = QMessageBox.question(
            self,
            "Delete Kit",
            f"Remove '{kit['name']}' from SliCut?",
            QMessageBox.Yes | QMessageBox.No,
        )
        if reply == QMessageBox.Yes:
            self.km.delete_kit(kit["id"])
            if self._active_kit_id == kit["id"]:
                self._go_overview()
            self.refresh()
            self.kits_changed.emit()

    def _on_toggle_kit(self, kit_id: str, enabled: bool):
        self.km.set_kit_enabled(kit_id, enabled)
        self.kits_changed.emit()

    def _open_kit_detail(self, kit_id: str):
        self._active_kit_id = kit_id
        self._active_cat = "All"
        self.cat_combo.blockSignals(True)
        self.cat_combo.setCurrentIndex(0)
        self.cat_combo.blockSignals(False)
        self._rebuild_detail_items()
        self.stack.setCurrentIndex(1)

    def refresh(self):
        while self.cards_lay.count():
            it = self.cards_lay.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

        q = self.search_edit.text().strip().lower()
        kits = [
            k for k in self.km.kits
            if not q
            or q in k["name"].lower()
            or q in k.get("description", "").lower()
            or any(q in t.lower() for t in k.get("tags", []))
        ]

        if not kits:
            empty = QFrame()
            empty.setObjectName("SubCard")
            el = QVBoxLayout(empty)
            el.setContentsMargins(10, 12, 10, 12)
            el.setSpacing(8)
            lbl = QLabel("No Creator Kits installed yet.\n\nInstall the 3 built-in Starter Kits or import any .slicutpack / .zip kit.")
            lbl.setWordWrap(True)
            lbl.setStyleSheet("color: #8A909E; font-size: 12px;")
            btn_quick = QPushButton("Install All 3 Starter Kits")
            btn_quick.setObjectName("PrimaryBtn")
            btn_quick.clicked.connect(self._install_all_starters_direct)
            el.addWidget(lbl)
            el.addWidget(btn_quick)
            self.cards_lay.addWidget(empty)
            self.cards_lay.addStretch()
            return

        for kit in kits:
            self.cards_lay.addWidget(self._make_kit_card(kit))
        self.cards_lay.addStretch()

    def _install_all_starters_direct(self):
        for p in self.km.list_starter_packs():
            try:
                self.km.import_kit_archive(str(p))
            except Exception:
                pass
        self.refresh()
        self.kits_changed.emit()

    def _make_kit_card(self, kit: dict) -> QFrame:
        accent = kit.get("color", "#E53935")
        card = _ClickableKitCard(kit["id"], accent)
        card.clicked.connect(self._open_kit_detail)
        card.setToolTip("Click anywhere on this kit card to open its assets")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(8, 8, 8, 8)
        cl.setSpacing(5)

        if kit.get("thumbnail") and Path(kit["thumbnail"]).exists():
            lbl_img = QLabel()
            lbl_img.setFixedHeight(64)
            lbl_img.setMinimumWidth(1)
            lbl_img.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            lbl_img.setScaledContents(True)
            pm = QPixmap(kit["thumbnail"])
            if not pm.isNull():
                lbl_img.setPixmap(pm)
            cl.addWidget(lbl_img)
        else:
            strip = QFrame()
            strip.setFixedHeight(10)
            strip.setStyleSheet(f"background-color: {accent}; border-radius: 3px;")
            cl.addWidget(strip)

        hdr = QHBoxLayout()
        chk = QCheckBox(_esc_amp(kit["name"]))
        chk.setStyleSheet("font-weight: 700; font-size: 12px;")
        chk.setMinimumWidth(0)
        chk.setChecked(kit.get("enabled", True))
        chk.setToolTip("Enable or disable this kit's presets across SliCut")
        chk.toggled.connect(lambda st, kid=kit["id"]: self._on_toggle_kit(kid, st))

        btn_del = QPushButton()
        btn_del.setFixedSize(24, 24)
        btn_del.setToolTip("Delete Kit")
        btn_del.setIcon(get_icon("trash", "#E53935", 13))
        btn_del.clicked.connect(lambda _, k=kit: self._on_delete_kit(k))
        hdr.addWidget(chk, 1)
        hdr.addWidget(btn_del)
        cl.addLayout(hdr)

        meta_txt = f"v{kit.get('version', '1.0')} • {kit.get('author', 'Community')}"
        if not kit.get("compatible", True):
            meta_txt += f"  [Requires SliCut {kit.get('min_slicut_version', '?')}+]"
        lbl_meta = QLabel(meta_txt)
        lbl_meta.setMinimumWidth(0)
        lbl_meta.setStyleSheet(
            "color: #F59E0B; font-size: 10px; font-weight: 600;"
            if not kit.get("compatible", True)
            else "color: #707786; font-size: 10px;"
        )
        cl.addWidget(lbl_meta)

        if kit.get("description"):
            desc = QLabel(kit["description"])
            desc.setWordWrap(True)
            desc.setMinimumWidth(0)
            desc.setStyleSheet("color: #8A909E; font-size: 11px;")
            cl.addWidget(desc)

        counts = []
        if kit.get("fx_presets"):
            counts.append(f"{len(kit['fx_presets'])} FX")
        if kit.get("motion_presets"):
            counts.append(f"{len(kit['motion_presets'])} Motion")
        if kit.get("mograph_templates"):
            counts.append(f"{len(kit['mograph_templates'])} MoGraph")
        if kit.get("transitions"):
            counts.append(f"{len(kit['transitions'])} Wipes")
        if kit.get("text_presets"):
            counts.append(f"{len(kit['text_presets'])} Text")
        if kit.get("luts"):
            counts.append(f"{len(kit['luts'])} LUTs")
        if kit.get("audio_presets"):
            counts.append(f"{len(kit['audio_presets'])} Audio")
        if kit.get("sfx"):
            counts.append(f"{len(kit['sfx'])} SFX")
        if kit.get("overlays"):
            counts.append(f"{len(kit['overlays'])} Overlays")
        if kit.get("color_presets"):
            counts.append(f"{len(kit['color_presets'])} Grades")
        if kit.get("themes"):
            counts.append(f"{len(kit['themes'])} Themes")
        if kit.get("project_templates"):
            counts.append(f"{len(kit['project_templates'])} Templates")
        if kit.get("fonts"):
            counts.append(f"{len(kit['fonts'])} Fonts")

        lbl_cnt = QLabel(" • ".join(counts) if counts else "Empty kit")
        lbl_cnt.setWordWrap(True)
        lbl_cnt.setMinimumWidth(0)
        lbl_cnt.setStyleSheet(f"color: {accent}; font-size: 10px; font-weight: 700;")
        cl.addWidget(lbl_cnt)
        return card

    def _rebuild_detail_items(self):
        while self.detail_lay.count():
            it = self.detail_lay.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

        kit = next((k for k in self.km.kits if k["id"] == self._active_kit_id), None)
        if not kit:
            self._go_overview()
            return
        self.lbl_detail_title.setText(kit["name"])
        cat = self._active_cat
        accent = kit.get("color", "#E53935")

        def add_header(title: str):
            lbl = QLabel(title)
            lbl.setStyleSheet(f"color: {accent}; font-weight: 700; font-size: 11px; margin-top: 4px;")
            self.detail_lay.addWidget(lbl)

        def add_section(title: str, rows: list[tuple[str, str, callable]]):
            if not rows:
                return
            add_header(title)
            for label, tip, cb in rows:
                b = QPushButton(_esc_amp(label))
                b.setMinimumWidth(0)
                b.setToolTip(tip)
                b.setStyleSheet("text-align: left; padding: 7px 10px;")
                b.clicked.connect(cb)
                self.detail_lay.addWidget(b)

        def add_audition_section(title: str, rows: list[tuple[str, str, callable, callable]]):
            """Renders rows with a left ▶ audition button and right apply/insert button."""
            if not rows:
                return
            add_header(title)
            for label, tip, preview_cb, apply_cb in rows:
                row_w = QWidget()
                rl = QHBoxLayout(row_w)
                rl.setContentsMargins(0, 0, 0, 0)
                rl.setSpacing(4)
                btn_p = QPushButton("▶")
                btn_p.setFixedSize(28, 30)
                btn_p.setToolTip(f"Preview '{label}'")
                btn_p.clicked.connect(preview_cb)
                btn_a = QPushButton(_esc_amp(label))
                btn_a.setMinimumWidth(0)
                btn_a.setToolTip(tip)
                btn_a.setStyleSheet("text-align: left; padding: 6px 9px;")
                btn_a.clicked.connect(apply_cb)
                rl.addWidget(btn_p)
                rl.addWidget(btn_a, 1)
                self.detail_lay.addWidget(row_w)

        if cat in ("All", "FX"):
            add_section("Video FX Stacks (Click to Apply):", [
                (f"★ {fx['name']}", fx.get("description", "Stack preset onto selected clip"), lambda _, x=fx: self.apply_fx_recipe.emit(x))
                for fx in kit.get("fx_presets", [])
            ])

        if cat in ("All", "Motion"):
            add_section("Keyframe Motion Presets (at Playhead):", [
                (
                    f"◆ {mp['name']}",
                    mp.get("description", "Apply relative keyframe motion curve to selected visual clip"),
                    lambda _, m=mp: self.apply_motion_preset.emit(m),
                )
                for mp in kit.get("motion_presets", [])
            ])

        if cat in ("All", "MoGraph"):
            add_section("Motion Graphic Templates:", [
                (
                    f"+ {mg['name']} ({len(mg.get('clips', []))} layers)",
                    mg.get("description", "Insert multi-layer motion graphic at playhead"),
                    lambda _, m=mg: self.spawn_mograph_template.emit(m),
                )
                for mg in kit.get("mograph_templates", [])
            ])

        if cat in ("All", "Wipes"):
            add_section("Custom Wipe Transitions:", [
                (f"⇄ {tr['name']}", "Apply custom luma-matte wipe transition", lambda _, n=tr["name"]: self.apply_transition.emit(n))
                for tr in kit.get("transitions", [])
            ])

        if cat in ("All", "Text"):
            add_section("Text & Caption Presets:", [
                (f"T  {tp['name']}", f"Anim: {tp.get('anim', 'None')}", lambda _, p=tp: self.apply_text_preset.emit(p))
                for tp in kit.get("text_presets", [])
            ])

        if cat in ("All", "LUT"):
            add_section("3D Color LUTs (.cube):", [
                (f"◈ {lut['name']}", "Apply 3D LUT in Color Grading", lambda _, l=lut: self.apply_lut.emit(l))
                for lut in kit.get("luts", [])
            ])

        if cat in ("All", "Audio"):
            add_audition_section("Audio FX Chains (▶ Preview • Click Apply):", [
                (
                    f"♪ {ap['name']}",
                    "Apply audio FX chain to selected clip",
                    lambda _, a=ap: self.preview_audio_recipe.emit(a),
                    lambda _, a=ap: self.apply_audio_recipe.emit(a),
                )
                for ap in kit.get("audio_presets", [])
            ])

        if cat in ("All", "SFX"):
            add_audition_section("Kit Sound Effects (▶ Preview • Click Insert):", [
                (
                    f"+ {sf['name']}",
                    "Insert SFX onto timeline at playhead",
                    lambda _, p=sf["path"], n=sf["name"]: self.preview_sfx.emit(p, n),
                    lambda _, p=sf["path"], n=sf["name"]: self.insert_sfx.emit(p, n),
                )
                for sf in kit.get("sfx", [])
            ])

            overlays = kit.get("overlays", [])
            if overlays:
                add_header("Kit Overlays (Click to Insert):")
                for ov in overlays:
                    card = QFrame()
                    card.setObjectName("SubCard")
                    ol = QHBoxLayout(card)
                    ol.setContentsMargins(6, 5, 6, 5)
                    ol.setSpacing(6)

                    thumb_lbl = QLabel()
                    thumb_lbl.setFixedSize(48, 30)
                    thumb_lbl.setAlignment(Qt.AlignCenter)
                    thumb_lbl.setStyleSheet("background-color: #0E1014; border-radius: 3px;")
                    ov_p = Path(ov["path"])
                    pm = None
                    if ov_p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") and ov_p.exists():
                        raw_pm = QPixmap(str(ov_p))
                        if not raw_pm.isNull():
                            pm = raw_pm.scaled(48, 30, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                    else:
                        img = get_cached_thumbnail(str(ov_p))
                        if img is not None and not img.isNull():
                            pm = QPixmap.fromImage(img).scaled(48, 30, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                    if pm is not None:
                        thumb_lbl.setPixmap(pm)
                    else:
                        thumb_lbl.setText("OV")
                        thumb_lbl.setStyleSheet("background-color: #0E1014; color: #8A909E; font-size: 9px; font-weight: 700; border-radius: 3px;")

                    btn_ov = QPushButton(_esc_amp(f"+ {ov['name']}"))
                    btn_ov.setMinimumWidth(0)
                    btn_ov.setToolTip("Import & place overlay onto timeline")
                    btn_ov.setStyleSheet("text-align: left; padding: 5px 8px;")
                    btn_ov.clicked.connect(lambda _, p=ov["path"], n=ov["name"]: self.insert_overlay.emit(p, n))

                    ol.addWidget(thumb_lbl)
                    ol.addWidget(btn_ov, 1)
                    self.detail_lay.addWidget(card)

        if cat in ("All", "Color"):
            add_section("Color Grading Presets (Slider Recipes):", [
                (
                    f"◐ {cp['name']}",
                    cp.get("description", "Apply color grading slider recipe"),
                    lambda _, c=cp: self.apply_color_preset.emit(c),
                )
                for cp in kit.get("color_presets", [])
            ])

        if cat in ("All", "Themes"):
            themes = kit.get("themes", [])
            if themes:
                add_header("Editor UI Themes (Click to Apply):")
                for th in themes:
                    pal = th.get("palette", {}) or {}
                    th_acc = pal.get("accent", accent)
                    th_bg = pal.get("bg_main", "#111215")
                    b = QPushButton(_esc_amp(f"■  {th['name']}"))
                    b.setMinimumWidth(0)
                    b.setToolTip(th.get("description", "Apply this custom UI color palette to SliCut"))
                    b.setStyleSheet(
                        f"text-align: left; padding: 7px 10px; background-color: {th_bg}; "
                        f"border-left: 4px solid {th_acc}; color: {pal.get('text', '#ECEEF2')};"
                    )
                    b.clicked.connect(lambda _, t=th: self.apply_theme_preset.emit(t))
                    self.detail_lay.addWidget(b)
                btn_rst = QPushButton("↺  Reset to Default Studio Theme")
                btn_rst.setMinimumWidth(0)
                btn_rst.setStyleSheet("text-align: left; padding: 6px 10px; color: #8A909E;")
                btn_rst.clicked.connect(self.reset_theme_requested.emit)
                self.detail_lay.addWidget(btn_rst)

        if cat in ("All", "Templates"):
            add_section("Export / Project Templates:", [
                (
                    f"⊞ {pt['name']}",
                    pt.get("description", "Apply resolution, FPS, and starter timeline layout"),
                    lambda _, p=pt: self.apply_project_template.emit(p),
                )
                for pt in kit.get("project_templates", [])
            ])

        if cat in ("All", "Fonts"):
            fonts = kit.get("fonts", [])
            add_section("Bundled Fonts (Click to Apply to Text Clip):", [
                (
                    f"Aa  {f.get('family') or f['name']}",
                    f"Apply font '{f.get('family') or f['name']}' to selected Text clip",
                    lambda _, fam=(f.get("family") or f["name"]): self.apply_font.emit(fam),
                )
                for f in fonts
            ])

        self.detail_lay.addStretch()
