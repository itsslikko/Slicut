# slicut/motion_graphics.py
import math
from PySide6.QtCore import Qt, QPointF, QRectF
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPainterPath, QPen

MOGRAPH_TEMPLATES = [
    ("sliding_lower_third", "Sliding Lower Third", "MAIN TITLE", "Subtitle description here", "#E53935", "#14161B"),
    ("line_reveal_title", "Line Reveal Title", "CHAPTER ONE", "Section overview", "#E53935", "#14161B"),
    ("callout_tag", "Callout Spec Tag", "FEATURE CALLOUT", "Key detail", "#F59E0B", "#14161B"),
    ("progress_bar", "Animated Stat Bar", "PROGRESS", "85", "#E53935", "#1C1F26"),
    ("popup_banner", "Pop-Up Info Card", "HIGHLIGHT", "Tap to explore", "#E53935", "#14161B"),
    ("flying_char_intro", "Flying-Line Character Intro", "CHARACTER NAME", "Power: 9000 | Speed: S+ | Rank: #1", "#E53935", "#111215"),
    ("subscribe_pill", "Subscribe / Follow Pill", "SUBSCRIBE", "@ItsSlikko", "#FF1E1E", "#14161B"),
    ("audio_beat_bar", "Audio Beat Visualizer", "NOW PLAYING", "Phonk Beat", "#E53935", "#111215"),
    ("countdown_timer", "Animated Countdown", "5", "GET READY", "#F59E0B", "#14161B"),
    ("focus_callout", "Red-Box Focus Callout", "LOOK HERE", "Key Detail", "#FF1E1E", "#111215"),
]


def _ease_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1.0 - (1.0 - t) ** 3


def _ease_out_back(t: float) -> float:
    t = max(0.0, min(1.0, t))
    c1 = 1.70158
    c3 = c1 + 1.0
    return 1.0 + c3 * ((t - 1.0) ** 3) + c1 * ((t - 1.0) ** 2)


