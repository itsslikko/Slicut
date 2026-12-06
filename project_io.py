# slicut/project_io.py
"""Project serialization, atomic save/open, .bak recovery, autosave, and migration controller."""
import json
from pathlib import Path
from PySide6.QtWidgets import QFileDialog, QMessageBox
from config import CONFIG, atomic_write_text
from logger import get_logger
from media_engine import WaveformBatchWorker, get_cached_thumbnail, get_cached_waveform, is_audio_only_extension
from project_migrations import CURRENT_SCHEMA_VERSION, migrate as migrate_project_data
from ui.relink_dialog import MissingMediaDialog, apply_relink_map, collect_missing_media
from ui.timeline import TimelineClip

_log = get_logger("slicut.project_io")


class ProjectIOController:
    """Encapsulates all project file I/O, autosave, crash recovery, and background media hydration."""

    def __init__(self, window):
        self.win = window

    def serialize_project(self) -> dict:
        w = self.win
        bin_items = []
        for fp, meta in w.media_bin.items_meta.items():
            bin_items.append({
                "path": fp,
                "name": meta.get("name", Path(fp).name),
                "folder": meta.get("folder", ""),
                "duration": float(meta.get("duration", 0.0)),
                "media_type": meta.get("media_type", "video"),
                "has_audio": bool(meta.get("has_audio", False)),
                "width": int(meta.get("width", 1920)),
                "height": int(meta.get("height", 1080)),
            })
        return {
            "schema_version": CURRENT_SCHEMA_VERSION,
            "version": CONFIG["APP_VERSION"],
            "tracks": w.timeline.canvas.tracks,
            "markers": w.timeline.canvas.markers,
            "color_grading": w.color_grading.get_global_values(),
            "color_grading_apply_to_all": w.color_grading.apply_to_all,
            "media_bin": {
                "folders": sorted(w.media_bin.folders),
                "items": bin_items,
            },
            "clips": [c.to_dict() for c in w.timeline.canvas.clips],
        }

    def restart_autosave_timer(self):
        w = self.win
        try:
            sec = max(15, min(600, int(w.settings.data.get("autosave_interval_sec", 60))))
        except (TypeError, ValueError):
            sec = 60
        w.autosave_timer.start(sec * 1000)

    def rebuild_clip(self, cd: dict) -> TimelineClip:
        subs = [self.rebuild_clip(sc) for sc in (cd.get("sub_clips") or [])]
        wf = []
        fp = cd.get("filepath", "")
        if fp and cd.get("media_type") in ("audio", "video"):
            cached_wf = get_cached_waveform(fp)
            if cached_wf is not None:
                wf = list(cached_wf)
        valid_fields = set(TimelineClip.__dataclass_fields__.keys())
        clean = {k: v for k, v in cd.items() if k in valid_fields and k != "sub_clips"}
        return TimelineClip(waveform=wf, sub_clips=subs, **clean)

    def on_bg_waveform_ready(self, fp: str, peaks: list):
        w = self.win
        updated = False
        for c in w.timeline.canvas.clips:
            if c.filepath == fp and c.media_type in ("audio", "video") and not c.waveform:
                c.waveform = list(peaks)
                updated = True
        if updated:
            w.timeline.canvas.update()

    def on_bg_thumb_ready(self, fp: str):
        w = self.win
        thumb = get_cached_thumbnail(fp)
        if fp in w.media_bin.items_meta and thumb is not None:
            w.media_bin.items_thumb[fp] = thumb
            w.media_bin.refresh()
        w.timeline.canvas.update()

    def load_project_data(self, data: dict):
        w = self.win
        data = migrate_project_data(data)
        if w._wf_worker and w._wf_worker.isRunning():
            w._wf_worker.stop()
            w._wf_worker.wait(500)

        relinked_any = False
        mb_data = data.get("media_bin") if isinstance(data.get("media_bin"), dict) else {}
        missing = collect_missing_media(data.get("clips", []), mb_data.get("items", []))
        if missing and MissingMediaDialog is not None:
            dlg = MissingMediaDialog(missing, w)
            if dlg.exec() and dlg.relink_map:
                updated_n = apply_relink_map(data, dlg.relink_map)
                relinked_any = updated_n > 0

        w.timeline.canvas.reset_history()
        w.timeline.canvas.tracks = data.get("tracks", w.timeline.canvas.tracks)
        w.timeline.canvas.markers = data.get("markers", [])
        w.timeline.canvas.clips.clear()
        w.color_grading.chk_apply_all.setChecked(True)
        w.color_grading.set_values(data.get("color_grading", {}))
        w.color_grading.chk_apply_all.setChecked(bool(data.get("color_grading_apply_to_all", True)))

        w.media_bin.current_folder = ""
        w.media_bin.folders = set(mb_data.get("folders", []) or [])
        w.media_bin.items_meta.clear()
        w.media_bin.items_thumb.clear()
        w.media_library.clear()

        missing_wf = []
        thumb_paths = []
        for item in (mb_data.get("items", []) or []):
            fp = str(item.get("path", "") or "")
            if not fp:
                continue
            mtype = "audio" if is_audio_only_extension(fp) else item.get("media_type", "video")
            meta = {
                "valid": True,
                "name": item.get("name", Path(fp).name),
                "path": fp,
                "folder": item.get("folder", ""),
                "duration": float(item.get("duration", 5.0)),
                "media_type": mtype,
                "has_audio": True if mtype == "audio" else bool(item.get("has_audio", False)),
                "width": int(item.get("width", 1920)),
                "height": int(item.get("height", 1080)),
                "waveform": get_cached_waveform(fp) or [],
            }
            w.media_library[fp] = meta
            w.media_bin.items_meta[fp] = meta
            w.media_bin.items_thumb[fp] = get_cached_thumbnail(fp)
            if Path(fp).exists():
                if meta["media_type"] in ("video", "image"):
                    thumb_paths.append(fp)
                if meta["has_audio"] and not meta["waveform"]:
                    missing_wf.append(fp)
        w.media_bin.refresh()

        raw_clips = [self.rebuild_clip(cd) for cd in data.get("clips", [])]
        # Auto-heal legacy audio-only files (e.g. MP3 with cover art) saved as video + split audio pair
        audio_pair_keys = {
            (c.group_id, c.filepath)
            for c in raw_clips
            if c.media_type == "audio" and c.group_id and is_audio_only_extension(c.filepath)
        }
        healed_group_ids = set()
        for clip in raw_clips:
            if clip.media_type == "video" and is_audio_only_extension(clip.filepath):
                if clip.group_id and (clip.group_id, clip.filepath) in audio_pair_keys:
                    healed_group_ids.add(clip.group_id)
                    continue
                clip.media_type = "audio"
                clip.muted = False
                a_tracks = [i for i, t in enumerate(w.timeline.canvas.tracks) if t["type"] == "audio"]
                if a_tracks and (clip.track_index not in a_tracks):
                    clip.track_index = a_tracks[0]
            w.timeline.canvas.clips.append(clip)
            if clip.filepath and Path(clip.filepath).exists():
                if clip.media_type in ("audio", "video") and not clip.waveform:
                    missing_wf.append(clip.filepath)
                if clip.media_type in ("video", "image"):
                    thumb_paths.append(clip.filepath)
        if healed_group_ids:
            for c in w.timeline.canvas.clips:
                if c.group_id in healed_group_ids:
                    c.group_id = ""

        w.timeline.canvas.selected_clip = None
        w.timeline.canvas.selected_clips = []
        w.inspector.set_clip(None)
        if relinked_any:
            w._mark_dirty()
            w.show_status("Relinked missing media files. Save project (Ctrl+S) to keep updated paths.", 6000)
        else:
            w._clear_dirty()
        w.timeline.canvas.viewport_changed.emit()
        w.timeline.canvas.update()
        w._sync_preview(force=True)

        if missing_wf or thumb_paths:
            w._wf_worker = WaveformBatchWorker(missing_wf, thumb_paths)
            w._wf_worker.waveform_ready.connect(self.on_bg_waveform_ready)
            w._wf_worker.thumb_ready.connect(self.on_bg_thumb_ready)
            w._wf_worker.start()

    def save_project_dialog(self) -> bool:
        w = self.win
        path = w._project_path
        if not path:
            path, _ = QFileDialog.getSaveFileName(
                w,
                "Save SliCut Project",
                str(Path.home() / "Videos" / "project.slicut.json"),
                "SliCut Project (*.slicut.json)",
            )
        if not path:
            return False
        if not path.lower().endswith(".slicut.json"):
            if path.lower().endswith(".json"):
                path = path[:-5] + ".slicut.json"
            else:
                path += ".slicut.json"
        try:
            atomic_write_text(path, json.dumps(self.serialize_project(), indent=2), keep_backup=True)
            w._project_path = path
            w._clear_dirty()
            w.show_status(f"Saved project to {path}", 4000)
            return True
        except Exception as exc:
            _log.exception("Project save failed")
            QMessageBox.critical(w, "Save Failed", f"Could not save project to:\n{path}\n\n{exc}")
            return False

    def open_project_path(self, path: str) -> bool:
        w = self.win
        if not path:
            return False
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            w._project_path = path
            self.load_project_data(data)
            return True
        except Exception as exc:
            _log.exception("Failed to open project %s", path)
            bak = Path(str(path) + ".bak")
            if bak.exists():
                reply = QMessageBox.question(
                    w,
                    "Damaged Project File",
                    f"Could not open '{Path(path).name}':\n{exc}\n\nA backup file ({bak.name}) was found. Restore from backup?",
                    QMessageBox.Yes | QMessageBox.No,
                )
                if reply == QMessageBox.Yes:
                    try:
                        bak_data = json.loads(bak.read_text(encoding="utf-8"))
                        w._project_path = path
                        self.load_project_data(bak_data)
                        w._mark_dirty()
                        w.show_status(f"Restored project from backup: {bak.name}", 6000)
                        return True
                    except Exception as bak_exc:
                        _log.exception("Backup restore also failed for %s", bak)
                        QMessageBox.critical(w, "Backup Restore Failed", f"Backup file could not be loaded either:\n{bak_exc}")
                        return False
            QMessageBox.warning(w, "Open Failed", f"Could not open project:\n{exc}")
            return False

    def open_project_dialog(self):
        w = self.win
        path, _ = QFileDialog.getOpenFileName(
            w,
            "Open SliCut Project",
            str(Path.home() / "Videos"),
            "SliCut Project (*.slicut.json)",
        )
        if path:
            self.open_project_path(path)

    def remove_autosave_file(self):
        ap = Path(CONFIG["AUTOSAVE_PATH"])
        try:
            if ap.exists():
                ap.unlink()
        except OSError as exc:
            _log.warning("Could not remove autosave file: %s", exc)

    def autosave_project(self):
        w = self.win
        if not w.timeline.canvas.clips:
            self.remove_autosave_file()
            return
        try:
            atomic_write_text(CONFIG["AUTOSAVE_PATH"], json.dumps(self.serialize_project(), indent=2), keep_backup=False)
        except Exception as exc:
            _log.warning("Autosave failed: %s", exc)

    def check_autosave_recovery(self):
        w = self.win
        ap = Path(CONFIG["AUTOSAVE_PATH"])
        if ap.exists():
            reply = QMessageBox.question(
                w,
                "Recover Session",
                "An auto-saved SliCut session was found (previous session did not close cleanly). Restore it?",
                QMessageBox.Yes | QMessageBox.No,
            )
            if reply == QMessageBox.Yes:
                try:
                    self.load_project_data(json.loads(ap.read_text(encoding="utf-8")))
                    w._mark_dirty()
                except Exception as exc:
                    _log.warning("Autosave recovery failed: %s", exc)
                    QMessageBox.warning(w, "Recovery Failed", f"Could not load autosave file:\n{exc}")
            else:
                self.remove_autosave_file()
