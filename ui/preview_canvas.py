# slicut/ui/preview_canvas.py
import math
import queue
import threading
import time
from PySide6.QtCore import Qt, QPointF, QRectF, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QStackedLayout, QWidget
from compositor import UnifiedCompositor, compute_fit_rect, has_active_grading, shape_base_size
from fx_library import MPV_NATIVE_FX_IDS, build_mpv_vf_chain
from keyframes import set_keyframe
from media_engine import ASYNC_DECODER, MpvGLWidget, extract_video_frame, probe_media
from ui.rigging import add_bone_joint, evaluate_puppet


class _PreviewGpuWorker:
    """Runs headless ModernGL/EGL GpuCompositor on a dedicated background thread.

    OpenGL/EGL contexts are thread-local: calling eglMakeCurrent() on Qt's GUI
    thread unbinds Qt's own OpenGL/Wayland backing context (used by MpvGLWidget
    and the main window), turning the entire SliCut window solid black.
    Isolating GpuCompositor on this worker thread keeps Qt's GUI context 100% intact.
    """

    def __init__(self):
        self._req_q: queue.Queue = queue.Queue(maxsize=1)
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._disabled: bool = False

    def _ensure_thread(self):
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._loop, name="SliCutPreviewGPU", daemon=True)
            self._thread.start()

    def _loop(self):
        gpu_comp = None
        try:
            while True:
                item = self._req_q.get()
                if item is None:
                    break
                cmd, payload, done_evt, res_box = item
                try:
                    if cmd == "release":
                        if gpu_comp is not None:
                            try:
                                gpu_comp.release()
                            except Exception:
                                pass
                            gpu_comp = None
                        res_box[0] = True
                    elif cmd == "render":
                        (
                            settings_data,
                            sw,
                            sh,
                            color_values,
                            apply_to_all,
                            proxy_resolver,
                            interactive_fast,
                            clips,
                            tracks,
                            t_now,
                        ) = payload
                        if gpu_comp is None:
                            from gpu_compositor import GpuCompositor, MODERNGL_AVAILABLE
                            if not MODERNGL_AVAILABLE:
                                res_box[1] = RuntimeError("moderngl not installed")
                                done_evt.set()
                                continue
                            gpu_comp = GpuCompositor(
                                settings_data,
                                sw,
                                sh,
                                color_values=color_values,
                                apply_to_all=apply_to_all,
                                proxy_resolver=proxy_resolver,
                                is_preview=True,
                                interactive_fast=interactive_fast,
                            )
                        else:
                            gpu_comp.resize(sw, sh)
                            gpu_comp.update_state(
                                color_values=color_values,
                                apply_to_all=apply_to_all,
                                interactive_fast=interactive_fast,
                            )
                        res_box[0] = gpu_comp.render_frame_qimage(clips, tracks, t_now)
                except Exception as exc:
                    if gpu_comp is not None:
                        try:
                            gpu_comp.release()
                        except Exception:
                            pass
                        gpu_comp = None
                    res_box[1] = exc
                finally:
                    done_evt.set()
        finally:
            if gpu_comp is not None:
                try:
                    gpu_comp.release()
                except Exception:
                    pass

    def render(
        self,
        settings_data: dict,
        sw: int,
        sh: int,
        color_values: dict,
        apply_to_all: bool,
        proxy_resolver,
        interactive_fast: bool,
        clips: list,
        tracks: list,
        t_now: float,
        timeout_sec: float = 2.0,
    ):
        if self._disabled:
            return None
        with self._lock:
            self._ensure_thread()
            done_evt = threading.Event()
            res_box: list = [None, None]
            payload = (
                dict(settings_data),
                int(sw),
                int(sh),
                dict(color_values or {}),
                bool(apply_to_all),
                proxy_resolver,
                bool(interactive_fast),
                list(clips),
                list(tracks),
                float(t_now),
            )
            try:
                self._req_q.put(("render", payload, done_evt, res_box), timeout=0.5)
            except queue.Full:
                return None
            if not done_evt.wait(timeout=timeout_sec):
                return None
            if res_box[1] is not None:
                self._disabled = True
                return None
            return res_box[0]

    def reset_error(self):
        self._disabled = False

    def release(self, stop_thread: bool = False):
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                return
            done_evt = threading.Event()
            res_box: list = [None, None]
            try:
                self._req_q.put(("release", None, done_evt, res_box), timeout=0.5)
                done_evt.wait(timeout=1.5)
            except Exception:
                pass
            if stop_thread:
                try:
                    self._req_q.put(None, timeout=0.5)
                except Exception:
                    pass
                self._thread.join(timeout=1.5)
                self._thread = None


