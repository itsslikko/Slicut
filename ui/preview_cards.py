# slicut/ui/preview_cards.py
import math
from PySide6.QtCore import Qt, QPointF, QRectF, QTimer, Signal
from PySide6.QtGui import (
    QBrush, QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QComboBox, QGridLayout, QHBoxLayout, QLineEdit, QScrollArea, QVBoxLayout, QWidget,
)


class AnimatedThumbCard(QWidget):
    """Visual card that animates a true mini preview of every FX and Transition on hover."""
    clicked = Signal(dict)

    def __init__(self, item_data: dict, mode: str = "fx", parent=None):
        super().__init__(parent)
        self.item_data = item_data
        self.mode = mode  # "fx" or "transition"
        self._hovered = False
        self._phase = 0.42
        self._timer = QTimer(self)
        self._timer.setInterval(30)
        self._timer.timeout.connect(self._tick)
        self.setFixedHeight(78)
        self.setMinimumWidth(124)
        self.setCursor(Qt.PointingHandCursor)

    def enterEvent(self, event):
        self._hovered = True
        self._phase = 0.0
        self._timer.start()
        self.update()

    def leaveEvent(self, event):
        self._hovered = False
        self._timer.stop()
        self._phase = 0.42
        self.update()

    def _tick(self):
        self._phase = (self._phase + 0.032) % 1.0
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self.item_data)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        rect = QRectF(1, 1, self.width() - 2, self.height() - 2)
        border_col = QColor("#E53935") if self._hovered else QColor("#2C303A")
        p.setBrush(QBrush(QColor("#16181D")))
        p.setPen(QPen(border_col, 1.5 if self._hovered else 1.0))
        p.drawRoundedRect(rect, 6, 6)

        thumb = QRectF(6, 5, self.width() - 12, 46)
        p.save()
        clip_path = QPainterPath()
        clip_path.addRoundedRect(thumb, 4, 4)
        p.setClipPath(clip_path)

        if self.mode == "fx":
            self._paint_fx_thumb(p, thumb)
        else:
            self._paint_transition_thumb(p, thumb)

        p.restore()

        p.setPen(QColor("#ECEEF2"))
        p.setFont(QFont("Inter", 9, QFont.Medium))
        lbl_rect = QRectF(5, 54, self.width() - 10, 20)
        p.drawText(lbl_rect, Qt.AlignCenter, self.item_data["name"][:21])

    def _draw_mini_scene(self, p: QPainter, r: QRectF, sun_col: QColor, hill_col: QColor, sky_top: QColor, sky_bot: QColor):
        grad = QLinearGradient(r.topLeft(), r.bottomLeft())
        grad.setColorAt(0.0, sky_top)
        grad.setColorAt(1.0, sky_bot)
        p.fillRect(r, grad)
        cx, cy = r.center().x(), r.center().y()
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(sun_col))
        p.drawEllipse(QPointF(cx - 22, cy - 8), 6.5, 6.5)
        p.setBrush(QBrush(hill_col))
        path = QPainterPath()
        path.moveTo(r.left() + 4, r.bottom())
        path.lineTo(cx - 4, r.top() + 14)
        path.lineTo(cx + 18, r.bottom())
        path.closeSubpath()
        p.drawPath(path)
        path2 = QPainterPath()
        path2.moveTo(cx + 2, r.bottom())
        path2.lineTo(cx + 22, r.top() + 20)
        path2.lineTo(r.right() - 4, r.bottom())
        path2.closeSubpath()
        p.setBrush(QBrush(hill_col.darker(120)))
        p.drawPath(path2)

    def _paint_fx_thumb(self, p: QPainter, r: QRectF):
        fid = self.item_data["id"]
        acc = QColor(self.item_data.get("accent", "#E53935"))
        t = self._phase
        cx, cy = r.center().x(), r.center().y()

        # Color palettes per FX type
        sky_top, sky_bot = QColor("#20242E"), QColor("#353B48")
        sun_col, hill_col = acc, QColor("#D5D9E2")

        if fid in ("bw", "noir_contrast"):
            sky_top = QColor("#111111" if fid == "noir_contrast" else "#2A2A2A")
            sky_bot = QColor("#444444" if fid == "noir_contrast" else "#5A5A5A")
            sun_col, hill_col = QColor("#FFFFFF"), QColor("#BDBDBD")
        elif fid == "sepia":
            sky_top, sky_bot = QColor("#3E2C1E"), QColor("#7A5C40")
            sun_col, hill_col = QColor("#E8C391"), QColor("#B89368")
        elif fid == "vintage_90s":
            sky_top, sky_bot = QColor("#3D2B1F"), QColor("#6E4E37")
            sun_col, hill_col = QColor("#F59E0B"), QColor("#D6C2A3")
        elif fid == "cyber_neon":
            sky_top, sky_bot = QColor("#12090B"), QColor("#4A0E17")
            sun_col, hill_col = QColor("#FF1E1E"), QColor("#FF6B6B")
        elif fid == "warm_sunset":
            sky_top, sky_bot = QColor("#4A1D12"), QColor("#C2410C")
            sun_col, hill_col = QColor("#FDE047"), QColor("#FDBA74")
        elif fid == "cold_steel":
            sky_top, sky_bot = QColor("#1B2026"), QColor("#47515C")
            sun_col, hill_col = QColor("#CBD5E1"), QColor("#94A3B8")
        elif fid == "invert_colors":
            sky_top, sky_bot = QColor("#E5E7EB"), QColor("#9CA3AF")
            sun_col, hill_col = QColor("#111827"), QColor("#1F2937")
        elif fid == "posterize":
            sky_top, sky_bot = QColor("#1F2937"), QColor("#DC2626")
            sun_col, hill_col = QColor("#FACC15"), QColor("#F8FAFC")
        elif fid == "solarize":
            sky_top, sky_bot = QColor("#111111"), QColor("#B91C1C")
            sun_col, hill_col = QColor("#FFFFFF"), QColor("#F59E0B")

        p.save()
        # Framing masks
        if fid == "circle_mask":
            path = QPainterPath()
            rad = min(r.width(), r.height()) * (0.36 + 0.08 * math.sin(t * math.pi * 2))
            path.addEllipse(r.center(), rad, rad)
            p.fillRect(r, QColor("#090A0D"))
            p.setClipPath(path)
        elif fid == "rounded_mask":
            path = QPainterPath()
            path.addRoundedRect(r.adjusted(8, 5, -8, -5), 10, 10)
            p.fillRect(r, QColor("#090A0D"))
            p.setClipPath(path)
        elif fid == "split_left":
            p.fillRect(r, QColor("#090A0D"))
            p.setClipRect(QRectF(r.x(), r.y(), r.width() * 0.5, r.height()))

        # Motion & transform FX
        if fid == "slow_zoom":
            sc = 1.0 + t * 0.5
            p.translate(cx, cy); p.scale(sc, sc); p.translate(-cx, -cy)
        elif fid == "slow_zoom_out":
            sc = 1.5 - t * 0.5
            p.translate(cx, cy); p.scale(sc, sc); p.translate(-cx, -cy)
        elif fid == "camera_shake":
            p.translate(math.sin(t * 26.0) * 3.5, math.cos(t * 31.0) * 2.5)
        elif fid == "impact_shake":
            p.translate(math.sin(t * 55.0) * 6.0, math.cos(t * 49.0) * 4.5)
        elif fid == "pan_left":
            p.translate(-t * 18.0 + 9.0, 0)
        elif fid == "pan_right":
            p.translate(t * 18.0 - 9.0, 0)
        elif fid == "orbit_drift":
            p.translate(math.sin(t * math.pi * 2) * 8.0, math.cos(t * math.pi * 2) * 4.0)
        elif fid == "heartbeat_pulse":
            sc = 1.0 + abs(math.sin(t * math.pi * 4)) * 0.25
            p.translate(cx, cy); p.scale(sc, sc); p.translate(-cx, -cy)
        elif fid == "rotate_spin":
            p.translate(cx, cy); p.rotate(t * 360.0); p.translate(-cx, -cy)
        elif fid == "mirror_h":
            p.translate(cx, cy); p.scale(-1.0, 1.0); p.translate(-cx, -cy)
        elif fid == "mirror_v":
            p.translate(cx, cy); p.scale(1.0, -1.0); p.translate(-cx, -cy)
        elif fid == "fisheye" or fid == "pinch_bulge":
            sc = 1.0 + 0.3 * math.sin(t * math.pi * 2)
            p.translate(cx, cy); p.scale(sc, 1.0 / max(0.7, sc)); p.translate(-cx, -cy)
        elif fid == "wave_ripple":
            p.translate(math.sin(t * math.pi * 4) * 5.0, 0)

        self._draw_mini_scene(p, r, sun_col, hill_col, sky_top, sky_bot)

        # Post-overlays per FX
        if fid == "kaleidoscope":
            p.setPen(QPen(QColor("#F59E0B"), 1.5))
            p.drawLine(QPointF(cx, r.top()), QPointF(cx, r.bottom()))
            p.drawLine(QPointF(r.left(), cy), QPointF(r.right(), cy))
        elif fid in ("gaussian_blur", "dream_glow", "bloom_highlight"):
            g = QRadialGradient(r.center(), r.width() * 0.55)
            g.setColorAt(0.0, QColor(255, 255, 230, 95))
            g.setColorAt(1.0, QColor(255, 255, 255, 25))
            p.fillRect(r, g)
        elif fid == "radial_blur":
            p.setPen(QPen(QColor(255, 255, 255, 90), 1))
            for ang in range(0, 360, 30):
                rad = math.radians(ang + t * 40)
                p.drawLine(QPointF(cx + math.cos(rad) * 8, cy + math.sin(rad) * 8),
                           QPointF(cx + math.cos(rad) * 32, cy + math.sin(rad) * 22))
        elif fid == "motion_blur":
            p.setPen(QPen(QColor(255, 255, 255, 80), 2))
            for y in range(int(r.top()) + 8, int(r.bottom()) - 4, 8):
                off = (t * 25.0) % 16
                p.drawLine(int(r.left() + off), y, int(r.left() + off + 28), y)
        elif fid == "tilt_shift":
            p.fillRect(QRectF(r.left(), r.top(), r.width(), 11), QColor(255, 255, 255, 45))
            p.fillRect(QRectF(r.left(), r.bottom() - 11, r.width(), 11), QColor(255, 255, 255, 45))
        elif fid == "sharpen":
            p.setPen(QPen(QColor("#FFFFFF"), 1.6))
            p.drawRect(r.adjusted(14, 10, -14, -10))
        elif fid == "rgb_split":
            shift = 3 + t * 5
            p.setPen(QPen(QColor(255, 40, 40, 180), 2))
            p.drawEllipse(QPointF(cx - 22 + shift, cy - 8), 6.5, 6.5)
            p.setPen(QPen(QColor(40, 220, 160, 180), 2))
            p.drawEllipse(QPointF(cx - 22 - shift, cy - 8), 6.5, 6.5)
        elif fid in ("vhs_scanlines", "crt_tv"):
            p.setPen(QPen(QColor(0, 0, 0, 150), 1))
            for y in range(int(r.top()), int(r.bottom()), 3):
                p.drawLine(int(r.left()), y, int(r.right()), y)
            if fid == "crt_tv":
                p.setPen(QPen(QColor("#10B981"), 2))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(r.adjusted(2, 2, -2, -2), 8, 8)
        elif fid == "glitch_slices":
            for i in range(3):
                gy = r.top() + 6 + i * 13
                gx = math.sin(t * 40 + i * 2) * 10
                p.fillRect(QRectF(r.left() + gx + 10, gy, r.width() * 0.6, 5), QColor(255, 30, 30, 140))
        elif fid == "film_grain":
            p.setPen(QColor(255, 255, 255, 110))
            for i in range(28):
                gx = r.left() + ((i * 37 + int(t * 90)) % max(1, int(r.width())))
                gy = r.top() + ((i * 23 + int(t * 70)) % max(1, int(r.height())))
                p.drawPoint(int(gx), int(gy))
        elif fid == "pixelate":
            for gx in range(int(r.left()), int(r.right()), 9):
                for gy in range(int(r.top()), int(r.bottom()), 9):
                    alpha = 60 if ((gx + gy) // 9) % 2 == 0 else 20
                    p.fillRect(gx, gy, 8, 8, QColor(255, 255, 255, alpha))
        elif fid == "halftone":
            p.setBrush(QBrush(QColor(255, 255, 255, 90)))
            p.setPen(Qt.NoPen)
            for gx in range(int(r.left()) + 5, int(r.right()), 9):
                for gy in range(int(r.top()) + 5, int(r.bottom()), 9):
                    p.drawEllipse(QPointF(gx, gy), 2.2, 2.2)
        elif fid == "strobe_flash":
            if int(t * 10) % 2 == 0:
                p.fillRect(r, QColor(255, 255, 255, 165))
        elif fid == "vignette":
            g = QRadialGradient(r.center(), r.width() * 0.6)
            g.setColorAt(0.35, QColor(0, 0, 0, 0))
            g.setColorAt(1.0, QColor(0, 0, 0, 215))
            p.fillRect(r, g)
        elif fid in ("point_light_2d", "warm_sunbeam", "lens_flare"):
            lx = r.left() + r.width() * (0.25 + 0.5 * t)
            ly = r.center().y()
            g = QRadialGradient(QPointF(lx, ly), 28)
            g.setColorAt(0.0, QColor(251, 191, 36, 220))
            g.setColorAt(1.0, QColor(251, 191, 36, 0))
            p.fillRect(r, g)
            if fid == "lens_flare":
                p.setPen(QPen(QColor(253, 224, 71, 190), 2))
                p.drawLine(QPointF(r.left(), ly), QPointF(r.right(), ly))
        elif fid == "dual_rim_light":
            g = QLinearGradient(r.topLeft(), r.topRight())
            g.setColorAt(0.0, QColor(239, 68, 68, 170))
            g.setColorAt(0.5, QColor(0, 0, 0, 0))
            g.setColorAt(1.0, QColor(245, 158, 11, 170))
            p.fillRect(r, g)
        elif fid == "fog_haze":
            p.fillRect(r, QColor(203, 213, 225, 100))
        elif fid == "light_leak_red":
            g = QLinearGradient(r.topLeft(), r.bottomRight())
            g.setColorAt(0.0, QColor(220, 38, 38, 190))
            g.setColorAt(0.65, QColor(0, 0, 0, 0))
            p.fillRect(r, g)
        elif fid == "chroma_green":
            p.fillRect(r, QColor("#15803D"))
            p.setBrush(QBrush(QColor("#ECEEF2")))
            p.drawEllipse(r.center(), 11, 11)
        elif fid == "chroma_black":
            p.fillRect(r, QColor("#050505"))
            p.setBrush(QBrush(QColor("#E53935")))
            p.drawEllipse(r.center(), 11, 11)
        elif fid == "letterbox":
            p.fillRect(QRectF(r.left(), r.top(), r.width(), 8), QColor("#000000"))
            p.fillRect(QRectF(r.left(), r.bottom() - 8, r.width(), 8), QColor("#000000"))
        elif fid == "pillarbox":
            p.fillRect(QRectF(r.left(), r.top(), 14, r.height()), QColor("#000000"))
            p.fillRect(QRectF(r.right() - 14, r.top(), 14, r.height()), QColor("#000000"))
        elif fid == "beat_flash":
            alpha = int(max(0.0, (1.0 - t * 1.4)) * 225)
            p.fillRect(r, QColor(255, 255, 255, alpha))
        elif fid == "impact_rgb":
            sh = math.sin(t * 48.0) * 5.0
            p.setPen(QPen(QColor(255, 30, 30, 190), 2))
            p.drawRect(r.adjusted(8 + sh, 6, -8 + sh, -6))
            p.setPen(QPen(QColor(30, 230, 170, 190), 2))
            p.drawRect(r.adjusted(8 - sh, 6, -8 - sh, -6))
        elif fid == "hdr_glow":
            g = QRadialGradient(r.center(), r.width() * 0.55)
            g.setColorAt(0.0, QColor(255, 200, 90, 130))
            g.setColorAt(1.0, QColor(229, 57, 53, 35))
            p.fillRect(r, g)
        elif fid == "dir_blur":
            p.setPen(QPen(QColor(255, 255, 255, 110), 2))
            for y in range(int(r.top()) + 6, int(r.bottom()) - 4, 7):
                p.drawLine(int(r.left()), y, int(r.right()), y)
        elif fid == "time_echo":
            p.setOpacity(0.5)
            p.fillRect(r.translated(6 * math.sin(t * 6), 0), QColor(229, 57, 53, 80))
        elif fid == "velocity_vignette":
            g = QRadialGradient(r.center(), r.width() * 0.55)
            g.setColorAt(0.3, QColor(0, 0, 0, 0))
            g.setColorAt(1.0, QColor(120, 10, 10, 215))
            p.fillRect(r, g)
        elif fid == "particle_rain":
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(QColor("#10B981")))
            for i in range(9):
                px = r.left() + ((i * 0.618) % 1.0) * r.width()
                py = r.top() + (((i * 0.37) + t * 1.2) % 1.0) * r.height()
                p.drawRoundedRect(QRectF(px - 4, py - 2.5, 8, 5), 1.5, 1.5)
        elif fid == "drop_shadow":
            p.setPen(QPen(QColor("#E53935"), 3))
            p.setBrush(Qt.NoBrush)
            p.drawRect(r.adjusted(4, 4, -4, -4))
        p.restore()

    def _draw_clip_b(self, p: QPainter, r: QRectF):
        g = QLinearGradient(r.topLeft(), r.bottomRight())
        g.setColorAt(0.0, QColor("#E53935"))
        g.setColorAt(1.0, QColor("#991B1B"))
        p.fillRect(r, g)
        p.setPen(QColor(255, 255, 255, 190))
        p.setFont(QFont("Inter", 10, QFont.Bold))
        p.drawText(r, Qt.AlignCenter, "B")

    def _paint_transition_thumb(self, p: QPainter, r: QRectF):
        kind = self.item_data["kind"]
        t = self._phase

        # Base Clip A
        p.fillRect(r, QColor("#222630"))
        p.setPen(QColor("#8A909E"))
        p.setFont(QFont("Inter", 10, QFont.Bold))
        p.drawText(r, Qt.AlignCenter, "A")

        p.save()
        if kind == "fade":
            p.setOpacity(t)
            self._draw_clip_b(p, r)
        elif kind == "fadeblack":
            if t < 0.5:
                p.fillRect(r, QColor(0, 0, 0, int((t * 2.0) * 255)))
            else:
                p.fillRect(r, QColor("#000000"))
                p.setOpacity((t - 0.5) * 2.0)
                self._draw_clip_b(p, r)
        elif kind == "fadewhite":
            if t < 0.5:
                p.fillRect(r, QColor(255, 255, 255, int((t * 2.0) * 245)))
            else:
                self._draw_clip_b(p, r)
                p.fillRect(r, QColor(255, 255, 255, int((1.0 - (t - 0.5) * 2.0) * 245)))
        elif kind == "fadegrays":
            p.fillRect(r, QColor(120, 120, 120, int(math.sin(t * math.pi) * 200)))
            p.setOpacity(t)
            self._draw_clip_b(p, r)
        elif kind == "distance":
            p.setOpacity(t)
            self._draw_clip_b(p, r)
            p.setPen(QPen(QColor("#FFFFFF"), 1.5))
            p.drawRect(r.adjusted(4 * (1 - t), 4 * (1 - t), -4 * (1 - t), -4 * (1 - t)))
        elif kind == "glowfade":
            p.setOpacity(t)
            self._draw_clip_b(p, r)
            p.fillRect(r, QColor(255, 210, 120, int(math.sin(t * math.pi) * 140)))
        elif kind == "pixelize":
            cols, rows = 8, 4
            cw, ch = r.width() / cols, r.height() / rows
            for ix in range(cols):
                for iy in range(rows):
                    thresh = ((ix * 3 + iy * 5) % (cols * rows)) / float(cols * rows)
                    if t > thresh:
                        p.fillRect(QRectF(r.x() + ix * cw, r.y() + iy * ch, cw - 0.5, ch - 0.5), QColor("#E53935"))
        elif kind in ("wipeleft", "smoothleft", "revealleft"):
            p.setClipRect(QRectF(r.x(), r.y(), r.width() * t, r.height()))
            self._draw_clip_b(p, r)
        elif kind in ("wiperight", "smoothright", "revealright"):
            w = r.width() * t
            p.setClipRect(QRectF(r.right() - w, r.y(), w, r.height()))
            self._draw_clip_b(p, r)
        elif kind in ("wipeup", "smoothup", "revealup"):
            h = r.height() * t
            p.setClipRect(QRectF(r.x(), r.bottom() - h, r.width(), h))
            self._draw_clip_b(p, r)
        elif kind in ("wipedown", "smoothdown", "revealdown"):
            p.setClipRect(QRectF(r.x(), r.y(), r.width(), r.height() * t))
            self._draw_clip_b(p, r)
        elif kind in ("wipetl", "diagtl"):
            p.setClipRect(QRectF(r.x(), r.y(), r.width() * t, r.height() * t))
            self._draw_clip_b(p, r)
        elif kind in ("wipetr", "diagtr"):
            w = r.width() * t
            p.setClipRect(QRectF(r.right() - w, r.y(), w, r.height() * t))
            self._draw_clip_b(p, r)
        elif kind in ("wipebl", "diagbl"):
            h = r.height() * t
            p.setClipRect(QRectF(r.x(), r.bottom() - h, r.width() * t, h))
            self._draw_clip_b(p, r)
        elif kind in ("wipebr", "diagbr"):
            w, h = r.width() * t, r.height() * t
            p.setClipRect(QRectF(r.right() - w, r.bottom() - h, w, h))
            self._draw_clip_b(p, r)
        elif kind == "horzopen":
            w = r.width() * t
            p.setClipRect(QRectF(r.center().x() - w / 2, r.y(), w, r.height()))
            self._draw_clip_b(p, r)
        elif kind == "vertopen":
            h = r.height() * t
            p.setClipRect(QRectF(r.x(), r.center().y() - h / 2, r.width(), h))
            self._draw_clip_b(p, r)
        elif "slide" in kind or "cover" in kind:
            dx = r.width() * (1.0 - t) if "left" in kind else (-r.width() * (1.0 - t) if "right" in kind else 0)
            dy = r.height() * (1.0 - t) if "up" in kind else (-r.height() * (1.0 - t) if "down" in kind else 0)
            self._draw_clip_b(p, r.translated(dx, dy))
        elif kind in ("circleopen", "circlecrop"):
            path = QPainterPath()
            rad = math.hypot(r.width(), r.height()) * 0.55 * t
            path.addEllipse(r.center(), rad, rad)
            p.setClipPath(path)
            self._draw_clip_b(p, r)
        elif kind == "circleclose":
            self._draw_clip_b(p, r)
            path = QPainterPath()
            rad = math.hypot(r.width(), r.height()) * 0.55 * (1.0 - t)
            path.addEllipse(r.center(), rad, rad)
            p.setClipPath(path)
            p.fillRect(r, QColor("#222630"))
        elif kind == "rectcrop":
            w, h = r.width() * t, r.height() * t
            p.setClipRect(QRectF(r.center().x() - w / 2, r.center().y() - h / 2, w, h))
            self._draw_clip_b(p, r)
        elif kind == "radial":
            path = QPainterPath()
            path.moveTo(r.center())
            m = max(r.width(), r.height())
            path.arcTo(QRectF(r.center().x() - m, r.center().y() - m, m * 2, m * 2), 90, -360.0 * t)
            path.closeSubpath()
            p.setClipPath(path)
            self._draw_clip_b(p, r)
        elif kind in ("hlslice", "hrslice"):
            bands = 5
            bh = r.height() / bands
            for i in range(bands):
                off = max(0.0, min(1.0, t * 1.4 - i * 0.1))
                bw = r.width() * off
                bx = r.x() if kind == "hlslice" else r.right() - bw
                p.fillRect(QRectF(bx, r.y() + i * bh, bw, bh - 1), QColor("#E53935"))
        elif kind in ("vuslice", "vdslice"):
            bands = 6
            bw = r.width() / bands
            for i in range(bands):
                off = max(0.0, min(1.0, t * 1.4 - i * 0.08))
                bh = r.height() * off
                by = r.y() if kind == "vdslice" else r.bottom() - bh
                p.fillRect(QRectF(r.x() + i * bw, by, bw - 1, bh), QColor("#E53935"))
        elif kind == "squeezeh":
            w = max(2.0, r.width() * t)
            self._draw_clip_b(p, QRectF(r.center().x() - w / 2, r.y(), w, r.height()))
        elif kind == "squeezev":
            h = max(2.0, r.height() * t)
            self._draw_clip_b(p, QRectF(r.x(), r.center().y() - h / 2, r.width(), h))
        elif kind == "zoomin":
            sc = 0.2 + 0.8 * t
            w, h = r.width() * sc, r.height() * sc
            self._draw_clip_b(p, QRectF(r.center().x() - w / 2, r.center().y() - h / 2, w, h))
        elif kind == "zoomout":
            sc = 1.6 - 0.6 * t
            w, h = r.width() * sc, r.height() * sc
            self._draw_clip_b(p, QRectF(r.center().x() - w / 2, r.center().y() - h / 2, w, h))
        elif kind == "hblur":
            dx = (1.0 - t) * r.width()
            self._draw_clip_b(p, r.translated(dx, 0))
            p.setPen(QPen(QColor(255, 255, 255, 130), 2))
            for y in range(int(r.top()) + 8, int(r.bottom()) - 4, 9):
                p.drawLine(int(r.left() + dx * 0.4), y, int(r.right()), y)
        elif kind in ("whipleft", "whipright", "whipup", "whipdown"):
            dx = r.width() * (1.0 - t) if kind == "whipleft" else (-r.width() * (1.0 - t) if kind == "whipright" else 0)
            dy = r.height() * (1.0 - t) if kind == "whipup" else (-r.height() * (1.0 - t) if kind == "whipdown" else 0)
            self._draw_clip_b(p, r.translated(dx, dy))
            p.setPen(QPen(QColor(255, 255, 255, 140), 2))
            p.drawLine(QPointF(r.left(), r.center().y()), QPointF(r.right(), r.center().y()))
        elif kind == "zoomblur":
            sc = 0.25 + 0.75 * t
            w, h = r.width() * sc, r.height() * sc
            self._draw_clip_b(p, QRectF(r.center().x() - w / 2, r.center().y() - h / 2, w, h))
            p.fillRect(r, QColor(255, 255, 255, int(math.sin(t * math.pi) * 110)))
        elif kind == "flashcut":
            if t < 0.35:
                p.fillRect(r, QColor(255, 255, 255, 235))
            else:
                self._draw_clip_b(p, r)
                p.fillRect(r, QColor(255, 255, 255, int(max(0, 1.0 - (t - 0.35) * 2.0) * 200)))
        elif kind == "luma_wipe":
            w = r.width() * t
            p.setClipRect(QRectF(r.x(), r.y(), w, r.height()))
            self._draw_clip_b(p, r)
            p.setPen(QPen(QColor("#F59E0B"), 2))
            p.drawLine(QPointF(r.x() + w, r.top()), QPointF(r.x() + w, r.bottom()))
        elif kind == "glitch":
            for i in range(4):
                sh = r.height() / 4.0
                jx = math.sin(t * 45 + i * 3) * (1.0 - t) * 14
                if t > i * 0.18:
                    p.fillRect(QRectF(r.x() + jx, r.y() + i * sh, r.width(), sh - 1), QColor("#E53935"))
        else:
            p.setOpacity(t)
            self._draw_clip_b(p, r)
        p.restore()


