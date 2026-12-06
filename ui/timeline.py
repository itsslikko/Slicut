# slicut/ui/timeline.py
import copy
import hashlib
import uuid
from dataclasses import asdict, dataclass, field
from PySide6.QtCore import Qt, QLineF, QPointF, QRectF, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QHBoxLayout, QMenu, QPushButton, QScrollBar, QSlider, QVBoxLayout, QWidget
from config import CLIP_COLOR_PALETTE, get_track_height_px
from keyframes import evaluate_property
from media_engine import get_cached_thumbnail, get_cached_waveform
from ui.media_bin import SLICUT_MEDIA_MIME, extract_media_paths_from_mime

TIMELINE_CONFIG = {
    "PIXELS_PER_SEC": 60.0,
    "MIN_PPS": 4.0,
    "MAX_PPS": 240.0,
    "TRACK_HEIGHT": 54,
    "HEADER_WIDTH": 140,
    "RULER_HEIGHT": 28,
}


def auto_clip_color(filepath: str) -> str:
    if not filepath:
        return ""
    h = int(hashlib.md5(filepath.encode("utf-8", errors="ignore")).hexdigest()[:8], 16)
    return CLIP_COLOR_PALETTE[h % len(CLIP_COLOR_PALETTE)][1]


@dataclass
class TimelineClip:
    clip_id: str
    name: str
    filepath: str
    track_index: int
    start_sec: float
    duration_sec: float
    media_type: str  # "video", "audio", "image", "text", "shape", "marker", "light", "placeholder", "adjustment", "compound"
    source_offset: float = 0.0
    orig_duration_sec: float = 0.0
    orig_filepath: str = ""
    orig_source_offset: float = 0.0
    reversed_filepath: str = ""
    waveform: list[float] = field(default_factory=list)
    custom_color: str = ""
    group_id: str = ""
    # Transform & Keyframes
    pos_x: float = 0.5
    pos_y: float = 0.5
    scale: float = 1.0
    scale_x: float = 1.0
    scale_y: float = 1.0
    crop_left: float = 0.0
    crop_right: float = 0.0
    crop_top: float = 0.0
    crop_bottom: float = 0.0
    rotation: float = 0.0
    opacity: float = 100.0
    blend_mode: str = "Normal"
    keyframes: dict = field(default_factory=dict)
    bg_removed: bool = False
    bg_remove_tol: int = 32
    # Speed & Reverse
    speed: float = 1.0
    reversed: bool = False
    # Transitions & FX & Chroma Key
    transition_in: str = "None"
    transition_out: str = "None"
    transition_dur: float = 0.6
    transition_in_dur: float = 0.6
    transition_out_dur: float = 0.6
    fx_stack: list[dict] = field(default_factory=list)
    color_grading: dict = field(default_factory=dict)
    chroma_key: dict = field(default_factory=lambda: {"enabled": False})
    # Independent 2D Light & Custom Character Bone Rigging
    light_x: float = 0.5
    light_y: float = 0.35
    light_color: str = "#FBBF24"
    light_radius: float = 0.55
    light_intensity: int = 75
    light_style: str = "Point Glow"
    bones: list[dict] = field(default_factory=list)
    # Placeholder / Empty Canvas
    placeholder_mode: str = "Grid"
    # Audio controls & Audio FX
    volume: int = 100
    muted: bool = False
    fade_in_sec: float = 0.0
    fade_out_sec: float = 0.0
    audio_fx_stack: list[dict] = field(default_factory=list)
    # Text / Shape / Screen Marker
    text_content: str = "SLICUT TITLE"
    font_family: str = "Inter"
    font_size: int = 38
    fill_color: str = "#FFFFFF"
    bg_color: str = "none"
    stroke_color: str = "#E53935"
    shape_stroke_width: int = 3
    shape_no_fill: bool = False
    shape_fullscreen: bool = False
    text_stroke_color: str = "#000000"
    text_stroke_width: int = 0
    text_glow_color: str = "none"
    text_glow_radius: int = 0
    text_gradient_color: str = "none"
    text_highlight_color: str = "#E53935"
    is_caption: bool = False
    text_overflow: str = "Auto-Expand"
    text_anim: str = "None"
    mograph_template: str = "sliding_lower_third"
    mograph_subtitle: str = "Subtitle description"
    mograph_speed: float = 1.0
    shape_kind: str = "Rounded Box"
    strokes: list[dict] = field(default_factory=list)
    # Compound Clip children
    sub_clips: list = field(default_factory=list)

    def __post_init__(self):
        if self.orig_duration_sec <= 0.0:
            self.orig_duration_sec = round(self.duration_sec * max(0.25, self.speed), 3)
        if not self.custom_color and self.media_type in ("video", "image") and self.filepath:
            self.custom_color = auto_clip_color(self.filepath)

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("waveform", None)
        d["sub_clips"] = [sc.to_dict() if isinstance(sc, TimelineClip) else sc for sc in self.sub_clips]
        return d