class PreviewOverlayCanvas(QWidget):
    """Unified Qt Viewport Overlay backed by UnifiedCompositor + Interactive Gizmos & Bone Rigging."""
    clip_selected = Signal(object)
    clip_transformed = Signal(object)
    color_picked = Signal(str)

    def __init__(self, settings_mgr, timeline_canvas, color_grading_panel, proxy_manager=None, parent=None):
        super().__init__(parent)
        self.settings = settings_mgr
        self.timeline = timeline_canvas
        self.color_grading = color_grading_panel
        self.proxy_manager = proxy_manager
        self.mpv_active_clip_id: str | None = None
        self.preview_quality: float = float(settings_mgr.data.get("preview_quality", 1.0))
        self.interactive_preview: bool = False
        self._gpu_worker = _PreviewGpuWorker()
        self._media_dim_cache: dict[str, tuple[int, int]] = {}
        self.draw_mode: bool = False
        self.rig_edit_mode: bool = False
        self.eyedropper_mode: bool = False
        self.marker_color: str = "#FF1E1E"
        self.marker_width: int = 6
        self.marker_alpha: float = 1.0

        self._drag_mode = None
        self._drag_clip = None
        self._drag_bone_idx = -1
        self._drag_start_pos = QPointF()
        self._drag_orig = {}
        self._active_stroke = None
        self._last_drag_emit_ts = 0.0

        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAutoFillBackground(False)
        self.setMinimumSize(480, 260)
        self.setMouseTracking(True)
        ASYNC_DECODER.frame_ready.connect(self.update)

    def _compositor(self) -> UnifiedCompositor:
        return UnifiedCompositor(
            self.settings,
            color_values=self.color_grading.get_values(),
            apply_to_all=self.color_grading.apply_to_all,
            proxy_resolver=(self.proxy_manager.resolve_for_preview if self.proxy_manager else None),
            interactive_fast=self.interactive_preview,
        )

    def release_gpu(self, stop_thread: bool = False):
        """Releases the dedicated preview GPU worker's headless ModernGL context."""
        self._gpu_worker.release(stop_thread=stop_thread)

    def _render_gpu_frame(self, sw: int, sh: int, t_now: float):
        if not bool(self.settings.data.get("use_gpu_compositor", True)):
            self._gpu_worker.release(stop_thread=False)
            return None
        return self._gpu_worker.render(
            self.settings.data,
            sw,
            sh,
            self.color_grading.get_values(),
            self.color_grading.apply_to_all,
            (self.proxy_manager.resolve_for_preview if self.proxy_manager else None),
            self.interactive_preview,
            self.timeline.clips,
            self.timeline.tracks,
            t_now,
        )

    def _get_media_dims(self, filepath: str) -> tuple[int, int] | None:
        if not filepath:
            return None
        dims = self._media_dim_cache.get(filepath)
        if dims is not None:
            return dims
        win = self.window()
        mlib = getattr(win, "media_library", None)
        if isinstance(mlib, dict) and filepath in mlib:
            meta = mlib[filepath]
            w = int(meta.get("width", 0) or 0)
            h = int(meta.get("height", 0) or 0)
            if w > 0 and h > 0:
                self._media_dim_cache[filepath] = (w, h)
                return (w, h)
        meta = probe_media(filepath)
        if meta.get("valid") and meta.get("width", 0) > 0 and meta.get("height", 0) > 0:
            dims = (int(meta["width"]), int(meta["height"]))
            self._media_dim_cache[filepath] = dims
            return dims
        return None

    def get_stage_rect(self) -> QRectF:
        vw = max(1, self.settings.data["width"])
        vh = max(1, self.settings.data["height"])
        aspect = vw / vh
        pad = 12
        avail_w = max(100, self.width() - pad * 2)
        avail_h = max(100, self.height() - pad * 2)
        if avail_w / avail_h > aspect:
            sh = avail_h
            sw = sh * aspect
        else:
            sw = avail_w
            sh = sw / aspect
        sx = (self.width() - sw) / 2.0
        sy = (self.height() - sh) / 2.0
        return QRectF(sx, sy, sw, sh)

    def _sync_prop_and_keyframe(self, clip, prop: str, val: float):
        setattr(clip, prop, val)
        if clip.keyframes.get(prop):
            lt = max(0.0, self.timeline.playhead_sec - clip.start_sec)
            set_keyframe(clip.keyframes[prop], lt, val)

    def paintEvent(self, event):
        p = self.settings.get_active_palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)

        stage = self.get_stage_rect()
        t_now = self.timeline.playhead_sec
        comp = self._compositor()
        active_layers = comp.active_clips_at(self.timeline.clips, self.timeline.tracks, t_now)

        bg_outside = QColor("#0A0B0E")
        painter.fillRect(QRectF(0, 0, self.width(), stage.top()), bg_outside)
        painter.fillRect(QRectF(0, stage.bottom(), self.width(), self.height() - stage.bottom()), bg_outside)
        painter.fillRect(QRectF(0, stage.top(), stage.left(), stage.height()), bg_outside)
        painter.fillRect(QRectF(stage.right(), stage.top(), self.width() - stage.right(), stage.height()), bg_outside)

        joined_map = comp.active_joined_transitions(self.timeline.clips, self.timeline.tracks, t_now)
        joined_out_ids, joined_in_ids = comp.joined_edge_ids(self.timeline.clips, self.timeline.tracks)
        any_transition_active = bool(joined_map) or any(
            comp.transition_progress(c, t_now, joined_out_ids, joined_in_ids)[0] != "None"
            for c in active_layers
        )
        has_adjustment = any(c.media_type == "adjustment" for c in active_layers)
        # Only use libmpv backing when the MPV clip is strictly the bottom-most active layer
        # so shapes/images placed underneath a video clip are never hidden by the OpenGL layer.
        mpv_is_backing = (
            not any_transition_active
            and not has_adjustment
            and bool(active_layers)
            and self.mpv_active_clip_id is not None
            and active_layers[0].clip_id == self.mpv_active_clip_id
        )

        painter.save()
        painter.setClipRect(stage)

        if not active_layers:
            painter.fillRect(stage, QColor("#000000"))
            painter.setPen(QColor(p["text_dim"]))
            painter.setFont(QFont("Inter", 11))
            painter.drawText(
                stage,
                Qt.AlignCenter,
                f"Preview Stage  •  {self.settings.data['width']}x{self.settings.data['height']}\n"
                "Drop media into the bin or drag clips onto the timeline",
            )
        elif mpv_is_backing:
            for clip in active_layers[1:]:
                comp.draw_clip(
                    painter, stage, clip, t_now,
                    mpv_is_backing=True,
                    mpv_active_clip_id=self.mpv_active_clip_id,
                    force_transition=comp.transition_progress(clip, t_now, joined_out_ids, joined_in_ids),
                    fast_trans=False,
                    is_export=False,
                )
        else:
            painter.fillRect(stage, QColor("#000000"))
            q_scale = max(0.25, min(1.0, float(getattr(self, "preview_quality", 1.0))))
            if self.interactive_preview:
                q_scale = min(q_scale, 0.75)
            dpr = max(1.0, float(self.devicePixelRatioF()))
            sw = max(64, int(round(stage.width() * dpr * q_scale)))
            sh = max(64, int(round(stage.height() * dpr * q_scale)))
            frame_img = self._render_gpu_frame(sw, sh, t_now)
            if frame_img is None:
                frame_img = comp.render_frame_qimage(
                    self.timeline.clips, self.timeline.tracks, t_now, sw, sh, is_export=False
                )
            painter.drawImage(stage, frame_img)

        painter.restore()

        painter.setPen(QPen(QColor("#F59E0B" if self.eyedropper_mode else p["border"]), 2 if self.eyedropper_mode else 1))
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(stage)

        sel = self.timeline.selected_clip
        if sel and sel in active_layers:
            if sel.media_type == "light":
                self._draw_light_handle(painter, stage, sel)
            elif sel.media_type == "marker" and self.draw_mode:
                painter.setPen(QPen(QColor(self.marker_color), 1.5, Qt.DashLine))
                painter.drawRect(stage.adjusted(2, 2, -2, -2))
            elif sel.media_type not in ("marker", "mograph", "adjustment"):
                self._draw_gizmo(painter, stage, sel, t_now, p["accent"])
            if getattr(sel, "bones", None):
                self._draw_puppet_rig_overlay(painter, stage, sel, t_now)

    def _draw_light_handle(self, painter: QPainter, stage: QRectF, clip):
        lx = stage.x() + stage.width() * clip.light_x
        ly = stage.y() + stage.height() * clip.light_y
        painter.setPen(QPen(QColor("#FFFFFF"), 2))
        painter.setBrush(QBrush(QColor(clip.light_color)))
        painter.drawEllipse(QPointF(lx, ly), 9, 9)
        painter.setFont(QFont("Inter", 8, QFont.Bold))
        painter.drawText(int(lx + 12), int(ly + 4), "2D Light")

    def _limb_screen_points(self, stage: QRectF, clip, t_now: float):
        center, hw, hh, _ = self._clip_screen_box(stage, clip, t_now)
        limbs = evaluate_puppet(clip, max(0.0, t_now - clip.start_sec))
        out = []
        for l in limbs:
            px = center.x() + (l["wx"] - 0.5) * hw * 2.0
            py = center.y() + (l["wy"] - 0.5) * hh * 2.0
            hx = center.x() + (l["hx"] - 0.5) * hw * 2.0
            hy = center.y() + (l["hy"] - 0.5) * hh * 2.0
            out.append((l, QPointF(px, py), QPointF(hx, hy)))
        return out

    def _draw_puppet_rig_overlay(self, painter: QPainter, stage: QRectF, clip, t_now: float):
        pts = self._limb_screen_points(stage, clip, t_now)
        is_edit = self.rig_edit_mode
        body_fill = QColor(52, 211, 153, 125) if is_edit else QColor(245, 158, 11, 130)
        body_edge = QColor("#34D399" if is_edit else "#F59E0B")
        tip_col = QColor("#10B981" if is_edit else "#E53935")

        for l, pv, hd in pts:
            dx = hd.x() - pv.x()
            dy = hd.y() - pv.y()
            length = max(1.0, math.hypot(dx, dy))
            nx, ny = -dy / length, dx / length
            w_base = min(9.0, max(4.0, length * 0.14))
            mid = QPointF(pv.x() + dx * 0.18, pv.y() + dy * 0.18)
            poly = QPolygonF([
                pv,
                QPointF(mid.x() + nx * w_base, mid.y() + ny * w_base),
                hd,
                QPointF(mid.x() - nx * w_base, mid.y() - ny * w_base),
            ])
            painter.setPen(QPen(body_edge, 1.6))
            painter.setBrush(QBrush(body_fill))
            painter.drawPolygon(poly)

            painter.setPen(QPen(QColor("#FFFFFF"), 1.3))
            painter.setBrush(QBrush(body_edge))
            painter.drawEllipse(pv, 5.0, 5.0)

            painter.setBrush(QBrush(tip_col))
            painter.drawEllipse(hd, 6.0, 6.0)

            painter.setPen(QColor("#FFFFFF"))
            painter.setFont(QFont("Inter", 8, QFont.Bold))
            painter.drawText(int(hd.x() + 9), int(hd.y() + 3), l["name"])

    def _clip_screen_box(self, stage: QRectF, clip, t_now: float):
        comp = self._compositor()
        x_norm, y_norm, sc, sc_x, sc_y, rot, _ = comp.eval_transform(clip, t_now)
        cx = stage.x() + stage.width() * x_norm
        cy = stage.y() + stage.height() * y_norm
        if clip.media_type in ("video", "image"):
            dims = self._get_media_dims(clip.filepath) if clip.filepath else None
            if dims is not None:
                cl = max(0.0, min(0.45, float(getattr(clip, "crop_left", 0.0))))
                cr = max(0.0, min(0.45, float(getattr(clip, "crop_right", 0.0))))
                ct = max(0.0, min(0.45, float(getattr(clip, "crop_top", 0.0))))
                cb = max(0.0, min(0.45, float(getattr(clip, "crop_bottom", 0.0))))
                cw = max(2.0, dims[0] * (1.0 - cl - cr))
                ch = max(2.0, dims[1] * (1.0 - ct - cb))
                bw, bh = compute_fit_rect(cw, ch, stage.width(), stage.height())
            else:
                bw, bh = stage.width(), stage.height()
            hw = (bw * 0.5) * sc * sc_x
            hh = (bh * 0.5) * sc * sc_y
        elif clip.media_type in ("marker", "placeholder"):
            hw = (stage.width() * 0.48) * sc * sc_x
            hh = (stage.height() * 0.48) * sc * sc_y
        elif clip.media_type == "text":
            hw = (stage.width() * 0.36) * sc * sc_x
            hh = 45.0 * sc * sc_y
        elif clip.media_type == "shape":
            bw, bh = shape_base_size(stage.width(), stage.height(), clip)
            hw = (bw * 0.5) * sc * sc_x
            hh = (bh * 0.5) * sc * sc_y
        else:
            s = min(stage.width(), stage.height()) * 0.24
            hw = s * sc * sc_x
            hh = s * sc * sc_y
        return QPointF(cx, cy), max(16.0, hw), max(16.0, hh), rot

    def _draw_gizmo(self, painter: QPainter, stage: QRectF, clip, t_now: float, accent_hex: str):
        center, hw, hh, rot = self._clip_screen_box(stage, clip, t_now)
        painter.save()
        painter.translate(center)
        painter.rotate(rot)
        col = QColor(accent_hex)
        painter.setPen(QPen(col, 1.8, Qt.DashLine))
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(QRectF(-hw, -hh, hw * 2, hh * 2))

        # 4 Corner Handles (Proportional Scale)
        painter.setPen(QPen(QColor("#FFFFFF"), 1.5))
        painter.setBrush(QBrush(col))
        for dx in (-hw, hw):
            for dy in (-hh, hh):
                painter.drawRect(QRectF(dx - 5, dy - 5, 10, 10))

        # 4 Edge Midpoint Handles (One-Sided Resize)
        painter.setBrush(QBrush(QColor("#F59E0B")))
        painter.drawRect(QRectF(-hw - 4, -5, 8, 10))
        painter.drawRect(QRectF(hw - 4, -5, 8, 10))
        painter.drawRect(QRectF(-5, -hh - 4, 10, 8))
        painter.drawRect(QRectF(-5, hh - 4, 10, 8))

        # Rotation Handle
        painter.setBrush(QBrush(col))
        painter.drawLine(QPointF(0, -hh), QPointF(0, -hh - 22))
        painter.drawEllipse(QPointF(0, -hh - 26), 5.5, 5.5)
        painter.restore()

    def _sample_pixel_at(self, pos: QPointF) -> str | None:
        stage = self.get_stage_rect()
        if not stage.contains(pos):
            return None
        sel = self.timeline.selected_clip
        if not sel or sel.media_type not in ("video", "image") or not sel.filepath:
            return None
        t_now = self.timeline.playhead_sec
        spd = max(0.25, getattr(sel, "speed", 1.0))
        src_t = sel.source_offset + max(0.0, (t_now - sel.start_sec) * spd)
        img = extract_video_frame(sel.filepath, src_t)
        if not img or img.isNull():
            return None
        center, hw, hh, _ = self._clip_screen_box(stage, sel, t_now)
        nx = max(0.0, min(0.999, (pos.x() - (center.x() - hw)) / max(1.0, hw * 2.0)))
        ny = max(0.0, min(0.999, (pos.y() - (center.y() - hh)) / max(1.0, hh * 2.0)))
        px = int(nx * img.width())
        py = int(ny * img.height())
        return img.pixelColor(px, py).name()

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        stage = self.get_stage_rect()
        pos = event.position()
        t_now = self.timeline.playhead_sec
        comp = self._compositor()
        active = comp.active_clips_at(self.timeline.clips, self.timeline.tracks, t_now)
        sel = self.timeline.selected_clip

        if self.eyedropper_mode:
            hx = self._sample_pixel_at(pos)
            self.eyedropper_mode = False
            self.setCursor(Qt.ArrowCursor)
            self.update()
            if hx:
                self.color_picked.emit(hx)
            return

        if sel and sel.media_type == "marker" and self.draw_mode and stage.contains(pos):
            self.timeline.push_undo()
            nx = max(0.0, min(1.0, (pos.x() - stage.x()) / max(1.0, stage.width())))
            ny = max(0.0, min(1.0, (pos.y() - stage.y()) / max(1.0, stage.height())))
            stroke = {
                "color": self.marker_color,
                "width": self.marker_width,
                "alpha": self.marker_alpha,
                "points": [[round(nx, 4), round(ny, 4)]],
            }
            sel.strokes.append(stroke)
            self._active_stroke = stroke
            self._drag_mode = "draw"
            self._drag_clip = sel
            self.update()
            return

        if sel and sel.media_type == "light":
            if stage.contains(pos):
                self._drag_mode = "light"
                self._drag_clip = sel
                return

        if sel and sel in active and (getattr(sel, "bones", None) or self.rig_edit_mode):
            center, hw, hh, _ = self._clip_screen_box(stage, sel, t_now)
            pts = self._limb_screen_points(stage, sel, t_now)
            if self.rig_edit_mode:
                for l, pv, hd in pts:
                    if math.hypot(pos.x() - hd.x(), pos.y() - hd.y()) <= 13:
                        self._drag_mode = "bone_edit_tip"
                        self._drag_clip = sel
                        self._drag_bone_idx = l["index"]
                        return
                    if math.hypot(pos.x() - pv.x(), pos.y() - pv.y()) <= 13:
                        self._drag_mode = "bone_edit_root"
                        self._drag_clip = sel
                        self._drag_bone_idx = l["index"]
                        return
                if stage.contains(pos):
                    nx = max(0.02, min(0.98, 0.5 + (pos.x() - center.x()) / max(1.0, hw * 2.0)))
                    ny = max(0.02, min(0.98, 0.5 + (pos.y() - center.y()) / max(1.0, hh * 2.0)))
                    add_bone_joint(sel, nx=nx, ny=ny)
                    self.clip_transformed.emit(sel)
                    self.update()
                    return
            else:
                for l, pv, hd in pts:
                    if math.hypot(pos.x() - hd.x(), pos.y() - hd.y()) <= 13:
                        self._drag_mode = "limb_rotate"
                        self._drag_clip = sel
                        self._drag_bone_idx = l["index"]
                        self._drag_orig = {
                            "pv": pv,
                            "start_ang": math.degrees(math.atan2(pos.y() - pv.y(), pos.x() - pv.x())),
                            "orig_local": l["local_angle"],
                        }
                        return
                    if l["parent"] < 0 and math.hypot(pos.x() - pv.x(), pos.y() - pv.y()) <= 13:
                        self._drag_mode = "limb_root_move"
                        self._drag_clip = sel
                        self._drag_bone_idx = l["index"]
                        self._drag_start_pos = pos
                        self._drag_orig = {
                            "tx": float(sel.bones[l["index"]].get("tx", 0.0)),
                            "ty": float(sel.bones[l["index"]].get("ty", 0.0)),
                        }
                        return

        if sel and sel in active and sel.media_type not in ("marker", "light", "mograph", "adjustment"):
            center, hw, hh, rot = self._clip_screen_box(stage, sel, t_now)
            ev_x, ev_y, ev_sc, ev_sx, ev_sy, ev_rot, _ = comp.eval_transform(sel, t_now)
            rad = math.radians(-rot)
            dx, dy = pos.x() - center.x(), pos.y() - center.y()
            lx = dx * math.cos(rad) - dy * math.sin(rad)
            ly = dx * math.sin(rad) + dy * math.cos(rad)

            if math.hypot(lx, ly - (-hh - 26)) <= 12:
                self._drag_mode = "rotate"
                self._drag_clip = sel
                self._drag_start_pos = pos
                self._drag_orig = {"rot": ev_rot}
                return

            edge_handles = [
                ("edge_left", -hw, 0.0),
                ("edge_right", hw, 0.0),
                ("edge_top", 0.0, -hh),
                ("edge_bottom", 0.0, hh),
            ]
            for emode, ex_h, ey_h in edge_handles:
                if math.hypot(lx - ex_h, ly - ey_h) <= 12:
                    self._drag_mode = emode
                    self._drag_clip = sel
                    self._drag_start_pos = pos
                    self._drag_orig = {
                        "pos_x": ev_x, "pos_y": ev_y,
                        "scale_x": ev_sx, "scale_y": ev_sy,
                        "hw": hw, "hh": hh, "rot": rot,
                    }
                    return

            for cx_h in (-hw, hw):
                for cy_h in (-hh, hh):
                    if math.hypot(lx - cx_h, ly - cy_h) <= 12:
                        self._drag_mode = "scale"
                        self._drag_clip = sel
                        self._drag_start_pos = pos
                        self._drag_orig = {"scale": ev_sc, "dist": max(10.0, math.hypot(dx, dy))}
                        return

        for clip in reversed(active):
            if clip.media_type in ("marker", "light", "adjustment"):
                continue
            ev_x, ev_y, _, _, _, _, _ = comp.eval_transform(clip, t_now)
            center, hw, hh, rot = self._clip_screen_box(stage, clip, t_now)
            rad = math.radians(-rot)
            dx, dy = pos.x() - center.x(), pos.y() - center.y()
            lx = dx * math.cos(rad) - dy * math.sin(rad)
            ly = dx * math.sin(rad) + dy * math.cos(rad)
            if -hw <= lx <= hw and -hh <= ly <= hh:
                self.timeline.selected_clip = clip
                self.timeline.selected_clips = [clip]
                self.timeline.update()
                self.clip_selected.emit(clip)
                self._drag_mode = "move"
                self._drag_clip = clip
                self._drag_start_pos = pos
                self._drag_orig = {"pos_x": ev_x, "pos_y": ev_y}
                self.update()
                return

    def mouseMoveEvent(self, event):
        sel = self.timeline.selected_clip
        if not self._drag_clip or not self._drag_mode:
            if self.eyedropper_mode or (sel and sel.media_type == "marker" and self.draw_mode):
                self.setCursor(Qt.CrossCursor)
            else:
                self.setCursor(Qt.ArrowCursor)
            return

        stage = self.get_stage_rect()
        pos = event.position()
        clip = self._drag_clip

        if self._drag_mode == "draw" and self._active_stroke is not None:
            nx = max(0.0, min(1.0, (pos.x() - stage.x()) / max(1.0, stage.width())))
            ny = max(0.0, min(1.0, (pos.y() - stage.y()) / max(1.0, stage.height())))
            self._active_stroke["points"].append([round(nx, 4), round(ny, 4)])
            self.update()
            return

        if self._drag_mode == "light":
            clip.light_x = round(max(0.0, min(1.0, (pos.x() - stage.x()) / max(1.0, stage.width()))), 3)
            clip.light_y = round(max(0.0, min(1.0, (pos.y() - stage.y()) / max(1.0, stage.height()))), 3)
        elif self._drag_mode in ("bone_edit_tip", "bone_edit_root") and 0 <= self._drag_bone_idx < len(clip.bones):
            center, hw, hh, _ = self._clip_screen_box(stage, clip, self.timeline.playhead_sec)
            nx = round(max(0.02, min(0.98, 0.5 + (pos.x() - center.x()) / max(1.0, hw * 2.0))), 4)
            ny = round(max(0.02, min(0.98, 0.5 + (pos.y() - center.y()) / max(1.0, hh * 2.0))), 4)
            b = clip.bones[self._drag_bone_idx]
            if self._drag_mode == "bone_edit_tip":
                b["rtx"], b["rty"] = nx, ny
            else:
                dx_b, dy_b = nx - b.get("rx", nx), ny - b.get("ry", ny)
                b["rx"], b["ry"] = nx, ny
                b["rtx"] = round(max(0.02, min(0.98, b.get("rtx", nx) + dx_b)), 4)
                b["rty"] = round(max(0.02, min(0.98, b.get("rty", ny) + dy_b)), 4)
        elif self._drag_mode == "limb_root_move" and 0 <= self._drag_bone_idx < len(clip.bones):
            center, hw, hh, _ = self._clip_screen_box(stage, clip, self.timeline.playhead_sec)
            dtx = (pos.x() - self._drag_start_pos.x()) / max(1.0, hw * 2.0)
            dty = (pos.y() - self._drag_start_pos.y()) / max(1.0, hh * 2.0)
            clip.bones[self._drag_bone_idx]["tx"] = round(self._drag_orig["tx"] + dtx, 4)
            clip.bones[self._drag_bone_idx]["ty"] = round(self._drag_orig["ty"] + dty, 4)
        elif self._drag_mode == "limb_rotate" and 0 <= self._drag_bone_idx < len(clip.bones):
            pv = self._drag_orig["pv"]
            cur_ang = math.degrees(math.atan2(pos.y() - pv.y(), pos.x() - pv.x()))
            delta = cur_ang - self._drag_orig["start_ang"]
            new_ang = round(self._drag_orig["orig_local"] + delta, 1)
            clip.bones[self._drag_bone_idx]["angle"] = new_ang
            kf_key = f"limb_{self._drag_bone_idx}_angle"
            if clip.keyframes.get(kf_key):
                lt = max(0.0, self.timeline.playhead_sec - clip.start_sec)
                set_keyframe(clip.keyframes[kf_key], lt, new_ang)
        elif self._drag_mode in ("edge_left", "edge_right", "edge_top", "edge_bottom"):
            rad = math.radians(-self._drag_orig["rot"])
            raw_dx = pos.x() - self._drag_start_pos.x()
            raw_dy = pos.y() - self._drag_start_pos.y()
            ldx = raw_dx * math.cos(rad) - raw_dy * math.sin(rad)
            ldy = raw_dx * math.sin(rad) + raw_dy * math.cos(rad)
            orig_hw = max(10.0, self._drag_orig["hw"])
            orig_hh = max(10.0, self._drag_orig["hh"])
            if self._drag_mode == "edge_right":
                new_hw = max(12.0, orig_hw + ldx * 0.5)
                ratio = new_hw / orig_hw
                self._sync_prop_and_keyframe(clip, "scale_x", round(max(0.1, min(5.0, self._drag_orig["scale_x"] * ratio)), 3))
                shift_x = (new_hw - orig_hw) / max(1.0, stage.width())
                self._sync_prop_and_keyframe(clip, "pos_x", round(self._drag_orig["pos_x"] + shift_x, 4))
            elif self._drag_mode == "edge_left":
                new_hw = max(12.0, orig_hw - ldx * 0.5)
                ratio = new_hw / orig_hw
                self._sync_prop_and_keyframe(clip, "scale_x", round(max(0.1, min(5.0, self._drag_orig["scale_x"] * ratio)), 3))
                shift_x = -(new_hw - orig_hw) / max(1.0, stage.width())
                self._sync_prop_and_keyframe(clip, "pos_x", round(self._drag_orig["pos_x"] + shift_x, 4))
            elif self._drag_mode == "edge_bottom":
                new_hh = max(12.0, orig_hh + ldy * 0.5)
                ratio = new_hh / orig_hh
                self._sync_prop_and_keyframe(clip, "scale_y", round(max(0.1, min(5.0, self._drag_orig["scale_y"] * ratio)), 3))
                shift_y = (new_hh - orig_hh) / max(1.0, stage.height())
                self._sync_prop_and_keyframe(clip, "pos_y", round(self._drag_orig["pos_y"] + shift_y, 4))
            elif self._drag_mode == "edge_top":
                new_hh = max(12.0, orig_hh - ldy * 0.5)
                ratio = new_hh / orig_hh
                self._sync_prop_and_keyframe(clip, "scale_y", round(max(0.1, min(5.0, self._drag_orig["scale_y"] * ratio)), 3))
                shift_y = -(new_hh - orig_hh) / max(1.0, stage.height())
                self._sync_prop_and_keyframe(clip, "pos_y", round(self._drag_orig["pos_y"] + shift_y, 4))
        elif self._drag_mode == "move":
            dx = (pos.x() - self._drag_start_pos.x()) / max(1.0, stage.width())
            dy = (pos.y() - self._drag_start_pos.y()) / max(1.0, stage.height())
            nx = round(max(-0.5, min(1.5, self._drag_orig["pos_x"] + dx)), 3)
            ny = round(max(-0.5, min(1.5, self._drag_orig["pos_y"] + dy)), 3)
            self._sync_prop_and_keyframe(clip, "pos_x", nx)
            self._sync_prop_and_keyframe(clip, "pos_y", ny)
        elif self._drag_mode == "scale":
            center, _, _, _ = self._clip_screen_box(stage, clip, self.timeline.playhead_sec)
            cur_dist = max(10.0, math.hypot(pos.x() - center.x(), pos.y() - center.y()))
            ns = round(max(0.1, min(5.0, self._drag_orig["scale"] * (cur_dist / self._drag_orig["dist"]))), 3)
            self._sync_prop_and_keyframe(clip, "scale", ns)
        elif self._drag_mode == "rotate":
            center, _, _, _ = self._clip_screen_box(stage, clip, self.timeline.playhead_sec)
            nr = round(math.degrees(math.atan2(pos.y() - center.y(), pos.x() - center.x())) + 90.0, 1)
            self._sync_prop_and_keyframe(clip, "rotation", nr)

        now_ts = time.monotonic()
        if (now_ts - self._last_drag_emit_ts) >= 0.06:
            self._last_drag_emit_ts = now_ts
            self.clip_transformed.emit(clip)
        self.update()

    def mouseReleaseEvent(self, event):
        if self._drag_clip is not None:
            self.clip_transformed.emit(self._drag_clip)
        self._drag_mode = None
        self._drag_clip = None
        self._drag_bone_idx = -1
        self._active_stroke = None