class SearchableCardLibrary(QWidget):
    item_clicked = Signal(dict)

    def __init__(self, catalog: list[dict], categories: list[str], mode: str, hint: str = "", parent=None):
        super().__init__(parent)
        self.catalog = catalog
        self.mode = mode
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(6)

        filter_row = QHBoxLayout()
        filter_row.setContentsMargins(0, 0, 0, 0)
        filter_row.setSpacing(6)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(f"Search ({len(catalog)})...")
        self.search_edit.textChanged.connect(self._rebuild)

        self.cat_combo = QComboBox()
        self.cat_combo.addItems(categories)
        self.cat_combo.setMinimumWidth(86)
        self.cat_combo.setMaximumWidth(120)
        self.cat_combo.currentTextChanged.connect(self._rebuild)

        filter_row.addWidget(self.search_edit, 1)
        filter_row.addWidget(self.cat_combo)
        lay.addLayout(filter_row)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.grid_host = QWidget()
        self.grid = QGridLayout(self.grid_host)
        self.grid.setContentsMargins(2, 2, 2, 2)
        self.grid.setSpacing(6)
        self.scroll.setWidget(self.grid_host)
        lay.addWidget(self.scroll, 1)

        self._rebuild()

    def update_catalog(self, catalog: list[dict], categories: list[str] | None = None):
        self.catalog = list(catalog)
        self.search_edit.setPlaceholderText(f'Search ({len(self.catalog)})...')
        if categories is not None:
            cur = self.cat_combo.currentText()
            self.cat_combo.blockSignals(True)
            self.cat_combo.clear()
            self.cat_combo.addItems(categories)
            idx = self.cat_combo.findText(cur)
            self.cat_combo.setCurrentIndex(idx if idx >= 0 else 0)
            self.cat_combo.blockSignals(False)
        self._rebuild()

    def _rebuild(self):
        while self.grid.count():
            it = self.grid.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

        q = self.search_edit.text().strip().lower()
        cat = self.cat_combo.currentText()
        filtered = [
            item for item in self.catalog
            if (cat == "All" or item["category"] == cat)
            and (not q or q in item["name"].lower() or q in item["category"].lower())
        ]

        for idx, item in enumerate(filtered):
            card = AnimatedThumbCard(item, self.mode)
            card.clicked.connect(self.item_clicked.emit)
            self.grid.addWidget(card, idx // 2, idx % 2)
        self.grid.setRowStretch((len(filtered) // 2) + 1, 1)