class TimelineCanvas(QWidget):
    clip_selected = Signal(object)
    playhead_changed = Signal(float, bool)  # sec, is_scrubbing
    request_detach_audio = Signal(object)
    request_save_clip = Signal(object)
    request_reverse_toggle = Signal(object, bool)
    request_save_clip_to_kit = Signal(object, str)
    request_auto_edit = Signal(object, str)  # clip, want_reverse
    media_dropped_on_timeline = Signal(str, int, float)  # filepath, track_idx, start_sec
    viewport_changed = Signal()
    state_changed = Signal()
    external_files_dropped_on_timeline = Signal(list, int, float)

    def __init__(self, settings_mgr, parent=None):
        super().__init__(parent)
        self.settings = settings_mgr
        self.tracks = [
            {"name": "V3", "type": "video", "visible": True, "locked": False},
            {"name": "V2", "type": "video", "visible": True, "locked": False},
            {"name": "V1", "type": "video", "visible": True, "locked": False},
            {"name": "A1", "type": "audio", "visible": True, "locked": False},
            {"name": "A2", "type": "audio", "visible": True, "locked": False},
        ]
        self.clips: list[TimelineClip] = []
        self.markers: list[float] = []
        self.playhead_sec = 0.0
        self.scroll_x_sec = 0.0
        self.scroll_y_px = 0.0
        self.pps = TIMELINE_CONFIG["PIXELS_PER_SEC"]
        self.snap_enabled = True
        self.selected_clip: TimelineClip | None = None
        self.selected_clips: list[TimelineClip] = []
        self._clipboard_clip: TimelineClip | None = None

        self._undo_stack = []
        self._redo_stack = []

        self._dragging_clip = None
        self._drag_mode = None  # "move", "trim_r", "trim_l", "pan"
        self._drag_offset_sec = 0.0
        self._drag_orig_state: dict = {}
        self._drag_overlap_warning = False
        self._pan_start_x = 0.0
        self._pan_start_y = 0.0
        self._pan_orig_scroll = 0.0
        self._pan_orig_scroll_y = 0.0
        self._scrubbing = False
        self._hover_del_track = -1
        self._drag_undo_pushed = False
        self._last_max_sec = 30.0

        self._bg_cache: QPixmap | None = None
        self._bg_cache_dirty = True
        self._bg_cache_key = None

        self._drop_ghost = None  # (track_idx, start_sec, label)

        self.setAcceptDrops(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumHeight(230)
        self.setMouseTracking(True)

    def invalidate_cache(self):
        self._bg_cache_dirty = True

    def update(self, *args, **kwargs):
        self._bg_cache_dirty = True
        super().update(*args, **kwargs)

    def update_playhead_only(self):
        """Repaints only the playhead overlay using the cached timeline backing pixmap."""
        super().update()

    # --- Coordinate Helpers (Viewport-aware) ---
    def sec_to_x(self, sec: float) -> float:
        return TIMELINE_CONFIG["HEADER_WIDTH"] + (sec - self.scroll_x_sec) * self.pps

    def x_to_sec(self, x: float) -> float:
        return max(0.0, self.scroll_x_sec + (x - TIMELINE_CONFIG["HEADER_WIDTH"]) / max(1.0, self.pps))

    def track_height_px(self) -> int:
        mode = self.settings.data.get("track_height_mode", "normal") if hasattr(self.settings, "data") else "normal"
        return get_track_height_px(mode)

    def track_to_y(self, track_idx: int) -> float:
        return TIMELINE_CONFIG["RULER_HEIGHT"] + track_idx * self.track_height_px() - self.scroll_y_px

    def y_to_track(self, y: float) -> int:
        return int((y - TIMELINE_CONFIG["RULER_HEIGHT"] + self.scroll_y_px) // max(1, self.track_height_px()))

    def max_scroll_y(self) -> float:
        rh = TIMELINE_CONFIG["RULER_HEIGHT"]
        th = self.track_height_px()
        total_h = len(self.tracks) * th
        avail_h = max(th, self.height() - rh)
        return max(0.0, float(total_h - avail_h))

    def set_scroll_y(self, y_px: float):
        self.scroll_y_px = max(0.0, min(self.max_scroll_y(), float(y_px)))
        self.viewport_changed.emit()
        self.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.scroll_y_px = max(0.0, min(self.max_scroll_y(), self.scroll_y_px))
        self.viewport_changed.emit()

    def max_timeline_sec(self) -> float:
        mx = max([c.start_sec + c.duration_sec for c in self.clips], default=30.0)
        return max(30.0, mx + 15.0)

    def _snapshot_clips(self) -> list[TimelineClip]:
        """Deep-copies clips without heavy waveform peak arrays to keep undo RAM low."""
        snaps = []
        for c in self.clips:
            saved_wf = c.waveform
            c.waveform = []
            try:
                snaps.append(copy.deepcopy(c))
            finally:
                c.waveform = saved_wf
        return snaps

    def _restore_waveforms(self, clips: list[TimelineClip]):
        for c in clips:
            if c.filepath and c.media_type in ("audio", "video") and not c.waveform:
                wf = get_cached_waveform(c.filepath)
                if wf:
                    c.waveform = wf

    def reset_history(self):
        self._undo_stack.clear()
        self._redo_stack.clear()

    def push_undo(self):
        snap = (copy.deepcopy(self.tracks), self._snapshot_clips(), list(self.markers))
        self._undo_stack.append(snap)
        max_undo = max(10, min(200, int(self.settings.data.get("undo_limit", 40)))) if hasattr(self.settings, "data") else 40
        while len(self._undo_stack) > max_undo:
            self._undo_stack.pop(0)
        self._redo_stack.clear()

    def undo(self):
        if not self._undo_stack:
            return
        cur = (copy.deepcopy(self.tracks), self._snapshot_clips(), list(self.markers))
        self._redo_stack.append(cur)
        self.tracks, self.clips, self.markers = self._undo_stack.pop()
        self._restore_waveforms(self.clips)
        self.selected_clip = None
        self.selected_clips = []
        self.clip_selected.emit(None)
        self.state_changed.emit()
        self.update()

    def redo(self):
        if not self._redo_stack:
            return
        cur = (copy.deepcopy(self.tracks), self._snapshot_clips(), list(self.markers))
        self._undo_stack.append(cur)
        self.tracks, self.clips, self.markers = self._redo_stack.pop()
        self._restore_waveforms(self.clips)
        self.selected_clip = None
        self.selected_clips = []
        self.clip_selected.emit(None)
        self.state_changed.emit()
        self.update()

    # --- Strict Non-Overlapping Placement (Stacking Disabled Permanently) ---
    def _has_overlap(self, track_index: int, start: float, duration: float, ignore_clips: set | None = None) -> bool:
        ignore = ignore_clips or set()
        end = start + duration
        for other in self.clips:
            if other.track_index != track_index or other.clip_id in ignore:
                continue
            o_start = other.start_sec
            o_end = other.start_sec + other.duration_sec
            if start < o_end - 0.002 and end > o_start + 0.002:
                return True
        return False

    def _resolve_non_overlapping_start(self, track_index: int, desired_start: float, duration: float, ignore_clip=None) -> float:
        """Used when adding new clips: finds the nearest open non-overlapping slot."""
        ignore = {ignore_clip.clip_id} if ignore_clip else set()
        others = [c for c in self.clips if c.track_index == track_index and c.clip_id not in ignore]
        others.sort(key=lambda c: c.start_sec)
        start = max(0.0, desired_start)
        end = start + duration

        for other in others:
            o_start = other.start_sec
            o_end = other.start_sec + other.duration_sec
            if start < o_end - 0.002 and end > o_start + 0.002:
                left_cand = o_start - duration
                left_ok = left_cand >= 0.0 and not self._has_overlap(track_index, left_cand, duration, ignore)
                if left_ok and abs(desired_start - left_cand) < abs(desired_start - o_end):
                    start = left_cand
                else:
                    start = o_end
                end = start + duration
        return max(0.0, round(start, 3))

    def _resolve_drop_position(self, clip: TimelineClip, desired_track: int, desired_start: float, ignore_ids: set) -> tuple[int, float] | None:
        """Resolves a dragged clip's drop position without ever deleting or jumping far off-screen.
        Returns (track, start) if a clean open spot or adjacent edge fits; otherwise None (bounce back)."""
        dur = clip.duration_sec
        start = max(0.0, round(desired_start, 3))
        if not self._has_overlap(desired_track, start, dur, ignore_ids):
            return desired_track, start

        # Try snapping cleanly to the nearest left or right edge of the overlapped clip(s)
        candidates = []
        for other in self.clips:
            if other.track_index != desired_track or other.clip_id in ignore_ids:
                continue
            o_start = other.start_sec
            o_end = other.start_sec + other.duration_sec
            if start < o_end - 0.002 and (start + dur) > o_start + 0.002:
                left_pos = round(o_start - dur, 3)
                right_pos = round(o_end, 3)
                if left_pos >= 0.0 and not self._has_overlap(desired_track, left_pos, dur, ignore_ids):
                    candidates.append((abs(start - left_pos), left_pos))
                if not self._has_overlap(desired_track, right_pos, dur, ignore_ids):
                    candidates.append((abs(start - right_pos), right_pos))

        if candidates:
            candidates.sort(key=lambda x: x[0])
            best_dist, best_pos = candidates[0]
            # Only snap to edge if it's reasonably close; otherwise bounce back so clip never vanishes off-screen
            max_snap_jump = max(3.0, dur * 1.5)
            if best_dist <= max_snap_jump:
                return desired_track, best_pos

        return None

    def find_or_create_free_track(
        self,
        track_type: str,
        desired_track: int | None,
        start_sec: float,
        duration_sec: float,
    ) -> int:
        """Finds an unlocked track of track_type with no overlap at [start_sec, start_sec+duration_sec].
        If all existing tracks of track_type are occupied there, auto-creates a new track."""
        valid_tracks = [
            i for i, t in enumerate(self.tracks)
            if t["type"] == track_type and not t.get("locked", False)
        ]
        if desired_track is not None and desired_track in valid_tracks:
            if not self._has_overlap(desired_track, start_sec, duration_sec):
                return desired_track

        if desired_track is not None and valid_tracks:
            ordered = sorted(valid_tracks, key=lambda idx: (abs(idx - desired_track), idx))
        else:
            ordered = list(valid_tracks)

        for idx in ordered:
            if not self._has_overlap(idx, start_sec, duration_sec):
                return idx

        # All tracks of this type are occupied at start_sec -> create a fresh track without overlapping
        if track_type == "video":
            self.tracks.insert(0, {"name": "V", "type": "video", "visible": True, "locked": False})
            for c in self.clips:
                c.track_index += 1
            self._renumber_tracks()
            return 0
        else:
            self.tracks.append({"name": "A", "type": "audio", "visible": True, "locked": False})
            self._renumber_tracks()
            return len(self.tracks) - 1

    def _snap_time(self, sec: float, ignore_clip=None, ignore_ids: set | None = None) -> float:
        if not self.snap_enabled:
            return max(0.0, sec)
        thresh = max(0.08, 10.0 / max(1.0, self.pps))
        targets = [0.0, self.playhead_sec] + list(self.markers)
        for c in self.clips:
            if c is ignore_clip or (ignore_ids and c.clip_id in ignore_ids):
                continue
            targets.append(c.start_sec)
            targets.append(c.start_sec + c.duration_sec)
        best = sec
        best_d = thresh
        for t in targets:
            d = abs(sec - t)
            if d < best_d:
                best_d = d
                best = t
        return max(0.0, round(best, 3))

    def _renumber_tracks(self):
        v_tracks = [t for t in self.tracks if t["type"] == "video"]
        a_tracks = [t for t in self.tracks if t["type"] == "audio"]
        for i, t in enumerate(v_tracks):
            t["name"] = f"V{len(v_tracks) - i}"
        for i, t in enumerate(a_tracks):
            t["name"] = f"A{i + 1}"

    def add_track(self, track_type: str):
        self.push_undo()
        if track_type == "video":
            self.tracks.insert(0, {"name": "V", "type": "video", "visible": True, "locked": False})
            for c in self.clips:
                c.track_index += 1
        else:
            self.tracks.append({"name": "A", "type": "audio", "visible": True, "locked": False})
        self._renumber_tracks()
        self.viewport_changed.emit()
        self.state_changed.emit()
        self.update()

    def delete_track(self, track_idx: int) -> bool:
        if not (0 <= track_idx < len(self.tracks)):
            return False
        ttype = self.tracks[track_idx]["type"]
        if sum(1 for t in self.tracks if t["type"] == ttype) <= 1:
            return False
        self.push_undo()
        self.tracks.pop(track_idx)
        kept = []
        for c in self.clips:
            if c.track_index == track_idx:
                if c is self.selected_clip:
                    self.selected_clip = None
                if c in self.selected_clips:
                    self.selected_clips.remove(c)
                continue
            if c.track_index > track_idx:
                c.track_index -= 1
            kept.append(c)
        self.clips = kept
        self._renumber_tracks()
        self.clip_selected.emit(self.selected_clip)
        self.viewport_changed.emit()
        self.state_changed.emit()
        self.update()
        return True

    def add_clip(self, clip: TimelineClip):
        self.push_undo()
        clip.start_sec = self._resolve_non_overlapping_start(clip.track_index, clip.start_sec, clip.duration_sec)
        self.clips.append(clip)
        self.selected_clip = clip
        self.selected_clips = [clip]
        self.clip_selected.emit(clip)
        self.viewport_changed.emit()
        self.state_changed.emit()
        self.update()

    def copy_selected_clip(self):
        if self.selected_clip:
            self._clipboard_clip = copy.deepcopy(self.selected_clip)

    def paste_clip_at_playhead(self):
        if not self._clipboard_clip:
            return
        dup = copy.deepcopy(self._clipboard_clip)
        dup.clip_id = str(uuid.uuid4())[:8]
        dup.start_sec = round(self.playhead_sec, 3)
        self.add_clip(dup)

    def duplicate_selected_clip(self):
        c = self.selected_clip
        if not c:
            return
        dup = copy.deepcopy(c)
        dup.clip_id = str(uuid.uuid4())[:8]
        dup.start_sec = round(c.start_sec + c.duration_sec + 0.1, 3)
        self.add_clip(dup)

    def get_group_members(self, clip: TimelineClip) -> list[TimelineClip]:
        gid = getattr(clip, "group_id", "")
        if not gid:
            return [clip]
        return [c for c in self.clips if getattr(c, "group_id", "") == gid]

    def group_selected_clips(self):
        if len(self.selected_clips) < 2:
            return
        self.push_undo()
        gid = "grp_" + str(uuid.uuid4())[:6]
        for c in self.selected_clips:
            c.group_id = gid
        self.state_changed.emit()
        self.update()

    def ungroup_selected_clips(self):
        targets = list(self.selected_clips) if self.selected_clips else ([self.selected_clip] if self.selected_clip else [])
        gids = {getattr(c, "group_id", "") for c in targets if getattr(c, "group_id", "")}
        if not gids:
            return
        self.push_undo()
        for c in self.clips:
            if getattr(c, "group_id", "") in gids:
                c.group_id = ""
        if self.selected_clip:
            self.selected_clips = [self.selected_clip]
        self.state_changed.emit()
        self.update()

    def group_selected_into_compound(self):
        self.group_selected_clips()

    def unpack_selected_compound(self):
        self.ungroup_selected_clips()

    def _split_margin_sec(self) -> float:
        fps = max(1, int(self.settings.data.get("fps", 30)))
        return max(0.05, round(2.0 / float(fps), 3))

    def _split_single_clip(self, c: TimelineClip, t: float) -> TimelineClip | None:
        if 0 <= c.track_index < len(self.tracks) and self.tracks[c.track_index].get("locked", False):
            return None
        margin = self._split_margin_sec()
        if not (c.start_sec + margin < t < c.start_sec + c.duration_sec - margin):
            return None
        left_dur = round(t - c.start_sec, 3)
        right_dur = round(c.duration_sec - left_dur, 3)
        spd = max(0.25, float(c.speed))

        wf_left, wf_right = c.waveform, []
        if c.waveform:
            split_idx = int((left_dur / max(0.01, c.duration_sec)) * len(c.waveform))
            wf_left = list(c.waveform[:split_idx])
            wf_right = list(c.waveform[split_idx:])

        orig_kfs = copy.deepcopy(c.keyframes)
        orig_src_off = float(c.source_offset)
        orig_fwd_off = float(getattr(c, "orig_source_offset", orig_src_off))
        is_rev = bool(getattr(c, "reversed", False))
        is_pre_rev = bool(getattr(c, "reversed_filepath", "") and c.filepath == getattr(c, "reversed_filepath", ""))

        c.duration_sec = left_dur
        c.orig_duration_sec = round(left_dur * spd, 3)
        c.waveform = wf_left

        right_clip = copy.deepcopy(c)
        right_clip.clip_id = str(uuid.uuid4())[:8]
        right_clip.start_sec = round(t, 3)
        right_clip.duration_sec = right_dur
        right_clip.orig_duration_sec = round(right_dur * spd, 3)
        right_clip.waveform = wf_right
        right_clip.fade_in_sec = 0.0
        right_clip.transition_in = "None"
        c.fade_out_sec = 0.0
        c.transition_out = "None"

        if is_rev and is_pre_rev:
            # Pre-rendered reversed MP4 plays forward (0 -> end), while original forward source runs backwards
            c.source_offset = round(orig_src_off, 3)
            right_clip.source_offset = round(orig_src_off + left_dur * spd, 3)
            c.orig_source_offset = round(orig_fwd_off + right_dur * spd, 3)
            right_clip.orig_source_offset = round(orig_fwd_off, 3)
        elif is_rev:
            # Legacy reversed clip: compositor reads from source_offset + dur*spd backwards
            c.source_offset = round(orig_src_off + right_dur * spd, 3)
            right_clip.source_offset = round(orig_src_off, 3)
            c.orig_source_offset = c.source_offset
            right_clip.orig_source_offset = right_clip.source_offset
        else:
            c.source_offset = round(orig_src_off, 3)
            right_clip.source_offset = round(orig_src_off + left_dur * spd, 3)
            c.orig_source_offset = c.source_offset
            right_clip.orig_source_offset = right_clip.source_offset

        # Partition keyframes and insert exact interpolated boundary keyframes at left_dur / t=0
        left_kfs, right_kfs = {}, {}
        for prop, klist in orig_kfs.items():
            if not klist:
                continue
            sorted_k = sorted(klist, key=lambda k: k["t"])
            lk = [dict(k) for k in sorted_k if k["t"] < left_dur - 0.001]
            rk = []
            for k in sorted_k:
                if k["t"] > left_dur + 0.001:
                    nk = dict(k)
                    nk["t"] = round(k["t"] - left_dur, 3)
                    rk.append(nk)
            exact_cut = [k for k in sorted_k if abs(k["t"] - left_dur) <= 0.001]
            if exact_cut:
                cut_val = float(exact_cut[0]["v"])
                cut_ease = exact_cut[0].get("ease", "Linear")
                cut_bz = list(exact_cut[0].get("bezier", [0.42, 0.0, 0.58, 1.0]))
            else:
                cut_val = float(evaluate_property(float(sorted_k[0]["v"]), sorted_k, left_dur))
                cut_ease = "Linear"
                cut_bz = [0.42, 0.0, 0.58, 1.0]

            if lk or exact_cut:
                lk.append({"t": round(left_dur, 3), "v": round(cut_val, 4), "ease": cut_ease, "bezier": list(cut_bz)})
                left_kfs[prop] = lk
            if rk or exact_cut:
                rk.insert(0, {"t": 0.0, "v": round(cut_val, 4), "ease": cut_ease, "bezier": list(cut_bz)})
                right_kfs[prop] = rk

        c.keyframes = left_kfs
        right_clip.keyframes = right_kfs
        self.clips.append(right_clip)
        return right_clip

    def split_selected_at_playhead(self) -> TimelineClip | None:
        c = self.selected_clip
        if not c or c.media_type == "compound":
            return None
        t = self.playhead_sec
        margin = self._split_margin_sec()
        members = self.get_group_members(c)
        splittable = [
            m for m in members
            if not (0 <= m.track_index < len(self.tracks) and self.tracks[m.track_index].get("locked", False))
            and (m.start_sec + margin < t < m.start_sec + m.duration_sec - margin)
        ]
        if not splittable:
            return None

        self.push_undo()
        has_group = bool(getattr(c, "group_id", ""))
        right_gid = ("grp_" + str(uuid.uuid4())[:6]) if has_group else ""
        primary_right = None
        new_rights = []
        for m in splittable:
            rc = self._split_single_clip(m, t)
            if rc:
                if right_gid:
                    rc.group_id = right_gid
                new_rights.append(rc)
                if m is c:
                    primary_right = rc

        if primary_right is None and new_rights:
            primary_right = new_rights[0]
        if primary_right:
            self.selected_clip = primary_right
            self.selected_clips = new_rights if has_group else [primary_right]
            self.clip_selected.emit(primary_right)
            self.state_changed.emit()
            self.update()
        return primary_right

    def delete_selected_clip(self, ripple: bool = False):
        if not self.selected_clip or self.selected_clip not in self.clips:
            return
        to_remove = []
        base_set = list(self.selected_clips) if self.selected_clips else [self.selected_clip]
        for item in base_set:
            for m in self.get_group_members(item):
                if m in self.clips and m not in to_remove:
                    if not (0 <= m.track_index < len(self.tracks) and self.tracks[m.track_index].get("locked", False)):
                        to_remove.append(m)
        if not to_remove:
            return
        self.push_undo()
        for removed in to_remove:
            if removed in self.clips:
                self.clips.remove(removed)
                if ripple:
                    for c in self.clips:
                        if c.track_index == removed.track_index and c.start_sec > removed.start_sec:
                            c.start_sec = max(0.0, round(c.start_sec - removed.duration_sec, 3))
        self.selected_clip = None
        self.selected_clips = []
        self.clip_selected.emit(None)
        self.viewport_changed.emit()
        self.state_changed.emit()
        self.update()

    def _hit_marker_index(self, x: float, tol_px: float = 8.0) -> int:
        best_idx = -1
        best_dist = float(tol_px)
        for i, m in enumerate(self.markers):
            d = abs(self.sec_to_x(m) - x)
            if d <= best_dist:
                best_dist = d
                best_idx = i
        return best_idx

    def add_marker_at_playhead(self):
        """Toggles a beat marker at the playhead (adds if none nearby, removes if already present). Undoable."""
        t = round(float(self.playhead_sec), 3)
        tol_sec = max(0.08, 8.0 / max(1.0, self.pps))
        near_idx = -1
        near_dist = tol_sec
        for i, m in enumerate(self.markers):
            d = abs(float(m) - t)
            if d <= near_dist:
                near_dist = d
                near_idx = i
        self.push_undo()
        if near_idx >= 0:
            self.markers.pop(near_idx)
        else:
            self.markers.append(t)
            self.markers.sort()
        self.state_changed.emit()
        self.update()

    def remove_marker_at_index(self, idx: int) -> bool:
        if not (0 <= idx < len(self.markers)):
            return False
        self.push_undo()
        self.markers.pop(idx)
        self.state_changed.emit()
        self.update()
        return True

    def clear_all_markers(self) -> int:
        if not self.markers:
            return 0
        count = len(self.markers)
        self.push_undo()
        self.markers.clear()
        self.state_changed.emit()
        self.update()
        return count

    def next_marker_sec(self, from_sec: float | None = None) -> float | None:
        ref = float(self.playhead_sec if from_sec is None else from_sec)
        for m in sorted(self.markers):
            if float(m) > ref + 0.02:
                return float(m)
        return None

    def prev_marker_sec(self, from_sec: float | None = None) -> float | None:
        ref = float(self.playhead_sec if from_sec is None else from_sec)
        for m in reversed(sorted(self.markers)):
            if float(m) < ref - 0.02:
                return float(m)
        return None

    def set_pps(self, pps: float):
        self.pps = max(TIMELINE_CONFIG["MIN_PPS"], min(TIMELINE_CONFIG["MAX_PPS"], float(pps)))
        self.viewport_changed.emit()
        self.update()

    def zoom(self, factor: float):
        self.set_pps(self.pps * factor)

    def fit_to_screen(self):
        avail_w = max(200.0, self.width() - TIMELINE_CONFIG["HEADER_WIDTH"] - 24.0)
        tot = max(10.0, max([c.start_sec + c.duration_sec for c in self.clips], default=20.0))
        self.scroll_x_sec = 0.0
        self.set_pps(avail_w / tot)

    # --- Header Button Rects ---
    def _track_btn_rects(self, idx: int):
        th = self.track_height_px()
        hw = TIMELINE_CONFIG["HEADER_WIDTH"]
        y = self.track_to_y(idx) + (th - 20) / 2.0
        r_del = QRectF(hw - 24, y, 18, 20)
        r_lock = QRectF(hw - 46, y, 18, 20)
        r_vis = QRectF(hw - 68, y, 18, 20)
        return r_vis, r_lock, r_del

    # --- Drag & Drop FROM Project Bin ---
    def dragEnterEvent(self, event):
        if event.mimeData().hasFormat(SLICUT_MEDIA_MIME) or extract_media_paths_from_mime(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        is_bin = event.mimeData().hasFormat(SLICUT_MEDIA_MIME)
        ext_files = [] if is_bin else extract_media_paths_from_mime(event.mimeData())
        if not is_bin and not ext_files:
            event.ignore()
            return
        pos = event.position()
        tidx = max(0, min(len(self.tracks) - 1, self.y_to_track(pos.y())))
        sec = self._snap_time(self.x_to_sec(pos.x()))
        from pathlib import Path
        if is_bin:
            fp = bytes(event.mimeData().data(SLICUT_MEDIA_MIME)).decode("utf-8", errors="ignore")
            name = Path(fp).name
        else:
            name = Path(ext_files[0]).name if len(ext_files) == 1 else f"{len(ext_files)} files"
        self._drop_ghost = (tidx, sec, name)
        self.update()
        event.acceptProposedAction()

    def dragLeaveEvent(self, event):
        self._drop_ghost = None
        self.update()

    def dropEvent(self, event):
        self._drop_ghost = None
        pos = event.position()
        tidx = max(0, min(len(self.tracks) - 1, self.y_to_track(pos.y())))
        sec = self._snap_time(self.x_to_sec(pos.x()))
        if event.mimeData().hasFormat(SLICUT_MEDIA_MIME):
            fp = bytes(event.mimeData().data(SLICUT_MEDIA_MIME)).decode("utf-8", errors="ignore")
            self.media_dropped_on_timeline.emit(fp, tidx, sec)
            self.update()
            event.acceptProposedAction()
            return
        ext_files = extract_media_paths_from_mime(event.mimeData())
        if ext_files:
            self.external_files_dropped_on_timeline.emit(ext_files, tidx, sec)
            self.update()
            event.acceptProposedAction()
            return
        event.ignore()

    def _render_static_body(self, painter: QPainter, w: int, h: int, p: dict):
        hw = TIMELINE_CONFIG["HEADER_WIDTH"]
        rh = TIMELINE_CONFIG["RULER_HEIGHT"]
        th = self.track_height_px()

        painter.fillRect(0, 0, w, h, QColor(p["bg_main"]))

        # Time Ruler
        painter.fillRect(0, 0, hw, rh, QColor(p["bg_panel"]))
        painter.fillRect(hw, 0, w - hw, rh, QColor(p["bg_panel"]))
        painter.setPen(QPen(QColor(p["text_dim"]), 1))
        painter.setFont(QFont("Inter", 9))
        painter.drawText(12, rh - 10, "TRACKS")

        vis_start = max(0.0, self.scroll_x_sec)
        vis_end = self.x_to_sec(w) + 1.0
        if self.pps >= 45:
            step = 1
        elif self.pps >= 20:
            step = 5
        elif self.pps >= 8:
            step = 15
        else:
            step = 30

        first_tick = int(vis_start // step) * step
        sec = first_tick
        while sec <= vis_end:
            x = int(self.sec_to_x(sec))
            if x >= hw:
                painter.drawLine(x, rh - 8, x, rh)
                lbl = f"{sec // 60}:{sec % 60:02d}" if sec >= 60 else f"{sec}s"
                painter.drawText(x + 3, rh - 10, lbl)
            sec += step

        # Tracks & Headers
        painter.save()
        painter.setClipRect(QRectF(0, rh, w, h - rh))
        v_count = sum(1 for t in self.tracks if t["type"] == "video")
        a_count = sum(1 for t in self.tracks if t["type"] == "audio")
        for idx, tr in enumerate(self.tracks):
            y = int(round(self.track_to_y(idx)))
            if y + th < rh or y > h:
                continue
            painter.fillRect(0, y, hw, th, QColor(p["bg_elevated"]))
            painter.fillRect(hw, y, w - hw, th, QColor(p["bg_panel"] if idx % 2 == 0 else p["bg_main"]))
            painter.setPen(QPen(QColor(p["border"]), 1))
            painter.drawLine(0, y + th, w, y + th)
            painter.drawLine(hw, y, hw, y + th)

            dot_col = QColor(p["accent"]) if tr["type"] == "video" else QColor(p["waveform"])
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(dot_col))
            painter.drawEllipse(QPointF(14, y + th / 2.0), 3.8, 3.8)

            painter.setPen(QColor(p["text"] if tr.get("visible", True) else p["text_dim"]))
            painter.setFont(QFont("Inter", 10, QFont.Bold))
            painter.drawText(24, y + th // 2 + 4, tr["name"])

            r_vis, r_lock, r_del = self._track_btn_rects(idx)
            vis = tr.get("visible", True)
            painter.setBrush(QBrush(QColor(p["bg_panel"]) if vis else QColor("#4A1D1D")))
            painter.setPen(QPen(QColor(p["border"]), 1))
            painter.drawRoundedRect(r_vis, 3, 3)
            painter.setPen(QColor(p["text"] if vis else "#EF4444"))
            painter.setFont(QFont("Inter", 8, QFont.Bold))
            painter.drawText(r_vis, Qt.AlignCenter, "V" if tr["type"] == "video" else "A")

            locked = tr.get("locked", False)
            painter.setBrush(QBrush(QColor(p["accent"]) if locked else QColor(p["bg_panel"])))
            painter.setPen(QPen(QColor(p["border"]), 1))
            painter.drawRoundedRect(r_lock, 3, 3)
            painter.setPen(QColor("#FFFFFF" if locked else p["text_dim"]))
            painter.drawText(r_lock, Qt.AlignCenter, "L")

            can_del = (v_count > 1) if tr["type"] == "video" else (a_count > 1)
            if can_del:
                is_hov = (self._hover_del_track == idx)
                painter.setBrush(QBrush(QColor(p["accent"]) if is_hov else QColor(p["bg_panel"])))
                painter.setPen(QPen(QColor(p["accent"] if is_hov else p["border"]), 1))
                painter.drawRoundedRect(r_del, 3, 3)
                painter.setPen(QColor("#FFFFFF" if is_hov else p["text_dim"]))
                painter.drawText(r_del, Qt.AlignCenter, "×")

        painter.restore()

        # Clips (draw dragging clip last so it always renders visibly on top while moving through others)
        painter.save()
        painter.setClipRect(QRectF(hw, rh, w - hw, h - rh))
        ordered_clips = [c for c in self.clips if c is not self._dragging_clip]
        if self._dragging_clip and self._dragging_clip in self.clips:
            ordered_clips.append(self._dragging_clip)

        for clip in ordered_clips:
            if clip.track_index >= len(self.tracks):
                continue
            if clip.start_sec + clip.duration_sec < vis_start or clip.start_sec > vis_end:
                continue

            y = self.track_to_y(clip.track_index) + 4
            ch = th - 8
            if y + ch < rh or y > h:
                continue
            x = self.sec_to_x(clip.start_sec)
            cw = max(22.0, clip.duration_sec * self.pps)
            rect = QRectF(x, y, cw, ch)

            if clip.custom_color:
                bg = QColor(clip.custom_color)
            elif clip.media_type == "audio":
                bg = QColor(p["clip_audio"])
            elif clip.media_type == "adjustment":
                bg = QColor(p.get("clip_adjust", "#3A311D"))
            elif clip.media_type == "compound":
                bg = QColor(p.get("clip_compound", "#332924"))
            elif clip.media_type == "marker":
                bg = QColor(p.get("clip_marker", "#3D1F22"))
            elif clip.media_type == "light":
                bg = QColor(p.get("clip_light", "#3E3219"))
            elif clip.media_type == "placeholder":
                bg = QColor(p.get("clip_placeholder", "#25262B"))
            elif clip.media_type == "mograph":
                bg = QColor(p.get("clip_mograph", "#3A2226"))
            elif clip.media_type in ("text", "shape"):
                bg = QColor(p.get("clip_overlay", "#382628"))
            else:
                bg = QColor(p["clip_video"])

            is_sel = clip is self.selected_clip or clip in self.selected_clips
            is_drag_blocked = (clip is self._dragging_clip and self._drag_overlap_warning)
            if is_drag_blocked:
                bg = QColor(180, 30, 30, 175)
            painter.setBrush(QBrush(bg))
            border_col = QColor("#FF3B3B") if is_drag_blocked else (QColor(p["accent"]) if is_sel else QColor(p["border"]))
            painter.setPen(QPen(border_col, 2 if (is_sel or is_drag_blocked) else 1, Qt.DashLine if is_drag_blocked else Qt.SolidLine))
            painter.drawRoundedRect(rect, 5, 5)

            text_x_off = 7
            if clip.media_type in ("video", "image") and clip.filepath and cw >= 56:
                thumb = get_cached_thumbnail(clip.filepath)
                if thumb and not thumb.isNull():
                    tw_img = min(44.0, ch * 1.35)
                    t_rect = QRectF(max(hw, x + 2), y + 2, tw_img, ch - 4)
                    if t_rect.right() < rect.right() - 4:
                        painter.drawImage(t_rect, thumb)
                        text_x_off = int(tw_img + 8)

            if clip.waveform and not clip.muted:
                painter.setPen(QPen(QColor(p["waveform"]), 1))
                num_peaks = len(clip.waveform)
                mid_y = y + ch * 0.66
                max_amp = ch * 0.28
                px_start = max(2, int(hw - x))
                px_end = min(int(cw) - 2, int(w - x))
                fi_px = min(cw * 0.48, float(getattr(clip, "fade_in_sec", 0.0)) * self.pps)
                fo_px = min(cw * 0.48, float(getattr(clip, "fade_out_sec", 0.0)) * self.pps)
                wf_lines = []
                inv_cw = num_peaks / max(1.0, cw)
                for px in range(px_start, px_end, 2):
                    idx_p = int(px * inv_cw)
                    if idx_p >= num_peaks:
                        idx_p = num_peaks - 1
                    elif idx_p < 0:
                        idx_p = 0
                    fade_m = 1.0
                    if fi_px > 1.0 and px < fi_px:
                        fade_m = min(fade_m, max(0.0, px / fi_px))
                    if fo_px > 1.0 and px > cw - fo_px:
                        fade_m = min(fade_m, max(0.0, (cw - px) / fo_px))
                    amp = clip.waveform[idx_p] * max_amp * fade_m
                    lx = x + px
                    wf_lines.append(QLineF(lx, mid_y - amp, lx, mid_y + amp))
                if wf_lines:
                    painter.drawLines(wf_lines)

            if clip.fade_in_sec > 0.02:
                fw = min(cw * 0.48, clip.fade_in_sec * self.pps)
                poly = QPolygonF([QPointF(x, y + ch), QPointF(x, y), QPointF(x + fw, y)])
                painter.setBrush(QBrush(QColor(245, 158, 11, 52)))
                painter.setPen(Qt.NoPen)
                painter.drawPolygon(poly)
                painter.setPen(QPen(QColor("#F59E0B"), 2.0))
                painter.drawLine(QPointF(x, y + ch), QPointF(x + fw, y + 2))
                painter.setBrush(QBrush(QColor("#F59E0B")))
                painter.setPen(QPen(QColor("#111215"), 1))
                painter.drawEllipse(QPointF(x + fw, y + 3), 3.5, 3.5)
            if clip.fade_out_sec > 0.02:
                fw = min(cw * 0.48, clip.fade_out_sec * self.pps)
                poly = QPolygonF([QPointF(x + cw, y + ch), QPointF(x + cw, y), QPointF(x + cw - fw, y)])
                painter.setBrush(QBrush(QColor(245, 158, 11, 52)))
                painter.setPen(Qt.NoPen)
                painter.drawPolygon(poly)
                painter.setPen(QPen(QColor("#F59E0B"), 2.0))
                painter.drawLine(QPointF(x + cw - fw, y + 2), QPointF(x + cw, y + ch))
                painter.setBrush(QBrush(QColor("#F59E0B")))
                painter.setPen(QPen(QColor("#111215"), 1))
                painter.drawEllipse(QPointF(x + cw - fw, y + 3), 3.5, 3.5)

            if clip.transition_in != "None":
                in_d = float(getattr(clip, "transition_in_dur", clip.transition_dur))
                tw = min(cw * 0.45, in_d * self.pps)
                painter.fillRect(QRectF(x + 1, y + 1, tw, 5), QColor("#F59E0B"))
            if clip.transition_out != "None":
                out_d = float(getattr(clip, "transition_out_dur", clip.transition_dur))
                tw = min(cw * 0.45, out_d * self.pps)
                painter.fillRect(QRectF(x + cw - tw - 1, y + 1, tw, 5), QColor("#F59E0B"))

            vol_kfs = sorted(clip.keyframes.get("volume", []), key=lambda k: k["t"])
            if vol_kfs and not clip.muted:
                painter.setPen(QPen(QColor("#34D399"), 1.8))
                prev_pt = None
                for vk in vol_kfs:
                    vx = x + float(vk["t"]) * self.pps
                    v_norm = max(0.0, min(1.0, float(vk["v"]) / 150.0))
                    vy = y + ch - 4.0 - v_norm * (ch - 10.0)
                    pt = QPointF(vx, vy)
                    if prev_pt is not None:
                        painter.drawLine(prev_pt, pt)
                    prev_pt = pt
                painter.setBrush(QBrush(QColor("#34D399")))
                painter.setPen(QPen(QColor("#111215"), 1))
                for vk in vol_kfs:
                    vx = x + float(vk["t"]) * self.pps
                    if hw <= vx <= w:
                        v_norm = max(0.0, min(1.0, float(vk["v"]) / 150.0))
                        vy = y + ch - 4.0 - v_norm * (ch - 10.0)
                        painter.drawEllipse(QPointF(vx, vy), 3.2, 3.2)

            kf_times = {round(kf["t"], 2) for klist in clip.keyframes.values() for kf in klist}
            if kf_times:
                painter.setBrush(QBrush(QColor("#F59E0B")))
                painter.setPen(Qt.NoPen)
                for kt in kf_times:
                    kx = x + kt * self.pps
                    if hw <= kx <= w:
                        ky = y + ch - 8
                        painter.drawPolygon(QPolygonF([QPointF(kx, ky - 4), QPointF(kx + 4, ky), QPointF(kx, ky + 4), QPointF(kx - 4, ky)]))

            badges = []
            if abs(clip.speed - 1.0) > 0.01:
                badges.append(f"{clip.speed:.2g}x")
            if clip.reversed:
                badges.append("REV")
            if clip.muted:
                badges.append("MUTE")
            if any(fx.get("id") == "chroma_green" and fx.get("enabled", True) for fx in clip.fx_stack):
                badges.append("KEY")
            n_afx = sum(1 for fx in getattr(clip, "audio_fx_stack", []) if fx.get("enabled", True))
            if n_afx:
                badges.append(f"AFX:{n_afx}")
            if getattr(clip, "group_id", ""):
                badges.append("GRP")
            label = clip.name[:20] + ("  [" + " ".join(badges) + "]" if badges else "")
            painter.setPen(QColor(p["text"]))
            painter.setFont(QFont("Inter", 9, QFont.Medium))
            draw_tx = max(hw + 6, int(x + text_x_off))
            painter.drawText(draw_tx, int(y + 15), label)

        if self._drop_ghost:
            g_tr, g_sec, g_name = self._drop_ghost
            gy = self.track_to_y(g_tr) + 4
            gx = self.sec_to_x(g_sec)
            gw = max(60.0, 5.0 * self.pps)
            painter.setBrush(QBrush(QColor(229, 57, 53, 85)))
            painter.setPen(QPen(QColor("#E53935"), 2, Qt.DashLine))
            painter.drawRoundedRect(QRectF(gx, gy, gw, th - 8), 5, 5)
            painter.setPen(QColor("#FFFFFF"))
            painter.drawText(int(gx + 8), int(gy + 18), f"Drop: {g_name[:22]}")

        by_track: dict[int, list] = {}
        for c in self.clips:
            if c.media_type in ("video", "image", "text", "shape", "placeholder"):
                by_track.setdefault(c.track_index, []).append(c)
        for tidx, clist in by_track.items():
            clist.sort(key=lambda c: c.start_sec)
            for i in range(len(clist) - 1):
                ca, cb = clist[i], clist[i + 1]
                cut_t = ca.start_sec + ca.duration_sec
                if abs(cb.start_sec - cut_t) <= 0.12 and ca.transition_out != "None" and cb.transition_in != "None":
                    cx = self.sec_to_x(cut_t)
                    if hw <= cx <= w:
                        cy = self.track_to_y(tidx) + th / 2.0
                        painter.setBrush(QBrush(QColor("#F59E0B")))
                        painter.setPen(QPen(QColor("#111215"), 1.5))
                        painter.drawRoundedRect(QRectF(cx - 10, cy - 9, 20, 18), 4, 4)
                        painter.setPen(QColor("#111215"))
                        painter.setFont(QFont("Inter", 8, QFont.Bold))
                        painter.drawText(QRectF(cx - 10, cy - 9, 20, 18), Qt.AlignCenter, "⇄")

        painter.setPen(QPen(QColor("#F59E0B"), 2))
        for m in self.markers:
            mx = int(self.sec_to_x(m))
            if hw <= mx <= w:
                painter.drawLine(mx, rh, mx, h)
        painter.restore()

        # Draw clickable/right-clickable amber marker flags on the ruler
        for m in self.markers:
            mx = self.sec_to_x(m)
            if hw <= mx <= w:
                flag = QPolygonF([
                    QPointF(mx - 5, rh - 10),
                    QPointF(mx + 5, rh - 10),
                    QPointF(mx + 5, rh - 4),
                    QPointF(mx, rh),
                    QPointF(mx - 5, rh - 4),
                ])
                painter.setBrush(QBrush(QColor("#F59E0B")))
                painter.setPen(QPen(QColor("#111215"), 1))
                painter.drawPolygon(flag)

    def paintEvent(self, event):
        p = self.settings.get_active_palette()
        w, h = self.width(), self.height()
        if w <= 0 or h <= 0:
            return
        dpr = self.devicePixelRatioF()
        hw = TIMELINE_CONFIG["HEADER_WIDTH"]
        rh = TIMELINE_CONFIG["RULER_HEIGHT"]
        th = self.track_height_px()
        cache_key = (w, h, round(dpr, 2), round(self.scroll_x_sec, 4), round(self.scroll_y_px, 1), round(self.pps, 3), th, p.get("bg_main"), p.get("accent"))

        if self._bg_cache is None or self._bg_cache_dirty or self._bg_cache_key != cache_key:
            pm = QPixmap(max(1, int(round(w * dpr))), max(1, int(round(h * dpr))))
            pm.setDevicePixelRatio(dpr)
            pm.fill(QColor(p["bg_main"]))
            cp = QPainter(pm)
            cp.setRenderHint(QPainter.Antialiasing)
            self._render_static_body(cp, w, h, p)
            cp.end()
            self._bg_cache = pm
            self._bg_cache_key = cache_key
            self._bg_cache_dirty = False

        painter = QPainter(self)
        painter.drawPixmap(0, 0, self._bg_cache)

        px = self.sec_to_x(self.playhead_sec)
        if hw - 8 <= px <= w + 8:
            painter.setRenderHint(QPainter.Antialiasing)
            accent = QColor(p["accent"])
            painter.setPen(QPen(accent, 2))
            painter.drawLine(QPointF(px, rh - 4), QPointF(px, h))
            cap = QPolygonF([QPointF(px - 7, 2), QPointF(px + 7, 2), QPointF(px + 7, 13), QPointF(px, 23), QPointF(px - 7, 13)])
            painter.setBrush(QBrush(accent))
            painter.setPen(QPen(QColor("#FFFFFF"), 1))
            painter.drawPolygon(cap)

    def _set_playhead_from_x(self, x: float, scrubbing: bool = True):
        self.playhead_sec = round(self.x_to_sec(x), 3)
        self.playhead_changed.emit(self.playhead_sec, scrubbing)
        self.update_playhead_only()

    def _hit_clip(self, x: float, y: float):
        hw = TIMELINE_CONFIG["HEADER_WIDTH"]
        rh = TIMELINE_CONFIG["RULER_HEIGHT"]
        if x < hw or y < rh:
            return None
        clicked_track = self.y_to_track(y)
        for clip in reversed(self.clips):
            if clip.track_index != clicked_track:
                continue
            cx = self.sec_to_x(clip.start_sec)
            cw = max(22.0, clip.duration_sec * self.pps)
            if cx <= x <= cx + cw:
                return clip
        return None

    def wheelEvent(self, event):
        dy = event.angleDelta().y()
        dx = event.angleDelta().x()
        mods = event.modifiers()
        if mods & Qt.ControlModifier:
            self.zoom(1.18 if dy > 0 else 0.85)
        elif (mods & Qt.ShiftModifier) or (dy == 0 and dx != 0):
            raw = dy if dy != 0 else dx
            step_y = 36.0 * (-1 if raw > 0 else 1)
            self.set_scroll_y(self.scroll_y_px + step_y)
        else:
            step = (80.0 / max(1.0, self.pps)) * (-1 if dy > 0 else 1)
            self.scroll_x_sec = max(0.0, self.scroll_x_sec + step)
            self.viewport_changed.emit()
            self.update()

    def contextMenuEvent(self, event):
        pos = event.pos()
        x, y = pos.x(), pos.y()
        hw = TIMELINE_CONFIG["HEADER_WIDTH"]
        rh = TIMELINE_CONFIG["RULER_HEIGHT"]

        if x < hw and y >= rh:
            tidx = self.y_to_track(y)
            if 0 <= tidx < len(self.tracks):
                menu = QMenu(self)
                act_v = menu.addAction("Add Video Track")
                act_a = menu.addAction("Add Audio Track")
                menu.addSeparator()
                act_del = menu.addAction(f"Delete Track ({self.tracks[tidx]['name']})")
                chosen = menu.exec(event.globalPos())
                if chosen == act_v:
                    self.add_track("video")
                elif chosen == act_a:
                    self.add_track("audio")
                elif chosen == act_del:
                    self.delete_track(tidx)
                return

        def _fmt_m(sec_val: float) -> str:
            return f"{int(sec_val // 60):02d}:{sec_val % 60:05.2f}"

        m_hit = self._hit_marker_index(x) if x >= hw else -1

        # Right-click on the ruler -> Marker management menu
        if x >= hw and y <= rh:
            menu = QMenu(self)
            act_del_m = menu.addAction(f"Delete Marker ({_fmt_m(self.markers[m_hit])})") if m_hit >= 0 else None
            act_add_m = menu.addAction(f"Add Marker Here ({_fmt_m(self.x_to_sec(x))})") if m_hit < 0 else None
            act_clr_m = menu.addAction(f"Clear All Markers ({len(self.markers)})") if self.markers else None
            chosen = menu.exec(event.globalPos())
            if act_del_m and chosen == act_del_m:
                self.remove_marker_at_index(m_hit)
            elif act_add_m and chosen == act_add_m:
                self.push_undo()
                self.markers.append(round(self.x_to_sec(x), 3))
                self.markers.sort()
                self.state_changed.emit()
                self.update()
            elif act_clr_m and chosen == act_clr_m:
                self.clear_all_markers()
            return

        clip = self._hit_clip(x, y)
        if clip:
            if clip not in self.selected_clips:
                self.selected_clip = clip
                self.selected_clips = self.get_group_members(clip)
                self.clip_selected.emit(clip)
                self.update()
            else:
                self.selected_clip = clip

            menu = QMenu(self)
            act_split = menu.addAction("Split at Playhead")
            act_copy = menu.addAction("Copy Clip")
            act_dup = menu.addAction("Duplicate Clip")

            act_group = menu.addAction(f"Group Clips ({len(self.selected_clips)})") if len(self.selected_clips) >= 2 else None
            has_grp = any(getattr(c, "group_id", "") for c in self.selected_clips)
            act_ungroup = menu.addAction("Ungroup Clips") if has_grp else None

            act_detach = None
            act_save = None
            if clip.media_type == "video":
                act_detach = menu.addAction("Detach Audio to Timeline")
                act_save = menu.addAction("Save Clip as Standalone Video...")

            auto_actions = {}
            if clip.media_type in ("audio", "video") and clip.filepath:
                ae_menu = menu.addMenu("Auto Edit...")
                auto_actions[ae_menu.addAction("Auto Beat-Markers...")] = "beats"
                auto_actions[ae_menu.addAction("Remove Silence (Jump-Cut)...")] = "silence"
                auto_actions[ae_menu.addAction("Auto-Duck Under Voice...")] = "duck"

            kit_menu = menu.addMenu("Save to Kit...")
            kit_actions = {}
            if getattr(clip, "fx_stack", None):
                kit_actions[kit_menu.addAction("Save Video FX Stack to Kit...")] = "fx"
            if getattr(clip, "audio_fx_stack", None):
                kit_actions[kit_menu.addAction("Save Audio FX Chain to Kit...")] = "audio"
            if any(bool(v) for v in (getattr(clip, "keyframes", None) or {}).values()):
                kit_actions[kit_menu.addAction("Save Keyframe Motion to Kit...")] = "motion"
            if clip.media_type == "text":
                kit_actions[kit_menu.addAction("Save Text Style to Kit...")] = "text"
            if getattr(clip, "color_grading", None):
                kit_actions[kit_menu.addAction("Save Clip Color Grade to Kit...")] = "color"
            if not kit_actions:
                act_empty = kit_menu.addAction("(Add FX, Keyframes, or Text style first)")
                act_empty.setEnabled(False)

            col_menu = menu.addMenu("Clip Color")
            col_actions = {}
            act_auto = col_menu.addAction("Auto by Source")
            for cname, chex in CLIP_COLOR_PALETTE:
                col_actions[col_menu.addAction(cname)] = chex

            act_m_del = None
            act_m_toggle = None
            act_m_clr = None
            if m_hit >= 0 or self.markers:
                m_menu = menu.addMenu("Markers")
                if m_hit >= 0:
                    act_m_del = m_menu.addAction(f"Delete Marker Here ({_fmt_m(self.markers[m_hit])})")
                act_m_toggle = m_menu.addAction("Toggle Marker at Playhead (M)")
                if self.markers:
                    act_m_clr = m_menu.addAction(f"Clear All Markers ({len(self.markers)})")

            menu.addSeparator()
            act_rev = menu.addAction("Toggle Reverse") if clip.media_type in ("video", "audio") else None
            act_del = menu.addAction("Delete Clip")

            chosen = menu.exec(event.globalPos())
            if chosen == act_split:
                self.split_selected_at_playhead()
            elif chosen == act_copy:
                self.copy_selected_clip()
            elif chosen == act_dup:
                self.duplicate_selected_clip()
            elif act_group and chosen == act_group:
                self.group_selected_clips()
            elif act_ungroup and chosen == act_ungroup:
                self.ungroup_selected_clips()
            elif act_detach and chosen == act_detach:
                self.request_detach_audio.emit(clip)
            elif act_save and chosen == act_save:
                self.request_save_clip.emit(clip)
            elif chosen == act_auto:
                clip.custom_color = auto_clip_color(clip.filepath)
                self.update()
            elif chosen in auto_actions:
                self.request_auto_edit.emit(clip, auto_actions[chosen])
            elif chosen in kit_actions:
                self.request_save_clip_to_kit.emit(clip, kit_actions[chosen])
            elif chosen in col_actions:
                clip.custom_color = col_actions[chosen]
                self.update()
            elif act_rev and chosen == act_rev:
                self.request_reverse_toggle.emit(clip, not clip.reversed)
            elif act_m_del and chosen == act_m_del:
                self.remove_marker_at_index(m_hit)
            elif act_m_toggle and chosen == act_m_toggle:
                self.add_marker_at_playhead()
            elif act_m_clr and chosen == act_m_clr:
                self.clear_all_markers()
            elif chosen == act_del:
                self.delete_selected_clip(False)
            return

        # Right-click on empty timeline area -> delete marker under cursor or clear all markers
        if x >= hw and (m_hit >= 0 or self.markers):
            menu = QMenu(self)
            act_del_m = menu.addAction(f"Delete Marker ({_fmt_m(self.markers[m_hit])})") if m_hit >= 0 else None
            act_clr_m = menu.addAction(f"Clear All Markers ({len(self.markers)})") if self.markers else None
            chosen = menu.exec(event.globalPos())
            if act_del_m and chosen == act_del_m:
                self.remove_marker_at_index(m_hit)
            elif act_clr_m and chosen == act_clr_m:
                self.clear_all_markers()

    def mousePressEvent(self, event):
        self.setFocus()
        if event.button() == Qt.MiddleButton:
            self._drag_mode = "pan"
            self._pan_start_x = event.position().x()
            self._pan_orig_scroll = self.scroll_x_sec
            return
        if event.button() != Qt.LeftButton:
            return
        hw = TIMELINE_CONFIG["HEADER_WIDTH"]
        rh = TIMELINE_CONFIG["RULER_HEIGHT"]
        x, y = event.position().x(), event.position().y()

        if x < hw and y >= rh:
            for idx in range(len(self.tracks)):
                r_vis, r_lock, r_del = self._track_btn_rects(idx)
                pt = QPointF(x, y)
                if r_vis.contains(pt):
                    self.tracks[idx]["visible"] = not self.tracks[idx].get("visible", True)
                    self.update()
                    self.playhead_changed.emit(self.playhead_sec, False)
                    return
                if r_lock.contains(pt):
                    self.tracks[idx]["locked"] = not self.tracks[idx].get("locked", False)
                    self.update()
                    return
                if r_del.contains(pt):
                    self.delete_track(idx)
                    return
            return

        playhead_px = self.sec_to_x(self.playhead_sec)
        if x >= hw and (y <= rh or abs(x - playhead_px) <= 8):
            self._scrubbing = True
            self._set_playhead_from_x(x, scrubbing=True)
            return

        if x >= hw:
            clip = self._hit_clip(x, y)
            if clip:
                if 0 <= clip.track_index < len(self.tracks) and self.tracks[clip.track_index].get("locked", False):
                    self.selected_clip = clip
                    self.clip_selected.emit(clip)
                    self.update()
                    return
                self._drag_undo_pushed = False
                if event.modifiers() & Qt.ShiftModifier:
                    for m in self.get_group_members(clip):
                        if m not in self.selected_clips:
                            self.selected_clips.append(m)
                else:
                    self.selected_clips = self.get_group_members(clip)
                self.selected_clip = clip
                self._dragging_clip = clip
                self._drag_overlap_warning = False
                click_sec = self.x_to_sec(x)
                left_edge_px = self.sec_to_x(clip.start_sec)
                cw = max(22.0, clip.duration_sec * self.pps)
                right_edge_px = left_edge_px + cw

                # Save original positions of clip + group members for rigid movement & safe bounce-back
                members = self.get_group_members(clip)
                self._drag_orig_state = {
                    "clip_track": clip.track_index,
                    "clip_start": clip.start_sec,
                    "min_member_start": min(m.start_sec for m in members),
                    "members": {m.clip_id: (m.track_index, m.start_sec) for m in members},
                    "sub_clips": {sc.clip_id: sc.start_sec for sc in (clip.sub_clips or [])} if clip.media_type == "compound" else {},
                }

                # Only trigger trim handles when clip is wide enough so short clips & overlays always drag smoothly
                edge_tol = min(7.0, cw * 0.20) if cw >= 32.0 else 0.0
                if edge_tol > 0.0 and abs(x - left_edge_px) <= edge_tol:
                    self._drag_mode = "trim_l"
                elif edge_tol > 0.0 and abs(x - right_edge_px) <= edge_tol:
                    self._drag_mode = "trim_r"
                else:
                    self._drag_mode = "move"
                    self._drag_offset_sec = max(0.0, click_sec - clip.start_sec)
                self.clip_selected.emit(clip)
                self.update()
                return

            self._scrubbing = True
            self._set_playhead_from_x(x, scrubbing=True)

    def mouseMoveEvent(self, event):
        hw = TIMELINE_CONFIG["HEADER_WIDTH"]
        rh = TIMELINE_CONFIG["RULER_HEIGHT"]
        x, y = event.position().x(), event.position().y()

        if self._drag_mode == "pan":
            dx = (x - self._pan_start_x) / max(1.0, self.pps)
            self.scroll_x_sec = max(0.0, self._pan_orig_scroll - dx)
            self.viewport_changed.emit()
            self.update()
            return

        if self._scrubbing:
            self._set_playhead_from_x(x, scrubbing=True)
            return

        if not self._dragging_clip:
            new_hov = -1
            if x < hw and y >= rh:
                for idx in range(len(self.tracks)):
                    _, _, r_del = self._track_btn_rects(idx)
                    if r_del.contains(QPointF(x, y)):
                        new_hov = idx
                        break
            if new_hov != self._hover_del_track:
                self._hover_del_track = new_hov
                self.update()
            playhead_px = self.sec_to_x(self.playhead_sec)
            if new_hov >= 0:
                self.setCursor(Qt.PointingHandCursor)
            elif x >= hw and (y <= rh or abs(x - playhead_px) <= 8):
                self.setCursor(Qt.SplitHCursor)
            else:
                self.setCursor(Qt.ArrowCursor)
            return

        clip = self._dragging_clip
        if not self._drag_undo_pushed:
            self.push_undo()
            self._drag_undo_pushed = True
        if self._drag_mode == "trim_r":
            end_sec = max(clip.start_sec + 0.15, self._snap_time(self.x_to_sec(x), ignore_clip=clip))
            next_starts = [c.start_sec for c in self.clips if c.track_index == clip.track_index and c is not clip and c.start_sec >= clip.start_sec]
            if next_starts:
                end_sec = min(end_sec, min(next_starts))
            clip.duration_sec = max(0.15, round(end_sec - clip.start_sec, 3))
            clip.orig_duration_sec = round(clip.duration_sec * max(0.25, clip.speed), 3)
        elif self._drag_mode == "trim_l":
            old_end = clip.start_sec + clip.duration_sec
            new_start = min(old_end - 0.15, max(0.0, self._snap_time(self.x_to_sec(x), ignore_clip=clip)))
            prev_ends = [c.start_sec + c.duration_sec for c in self.clips if c.track_index == clip.track_index and c is not clip and (c.start_sec + c.duration_sec) <= old_end - 0.1]
            if prev_ends:
                new_start = max(new_start, max(prev_ends))
            delta = new_start - clip.start_sec
            if clip.media_type in ("video", "audio"):
                if clip.source_offset + delta * clip.speed >= 0.0:
                    clip.start_sec = round(new_start, 3)
                    clip.duration_sec = max(0.15, round(old_end - new_start, 3))
                    clip.source_offset = max(0.0, round(clip.source_offset + delta * clip.speed, 3))
                    clip.orig_duration_sec = round(clip.duration_sec * max(0.25, clip.speed), 3)
            else:
                # Non-media clips (text, shape, mograph, adjustment, light, marker) trim freely on left edge
                clip.start_sec = round(new_start, 3)
                clip.duration_sec = max(0.15, round(old_end - new_start, 3))
                clip.orig_duration_sec = clip.duration_sec
        else:
            # Rigidly move clip + group members from drag-start snapshot so relative timing never drifts
            members = self.get_group_members(clip)
            ignore_ids = {m.clip_id for m in members}
            orig_clip_start = self._drag_orig_state.get("clip_start", clip.start_sec)
            min_member_start = self._drag_orig_state.get("min_member_start", orig_clip_start)
            new_sec = self._snap_time(max(0.0, self.x_to_sec(x) - self._drag_offset_sec), ignore_clip=clip, ignore_ids=ignore_ids)
            total_delta = max(-min_member_start, new_sec - orig_clip_start)

            target_track = clip.track_index
            cand_track = self.y_to_track(y)
            if 0 <= cand_track < len(self.tracks) and not self.tracks[cand_track].get("locked", False):
                tt = self.tracks[cand_track]["type"]
                need = "audio" if clip.media_type == "audio" else "video"
                if tt == need:
                    target_track = cand_track

            clip.track_index = target_track
            orig_members = self._drag_orig_state.get("members", {})
            for m in members:
                base_st = orig_members.get(m.clip_id, (m.track_index, m.start_sec))[1]
                m.start_sec = max(0.0, round(base_st + total_delta, 3))
            if clip.media_type == "compound" and clip.sub_clips:
                orig_subs = self._drag_orig_state.get("sub_clips", {})
                for sc in clip.sub_clips:
                    base_st = orig_subs.get(sc.clip_id, sc.start_sec)
                    sc.start_sec = max(0.0, round(base_st + total_delta, 3))

            self._drag_overlap_warning = any(
                self._has_overlap(m.track_index, m.start_sec, m.duration_sec, ignore_ids)
                for m in members
            )

        cur_max = self.max_timeline_sec()
        if abs(cur_max - self._last_max_sec) > 0.5:
            self._last_max_sec = cur_max
            self.viewport_changed.emit()
        self.update()

    def mouseReleaseEvent(self, event):
        if self._scrubbing:
            self._scrubbing = False
            self.playhead_changed.emit(self.playhead_sec, False)

        if self._dragging_clip and self._drag_mode == "move":
            clip = self._dragging_clip
            members = self.get_group_members(clip)
            ignore_ids = {m.clip_id for m in members}
            orig_clip_start = self._drag_orig_state.get("clip_start", clip.start_sec)
            min_member_start = self._drag_orig_state.get("min_member_start", orig_clip_start)
            orig_members = self._drag_orig_state.get("members", {})
            resolved = self._resolve_drop_position(clip, clip.track_index, clip.start_sec, ignore_ids)

            def _restore_orig():
                if not self._drag_orig_state:
                    return
                for m in members:
                    if m.clip_id in orig_members:
                        m.track_index, m.start_sec = orig_members[m.clip_id]
                if clip.media_type == "compound" and clip.sub_clips:
                    orig_subs = self._drag_orig_state.get("sub_clips", {})
                    for sc in clip.sub_clips:
                        if sc.clip_id in orig_subs:
                            sc.start_sec = orig_subs[sc.clip_id]

            if resolved is not None:
                new_tr, new_st = resolved
                total_delta = new_st - orig_clip_start
                if min_member_start + total_delta < -0.0005:
                    _restore_orig()
                else:
                    clip.track_index = new_tr
                    for m in members:
                        base_st = orig_members.get(m.clip_id, (m.track_index, m.start_sec))[1]
                        m.start_sec = max(0.0, round(base_st + total_delta, 3))
                    if clip.media_type == "compound" and clip.sub_clips:
                        orig_subs = self._drag_orig_state.get("sub_clips", {})
                        for sc in clip.sub_clips:
                            base_st = orig_subs.get(sc.clip_id, sc.start_sec)
                            sc.start_sec = max(0.0, round(base_st + total_delta, 3))
                    group_conflict = any(
                        self._has_overlap(m.track_index, m.start_sec, m.duration_sec, ignore_ids)
                        for m in members
                    )
                    if group_conflict:
                        _restore_orig()
            else:
                _restore_orig()

            self.viewport_changed.emit()
            if self._drag_undo_pushed:
                self.state_changed.emit()
            self.update()
        elif self._dragging_clip and self._drag_mode in ("trim_l", "trim_r") and self._drag_undo_pushed:
            self.viewport_changed.emit()
            self.state_changed.emit()
            self.update()

        self._dragging_clip = None
        self._drag_mode = None
        self._drag_orig_state = {}
        self._drag_overlap_warning = False
        self._drag_undo_pushed = False


class TimelineWidget(QWidget):
    def __init__(self, settings_mgr, parent=None):
        super().__init__(parent)
        self.settings = settings_mgr
        self.canvas = TimelineCanvas(settings_mgr)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        bar = QHBoxLayout()
        bar.setContentsMargins(4, 2, 4, 2)
        bar.setSpacing(5)

        self.btn_add_video = QPushButton("+ V")
        self.btn_add_video.setToolTip("Add Video Track")
        self.btn_add_audio = QPushButton("+ A")
        self.btn_add_audio.setToolTip("Add Audio Track")

        self.btn_split = QPushButton("Split")
        self.btn_delete = QPushButton("Delete")
        self.btn_ripple = QPushButton("Gapless")
        self.btn_ripple.setCheckable(True)
        self.btn_ripple.setChecked(True)
        self.btn_snap = QPushButton("Snap")
        self.btn_snap.setCheckable(True)
        self.btn_snap.setChecked(True)
        self.btn_snap.toggled.connect(self._on_snap_toggled)

        self.btn_detach_audio = QPushButton("Detach Audio")
        self.btn_freeze = QPushButton("Freeze")
        self.btn_save_clip = QPushButton("Save Clip")
        self.btn_adjust = QPushButton("+ Adjust")
        self.btn_marker = QPushButton("Marker")
        self.btn_marker.setToolTip("Toggle Beat Marker at Playhead (M)")
        self.btn_clear_markers = QPushButton("Clear Markers")
        self.btn_clear_markers.setToolTip("Delete all beat markers on the timeline (Undoable with Ctrl+Z)")

        self.btn_zoom_out = QPushButton()
        self.btn_zoom_out.setFixedSize(26, 26)
        self.sl_zoom = QSlider(Qt.Horizontal)
        self.sl_zoom.setRange(int(TIMELINE_CONFIG["MIN_PPS"]), int(TIMELINE_CONFIG["MAX_PPS"]))
        self.sl_zoom.setValue(int(TIMELINE_CONFIG["PIXELS_PER_SEC"]))
        self.sl_zoom.setFixedWidth(96)
        self.sl_zoom.valueChanged.connect(lambda v: self.canvas.set_pps(float(v)))
        self.btn_zoom_in = QPushButton()
        self.btn_zoom_in.setFixedSize(26, 26)
        self.btn_zoom_fit = QPushButton()
        self.btn_zoom_fit.setFixedSize(26, 26)
        self.btn_zoom_fit.setToolTip("Fit Timeline to Screen")

        self.btn_split.clicked.connect(self.canvas.split_selected_at_playhead)
        self.btn_delete.clicked.connect(lambda: self.canvas.delete_selected_clip(self.btn_ripple.isChecked()))
        self.btn_add_video.clicked.connect(lambda: self.canvas.add_track("video"))
        self.btn_add_audio.clicked.connect(lambda: self.canvas.add_track("audio"))
        self.btn_marker.clicked.connect(self.canvas.add_marker_at_playhead)
        self.btn_clear_markers.clicked.connect(self.canvas.clear_all_markers)
        self.btn_zoom_out.clicked.connect(lambda: self.canvas.zoom(0.8))
        self.btn_zoom_in.clicked.connect(lambda: self.canvas.zoom(1.25))
        self.btn_zoom_fit.clicked.connect(self.canvas.fit_to_screen)

        bar.addWidget(self.btn_add_video)
        bar.addWidget(self.btn_add_audio)
        bar.addSpacing(8)
        for w in [
            self.btn_split, self.btn_delete, self.btn_ripple, self.btn_snap,
            self.btn_detach_audio, self.btn_freeze, self.btn_save_clip,
            self.btn_adjust, self.btn_marker, self.btn_clear_markers,
        ]:
            bar.addWidget(w)
        bar.addStretch()
        bar.addWidget(self.btn_zoom_out)
        bar.addWidget(self.sl_zoom)
        bar.addWidget(self.btn_zoom_in)
        bar.addWidget(self.btn_zoom_fit)

        self.hscroll = QScrollBar(Qt.Horizontal)
        self.hscroll.setRange(0, 600)
        self.hscroll.valueChanged.connect(self._on_scroll_bar)
        self.canvas.viewport_changed.connect(self._sync_scroll_and_zoom)

        mid_row = QHBoxLayout()
        mid_row.setContentsMargins(0, 0, 0, 0)
        mid_row.setSpacing(2)
        mid_row.addWidget(self.canvas, 1)
        self.vscroll = QScrollBar(Qt.Vertical)
        self.vscroll.setRange(0, 0)
        self.vscroll.setToolTip("Vertical Track Scroll (or Shift + Scroll)")
        self.vscroll.valueChanged.connect(lambda v: (setattr(self.canvas, "scroll_y_px", float(v)), self.canvas.update()))
        mid_row.addWidget(self.vscroll)

        layout.addLayout(bar)
        layout.addLayout(mid_row, 1)
        layout.addWidget(self.hscroll)

    def _on_snap_toggled(self, checked: bool):
        self.canvas.snap_enabled = checked

    def _on_scroll_bar(self, val: int):
        self.canvas.scroll_x_sec = val / 10.0
        self.canvas.update()

    def _sync_scroll_and_zoom(self):
        self.sl_zoom.blockSignals(True)
        self.sl_zoom.setValue(int(round(self.canvas.pps)))
        self.sl_zoom.blockSignals(False)

        mx = int(self.canvas.max_timeline_sec() * 10)
        self.hscroll.blockSignals(True)
        self.hscroll.setRange(0, max(100, mx))
        self.hscroll.setValue(int(round(self.canvas.scroll_x_sec * 10)))
        self.hscroll.blockSignals(False)

        my = int(round(self.canvas.max_scroll_y()))
        self.vscroll.blockSignals(True)
        self.vscroll.setRange(0, max(0, my))
        self.vscroll.setValue(int(round(self.canvas.scroll_y_px)))
        self.vscroll.blockSignals(False)