def draw_motion_graphic(painter: QPainter, stage: QRectF, clip, local_t: float):
    """Renders any procedural animated motion graphics template at local_t."""
    tpl = getattr(clip, "mograph_template", "sliding_lower_third")
    title = getattr(clip, "text_content", "MAIN TITLE")
    subtitle = getattr(clip, "mograph_subtitle", "Subtitle")
    accent = QColor(getattr(clip, "stroke_color", "#E53935"))
    bg = QColor(getattr(clip, "bg_color", "#14161B") if getattr(clip, "bg_color", "none") != "none" else "#14161B")
    text_col = QColor(getattr(clip, "fill_color", "#FFFFFF"))
    anim_speed = max(0.3, min(3.0, float(getattr(clip, "mograph_speed", 1.0))))
    dur = max(0.5, float(clip.duration_sec))

    # Enter & Exit normalized progress
    enter_dur = min(0.75 / anim_speed, dur * 0.4)
    exit_dur = min(0.55 / anim_speed, dur * 0.3)
    p_in = _ease_out_cubic(local_t / max(0.05, enter_dur))
    rem = dur - local_t
    p_out = _ease_out_cubic(rem / max(0.05, exit_dur)) if rem < exit_dur else 1.0
    p = min(p_in, p_out)

    s = stage.height() / 540.0
    painter.save()

    if tpl == "sliding_lower_third":
        bx = stage.x() + 36 * s
        by = stage.bottom() - 108 * s
        bw = 340 * s
        bh = 68 * s
        # Accent vertical bar shoots in first
        bar_h = bh * min(1.0, p * 1.6)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(accent))
        painter.drawRoundedRect(QRectF(bx, by + (bh - bar_h) / 2.0, 6 * s, bar_h), 3 * s, 3 * s)

        # Panel reveals right of bar
        rev = max(0.0, min(1.0, (p - 0.15) / 0.85))
        panel = QRectF(bx + 10 * s, by, bw * rev, bh)
        painter.setClipRect(panel)
        bg_c = QColor(bg)
        bg_c.setAlpha(220)
        painter.setBrush(QBrush(bg_c))
        painter.drawRoundedRect(QRectF(bx + 10 * s, by, bw, bh), 6 * s, 6 * s)

        painter.setPen(text_col)
        painter.setFont(QFont("Inter", max(10, int(19 * s)), QFont.Bold))
        painter.drawText(QRectF(bx + 22 * s, by + 8 * s, bw - 24 * s, 30 * s), Qt.AlignVCenter | Qt.AlignLeft, title)
        painter.setPen(QColor("#B0B6C3"))
        painter.setFont(QFont("Inter", max(9, int(12 * s))))
        painter.drawText(QRectF(bx + 22 * s, by + 36 * s, bw - 24 * s, 24 * s), Qt.AlignVCenter | Qt.AlignLeft, subtitle)

    elif tpl == "line_reveal_title":
        cx, cy = stage.center().x(), stage.center().y()
        line_w = 340 * s * min(1.0, p * 1.4)
        painter.setPen(QPen(accent, max(2.0, 3.5 * s)))
        painter.drawLine(QPointF(cx - line_w / 2.0, cy), QPointF(cx + line_w / 2.0, cy))

        rev = max(0.0, min(1.0, (p - 0.2) / 0.8))
        # Upper title slides up out of center mask
        painter.save()
        painter.setClipRect(QRectF(cx - 260 * s, cy - 70 * s, 520 * s, 66 * s))
        y_off = (1.0 - rev) * 52 * s
        painter.setPen(text_col)
        painter.setFont(QFont("Inter", max(12, int(30 * s)), QFont.Bold))
        painter.drawText(QRectF(cx - 250 * s, cy - 58 * s + y_off, 500 * s, 50 * s), Qt.AlignCenter, title)
        painter.restore()

        # Lower subtitle slides down out of center mask
        painter.save()
        painter.setClipRect(QRectF(cx - 260 * s, cy + 4 * s, 520 * s, 46 * s))
        y_off2 = -(1.0 - rev) * 38 * s
        painter.setPen(QColor("#CBD5E1"))
        painter.setFont(QFont("Inter", max(9, int(14 * s)), QFont.Medium))
        painter.drawText(QRectF(cx - 250 * s, cy + 8 * s + y_off2, 500 * s, 32 * s), Qt.AlignCenter, subtitle)
        painter.restore()

    elif tpl == "callout_tag":
        ax = stage.x() + stage.width() * clip.pos_x
        ay = stage.y() + stage.height() * clip.pos_y
        # Pulsing target ring
        pulse = 1.0 + 0.25 * math.sin(local_t * 6.0)
        painter.setPen(QPen(accent, 2.2 * s))
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(QPointF(ax, ay), 9 * s * pulse * p, 9 * s * pulse * p)
        painter.setBrush(QBrush(accent))
        painter.drawEllipse(QPointF(ax, ay), 4.5 * s * p, 4.5 * s * p)

        # Leader line elbow
        l1 = min(1.0, p * 1.6)
        p_mid = QPointF(ax + 48 * s * l1, ay - 48 * s * l1)
        painter.setPen(QPen(QColor("#FFFFFF"), 2.0 * s))
        painter.drawLine(QPointF(ax, ay), p_mid)
        if p > 0.35:
            l2 = min(1.0, (p - 0.35) / 0.65)
            p_end = QPointF(p_mid.x() + 140 * s * l2, p_mid.y())
            painter.drawLine(p_mid, p_end)
            box = QRectF(p_mid.x() + 6 * s, p_mid.y() - 44 * s, 180 * s * l2, 40 * s)
            painter.setClipRect(box)
            bg_c = QColor(bg)
            bg_c.setAlpha(215)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(bg_c))
            painter.drawRoundedRect(QRectF(p_mid.x() + 6 * s, p_mid.y() - 44 * s, 180 * s, 40 * s), 5 * s, 5 * s)
            painter.setPen(text_col)
            painter.setFont(QFont("Inter", max(9, int(13 * s)), QFont.Bold))
            painter.drawText(QRectF(p_mid.x() + 14 * s, p_mid.y() - 42 * s, 166 * s, 22 * s), Qt.AlignVCenter, title)
            painter.setPen(accent)
            painter.setFont(QFont("Inter", max(8, int(10 * s))))
            painter.drawText(QRectF(p_mid.x() + 14 * s, p_mid.y() - 22 * s, 166 * s, 18 * s), Qt.AlignVCenter, subtitle)

    elif tpl == "progress_bar":
        try:
            target_pct = max(0.0, min(100.0, float("".join(ch for ch in subtitle if ch.isdigit() or ch == ".") or "85")))
        except Exception:
            target_pct = 85.0
        cur_pct = target_pct * p
        bw = 360 * s
        bh = 58 * s
        bx = stage.x() + stage.width() * clip.pos_x - bw / 2.0
        by = stage.y() + stage.height() * clip.pos_y - bh / 2.0
        bg_c = QColor(bg)
        bg_c.setAlpha(225)
        painter.setPen(QPen(QColor("#2F3440"), 1.2 * s))
        painter.setBrush(QBrush(bg_c))
        painter.drawRoundedRect(QRectF(bx, by, bw, bh), 8 * s, 8 * s)

        painter.setPen(text_col)
        painter.setFont(QFont("Inter", max(10, int(13 * s)), QFont.Bold))
        painter.drawText(QRectF(bx + 14 * s, by + 6 * s, bw - 80 * s, 22 * s), Qt.AlignVCenter, title)
        painter.setPen(accent)
        painter.drawText(QRectF(bx + bw - 74 * s, by + 6 * s, 60 * s, 22 * s), Qt.AlignVCenter | Qt.AlignRight, f"{int(round(cur_pct))}%")

        track = QRectF(bx + 14 * s, by + 34 * s, bw - 28 * s, 12 * s)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(QColor("#2A2E38")))
        painter.drawRoundedRect(track, 6 * s, 6 * s)
        fill_w = track.width() * (cur_pct / 100.0)
        painter.setBrush(QBrush(accent))
        painter.drawRoundedRect(QRectF(track.x(), track.y(), fill_w, track.height()), 6 * s, 6 * s)

    elif tpl == "flying_char_intro":
        # Flying angled accent line + character name + side stat callouts
        cx = stage.x() + stage.width() * clip.pos_x
        cy = stage.y() + stage.height() * clip.pos_y
        l_prog = min(1.0, p * 1.45)
        start_pt = QPointF(cx - 210 * s, cy + 70 * s)
        mid_pt = QPointF(cx - 210 * s + 130 * s * l_prog, cy + 70 * s - 130 * s * l_prog)
        painter.setPen(QPen(accent, max(2.5, 4.0 * s), Qt.SolidLine, Qt.RoundCap))
        painter.drawLine(start_pt, mid_pt)
        if p > 0.3:
            h_prog = min(1.0, (p - 0.3) / 0.7)
            end_pt = QPointF(mid_pt.x() + 260 * s * h_prog, mid_pt.y())
            painter.drawLine(mid_pt, end_pt)
            painter.setPen(text_col)
            painter.setFont(QFont("Inter", max(12, int(24 * s)), QFont.Black))
            painter.drawText(QRectF(mid_pt.x() + 6 * s, mid_pt.y() - 36 * s, 280 * s * h_prog, 32 * s), Qt.AlignVCenter | Qt.AlignLeft, title)
            stats = [seg.strip() for seg in subtitle.split("|") if seg.strip()]
            for idx, st in enumerate(stats[:4]):
                sp_item = max(0.0, min(1.0, (p - 0.4 - idx * 0.08) / 0.5))
                if sp_item <= 0.01:
                    continue
                bx = mid_pt.x() + 10 * s + (1.0 - sp_item) * 40 * s
                by = mid_pt.y() + 10 * s + idx * 28 * s
                bg_c = QColor(bg)
                bg_c.setAlpha(int(215 * sp_item))
                painter.setPen(Qt.NoPen)
                painter.setBrush(QBrush(bg_c))
                painter.drawRoundedRect(QRectF(bx, by, 230 * s, 23 * s), 4 * s, 4 * s)
                painter.setBrush(QBrush(accent))
                painter.drawRect(QRectF(bx, by, 4 * s, 23 * s))
                tc = QColor(text_col)
                tc.setAlpha(int(255 * sp_item))
                painter.setPen(tc)
                painter.setFont(QFont("Inter", max(8, int(11 * s)), QFont.Bold))
                painter.drawText(QRectF(bx + 10 * s, by, 214 * s, 23 * s), Qt.AlignVCenter | Qt.AlignLeft, st)

    elif tpl == "subscribe_pill":
        pb = _ease_out_back(min(1.0, local_t / max(0.05, enter_dur))) * p_out
        cx = stage.x() + stage.width() * clip.pos_x
        cy = stage.y() + stage.height() * clip.pos_y
        bw, bh = 250 * s, 52 * s
        painter.translate(cx, cy)
        painter.scale(max(0.01, pb), max(0.01, pb))
        bg_c = QColor(bg)
        bg_c.setAlpha(235)
        painter.setPen(QPen(accent, 2.0 * s))
        painter.setBrush(QBrush(bg_c))
        painter.drawRoundedRect(QRectF(-bw / 2.0, -bh / 2.0, bw, bh), bh / 2.0, bh / 2.0)
        # Red subscribe badge on left
        pulse = 1.0 + 0.06 * math.sin(local_t * 8.0)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(accent))
        painter.drawRoundedRect(QRectF(-bw / 2.0 + 6 * s, -bh / 2.0 + 6 * s, 112 * s * pulse, bh - 12 * s), (bh - 12 * s) / 2.0, (bh - 12 * s) / 2.0)
        painter.setPen(QColor("#FFFFFF"))
        painter.setFont(QFont("Inter", max(9, int(13 * s)), QFont.Bold))
        painter.drawText(QRectF(-bw / 2.0 + 6 * s, -bh / 2.0 + 6 * s, 112 * s, bh - 12 * s), Qt.AlignCenter, title)
        painter.setPen(text_col)
        painter.setFont(QFont("Inter", max(9, int(12 * s)), QFont.Bold))
        painter.drawText(QRectF(-bw / 2.0 + 124 * s, -bh / 2.0, bw - 134 * s, bh), Qt.AlignVCenter | Qt.AlignLeft, subtitle)

    elif tpl == "audio_beat_bar":
        cx = stage.x() + stage.width() * clip.pos_x
        cy = stage.y() + stage.height() * clip.pos_y
        bars = 18
        total_w = 290 * s
        bar_w = (total_w / bars) * 0.62
        gap = total_w / bars
        max_h = 56 * s * p
        x0 = cx - total_w / 2.0
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(accent))
        for i in range(bars):
            amp = 0.22 + 0.78 * abs(math.sin(local_t * (5.5 + (i % 5) * 1.1) + i * 0.7))
            bh = max(4.0, max_h * amp)
            painter.drawRoundedRect(QRectF(x0 + i * gap, cy - bh / 2.0, bar_w, bh), 3 * s, 3 * s)
        painter.setPen(text_col)
        painter.setFont(QFont("Inter", max(9, int(11 * s)), QFont.Bold))
        painter.drawText(QRectF(x0, cy + max_h * 0.55 + 4 * s, total_w, 22 * s), Qt.AlignCenter, f"{title}  •  {subtitle}")

    elif tpl == "countdown_timer":
        try:
            start_n = max(1, int(float("".join(ch for ch in title if ch.isdigit()) or "5")))
        except Exception:
            start_n = 5
        rem_n = max(0, int(math.ceil(start_n - local_t * anim_speed)))
        frac = (local_t * anim_speed) % 1.0
        cx = stage.x() + stage.width() * clip.pos_x
        cy = stage.y() + stage.height() * clip.pos_y
        rad = 64 * s * p
        painter.setPen(QPen(QColor("#2A2E38"), 6 * s))
        painter.setBrush(QBrush(QColor(bg.red(), bg.green(), bg.blue(), 210)))
        painter.drawEllipse(QPointF(cx, cy), rad, rad)
        painter.setPen(QPen(accent, 6 * s, Qt.SolidLine, Qt.RoundCap))
        painter.drawArc(QRectF(cx - rad, cy - rad, rad * 2, rad * 2), 90 * 16, int(-360 * 16 * (1.0 - frac)))
        painter.setPen(text_col)
        painter.setFont(QFont("Inter", max(14, int(40 * s)), QFont.Black))
        painter.drawText(QRectF(cx - rad, cy - rad, rad * 2, rad * 2), Qt.AlignCenter, str(rem_n))
        painter.setPen(accent)
        painter.setFont(QFont("Inter", max(9, int(12 * s)), QFont.Bold))
        painter.drawText(QRectF(cx - 120 * s, cy + rad + 8 * s, 240 * s, 24 * s), Qt.AlignCenter, subtitle)

    elif tpl == "focus_callout":
        cx = stage.x() + stage.width() * clip.pos_x
        cy = stage.y() + stage.height() * clip.pos_y
        bw = 210 * s * max(0.1, p)
        bh = 130 * s * max(0.1, p)
        rect = QRectF(cx - bw / 2.0, cy - bh / 2.0, bw, bh)
        pulse = 2.5 + 1.5 * abs(math.sin(local_t * 6.0))
        painter.setPen(QPen(accent, pulse * s))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(rect, 8 * s, 8 * s)
        tag = QRectF(rect.left(), rect.top() - 30 * s, max(120 * s, bw * 0.72), 26 * s)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(accent))
        painter.drawRoundedRect(tag, 5 * s, 5 * s)
        painter.setPen(QColor("#FFFFFF"))
        painter.setFont(QFont("Inter", max(9, int(12 * s)), QFont.Bold))
        painter.drawText(tag, Qt.AlignCenter, title)

    else:  # popup_banner
        pb = _ease_out_back(min(1.0, local_t / max(0.05, enter_dur))) * p_out
        bw = 310 * s
        bh = 62 * s
        cx = stage.x() + stage.width() * clip.pos_x
        cy = stage.y() + stage.height() * clip.pos_y
        painter.translate(cx, cy)
        painter.scale(max(0.01, pb), max(0.01, pb))
        bg_c = QColor(bg)
        bg_c.setAlpha(235)
        painter.setPen(QPen(accent, 2.0 * s))
        painter.setBrush(QBrush(bg_c))
        painter.drawRoundedRect(QRectF(-bw / 2.0, -bh / 2.0, bw, bh), 10 * s, 10 * s)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(accent))
        painter.drawRoundedRect(QRectF(-bw / 2.0 + 10 * s, -bh / 2.0 + 10 * s, 8 * s, bh - 20 * s), 4 * s, 4 * s)
        painter.setPen(text_col)
        painter.setFont(QFont("Inter", max(10, int(17 * s)), QFont.Bold))
        painter.drawText(QRectF(-bw / 2.0 + 28 * s, -bh / 2.0 + 8 * s, bw - 38 * s, 26 * s), Qt.AlignVCenter, title)
        painter.setPen(QColor("#B0B6C3"))
        painter.setFont(QFont("Inter", max(9, int(12 * s))))
        painter.drawText(QRectF(-bw / 2.0 + 28 * s, -bh / 2.0 + 32 * s, bw - 38 * s, 22 * s), Qt.AlignVCenter, subtitle)

    painter.restore()