class PreviewCanvas(QWidget):
    """2-Layer Hybrid Preview Viewport: Hardware libmpv QOpenGLWidget beneath UnifiedCompositor Overlay."""
    clip_selected = Signal(object)
    clip_transformed = Signal(object)
    color_picked = Signal(str)
    mpv_ready = Signal(bool)

    def __init__(self, settings_mgr, timeline_canvas, color_grading_panel, proxy_manager=None, parent=None):
        super().__init__(parent)
        self.proxy_manager = proxy_manager
        self.mpv_widget = MpvGLWidget(settings_mgr, self)
        self.overlay = PreviewOverlayCanvas(settings_mgr, timeline_canvas, color_grading_panel, proxy_manager=proxy_manager, parent=self)
        self.overlay.raise_()
        self.setMinimumSize(480, 260)

        self.overlay.clip_selected.connect(self.clip_selected.emit)
        self.overlay.clip_transformed.connect(self.clip_transformed.emit)
        self.overlay.color_picked.connect(self.color_picked.emit)
        self.mpv_widget.mpv_ready.connect(self.mpv_ready.emit)

    def sync_stage_geometry(self):
        self.overlay.setGeometry(self.rect())
        stage_r = self.overlay.get_stage_rect().toRect()
        if stage_r.width() > 0 and stage_r.height() > 0:
            self.mpv_widget.setGeometry(stage_r)
        self.overlay.raise_()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.sync_stage_geometry()

    def showEvent(self, event):
        super().showEvent(event)
        self.sync_stage_geometry()

    def set_preview_quality(self, scale: float):
        self.overlay.preview_quality = max(0.25, min(1.0, float(scale)))
        if bool(self.overlay.settings.data.get("use_gpu_compositor", True)):
            self.overlay._gpu_worker.reset_error()
        else:
            self.overlay.release_gpu(stop_thread=False)
        self.overlay.update()

    def set_interactive_preview(self, active: bool):
        active = bool(active)
        if self.overlay.interactive_preview == active:
            return
        self.overlay.interactive_preview = active
        if not active:
            self.overlay.update()

    def set_rig_edit_mode(self, enabled: bool):
        self.overlay.rig_edit_mode = enabled
        self.overlay.update()

    def set_draw_mode(self, enabled: bool):
        self.overlay.draw_mode = enabled
        self.overlay.update()

    def set_eyedropper_mode(self, enabled: bool):
        self.overlay.eyedropper_mode = enabled
        self.overlay.update()

    def set_marker_style(self, color: str = None, width: int = None, alpha: float = None):
        if color is not None:
            self.overlay.marker_color = color
        if width is not None:
            self.overlay.marker_width = width
        if alpha is not None:
            self.overlay.marker_alpha = alpha
        self.overlay.update()

    def is_in_transition(self, t_now: float) -> bool:
        comp = self.overlay._compositor()
        if comp.active_joined_transitions(self.overlay.timeline.clips, self.overlay.timeline.tracks, t_now):
            return True
        out_ids, in_ids = comp.joined_edge_ids(self.overlay.timeline.clips, self.overlay.timeline.tracks)
        for c in self.overlay.timeline.clips:
            if c.media_type in ("video", "image", "text", "shape", "placeholder", "adjustment"):
                if c.start_sec <= t_now <= c.start_sec + c.duration_sec:
                    if comp.transition_progress(c, t_now, out_ids, in_ids)[0] != "None":
                        return True
        return False

    def needs_software_compositor(self, t_now: float) -> bool:
        """Returns True if an active transition or Adjustment Layer requires full software compositing."""
        if self.is_in_transition(t_now):
            return True
        comp = self.overlay._compositor()
        active_layers = comp.active_clips_at(self.overlay.timeline.clips, self.overlay.timeline.tracks, t_now)
        return any(c.media_type == "adjustment" for c in active_layers)

    def needs_overlay_tick(self, t_now: float) -> bool:
        """Returns False when clean MPV OpenGL video is playing with no overlays/gizmos changing,
        avoiding redundant 30Hz translucent QWidget compositing over QOpenGLWidget."""
        if self.overlay.mpv_active_clip_id is None:
            return True
        comp = self.overlay._compositor()
        active_layers = comp.active_clips_at(self.overlay.timeline.clips, self.overlay.timeline.tracks, t_now)
        if not active_layers or active_layers[0].clip_id != self.overlay.mpv_active_clip_id:
            return True
        if len(active_layers) > 1:
            return True
        return False

    def can_use_mpv_for_clip(self, clip) -> bool:
        if not self.mpv_widget.active or clip is None:
            return False
        if clip.media_type != "video" or not clip.filepath:
            return False
        if not self.overlay.color_grading.apply_to_all and has_active_grading(getattr(clip, "color_grading", {}) or {}):
            return False
        if self.overlay.color_grading.apply_to_all:
            gvals = self.overlay.color_grading.get_values()
            if str(gvals.get("lut_path", "") or "") or int(gvals.get("temperature", 0) or 0) != 0:
                return False
        is_pre_rev = bool(getattr(clip, "reversed_filepath", "") and clip.filepath == getattr(clip, "reversed_filepath", ""))
        if (clip.reversed and not is_pre_rev) or getattr(clip, "bones", None) or getattr(clip, "bg_removed", False):
            return False
        if getattr(clip, "chroma_key", {}).get("enabled", False):
            return False
        if any(bool(v) for v in clip.keyframes.values()):
            return False
        if (
            abs(clip.pos_x - 0.5) > 0.005
            or abs(clip.pos_y - 0.5) > 0.005
            or abs(clip.scale - 1.0) > 0.005
            or abs(getattr(clip, "scale_x", 1.0) - 1.0) > 0.005
            or abs(getattr(clip, "scale_y", 1.0) - 1.0) > 0.005
            or abs(clip.rotation) > 0.5
            or clip.opacity < 99.0
        ):
            return False
        if any(float(getattr(clip, k, 0.0)) > 0.001 for k in ("crop_left", "crop_right", "crop_top", "crop_bottom")):
            return False
        if getattr(clip, "blend_mode", "Normal") != "Normal":
            return False
        if any(fx.get("enabled", True) and fx.get("id") not in MPV_NATIVE_FX_IDS for fx in clip.fx_stack):
            return False
        t_now = self.overlay.timeline.playhead_sec
        comp = self.overlay._compositor()
        active_layers = comp.active_clips_at(self.overlay.timeline.clips, self.overlay.timeline.tracks, t_now)
        if not active_layers or active_layers[0].clip_id != clip.clip_id:
            return False
        if any(c.media_type == "adjustment" for c in active_layers):
            return False
        joined_out_ids, joined_in_ids = comp.joined_edge_ids(self.overlay.timeline.clips, self.overlay.timeline.tracks)
        tr_name, tr_p = comp.transition_progress(clip, t_now, joined_out_ids, joined_in_ids)
        if tr_name != "None" and tr_p < 0.999:
            return False
        if clip.track_index in comp.active_joined_transitions(self.overlay.timeline.clips, self.overlay.timeline.tracks, t_now):
            return False
        return True

    def refresh_mpv_vf_only(self, clip):
        """Updates MPV native lavfi filters without re-seeking video or audio."""
        if clip is not None and self.overlay.mpv_active_clip_id == clip.clip_id and self.can_use_mpv_for_clip(clip):
            self.mpv_widget.set_vf_chain(build_mpv_vf_chain(clip.fx_stack))
            self.overlay.update()
            return True
        return False

    def sync_mpv(
        self,
        clip,
        t_now: float,
        playing: bool,
        force: bool = False,
        fast_scrub: bool = False,
        shuttle_rate: float = 1.0,
    ):
        prev_id = self.overlay.mpv_active_clip_id
        if self.can_use_mpv_for_clip(clip):
            self.overlay.mpv_active_clip_id = clip.clip_id
            src_t = clip.source_offset + max(0.0, t_now - clip.start_sec) * max(0.25, clip.speed)
            vf_str = build_mpv_vf_chain(clip.fx_stack)
            play_fp = self.proxy_manager.resolve_for_preview(clip.filepath) if self.proxy_manager else clip.filepath
            eff_speed = max(0.25, min(4.0, float(clip.speed) * max(0.25, float(shuttle_rate))))
            did_seek = self.mpv_widget.load_and_seek(
                play_fp,
                src_t,
                speed=eff_speed,
                volume=clip.volume,
                muted=clip.muted,
                play=playing,
                force=force,
                fast_scrub=fast_scrub,
                vf_chain=vf_str,
            )
            if force or prev_id != clip.clip_id or (did_seek and self.needs_overlay_tick(t_now)):
                self.overlay.update()
        else:
            self.overlay.mpv_active_clip_id = None
            self.mpv_widget.set_paused(True)
            self.overlay.update()

    def apply_color_grading(self, vals: dict):
        self.mpv_widget.apply_color_grading(vals if self.overlay.color_grading.apply_to_all else {})
        # If temperature or LUT toggled MPV eligibility, pause/clear MPV backing cleanly
        if self.overlay.mpv_active_clip_id is not None:
            t_now = self.overlay.timeline.playhead_sec
            cur_clip = next((c for c in self.overlay.timeline.clips if c.clip_id == self.overlay.mpv_active_clip_id), None)
            if cur_clip is None or not self.can_use_mpv_for_clip(cur_clip):
                self.overlay.mpv_active_clip_id = None
                self.mpv_widget.set_paused(True)
        self.overlay.update()

    def update(self):
        super().update()
        self.overlay.update()

    def shutdown(self):
        self.overlay.release_gpu(stop_thread=True)
        self.mpv_widget.shutdown()
