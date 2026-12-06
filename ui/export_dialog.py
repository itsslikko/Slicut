# slicut/ui/export_dialog.py
import os
import shutil
from pathlib import Path
from exporter import (
    EXPORT_PRESETS,
    EXPORT_PRESET_BY_ID,
    CompositorExportWorker,
    ExportWorker,
    MAX_SAFE_REVERSE_SEC,
    _flatten_clips,
    build_ffmpeg_export_command,
    estimate_export_size_mb,
    quality_pct_to_crf,
)


DEFAULT_EXPORT_QUALITY_PCT = 55  # maps to CRF/QP 24 (balanced size & quality)


def run_export_preflight(clips: list, tracks: list, output_path: str, settings_data: dict | None = None) -> dict:
    """Validates timeline media, output writability, disk space, and reverse caps before starting FFmpeg.
    Returns {'errors': [...], 'warnings': [...], 'info': [...]}."""
    errors: list[str] = []
    warnings: list[str] = []
    info: list[str] = []

    flat = _flatten_clips(clips or [])
    if not flat:
        errors.append("The timeline is empty. Add at least one clip before exporting.")
        return {"errors": errors, "warnings": warnings, "info": info}

    def _tr_vis(tidx: int) -> bool:
        if tracks and 0 <= tidx < len(tracks):
            return bool(tracks[tidx].get("visible", True))
        return True

    media_clips = [
        c for c in flat
        if c.media_type in ("video", "audio", "image") and getattr(c, "filepath", "") and _tr_vis(c.track_index)
    ]
    missing_files: list[str] = []
    seen_missing: set[str] = set()
    for c in media_clips:
        fp = c.filepath
        if not Path(fp).exists() and fp not in seen_missing:
            seen_missing.add(fp)
            missing_files.append(f"{c.name} ({fp})")

    if media_clips and len(missing_files) == len({c.filepath for c in media_clips}):
        errors.append("All source media files on the timeline are missing:\n  • " + "\n  • ".join(missing_files[:6]))
    elif missing_files:
        warnings.append(
            f"{len(missing_files)} missing media file(s) will be skipped or rendered black:\n  • "
            + "\n  • ".join(missing_files[:6])
        )

    for c in flat:
        if c.media_type == "video" and getattr(c, "reversed", False):
            is_pre_rev = bool(getattr(c, "reversed_filepath", "") and c.filepath == getattr(c, "reversed_filepath", ""))
            if not is_pre_rev:
                spd = max(0.25, min(4.0, float(getattr(c, "speed", 1.0))))
                src_dur = float(c.duration_sec) * spd
                if src_dur > MAX_SAFE_REVERSE_SEC:
                    warnings.append(
                        f"Reversed clip '{c.name}' ({src_dur:.1f}s) exceeds the {MAX_SAFE_REVERSE_SEC:.0f}s RAM-safe cap and will be capped."
                    )

    out_p = Path(output_path)
    out_dir = out_p.parent
    check_dir = out_dir
    while not check_dir.exists() and check_dir != check_dir.parent:
        check_dir = check_dir.parent

    if not check_dir.exists() or not os.access(str(check_dir), os.W_OK):
        errors.append(f"Output folder is not writable: {out_dir}")
    else:
        total_dur = max([float(c.start_sec) + float(c.duration_sec) for c in flat], default=5.0)
        w = int((settings_data or {}).get("width", 1920))
        h = int((settings_data or {}).get("height", 1080))
        px_ratio = max(0.5, (w * h) / (1920.0 * 1080.0))
        est_mb = max(50.0, total_dur * 2.5 * px_ratio)
        try:
            free_mb = shutil.disk_usage(str(check_dir)).free / (1024.0 * 1024.0)
            if free_mb < 250.0 or free_mb < est_mb * 1.25:
                warnings.append(
                    f"Low free disk space in {out_dir}: {free_mb:.0f} MB available (estimated need ~{est_mb:.0f} MB)."
                )
            else:
                info.append(f"Output disk space OK ({free_mb / 1024.0:.1f} GB free).")
        except Exception:
            pass

        # Check temp folder space (mirrors exporter._pick_temp_root fallback to ~/.cache/slicut/tmp)
        import tempfile as _tempfile
        need_tmp_bytes = int(total_dur * 6 * 1048576) + 512 * 1048576
        need_tmp_mb = need_tmp_bytes / (1024.0 * 1024.0)
        sys_tmp = Path(_tempfile.gettempdir())
        cache_tmp = Path.home() / ".cache" / "slicut" / "tmp"
        active_tmp = sys_tmp
        try:
            sys_free = shutil.disk_usage(str(sys_tmp)).free
            if sys_free < need_tmp_bytes:
                cache_check = cache_tmp
                while not cache_check.exists() and cache_check != cache_check.parent:
                    cache_check = cache_check.parent
                if cache_check.exists() and os.access(str(cache_check), os.W_OK):
                    if shutil.disk_usage(str(cache_check)).free >= need_tmp_bytes:
                        active_tmp = cache_tmp
        except OSError:
            pass

        tmp_check = active_tmp
        while not tmp_check.exists() and tmp_check != tmp_check.parent:
            tmp_check = tmp_check.parent
        if not tmp_check.exists() or not os.access(str(tmp_check), os.W_OK):
            errors.append(f"Temp folder is not writable: {active_tmp}")
        else:
            try:
                tmp_free_mb = shutil.disk_usage(str(tmp_check)).free / (1024.0 * 1024.0)
                if tmp_free_mb < 250.0 or tmp_free_mb < need_tmp_mb:
                    warnings.append(
                        f"Low free temp space in {active_tmp}: {tmp_free_mb:.0f} MB available "
                        f"(estimated temp need ~{need_tmp_mb:.0f} MB)."
                    )
                else:
                    info.append(f"Temp space OK ({active_tmp}: {tmp_free_mb / 1024.0:.1f} GB free).")
            except OSError:
                pass

    return {"errors": errors, "warnings": warnings, "info": info}


try:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import (
        QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout,
        QLabel, QLineEdit, QMessageBox, QProgressBar, QPushButton, QSlider,
        QTextEdit, QVBoxLayout, QWidget,
    )

    class ExportDialog(QDialog):
        def __init__(self, clips: list, settings_mgr, color_filter: str, parent=None, color_values=None, apply_to_all=True, tracks=None):
            super().__init__(parent)
            self.clips = clips
            self.tracks = tracks or []
            self.settings = settings_mgr
            self.color_filter = color_filter
            self.color_values = dict(color_values or {})
            self.apply_to_all = bool(apply_to_all)
            self.worker = None

            self.setWindowTitle("SliCut — Export Video")
            self.resize(620, 340)
            self._build_ui()

        def _build_ui(self):
            lay = QVBoxLayout(self)
            lay.setContentsMargins(18, 16, 18, 16)
            lay.setSpacing(12)

            self._total_dur = max([float(c.start_sec) + float(c.duration_sec) for c in _flatten_clips(self.clips)], default=5.0)

            main_card = QFrame()
            main_card.setObjectName("Panel")
            mc = QVBoxLayout(main_card)
            mc.setContentsMargins(14, 12, 14, 12)
            mc.setSpacing(10)

            pr_row = QHBoxLayout()
            pr_row.addWidget(QLabel("Preset:"))
            self.combo_preset = QComboBox()
            self.combo_preset.setMinimumHeight(32)
            for pr in EXPORT_PRESETS:
                self.combo_preset.addItem(pr["label"], pr["id"])
            self.combo_preset.currentIndexChanged.connect(self._on_preset_or_quality_changed)
            pr_row.addWidget(self.combo_preset, 1)
            mc.addLayout(pr_row)

            self.lbl_spec = QLabel("")
            self.lbl_spec.setStyleSheet("color: #8A909E; font-size: 12px;")
            mc.addWidget(self.lbl_spec)

            q_row = QHBoxLayout()
            q_row.addWidget(QLabel("Quality:"))
            self.sl_quality = QSlider(Qt.Horizontal)
            self.sl_quality.setRange(10, 100)
            self.sl_quality.setValue(DEFAULT_EXPORT_QUALITY_PCT)
            self.sl_quality.valueChanged.connect(self._on_preset_or_quality_changed)
            q_row.addWidget(self.sl_quality, 1)
            mc.addLayout(q_row)

            self.lbl_quality_est = QLabel("")
            self.lbl_quality_est.setStyleSheet("font-family: monospace; font-size: 11px; color: #F59E0B;")
            mc.addWidget(self.lbl_quality_est)

            row = QHBoxLayout()
            row.addWidget(QLabel("Save To:"))
            default_out = str(Path.home() / "Videos" / "slicut_export.mp4")
            self.out_edit = QLineEdit(default_out)
            self.out_edit.setMinimumHeight(32)
            btn_browse = QPushButton("Browse...")
            btn_browse.setMinimumHeight(32)
            btn_browse.clicked.connect(self._browse)
            row.addWidget(self.out_edit, 1)
            row.addWidget(btn_browse)
            mc.addLayout(row)

            lay.addWidget(main_card)

            toggle_row = QHBoxLayout()
            self.btn_adv_toggle = QPushButton("▸ Advanced Render Settings")
            self.btn_adv_toggle.setCheckable(True)
            self.btn_adv_toggle.setChecked(False)
            self.btn_adv_toggle.setStyleSheet("text-align: left; padding: 4px 10px; font-size: 12px;")
            self.btn_adv_toggle.toggled.connect(self._toggle_advanced)

            self.btn_log_toggle = QPushButton("▸ Render Log")
            self.btn_log_toggle.setCheckable(True)
            self.btn_log_toggle.setChecked(False)
            self.btn_log_toggle.setStyleSheet("text-align: left; padding: 4px 10px; font-size: 12px;")
            self.btn_log_toggle.toggled.connect(self._toggle_log)

            toggle_row.addWidget(self.btn_adv_toggle)
            toggle_row.addWidget(self.btn_log_toggle)
            toggle_row.addStretch()
            lay.addLayout(toggle_row)

            self.adv_panel = QFrame()
            self.adv_panel.setObjectName("Panel")
            al = QVBoxLayout(self.adv_panel)
            al.setContentsMargins(12, 10, 12, 10)
            al.setSpacing(8)

            self.chk_compositor = QCheckBox("Unified Single-Engine Renderer (Hybrid Pure-GPU Smart-Segment + 100% Preview Match)")
            self.chk_compositor.setChecked(True)
            al.addWidget(self.chk_compositor)

            self.chk_vaapi = QCheckBox(f"Use Hardware Encoding ({self.settings.data.get('video_encoder', 'auto').upper()} — auto-fallback to libx264)")
            self.chk_vaapi.setChecked(self.settings.data.get("use_vaapi", True))
            al.addWidget(self.chk_vaapi)
            self.adv_panel.setVisible(False)
            lay.addWidget(self.adv_panel)

            self._on_preset_or_quality_changed()

            self.progress_bar = QProgressBar()
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(0)
            self.progress_bar.setMinimumHeight(22)
            lay.addWidget(self.progress_bar)

            self.log_box = QTextEdit()
            self.log_box.setReadOnly(True)
            self.log_box.setMinimumHeight(120)
            self.log_box.setPlaceholderText("Render log will appear here...")
            self.log_box.setVisible(False)
            lay.addWidget(self.log_box, 1)

            btns = QHBoxLayout()
            btns.addStretch()
            self.btn_cancel = QPushButton("Close")
            self.btn_cancel.setMinimumHeight(34)
            self.btn_cancel.setMinimumWidth(96)
            self.btn_cancel.clicked.connect(self._on_cancel)
            self.btn_start = QPushButton("Start Render")
            self.btn_start.setObjectName("PrimaryBtn")
            self.btn_start.setMinimumHeight(34)
            self.btn_start.setMinimumWidth(130)
            self.btn_start.clicked.connect(self._start_render)
            btns.addWidget(self.btn_cancel)
            btns.addWidget(self.btn_start)
            lay.addLayout(btns)

        def _toggle_advanced(self, checked: bool):
            self.adv_panel.setVisible(checked)
            self.btn_adv_toggle.setText("▾ Advanced Render Settings" if checked else "▸ Advanced Render Settings")
            self._sync_dialog_height()

        def _toggle_log(self, checked: bool):
            self.log_box.setVisible(checked)
            self.btn_log_toggle.setText("▾ Render Log" if checked else "▸ Render Log")
            self._sync_dialog_height()

        def _sync_dialog_height(self):
            base_h = 330
            if self.adv_panel.isVisible():
                base_h += 85
            if self.log_box.isVisible():
                base_h += 150
            self.resize(self.width(), base_h)

        def _current_preset(self) -> dict:
            pid = str(self.combo_preset.currentData() or "project_mp4")
            return EXPORT_PRESET_BY_ID.get(pid, EXPORT_PRESETS[0])

        def _on_preset_or_quality_changed(self):
            pr = self._current_preset()
            pid = pr["id"]
            w = int(pr["width"]) if pr.get("width") else int(self.settings.data["width"])
            h = int(pr["height"]) if pr.get("height") else int(self.settings.data["height"])
            fps = int(pr["fps"]) if pr.get("fps") else int(self.settings.data["fps"])
            q_val = int(self.sl_quality.value())
            crf = quality_pct_to_crf(q_val)
            est_mb, est_mbps = estimate_export_size_mb(pid, w, h, fps, self._total_dur, q_val)

            if pr["audio_only"]:
                self.lbl_spec.setText(f"Audio-Only Export ({pr['ext'].upper().lstrip('.')})  •  Duration: {self._total_dur:.1f}s")
            elif pid == "gif":
                self.lbl_spec.setText(f"Animated GIF (max 720px @ {fps} FPS)  •  Duration: {self._total_dur:.1f}s")
            elif pid == "transparent_webm":
                self.lbl_spec.setText(f"VP9 WebM with Alpha Channel  •  {w}x{h} @ {fps} FPS  •  Duration: {self._total_dur:.1f}s")
            else:
                self.lbl_spec.setText(f"MP4 (H.264 / AAC)  •  {w}x{h} @ {fps} FPS  •  Duration: {self._total_dur:.1f}s")

            self.sl_quality.setEnabled(not pr["audio_only"])
            if pr["audio_only"]:
                self.lbl_quality_est.setText(f"Est. Size: ~{est_mb} MB")
            else:
                self.lbl_quality_est.setText(f"{q_val}% (CRF {crf} / ~{est_mbps} Mbps)  •  Est. ~{est_mb} MB")

            cur_out = self.out_edit.text().strip()
            if cur_out:
                p = Path(cur_out)
                if p.suffix.lower() != pr["ext"]:
                    self.out_edit.setText(str(p.with_suffix(pr["ext"])))

        def _browse(self):
            pr = self._current_preset()
            ext = pr["ext"]
            filt = f"Export File (*{ext});;All Files (*)"
            path, _ = QFileDialog.getSaveFileName(self, f"Save Exported {ext.upper().lstrip('.')}", self.out_edit.text(), filt)
            if path:
                if not path.lower().endswith(ext):
                    path += ext
                self.out_edit.setText(path)

        def _start_render(self):
            out_path = self.out_edit.text().strip()
            if not out_path:
                return

            preflight = run_export_preflight(self.clips, self.tracks, out_path, self.settings.data)
            if preflight["errors"]:
                QMessageBox.critical(self, "Export Pre-Flight Failed", "\n\n".join(preflight["errors"]))
                return
            if preflight["warnings"]:
                reply = QMessageBox.warning(
                    self,
                    "Export Pre-Flight Warnings",
                    "\n\n".join(preflight["warnings"]) + "\n\nContinue exporting anyway?",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                if reply != QMessageBox.Yes:
                    return

            Path(out_path).parent.mkdir(parents=True, exist_ok=True)
            self.log_box.clear()
            if not self.btn_log_toggle.isChecked():
                self.btn_log_toggle.setChecked(True)
            for msg in preflight.get("info", []):
                self.log_box.append(f"[Pre-Flight] {msg}")
            self.btn_start.setEnabled(False)
            self.btn_cancel.setText("Cancel Render")

            pr = self._current_preset()
            pid = pr["id"]
            if self.chk_compositor.isChecked() or pid != "project_mp4":
                self.worker = CompositorExportWorker(
                    self.clips,
                    self.tracks,
                    self.settings.data,
                    out_path,
                    use_vaapi=self.chk_vaapi.isChecked(),
                    color_values=self.color_values,
                    apply_to_all=self.apply_to_all,
                    export_preset=pid,
                    quality_pct=int(self.sl_quality.value()),
                )
            else:
                cmd, total_dur = build_ffmpeg_export_command(
                    self.clips,
                    self.settings.data,
                    self.color_filter,
                    out_path,
                    use_vaapi=self.chk_vaapi.isChecked(),
                    color_values=self.color_values,
                    apply_to_all=self.apply_to_all,
                )
                self.log_box.append("Running: " + " ".join(cmd) + "\n")
                self.worker = ExportWorker(cmd, total_dur, out_path)

            self.worker.progress.connect(self.progress_bar.setValue)
            self.worker.log_line.connect(self.log_box.append)
            self.worker.finished_ok.connect(self._on_done)
            self.worker.failed.connect(self._on_fail)
            self.worker.start()

        def _on_done(self, out_path: str):
            self.btn_start.setEnabled(True)
            self.btn_cancel.setText("Close")
            QMessageBox.information(self, "Export Complete", f"Video rendered successfully!\n\nSaved to:\n{out_path}")

        def _on_fail(self, msg: str):
            self.btn_start.setEnabled(True)
            self.btn_cancel.setText("Close")
            QMessageBox.warning(self, "Export Stopped", msg)

        def _on_cancel(self):
            if self.worker and self.worker.isRunning():
                self.worker.cancel()
            else:
                self.reject()
except Exception:
    ExportDialog = None
