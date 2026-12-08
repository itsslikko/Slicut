# slicut/playback_controller.py
"""Playback transport, J/K/L shuttle, hardware audio-clock slaving, and libmpv preview sync."""
import time
from icons import get_icon

try:
    from PySide6.QtCore import QTimer
except Exception:
    QTimer = None


class PlaybackController:
    """Manages timeline playback clock, frame stepping, shuttle rate, and audio/video synchronization."""

    SCRUB_COALESCE_MS = 25

    def __init__(self, window):
        self.win = window
        self._scrub_timer = None
        if QTimer is not None:
            self._scrub_timer = QTimer(window)
            self._scrub_timer.setSingleShot(True)
            self._scrub_timer.setInterval(self.SCRUB_COALESCE_MS)
            self._scrub_timer.timeout.connect(self._flush_scrub_preview)

    @staticmethod
    def format_tc(sec: float) -> str:
        return f"{int(sec // 60):02d}:{sec % 60:05.2f}"

    def find_primary_video_at(self, t: float):
        w = self.win
        tracks = w.timeline.canvas.tracks
        cands = [
            c for c in w.timeline.canvas.clips
            if c.media_type == "video" and c.filepath
            and 0 <= c.track_index < len(tracks)
            and tracks[c.track_index].get("visible", True)
            and c.start_sec <= t <= c.start_sec + c.duration_sec
        ]
        if not cands:
            return None
        cands.sort(key=lambda c: c.track_index, reverse=True)
        return cands[0]

    def find_active_audio_clips_at(self, t: float) -> list:
        """Returns ALL active unmuted audio clips across A1, A2, A3+ (plus unmuted video clips not playing via mpv_widget)."""
        w = self.win
        tracks = w.timeline.canvas.tracks
        mpv_vid_id = w.preview.overlay.mpv_active_clip_id
        cands = []
        for c in w.timeline.canvas.clips:
            if not c.filepath or getattr(c, "muted", False):
                continue
            if not (0 <= c.track_index < len(tracks)) or not tracks[c.track_index].get("visible", True):
                continue
            if not (c.start_sec <= t <= c.start_sec + c.duration_sec):
                continue
            if c.media_type == "audio":
                cands.append(c)
            elif c.media_type == "video" and c.clip_id != mpv_vid_id and len(getattr(c, "waveform", [])) > 0:
                cands.append(c)
        cands.sort(key=lambda c: c.track_index)
        return cands

    def sync_audio_only(self):
        w = self.win
        t = w.timeline.canvas.playhead_sec
        aclips = self.find_active_audio_clips_at(t)
        if w.is_playing:
            w.audio_player.tick_clips(aclips, t, shuttle_rate=w.shuttle_rate)
        else:
            w.audio_player.sync_clips(aclips, t, playing=False, force=False, shuttle_rate=w.shuttle_rate)

    def sync_preview(self, force: bool = False, fast_scrub: bool = False):
        w = self.win
        t = w.timeline.canvas.playhead_sec
        vclip = self.find_primary_video_at(t)
        w.preview.sync_mpv(
            vclip,
            t,
            playing=w.is_playing,
            force=force,
            fast_scrub=fast_scrub,
            shuttle_rate=w.shuttle_rate,
        )
        # Skip expensive synchronous exact audio seeks while actively scrubbing paused playhead.
        if fast_scrub and not w.is_playing:
            return
        aclips = self.find_active_audio_clips_at(t)
        w.audio_player.sync_clips(aclips, t, playing=w.is_playing, force=force, shuttle_rate=w.shuttle_rate)

    def _flush_scrub_preview(self):
        self.sync_preview(force=False, fast_scrub=True)

    def on_playhead_scrub(self, sec: float, is_scrubbing: bool):
        w = self.win
        w.lbl_timecode.setText(self.format_tc(sec))
        if is_scrubbing:
            w.preview.set_interactive_preview(True)
            if self._scrub_timer is not None:
                if not self._scrub_timer.isActive():
                    self._scrub_timer.start()
            else:
                self.sync_preview(force=False, fast_scrub=True)
        else:
            if self._scrub_timer is not None and self._scrub_timer.isActive():
                self._scrub_timer.stop()
            w.preview.set_interactive_preview(False)
            self.sync_preview(force=True, fast_scrub=False)
            if w.timeline.canvas.selected_clip:
                w.inspector.set_clip(w.timeline.canvas.selected_clip)

    def jump_playhead(self, sec: float):
        w = self.win
        w.timeline.canvas.playhead_sec = max(0.0, round(sec, 3))
        w.lbl_timecode.setText(self.format_tc(w.timeline.canvas.playhead_sec))
        self.sync_preview(force=True, fast_scrub=False)
        w.timeline.canvas.update_playhead_only()

    def step_frames(self, frames: int):
        w = self.win
        fps = max(1, int(w.settings.data.get("fps", 30)))
        self.jump_playhead(w.timeline.canvas.playhead_sec + frames / float(fps))

    def shuttle(self, direction: int):
        w = self.win
        if direction == 0:
            if w.is_playing:
                self.toggle_play()
            w.shuttle_rate = 1.0
            return
        if direction > 0:
            w.shuttle_rate = min(4.0, w.shuttle_rate * 2.0) if w.is_playing else 1.0
            if not w.is_playing:
                self.toggle_play()
            else:
                # Apply updated shuttle speed immediately to MPV video and active audio slots
                t = w.timeline.canvas.playhead_sec
                vclip = self.find_primary_video_at(t)
                if vclip and w.preview.overlay.mpv_active_clip_id == vclip.clip_id:
                    w.preview.mpv_widget.set_playback_speed(float(getattr(vclip, "speed", 1.0)) * w.shuttle_rate)
                aclips = self.find_active_audio_clips_at(t)
                if aclips:
                    w.audio_player.tick_clips(aclips, t, shuttle_rate=w.shuttle_rate)
        else:
            if w.is_playing:
                self.toggle_play()
            self.jump_playhead(max(0.0, w.timeline.canvas.playhead_sec - 1.0))

    def toggle_play(self):
        w = self.win
        w.is_playing = not w.is_playing
        if w.is_playing:
            project_end = max([c.start_sec + c.duration_sec for c in w.timeline.canvas.clips], default=0.0)
            if project_end > 0.0 and w.timeline.canvas.playhead_sec >= project_end - 0.04:
                w.timeline.canvas.playhead_sec = 0.0
                w.lbl_timecode.setText(self.format_tc(0.0))
                w.timeline.canvas.update_playhead_only()
            w._last_tick_mono = time.monotonic()
            w.btn_play.setIcon(get_icon("pause", "#FFFFFF", 18))
            w.preview.set_interactive_preview(False)
            self.sync_preview(force=True)
            w.play_timer.start()
        else:
            w.shuttle_rate = 1.0
            w.btn_play.setIcon(get_icon("play", "#FFFFFF", 18))
            w.play_timer.stop()
            w.preview.mpv_widget.set_paused(True)
            w.audio_player.pause()

    def stop_playback(self):
        w = self.win
        if w.is_playing:
            self.toggle_play()
        self.jump_playhead(0.0)

    def on_play_tick(self):
        w = self.win
        if w._in_play_tick:
            return
        w._in_play_tick = True
        try:
            self.do_play_tick()
        finally:
            w._in_play_tick = False

    def do_play_tick(self):
        w = self.win
        now_m = time.monotonic()
        dt = min(0.15, max(0.001, now_m - w._last_tick_mono)) if w._last_tick_mono > 0 else 0.033
        w._last_tick_mono = now_m
        w.timeline.canvas.playhead_sec += dt * w.shuttle_rate
        project_end = max([c.start_sec + c.duration_sec for c in w.timeline.canvas.clips], default=0.0)
        if project_end > 0.0 and w.timeline.canvas.playhead_sec >= project_end:
            w.timeline.canvas.playhead_sec = round(project_end, 3)
            w.lbl_timecode.setText(self.format_tc(w.timeline.canvas.playhead_sec))
            w.timeline.canvas.update_playhead_only()
            self.toggle_play()
            return
        t = w.timeline.canvas.playhead_sec
        w.lbl_timecode.setText(self.format_tc(t))
        w.timeline.canvas.update_playhead_only()

        vclip = self.find_primary_video_at(t)
        need_sw = w.preview.needs_software_compositor(t)
        if vclip is None or need_sw or not w.preview.can_use_mpv_for_clip(vclip):
            if w.preview.overlay.mpv_active_clip_id is not None:
                w.preview.overlay.mpv_active_clip_id = None
                w.preview.mpv_widget.set_paused(True)
                w.preview.overlay.update()
        elif w.preview.overlay.mpv_active_clip_id != vclip.clip_id:
            w.preview.sync_mpv(vclip, t, playing=True, force=True, shuttle_rate=w.shuttle_rate)

        aclips = self.find_active_audio_clips_at(t)
        if not aclips:
            w.audio_player.pause()
            w.audio_player._active_clip_ids.clear()
        else:
            w.audio_player.tick_clips(aclips, t, shuttle_rate=w.shuttle_rate)
            if abs(w.shuttle_rate - 1.0) < 0.01:
                aud_t = w.audio_player.get_master_clock_sec(aclips)
                if aud_t is not None and aud_t >= 0.0:
                    diff = aud_t - w.timeline.canvas.playhead_sec
                    if 0.02 < abs(diff) < 0.30 and diff > -0.15:
                        w.timeline.canvas.playhead_sec = max(0.0, w.timeline.canvas.playhead_sec + diff * 0.25)
                        w.lbl_timecode.setText(self.format_tc(w.timeline.canvas.playhead_sec))

        if w.preview.needs_overlay_tick(w.timeline.canvas.playhead_sec):
            w.preview.overlay.update()
