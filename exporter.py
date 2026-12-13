# slicut/exporter.py
import gc
import math
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections import deque
from pathlib import Path
from PySide6.QtCore import Qt, QPointF, QRectF, QThread, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QRadialGradient
from audio_fx import build_audio_filter_chain
from chroma_key import chroma_key_to_ffmpeg
from config import CONFIG, detect_vaapi_devices, get_default_vaapi_device
from fx_library import fx_to_ffmpeg
from logger import get_logger
from motion_graphics import draw_motion_graphic
from transitions_library import TRANSITION_BY_NAME

_log = get_logger("slicut.exporter")
MAX_SAFE_REVERSE_SEC = 35.0
STALL_TIMEOUT_SEC = 180.0  # kill an ffmpeg direct-segment attempt whose frame counter stops advancing


def _pick_temp_root(need_bytes: int):
    """Return a parent dir for export temp files, or None to use the system default.

    On Fedora (and others) /tmp is a RAM-backed tmpfs capped at ~50% of RAM, so long
    exports can fill it ("No space left on device"). If the default temp dir lacks
    `need_bytes` free, fall back to ~/.cache/slicut/tmp on the real disk."""
    try:
        if shutil.disk_usage(tempfile.gettempdir()).free >= need_bytes:
            return None
    except OSError:
        pass
    cand = Path.home() / ".cache" / "slicut" / "tmp"
    try:
        cand.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(str(cand)).free >= need_bytes:
            _log.info("Default temp dir is too small for this export; using %s", cand)
            return str(cand)
    except OSError:
        pass
    return None

def _concat_escape(path: str | Path) -> str:
    """Escapes single quotes for FFmpeg concat demuxer list files."""
    return str(path).replace("'", "'\\''")


def _run_cancellable_ffmpeg(cmd: list[str], cancel_check=None) -> tuple[int, str]:
    """Runs an FFmpeg subprocess with async stderr capture that terminates promptly if cancelled."""
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    err_chunks: list[bytes] = []

    def _read_err():
        try:
            if proc.stderr:
                data = proc.stderr.read()
                if data:
                    err_chunks.append(data)
        except OSError as exc:
            _log.debug("cancellable ffmpeg stderr read note: %s", exc)

    t_err = threading.Thread(target=_read_err, daemon=True)
    t_err.start()
    try:
        while proc.poll() is None:
            if cancel_check and cancel_check():
                try:
                    proc.terminate()
                    proc.wait(timeout=1.0)
                except Exception as exc:
                    _log.debug("cancellable ffmpeg terminate fallback: %s", exc)
                    try:
                        proc.kill()
                        proc.wait(timeout=1.0)
                    except Exception as kill_exc:
                        _log.debug("cancellable ffmpeg kill note: %s", kill_exc)
                t_err.join(timeout=1.0)
                return -1, "Cancelled"
            time.sleep(0.08)
        rc = proc.wait()
        t_err.join(timeout=2.0)
        err_text = b"".join(err_chunks).decode("utf-8", errors="replace")
        return rc, err_text
    finally:
        if proc.stderr:
            try:
                proc.stderr.close()
            except OSError as exc:
                _log.debug("cancellable ffmpeg stderr close note: %s", exc)


EXPORT_PRESETS = [
    {"id": "project_mp4", "label": "Project Default (H.264 MP4)", "ext": ".mp4", "width": 0, "height": 0, "fps": 0, "audio_only": False, "alpha": False},
    {"id": "youtube_1080p", "label": "YouTube 1080p Full HD (1920x1080 MP4)", "ext": ".mp4", "width": 1920, "height": 1080, "fps": 0, "audio_only": False, "alpha": False},
    {"id": "youtube_4k", "label": "YouTube 4K UHD (3840x2160 MP4)", "ext": ".mp4", "width": 3840, "height": 2160, "fps": 0, "audio_only": False, "alpha": False},
    {"id": "shorts_916", "label": "Shorts / Reels 9:16 (1080x1920 MP4)", "ext": ".mp4", "width": 1080, "height": 1920, "fps": 60, "audio_only": False, "alpha": False},
    {"id": "audio_mp3", "label": "Audio Only — MP3 (320 kbps)", "ext": ".mp3", "width": 0, "height": 0, "fps": 0, "audio_only": True, "alpha": False},
    {"id": "audio_wav", "label": "Audio Only — WAV (Lossless 48kHz)", "ext": ".wav", "width": 0, "height": 0, "fps": 0, "audio_only": True, "alpha": False},
    {"id": "gif", "label": "Animated GIF (High-Quality Palette)", "ext": ".gif", "width": 720, "height": 0, "fps": 15, "audio_only": False, "alpha": False},
    {"id": "transparent_webm", "label": "Transparent Overlay (VP9 WebM w/ Alpha)", "ext": ".webm", "width": 0, "height": 0, "fps": 0, "audio_only": False, "alpha": True},
]

EXPORT_PRESET_BY_ID = {p["id"]: p for p in EXPORT_PRESETS}


def quality_pct_to_crf(quality_pct: int) -> int:
    """Maps a user-friendly quality slider [10..100] to H.264/VP9 CRF/QP [34..14]. Default 75 -> 20."""
    q = max(10, min(100, int(quality_pct)))
    return max(14, min(34, int(round(36.0 - (q / 100.0) * 22.0))))


def estimate_export_size_mb(
    preset_id: str,
    width: int,
    height: int,
    fps: int,
    duration_sec: float,
    quality_pct: int = 75,
) -> tuple[float, float]:
    """Returns (estimated_size_mb, estimated_total_mbps) for live UI readout in ExportDialog."""
    dur = max(0.5, float(duration_sec))
    q = max(10, min(100, int(quality_pct))) / 100.0
    if preset_id == "audio_mp3":
        mbps = 0.32
        return round((mbps * dur) / 8.0, 2), mbps
    if preset_id == "audio_wav":
        mbps = 1.536  # 48kHz * 16-bit * 2ch
        return round((mbps * dur) / 8.0, 2), mbps
    if preset_id == "gif":
        px_f = max(0.25, (min(width, 720) * min(height, 720)) / (720.0 * 405.0))
        mbps = (2.5 + q * 5.5) * px_f
        return round((mbps * dur) / 8.0, 1), round(mbps, 1)

    px_ratio = max(0.2, (max(320, int(width)) * max(240, int(height))) / (1920.0 * 1080.0))
    fps_ratio = max(0.5, min(2.0, float(fps) / 30.0))
    # Empirical H.264/VP9 bitrate curve: 1080p30 @ 75% quality ≈ 8.0 Mbps + 0.192 Mbps audio
    base_v = (2.0 + (q ** 1.6) * 14.5) * px_ratio * (0.65 + 0.35 * fps_ratio)
    if preset_id == "transparent_webm":
        base_v *= 1.15
    total_mbps = round(base_v + 0.192, 1)
    est_mb = round((total_mbps * dur) / 8.0, 1)
    return max(0.1, est_mb), total_mbps


MAX_OPEN_VIDEO_READERS = 3
REVERSE_CHUNK_SEC = 5.0

_ENCODER_PROBE_CACHE: dict | None = None


def _test_ffmpeg_cmd(cmd: list[str], timeout_sec: float = 6.0) -> bool:
    try:
        proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=timeout_sec)
        return proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired) as exc:
        _log.debug("Encoder probe command failed (%s): %s", cmd[0], exc)
        return False


def probe_hardware_encoders(preferred_vaapi_device: str = "", force_refresh: bool = False) -> dict:
    """Probes FFmpeg for working VAAPI (/dev/dri/renderD*), NVENC (h264_nvenc), and libx264.
    Caches the probe result in memory so UI and export calls stay instant."""
    global _ENCODER_PROBE_CACHE
    if _ENCODER_PROBE_CACHE is not None and not force_refresh:
        return dict(_ENCODER_PROBE_CACHE)

    vaapi_nodes = detect_vaapi_devices()
    candidates = []
    if preferred_vaapi_device and Path(preferred_vaapi_device).exists():
        candidates.append(preferred_vaapi_device)
    for node in vaapi_nodes:
        if node not in candidates:
            candidates.append(node)

    working_vaapi_dev = None
    for dev in candidates:
        ok = _test_ffmpeg_cmd([
            "ffmpeg", "-v", "error",
            "-vaapi_device", dev,
            "-f", "lavfi", "-i", "color=c=black:s=64x64:d=0.1",
            "-vf", "format=nv12,hwupload",
            "-frames:v", "1",
            "-c:v", "h264_vaapi",
            "-f", "null", "-",
        ])
        if ok:
            working_vaapi_dev = dev
            break

    nvenc_ok = _test_ffmpeg_cmd([
        "ffmpeg", "-v", "error",
        "-f", "lavfi", "-i", "color=c=black:s=64x64:d=0.1",
        "-frames:v", "1",
        "-c:v", "h264_nvenc",
        "-f", "null", "-",
    ])

    result = {
        "vaapi_devices": vaapi_nodes,
        "vaapi_ok": working_vaapi_dev is not None,
        "vaapi_device": working_vaapi_dev,
        "nvenc_ok": nvenc_ok,
        "libx264_ok": True,
    }
    _ENCODER_PROBE_CACHE = dict(result)
    return result


def select_video_encoder(
    settings_data: dict,
    use_hw_override: bool | None = None,
    probe_result: dict | None = None,
) -> tuple[str, str | None]:
    """Selects ('vaapi' | 'nvenc' | 'libx264', vaapi_device_or_None) from settings & probe results.
    Respects user override ('video_encoder'), backward-compatible 'use_vaapi', and falls back cleanly."""
    if use_hw_override is False:
        return "libx264", None

    pref_enc = str((settings_data or {}).get("video_encoder", "auto") or "auto").lower()
    if pref_enc == "libx264":
        return "libx264", None
    if use_hw_override is None and not bool((settings_data or {}).get("use_vaapi", True)) and pref_enc == "auto":
        return "libx264", None

    pref_dev = str((settings_data or {}).get("vaapi_device", "") or get_default_vaapi_device())
    info = probe_result if probe_result is not None else probe_hardware_encoders(pref_dev)

    if pref_enc == "vaapi":
        if info.get("vaapi_ok") and info.get("vaapi_device"):
            return "vaapi", info["vaapi_device"]
        if pref_dev and Path(pref_dev).exists():
            return "vaapi", pref_dev
        return "libx264", None

    if pref_enc == "nvenc":
        if info.get("nvenc_ok"):
            return "nvenc", None
        if info.get("vaapi_ok") and info.get("vaapi_device"):
            return "vaapi", info["vaapi_device"]
        return "libx264", None

    # Auto mode: prefer working VAAPI, then NVENC, then software libx264
    if info.get("vaapi_ok") and info.get("vaapi_device"):
        return "vaapi", info["vaapi_device"]
    if info.get("nvenc_ok"):
        return "nvenc", None
    return "libx264", None



def _escape_drawtext(text: str) -> str:
    """Escapes every special FFmpeg filtergraph & drawtext metacharacter."""
    return (
        text.replace("\\", "\\\\")
        .replace(":", "\\:")
        .replace("'", "\\'")
        .replace("%", "\\%")
        .replace(",", "\\,")
        .replace(";", "\\;")
        .replace("[", "\\[")
        .replace("]", "\\]")
    )


def _keyframes_to_ffmpeg_expr(base_val: float, kf_list: list[dict], clip_start: float, scale_mult: float = 1.0, offset: float = 0.0) -> str:
    """Converts a clip's keyframe track into an FFmpeg piecewise if(between(t,...)) expression.
    t is the timeline timestamp in seconds."""
    if not kf_list:
        return f"{base_val * scale_mult + offset:.3f}"
    kfs = sorted(kf_list, key=lambda k: k["t"])
    if len(kfs) == 1:
        return f"{float(kfs[0]['v']) * scale_mult + offset:.3f}"

    first_v = float(kfs[0]["v"]) * scale_mult + offset
    last_v = float(kfs[-1]["v"]) * scale_mult + offset
    first_t = clip_start + float(kfs[0]["t"])

    expr = f"{last_v:.3f}"
    for i in range(len(kfs) - 2, -1, -1):
        t0 = clip_start + float(kfs[i]["t"])
        t1 = clip_start + float(kfs[i + 1]["t"])
        v0 = float(kfs[i]["v"]) * scale_mult + offset
        v1 = float(kfs[i + 1]["v"]) * scale_mult + offset
        span = max(0.001, t1 - t0)
        seg_expr = f"({v0:.3f}+({v1 - v0:.3f})*((t-{t0:.3f})/{span:.3f}))"
        expr = f"if(between(t,{t0:.3f},{t1:.3f}),{seg_expr},{expr})"

    expr = f"if(lt(t,{first_t:.3f}),{first_v:.3f},{expr})"
    return expr


def _flatten_clips(clips: list) -> list:
    flat = []
    for c in clips:
        if c.media_type == "compound" and getattr(c, "sub_clips", None):
            for sc in c.sub_clips:
                flat.append(sc)
        else:
            flat.append(c)
    return flat


def _render_marker_png(clip, w: int, h: int) -> str | None:
    strokes = getattr(clip, "strokes", None)
    if not strokes:
        return None
    out_dir = Path(CONFIG["GENERATED_DIR"])
    out_dir.mkdir(parents=True, exist_ok=True)
    png_path = out_dir / f"marker_{clip.clip_id}_{int(time.time())}.png"

    img = QImage(w, h, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.Antialiasing)
    scale_factor = h / 540.0

    for st in strokes:
        pts = st.get("points", [])
        if len(pts) < 2:
            continue
        col = QColor(st.get("color", "#FF1E1E"))
        col.setAlphaF(max(0.05, min(1.0, float(st.get("alpha", 1.0)))))
        pen = QPen(col, max(2.0, float(st.get("width", 6)) * scale_factor), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        painter.setPen(pen)
        path = QPainterPath()
        path.moveTo(QPointF(pts[0][0] * w, pts[0][1] * h))
        for pt in pts[1:]:
            path.lineTo(QPointF(pt[0] * w, pt[1] * h))
        painter.drawPath(path)

    painter.end()
    img.save(str(png_path), "PNG")
    return str(png_path)


def _render_light_png(clip, w: int, h: int) -> str:
    out_dir = Path(CONFIG["GENERATED_DIR"])
    out_dir.mkdir(parents=True, exist_ok=True)
    png_path = out_dir / f"light_{clip.clip_id}_{int(time.time())}.png"

    img = QImage(w, h, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.Antialiasing)
    lx = w * getattr(clip, "light_x", 0.5)
    ly = h * getattr(clip, "light_y", 0.35)
    rad = max(w, h) * max(0.15, getattr(clip, "light_radius", 0.55))
    col = QColor(getattr(clip, "light_color", "#FBBF24"))
    intensity = max(0, min(100, int(getattr(clip, "light_intensity", 75))))
    grad = QRadialGradient(QPointF(lx, ly), rad)
    col.setAlpha(int(min(230, intensity * 2.3)))
    grad.setColorAt(0.0, col)
    if getattr(clip, "light_style", "Point Glow") == "Spotlight":
        col.setAlpha(int(min(180, intensity * 1.6)))
        grad.setColorAt(0.55, col)
    col.setAlpha(0)
    grad.setColorAt(1.0, col)
    painter.fillRect(0, 0, w, h, grad)
    painter.end()
    img.save(str(png_path), "PNG")
    return str(png_path)


def _render_placeholder_png(clip, w: int, h: int) -> str | None:
    mode = getattr(clip, "placeholder_mode", "Grid")
    if mode == "Transparent":
        return None
    out_dir = Path(CONFIG["GENERATED_DIR"])
    out_dir.mkdir(parents=True, exist_ok=True)
    png_path = out_dir / f"ph_{clip.clip_id}_{int(time.time())}.png"
    img = QImage(w, h, QImage.Format_ARGB32)
    if mode == "Solid Black":
        img.fill(QColor("#000000"))
    elif mode == "Custom Color":
        img.fill(QColor(clip.bg_color if clip.bg_color != "none" else "#1E2028"))
    else:
        img.fill(QColor("#15171C"))
        p = QPainter(img)
        p.setPen(QPen(QColor("#282C36"), 2))
        for x in range(0, w, 60):
            p.drawLine(x, 0, x, h)
        for y in range(0, h, 60):
            p.drawLine(0, y, w, y)
        p.end()
    img.save(str(png_path), "PNG")
    return str(png_path)


def _render_mograph_png(clip, w: int, h: int) -> str:
    out_dir = Path(CONFIG["GENERATED_DIR"])
    out_dir.mkdir(parents=True, exist_ok=True)
    png_path = out_dir / f"mograph_{clip.clip_id}_{int(time.time())}.png"
    img = QImage(w, h, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    draw_motion_graphic(p, QRectF(0, 0, w, h), clip, clip.duration_sec * 0.5)
    p.end()
    img.save(str(png_path), "PNG")
    return str(png_path)


def _group_track_xfade_chains(visual_clips: list) -> list[list]:
    """Groups touching visual clips on the same track that share a joined transition into xfade chains."""
    by_track: dict[int, list] = {}
    for c in visual_clips:
        by_track.setdefault(c.track_index, []).append(c)

    chains = []
    for tidx in sorted(by_track.keys(), reverse=True):
        clist = sorted(by_track[tidx], key=lambda c: c.start_sec)
        cur_chain = []
        for c in clist:
            if cur_chain:
                prev = cur_chain[-1]
                touching = abs(c.start_sec - (prev.start_sec + prev.duration_sec)) <= 0.15
                has_join = touching and prev.transition_out != "None" and c.transition_in != "None"
                if has_join:
                    cur_chain.append(c)
                    continue
                chains.append(cur_chain)
                cur_chain = [c]
            else:
                cur_chain = [c]
        if cur_chain:
            chains.append(cur_chain)
    return chains


def _grading_to_ffmpeg_filter(values: dict) -> str:
    values = values or {}
    exp = int(values.get("exposure", 0))
    con = int(values.get("contrast", 0))
    sat = int(values.get("saturation", 0))
    tmp = int(values.get("temperature", 0))
    gam = int(values.get("gamma", 0))
    parts = []
    eq = []
    if exp: eq.append(f"brightness={exp / 200.0:.3f}")
    if con: eq.append(f"contrast={max(0.2, 1.0 + con / 100.0):.3f}")
    if sat: eq.append(f"saturation={max(0.0, 1.0 + sat / 100.0):.3f}")
    if gam: eq.append(f"gamma={max(0.2, 1.0 + gam / 100.0):.3f}")
    if eq: parts.append("eq=" + ":".join(eq))
    if tmp:
        parts.append(f"colorbalance=rs={tmp / 350.0:.3f}:bs={-tmp / 350.0:.3f}")
    return ",".join(parts)


def build_ffmpeg_export_command(
    clips: list,
    settings_data: dict,
    color_filter: str,
    output_path: str,
    use_vaapi: bool = True,
    color_values: dict | None = None,
    apply_to_all: bool = True,
) -> tuple[list[str], float]:
    """Builds a full-parity FFmpeg export command including:
    - Joined xfade transitions & solo fade in/out
    - Keyframed position, rotation & opacity expressions
    - Static rotation & opacity
    - Chroma key, all video/audio FX, color grading, lights, markers & motion graphics."""
    w = int(settings_data["width"])
    h = int(settings_data["height"])
    fps = int(settings_data["fps"])
    enc_kind, vaapi_dev = select_video_encoder(settings_data, use_hw_override=use_vaapi)

    flat = _flatten_clips(clips)
    total_dur = max([c.start_sec + c.duration_sec for c in flat], default=5.0)
    cmd = ["ffmpeg", "-y"]
    if enc_kind == "vaapi" and vaapi_dev:
        cmd += ["-vaapi_device", vaapi_dev]

    cmd += ["-f", "lavfi", "-i", f"color=c=black:s={w}x{h}:r={fps}:d={total_dur:.3f}"]

    visual_clips = [c for c in flat if c.media_type in ("video", "image") and c.filepath]
    placeholder_clips = [c for c in flat if c.media_type == "placeholder"]
    light_clips = [c for c in flat if c.media_type == "light"]
    mograph_clips = [c for c in flat if c.media_type == "mograph"]
    marker_clips = [c for c in flat if c.media_type == "marker" and getattr(c, "strokes", None)]
    adjust_clips = [c for c in flat if c.media_type == "adjustment"]
    audio_clips = [
        c for c in flat
        if c.media_type in ("audio", "video") and c.filepath and not getattr(c, "muted", False)
        and (c.media_type == "audio" or len(getattr(c, "waveform", [])) > 0)
    ]
    text_clips = [c for c in flat if c.media_type == "text"]

    input_map = {}
    in_idx = 1

    for pc in placeholder_clips:
        png = _render_placeholder_png(pc, w, h)
        if png:
            cmd += ["-loop", "1", "-t", f"{pc.duration_sec:.3f}", "-i", png]
            input_map[("p", pc.clip_id)] = in_idx
            in_idx += 1

    for c in visual_clips:
        spd = max(0.25, min(4.0, getattr(c, "speed", 1.0)))
        src_dur = c.duration_sec * spd
        if getattr(c, "reversed", False) and src_dur > MAX_SAFE_REVERSE_SEC:
            _log.warning("Capping reversed clip %s from %.1fs to %.1fs to protect 8GB RAM.", c.name, src_dur, MAX_SAFE_REVERSE_SEC)
            src_dur = MAX_SAFE_REVERSE_SEC
        if c.media_type == "image":
            cmd += ["-loop", "1", "-framerate", str(fps), "-t", f"{c.duration_sec:.3f}", "-i", c.filepath]
        else:
            cmd += ["-ss", f"{c.source_offset:.3f}", "-t", f"{src_dur:.3f}", "-i", c.filepath]
        input_map[("v", c.clip_id)] = in_idx
        in_idx += 1

    for lc in light_clips:
        png = _render_light_png(lc, w, h)
        cmd += ["-loop", "1", "-t", f"{lc.duration_sec:.3f}", "-i", png]
        input_map[("l", lc.clip_id)] = in_idx
        in_idx += 1

    for mg in mograph_clips:
        png = _render_mograph_png(mg, w, h)
        cmd += ["-loop", "1", "-t", f"{mg.duration_sec:.3f}", "-i", png]
        input_map[("g", mg.clip_id)] = in_idx
        in_idx += 1

    for mc in marker_clips:
        png = _render_marker_png(mc, w, h)
        if png:
            cmd += ["-loop", "1", "-t", f"{mc.duration_sec:.3f}", "-i", png]
            input_map[("m", mc.clip_id)] = in_idx
            in_idx += 1

    for c in audio_clips:
        if ("v", c.clip_id) in input_map:
            input_map[("a", c.clip_id)] = input_map[("v", c.clip_id)]
        else:
            spd = max(0.25, min(4.0, getattr(c, "speed", 1.0)))
            cmd += ["-ss", f"{c.source_offset:.3f}", "-t", f"{c.duration_sec * spd:.3f}", "-i", c.filepath]
            input_map[("a", c.clip_id)] = in_idx
            in_idx += 1

    fgraphs = []
    cur_v = "0:v"

    for i, pc in enumerate(placeholder_clips):
        if ("p", pc.clip_id) not in input_map:
            continue
        idx = input_map[("p", pc.clip_id)]
        lbl_p = f"vp{i}"
        en = f"between(t,{pc.start_sec:.3f},{pc.start_sec + pc.duration_sec:.3f})"
        fgraphs.append(f"[{cur_v}][{idx}:v]overlay=0:0:enable='{en}':eof_action=pass[{lbl_p}]")
        cur_v = lbl_p

    def build_clip_chain(c, in_label: str, out_label: str, for_xfade: bool = False):
        sw = max(16, int(w * c.scale))
        sh = max(16, int(h * c.scale))
        spd = max(0.25, min(4.0, getattr(c, "speed", 1.0)))

        v_chain = [f"fps={fps}"]
        if for_xfade:
            v_chain.append(f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black")
        else:
            v_chain.append(f"scale={sw}:{sh}:force_original_aspect_ratio=decrease")

        if c.media_type == "video" and getattr(c, "reversed", False):
            v_chain.append("reverse")

        if not for_xfade:
            if abs(spd - 1.0) > 0.01:
                v_chain.append(f"setpts=(PTS-STARTPTS)/{spd:.3f}+{c.start_sec:.3f}/TB")
            else:
                v_chain.append(f"setpts=PTS-STARTPTS+{c.start_sec:.3f}/TB")
        else:
            if abs(spd - 1.0) > 0.01:
                v_chain.append(f"setpts=(PTS-STARTPTS)/{spd:.3f}")
            else:
                v_chain.append("setpts=PTS-STARTPTS")

        ck_flt = chroma_key_to_ffmpeg(getattr(c, "chroma_key", None))
        if ck_flt:
            v_chain.append(ck_flt)

        for fx in getattr(c, "fx_stack", []):
            ff = fx_to_ffmpeg(fx)
            if ff:
                v_chain.append(ff)

        if not apply_to_all:
            grade = _grading_to_ffmpeg_filter(getattr(c, "color_grading", {}) or {})
            if grade:
                v_chain.append(grade)

        rot_kfs = getattr(c, "keyframes", {}).get("rotation", [])
        if rot_kfs:
            rot_expr = _keyframes_to_ffmpeg_expr(c.rotation, rot_kfs, 0.0 if for_xfade else c.start_sec, scale_mult=math.pi / 180.0)
            v_chain.append(f"format=rgba,rotate='{rot_expr}':fillcolor=none:ow='rotw(iw)':oh='roth(ih)'")
        elif abs(float(getattr(c, "rotation", 0.0))) > 0.2:
            rad = math.radians(float(c.rotation))
            v_chain.append(f"format=rgba,rotate={rad:.4f}:fillcolor=none:ow='rotw(iw)':oh='roth(ih)'")

        op_val = max(0.0, min(100.0, float(getattr(c, "opacity", 100.0))))
        if op_val < 99.5:
            v_chain.append(f"format=rgba,colorchannelmixer=aa={op_val / 100.0:.3f}")

        if not for_xfade:
            if getattr(c, "transition_in", "None") != "None":
                in_d = max(0.05, float(getattr(c, "transition_in_dur", c.transition_dur)))
                v_chain.append(f"format=rgba,fade=t=in:st={c.start_sec:.3f}:d={in_d:.3f}:alpha=1")
            if getattr(c, "transition_out", "None") != "None":
                out_d = max(0.05, float(getattr(c, "transition_out_dur", c.transition_dur)))
                st_out = max(c.start_sec, c.start_sec + c.duration_sec - out_d)
                v_chain.append(f"format=rgba,fade=t=out:st={st_out:.3f}:d={out_d:.3f}:alpha=1")
        else:
            v_chain.append("format=yuv420p,settb=AVTB")

        fgraphs.append(f"[{in_label}]{','.join(v_chain)}[{out_label}]")

    chains = _group_track_xfade_chains(visual_clips)
    seg_counter = 0
    for ch in chains:
        if len(ch) == 1:
            c = ch[0]
            idx = input_map[("v", c.clip_id)]
            lbl_clip = f"vc{seg_counter}"
            lbl_out = f"vo{seg_counter}"
            build_clip_chain(c, f"{idx}:v", lbl_clip, for_xfade=False)

            px_kfs = getattr(c, "keyframes", {}).get("pos_x", [])
            py_kfs = getattr(c, "keyframes", {}).get("pos_y", [])
            x_expr = _keyframes_to_ffmpeg_expr(c.pos_x, px_kfs, c.start_sec, scale_mult=float(w))
            y_expr = _keyframes_to_ffmpeg_expr(c.pos_y, py_kfs, c.start_sec, scale_mult=float(h))
            eval_part = ":eval=frame" if (px_kfs or py_kfs) else ""
            en = f"between(t,{c.start_sec:.3f},{c.start_sec + c.duration_sec:.3f})"
            fgraphs.append(
                f"[{cur_v}][{lbl_clip}]overlay=x='{x_expr}-overlay_w/2':y='{y_expr}-overlay_h/2'{eval_part}:enable='{en}':eof_action=pass[{lbl_out}]"
            )
            cur_v = lbl_out
            seg_counter += 1
        else:
            chain_start = ch[0].start_sec
            prev_lbl = f"xf_c{seg_counter}_0"
            build_clip_chain(ch[0], f"{input_map[('v', ch[0].clip_id)]}:v", prev_lbl, for_xfade=True)
            accum_dur = ch[0].duration_sec

            for j in range(1, len(ch)):
                c_next = ch[j]
                c_prev = ch[j - 1]
                nxt_lbl = f"xf_c{seg_counter}_{j}"
                build_clip_chain(c_next, f"{input_map[('v', c_next.clip_id)]}:v", nxt_lbl, for_xfade=True)

                tr_meta = TRANSITION_BY_NAME.get(c_next.transition_in, {"xfade": "fade"})
                xf_name = tr_meta.get("xfade", "fade")
                d_out = float(getattr(c_prev, "transition_out_dur", c_prev.transition_dur))
                d_in = float(getattr(c_next, "transition_in_dur", c_next.transition_dur))
                xf_dur = max(0.1, min(c_prev.duration_sec * 0.45, c_next.duration_sec * 0.45, (d_out + d_in) * 0.5))
                xf_offset = max(0.05, round(accum_dur - xf_dur, 3))

                out_xf = f"xf_out{seg_counter}_{j}"
                fgraphs.append(
                    f"[{prev_lbl}][{nxt_lbl}]xfade=transition={xf_name}:duration={xf_dur:.3f}:offset={xf_offset:.3f}[{out_xf}]"
                )
                prev_lbl = out_xf
                accum_dur = xf_offset + c_next.duration_sec

            shifted_lbl = f"xf_shift{seg_counter}"
            fgraphs.append(f"[{prev_lbl}]setpts=PTS-STARTPTS+{chain_start:.3f}/TB[{shifted_lbl}]")
            lbl_out = f"vo{seg_counter}"
            en = f"between(t,{chain_start:.3f},{chain_start + accum_dur:.3f})"
            fgraphs.append(f"[{cur_v}][{shifted_lbl}]overlay=0:0:enable='{en}':eof_action=pass[{lbl_out}]")
            cur_v = lbl_out
            seg_counter += 1

    for i, lc in enumerate(light_clips):
        idx = input_map[("l", lc.clip_id)]
        lbl_l = f"vl{i}"
        en = f"between(t,{lc.start_sec:.3f},{lc.start_sec + lc.duration_sec:.3f})"
        fgraphs.append(f"[{cur_v}][{idx}:v]overlay=0:0:enable='{en}':eof_action=pass[{lbl_l}]")
        cur_v = lbl_l

    for i, adj in enumerate(adjust_clips):
        adj_filters = [fx_to_ffmpeg(fx) for fx in adj.fx_stack if fx_to_ffmpeg(fx)]
        if adj_filters:
            lbl_adj = f"vadj{i}"
            fgraphs.append(f"[{cur_v}]{','.join(adj_filters)}[{lbl_adj}]")
            cur_v = lbl_adj

    if apply_to_all and color_filter:
        fgraphs.append(f"[{cur_v}]{color_filter}[vgraded]")
        cur_v = "vgraded"

    for i, mg in enumerate(mograph_clips):
        idx = input_map[("g", mg.clip_id)]
        lbl_g = f"vg{i}"
        en = f"between(t,{mg.start_sec:.3f},{mg.start_sec + mg.duration_sec:.3f})"
        fgraphs.append(f"[{cur_v}][{idx}:v]overlay=0:0:enable='{en}':eof_action=pass[{lbl_g}]")
        cur_v = lbl_g

    for i, mc in enumerate(marker_clips):
        if ("m", mc.clip_id) not in input_map:
            continue
        idx = input_map[("m", mc.clip_id)]
        lbl_m = f"vm{i}"
        en = f"between(t,{mc.start_sec:.3f},{mc.start_sec + mc.duration_sec:.3f})"
        fgraphs.append(f"[{cur_v}][{idx}:v]overlay=0:0:enable='{en}':eof_action=pass[{lbl_m}]")
        cur_v = lbl_m

    for i, tc in enumerate(text_clips):
        txt = _escape_drawtext(tc.text_content)
        fam = _escape_drawtext(getattr(tc, "font_family", "Sans") or "Sans")
        px_kfs = getattr(tc, "keyframes", {}).get("pos_x", [])
        py_kfs = getattr(tc, "keyframes", {}).get("pos_y", [])
        tx_expr = _keyframes_to_ffmpeg_expr(tc.pos_x, px_kfs, tc.start_sec, scale_mult=float(w))
        ty_expr = _keyframes_to_ffmpeg_expr(tc.pos_y, py_kfs, tc.start_sec, scale_mult=float(h))
        fsize = max(14, int(tc.font_size * (h / 540.0)))
        en = f"between(t,{tc.start_sec:.3f},{tc.start_sec + tc.duration_sec:.3f})"
        box_part = f":box=1:boxcolor={tc.bg_color}@0.75:boxborderw=10" if tc.bg_color and tc.bg_color != "none" else ""
        lbl_t = f"vt{i}"
        fgraphs.append(
            f"[{cur_v}]drawtext=text='{txt}':font='{fam}':fontcolor={tc.fill_color}:fontsize={fsize}"
            f":x='{tx_expr}-tw/2':y='{ty_expr}-th/2':shadowcolor=black@0.8:shadowx=2:shadowy=2{box_part}:enable='{en}'[{lbl_t}]"
        )
        cur_v = lbl_t

    if enc_kind == "vaapi" and vaapi_dev:
        fgraphs.append(f"[{cur_v}]format=nv12,hwupload[vfinal]")
    else:
        fgraphs.append(f"[{cur_v}]format=yuv420p[vfinal]")

    audio_labels = []
    for i, ac in enumerate(audio_clips):
        idx = input_map[("a", ac.clip_id)]
        delay_ms = int(round(ac.start_sec * 1000))
        fx_str = build_audio_filter_chain(ac)
        albl = f"ac{i}"
        fgraphs.append(f"[{idx}:a]{fx_str},adelay={delay_ms}:all=1[{albl}]")
        audio_labels.append(f"[{albl}]")

    if audio_labels:
        if len(audio_labels) == 1:
            fgraphs.append(f"{audio_labels[0]}anull[afinal]")
        else:
            fgraphs.append(f"{''.join(audio_labels)}amix=inputs={len(audio_labels)}:duration=longest:dropout_transition=0:normalize=0,alimiter=limit=0.95[afinal]")

    cmd += ["-filter_complex", ";".join(fgraphs), "-map", "[vfinal]"]
    if audio_labels:
        cmd += ["-map", "[afinal]", "-c:a", "aac", "-b:a", "192k"]

    if enc_kind == "vaapi" and vaapi_dev:
        cmd += ["-c:v", "h264_vaapi", "-qp", "20"]
    elif enc_kind == "nvenc":
        cmd += ["-c:v", "h264_nvenc", "-cq", "20"]
    else:
        cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"]

    cmd += ["-t", f"{total_dur:.3f}", output_path]
    return cmd, total_dur


def build_single_clip_export_command(clip, settings_data: dict, output_path: str) -> tuple[list[str], float]:
    spd = max(0.25, min(4.0, getattr(clip, "speed", 1.0)))
    rev = bool(getattr(clip, "reversed", False))
    v_filters = [fx_to_ffmpeg(fx) for fx in getattr(clip, "fx_stack", []) if fx_to_ffmpeg(fx)]
    ck = chroma_key_to_ffmpeg(getattr(clip, "chroma_key", None))
    if ck:
        v_filters.insert(0, ck)
    a_filter = build_audio_filter_chain(clip)
    use_vaapi = bool(settings_data.get("use_vaapi", True))
    enc_kind, vaapi_dev = select_video_encoder(settings_data, use_hw_override=use_vaapi)

    src_dur = round(clip.duration_sec * spd, 3)
    if rev and src_dur > MAX_SAFE_REVERSE_SEC:
        src_dur = MAX_SAFE_REVERSE_SEC
    needs_reencode = rev or abs(spd - 1.0) > 0.01 or bool(v_filters) or (a_filter != "anull") or getattr(clip, "muted", False)

    if not needs_reencode:
        cmd = [
            "ffmpeg", "-y",
            "-ss", f"{clip.source_offset:.3f}",
            "-t", f"{src_dur:.3f}",
            "-i", clip.filepath,
            "-c", "copy",
            output_path,
        ]
        return cmd, max(0.5, clip.duration_sec)

    cmd = ["ffmpeg", "-y"]
    if enc_kind == "vaapi" and vaapi_dev:
        cmd += ["-vaapi_device", vaapi_dev]
    cmd += ["-ss", f"{clip.source_offset:.3f}", "-t", f"{src_dur:.3f}", "-i", clip.filepath]

    vf_parts = []
    if rev:
        vf_parts.append("reverse")
    if abs(spd - 1.0) > 0.01:
        vf_parts.append(f"setpts=(PTS-STARTPTS)/{spd:.3f}")
    vf_parts.extend(v_filters)

    if enc_kind == "vaapi" and vaapi_dev:
        vf_parts.append("format=nv12,hwupload")
        cmd += ["-vf", ",".join(vf_parts), "-c:v", "h264_vaapi", "-qp", "20"]
    elif enc_kind == "nvenc":
        vf_parts.append("format=yuv420p")
        cmd += ["-vf", ",".join(vf_parts), "-c:v", "h264_nvenc", "-cq", "20"]
    else:
        vf_parts.append("format=yuv420p")
        cmd += ["-vf", ",".join(vf_parts), "-c:v", "libx264", "-preset", "veryfast", "-crf", "20"]

    if getattr(clip, "muted", False):
        cmd += ["-an"]
    else:
        if a_filter != "anull":
            cmd += ["-af", a_filter]
        cmd += ["-c:a", "aac", "-b:a", "192k"]

    cmd.append(output_path)
    return cmd, max(0.5, clip.duration_sec)


class ExportWorker(QThread):
    progress = Signal(int)
    log_line = Signal(str)
    finished_ok = Signal(str)
    failed = Signal(str)

    def __init__(self, cmd: list[str], total_dur: float, output_path: str):
        super().__init__()
        self.cmd = cmd
        self.total_dur = max(0.5, total_dur)
        self.output_path = output_path
        self._proc = None
        self._cancelled = False

    def cancel(self):
        self._cancelled = True
        if self._proc and self._proc.poll() is None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=1.5)
            except Exception as exc:
                _log.debug("FFmpeg terminate fallback to kill: %s", exc)
                try:
                    self._proc.kill()
                except OSError as kill_exc:
                    _log.debug("FFmpeg kill note: %s", kill_exc)

    def run(self):
        time_re = re.compile(r"time=(\d+):(\d+):(\d+\.\d+)")
        try:
            self._proc = subprocess.Popen(
                self.cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace"
            )
            for line in self._proc.stdout:
                self.log_line.emit(line.rstrip())
                m = time_re.search(line)
                if m:
                    h, mn, s = int(m.group(1)), int(m.group(2)), float(m.group(3))
                    cur = h * 3600 + mn * 60 + s
                    self.progress.emit(min(99, int((cur / self.total_dur) * 100)))
            rc = self._proc.wait()
            if self._cancelled:
                try:
                    if Path(self.output_path).exists():
                        Path(self.output_path).unlink()
                except OSError as exc:
                    _log.debug("Could not remove partial export %s: %s", self.output_path, exc)
                self.failed.emit("Export cancelled.")
            elif rc == 0:
                self.progress.emit(100)
                self.finished_ok.emit(self.output_path)
            else:
                self.failed.emit(f"FFmpeg exited with code {rc}. Check the log above.")
        except Exception as exc:
            _log.exception("ExportWorker error")
            self.failed.emit(str(exc))


def _prepare_reversed_video_file(
    filepath: str,
    source_offset: float,
    src_dur: float,
    fps: int,
    out_w: int,
    out_h: int,
    tmp_dir: Path,
    clip_id: str,
    cancel_check=None,
) -> str | None:
    """Safely pre-renders a reversed video segment in small RAM-safe chunks to a temporary MP4."""
    src_dur = max(0.2, min(float(src_dur), MAX_SAFE_REVERSE_SEC))
    out_w = max(2, int(out_w) - (int(out_w) % 2))
    out_h = max(2, int(out_h) - (int(out_h) % 2))
    final_rev = tmp_dir / f"rev_{clip_id}.mp4"

    chunk_files = []
    offset = 0.0
    idx = 0
    while offset < src_dur - 0.02:
        c_dur = min(REVERSE_CHUNK_SEC, src_dur - offset)
        c_start = max(0.0, source_offset + offset)
        c_out = tmp_dir / f"rev_{clip_id}_c{idx:03d}.mp4"
        cmd = [
            "ffmpeg", "-y", "-v", "error",
            "-threads", "0",
            "-ss", f"{c_start:.3f}",
            "-t", f"{c_dur:.3f}",
            "-i", filepath,
            "-an",
            "-vf", f"fps={fps},scale={out_w}:{out_h},reverse",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "16",
            "-pix_fmt", "yuv420p",
            str(c_out),
        ]
        rc, err_txt = _run_cancellable_ffmpeg(cmd, cancel_check=cancel_check)
        if rc != 0 or not c_out.exists():
            _log.warning("Chunked reverse failed for %s: %s", clip_id, err_txt[-300:])
            return None
        chunk_files.append(c_out)
        offset += c_dur
        idx += 1

    if not chunk_files:
        return None
    if len(chunk_files) == 1:
        chunk_files[0].rename(final_rev)
        return str(final_rev)

    # Concatenate chunks in reverse chronological order
    list_file = tmp_dir / f"rev_{clip_id}_list.txt"
    with open(list_file, "w", encoding="utf-8") as fh:
        for cf in reversed(chunk_files):
            fh.write(f"file '{_concat_escape(cf)}'\n")
    cat = subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(list_file), "-c", "copy", str(final_rev)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    if cat.returncode == 0 and final_rev.exists():
        return str(final_rev)
    return None



def _premix_audio_tracks(
    audio_clips: list,
    total_dur: float,
    tmp_dir: Path,
    log_cb=None,
    cancel_check=None,
) -> str | None:
    """Pre-mixes all active audio clips into a single 48kHz stereo WAV in RAM-safe batches.
    Fixes mono/stereo sample-rate mismatches, honors cubic preview volume, fades, and echo tails."""
    def _run_cmd(cmd: list[str]) -> tuple[int, str]:
        helper = globals().get("_run_cancellable_ffmpeg")
        if callable(helper):
            return helper(cmd, cancel_check=cancel_check)
        proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        return proc.returncode, proc.stderr.decode("utf-8", errors="replace")

    valid_clips = [c for c in audio_clips if c.filepath and Path(c.filepath).exists()]
    if not valid_clips:
        return None

    batch_size = 16
    batch_wavs: list[Path] = []

    for b_idx in range(0, len(valid_clips), batch_size):
        if cancel_check and cancel_check():
            return None
        batch = valid_clips[b_idx : b_idx + batch_size]
        b_out = tmp_dir / f"amix_batch_{b_idx // batch_size:03d}.wav"
        cmd = [
            "ffmpeg", "-y", "-v", "error", "-threads", "0",
            "-f", "lavfi", "-t", f"{total_dur:.3f}", "-i", "anullsrc=r=48000:cl=stereo",
        ]
        fgraphs = ["[0:a]aformat=sample_fmts=fltp:channel_layouts=stereo[base]"]
        labels = ["[base]"]

        for i, ac in enumerate(batch, start=1):
            spd = max(0.25, min(4.0, getattr(ac, "speed", 1.0)))
            src_off = max(0.0, float(ac.source_offset))
            src_dur = max(0.05, float(ac.duration_sec) * spd)
            if src_off > 0.01:
                cmd += ["-ss", f"{src_off:.3f}", "-t", f"{src_dur:.3f}", "-i", ac.filepath]
            else:
                cmd += ["-t", f"{src_dur:.3f}", "-i", ac.filepath]
            delay_ms = max(0, int(round(ac.start_sec * 1000)))
            fx_str = build_audio_filter_chain(ac, normalize_format=True)
            delay_part = f",adelay={delay_ms}|{delay_ms}" if delay_ms > 0 else ""
            lbl = f"a{i}"
            fgraphs.append(f"[{i}:a]{fx_str}{delay_part}[{lbl}]")
            labels.append(f"[{lbl}]")

        fgraphs.append(
            f"{''.join(labels)}amix=inputs={len(labels)}:duration=first:dropout_transition=0:normalize=0,"
            f"atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS[aout]"
        )

        cmd += [
            "-filter_complex", ";".join(fgraphs),
            "-map", "[aout]",
            "-ar", "48000", "-ac", "2", "-c:a", "pcm_f32le",
            str(b_out),
        ]
        rc, err_txt = _run_cmd(cmd)
        if cancel_check and cancel_check():
            return None
        if rc != 0 or not b_out.exists():
            err_msg = err_txt[-500:]
            _log.warning("Audio batch %d premix failed: %s", b_idx // batch_size, err_msg)
            if log_cb:
                log_cb(f"Audio premix failed (batch {b_idx // batch_size + 1}): {err_msg}")
            raise RuntimeError(f"Audio premix failed (batch {b_idx // batch_size + 1}): {err_msg}")
        batch_wavs.append(b_out)

    if not batch_wavs:
        return None

    final_wav = tmp_dir / "mixed_audio_final.wav"
    cmd = ["ffmpeg", "-y", "-v", "error", "-threads", "0"]
    for bw in batch_wavs:
        cmd += ["-i", str(bw)]

    if len(batch_wavs) == 1:
        fgraph = f"[0:a]alimiter=limit=0.95:attack=5:release=50,atrim=0:{total_dur:.3f}[afinal]"
    else:
        ins = "".join(f"[{i}:a]" for i in range(len(batch_wavs)))
        fgraph = (
            f"{ins}amix=inputs={len(batch_wavs)}:duration=longest:dropout_transition=0:normalize=0,"
            f"alimiter=limit=0.95:attack=5:release=50,atrim=0:{total_dur:.3f}[afinal]"
        )

    cmd += [
        "-filter_complex", fgraph,
        "-map", "[afinal]",
        "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le",
        str(final_wav),
    ]
    rc, err_txt = _run_cmd(cmd)
    if cancel_check and cancel_check():
        return None
    if rc == 0 and final_wav.exists():
        return str(final_wav)
    raise RuntimeError(f"Final audio mix failed: {err_txt[-400:]}")


class _SequentialVideoReader:
    """Streams sequential RGBA8888 frames via PyAV (in-process) or a multi-threaded FFmpeg pipe.
    Uses RGBA8888 directly so CompositorExportWorker avoids per-frame RGB24 format conversions."""
    def __init__(
        self,
        filepath: str,
        start_sec: float,
        duration_sec: float,
        fps: int,
        out_w: int,
        out_h: int,
        vaapi_device: str | None = None,
    ):
        self.filepath = filepath
        self.start_sec = max(0.0, float(start_sec))
        self.duration_sec = max(0.2, float(duration_sec))
        self.fps = max(1, int(fps))
        self.out_w = max(2, int(out_w) - (int(out_w) % 2))
        self.out_h = max(2, int(out_h) - (int(out_h) % 2))
        self.vaapi_device = vaapi_device if (vaapi_device and Path(vaapi_device).exists()) else None
        self._use_hwaccel = bool(self.vaapi_device)
        self.frame_bytes = self.out_w * self.out_h * 4
        self._proc = None
        self._av_container = None
        self._av_stream = None
        self._av_iter = None
        self._av_last_pts = -1e9
        self._next_idx = 0
        self._last_img: QImage | None = None
        self._last_raw: tuple[int, int, bytes] | None = None
        self.last_used_frame = 0
        if not self._try_open_pyav():
            self._start_pipe(self.start_sec)

    def _try_open_pyav(self) -> bool:
        try:
            import av as _av
            container = _av.open(self.filepath)
            stream = next((s for s in container.streams if s.type == "video"), None)
            if stream is None:
                container.close()
                return False
            stream.thread_type = "AUTO"
            self._av_container = container
            self._av_stream = stream
            self._av_iter = None
            self._av_last_pts = -1e9
            return True
        except Exception as exc:
            _log.debug("Export PyAV reader fallback to FFmpeg pipe (%s): %s", self.filepath, exc)
            self._av_container = None
            self._av_stream = None
            return False

    def _start_pipe(self, seek_sec: float):
        self.close()
        seek_sec = max(0.0, float(seek_sec))
        self.start_sec = seek_sec
        cmd = ["ffmpeg", "-v", "error", "-threads", "0"]
        if self._use_hwaccel and self.vaapi_device:
            cmd += ["-hwaccel", "vaapi", "-hwaccel_device", self.vaapi_device]
        if seek_sec > 0.001:
            cmd += ["-ss", f"{seek_sec:.3f}", "-i", self.filepath]
        else:
            cmd += ["-i", self.filepath]
        cmd += [
            "-t", f"{self.duration_sec + 0.75:.3f}",
            "-an",
            "-vf", f"fps={self.fps}:round=near,scale={self.out_w}:{self.out_h},setsar=1",
            "-f", "rawvideo", "-pix_fmt", "rgba", "-",
        ]
        try:
            self._proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=self.frame_bytes,
            )
        except Exception as exc:
            _log.debug("Export pipe open note (%s): %s", self.filepath, exc)
            self._proc = None

    def read_raw_frame_at(self, src_time: float) -> tuple[int, int, bytes] | None:
        """Returns top-down (width, height, RGBA8888 bytes) with zero QImage copies for GPU texture upload."""
        if self._av_container is not None and self._av_stream is not None:
            t = max(0.0, float(src_time))
            tb = float(self._av_stream.time_base) if self._av_stream.time_base else (1.0 / 1000.0)
            need_seek = (self._av_iter is None) or (t < self._av_last_pts - 0.04) or (t > self._av_last_pts + 2.0)
            try:
                if need_seek:
                    self._av_container.seek(int(t * 1_000_000), any_frame=False, backward=True)
                    self._av_iter = self._av_container.decode(self._av_stream)
                    self._av_last_pts = -1e9
                target_frame = None
                for frame in self._av_iter:
                    pts_sec = float(frame.pts * tb) if frame.pts is not None else t
                    self._av_last_pts = pts_sec
                    target_frame = frame
                    if pts_sec >= t - (0.5 / self.fps):
                        break
                if target_frame is not None:
                    rgba = target_frame.reformat(width=self.out_w, height=self.out_h, format="rgba")
                    arr = rgba.to_ndarray()
                    self._last_raw = (self.out_w, self.out_h, arr.tobytes())
                    self._last_img = None
                return self._last_raw
            except Exception as exc:
                _log.debug("Export PyAV read error (%s); switching to FFmpeg pipe: %s", self.filepath, exc)
                self._close_pyav()
                self._start_pipe(src_time)
                self._next_idx = 0

        rel = max(0.0, src_time - self.start_sec)
        target_idx = int(round(rel * self.fps))
        if self._proc is None or target_idx < self._next_idx - 1 or target_idx > self._next_idx + self.fps * 2:
            self._start_pipe(src_time)
            self._next_idx = 0
            target_idx = 0

        if self._proc is None or self._proc.stdout is None:
            return self._last_raw

        while self._next_idx <= target_idx:
            raw = self._proc.stdout.read(self.frame_bytes)
            if not raw or len(raw) < self.frame_bytes:
                if self._next_idx == 0 and self._use_hwaccel:
                    self._use_hwaccel = False
                    self._start_pipe(src_time)
                    self._next_idx = 0
                    if self._proc and self._proc.stdout:
                        raw = self._proc.stdout.read(self.frame_bytes)
                        if raw and len(raw) == self.frame_bytes:
                            self._last_raw = (self.out_w, self.out_h, raw)
                            self._last_img = None
                            self._next_idx += 1
                            continue
                break
            self._last_raw = (self.out_w, self.out_h, raw)
            self._last_img = None
            self._next_idx += 1
        return self._last_raw

    def read_frame_at(self, src_time: float) -> QImage | None:
        raw_res = self.read_raw_frame_at(src_time)
        if raw_res is None:
            return self._last_img
        if self._last_img is None:
            rw, rh, raw = raw_res
            self._last_img = QImage(raw, rw, rh, rw * 4, QImage.Format_RGBA8888).copy()
        return self._last_img

    def _close_pyav(self):
        if self._av_container is not None:
            try:
                self._av_container.close()
            except Exception as exc:
                _log.debug("Export PyAV close note: %s", exc)
            self._av_container = None
            self._av_stream = None
            self._av_iter = None

    def close(self):
        self._last_img = None
        self._last_raw = None
        self._close_pyav()
        if self._proc is not None:
            try:
                if self._proc.stdout:
                    self._proc.stdout.close()
            except OSError as exc:
                _log.debug("Reader stdout close note: %s", exc)
            try:
                self._proc.terminate()
                self._proc.wait(timeout=1.0)
            except Exception as exc:
                _log.debug("Reader terminate fallback to kill: %s", exc)
                try:
                    self._proc.kill()
                    self._proc.wait(timeout=1.0)
                except Exception as kill_exc:
                    _log.debug("Reader kill note: %s", kill_exc)
            self._proc = None


def _has_active_grading_dict(values: dict | None) -> bool:
    if not values:
        return False
    if str(values.get("lut_path", "") or "").strip() and int(values.get("lut_intensity", 100) or 0) > 0:
        return True
    return any(int(values.get(k, 0) or 0) != 0 for k in ("exposure", "contrast", "saturation", "temperature", "gamma"))


def _has_cube_lut_dict(values: dict | None) -> bool:
    if not values:
        return False
    return bool(str(values.get("lut_path", "") or "").strip() and int(values.get("lut_intensity", 100) or 0) > 0)


def _grading_to_vaapi_procamp(values: dict | None) -> str:
    """Converts basic Exposure/Contrast/Saturation grading into zero-copy Intel/AMD procamp_vaapi.
    Returns empty string if Temperature, Gamma, or a 3D LUT are active (handled in CPU/Compositor)."""
    if not values or _has_cube_lut_dict(values):
        return ""
    if int(values.get("temperature", 0) or 0) != 0 or int(values.get("gamma", 0) or 0) != 0:
        return ""
    exp = max(-100, min(100, int(values.get("exposure", 0) or 0)))
    con = max(-100, min(100, int(values.get("contrast", 0) or 0)))
    sat = max(-100, min(100, int(values.get("saturation", 0) or 0)))
    if exp == 0 and con == 0 and sat == 0:
        return ""
    parts = []
    if exp != 0:
        parts.append(f"b={exp * 0.5:.2f}")
    if con != 0:
        parts.append(f"c={max(0.2, 1.0 + con / 100.0):.3f}")
    if sat != 0:
        parts.append(f"s={max(0.0, 1.0 + sat / 100.0):.3f}")
    return "procamp_vaapi=" + ":".join(parts)


# Static pixel-only Video FX with exact, dimension-preserving FFmpeg filters in fx_to_ffmpeg().
# Motion/keying/mask/dynamic FX stay on UnifiedCompositor for 100% preview parity.
FFMPEG_SAFE_NATIVE_FX_IDS = {
    "bw", "sepia", "vintage_90s", "cyber_neon", "warm_sunset", "cold_steel",
    "invert_colors", "posterize", "solarize", "noir_contrast",
    "gaussian_blur", "radial_blur", "motion_blur", "dir_blur", "tilt_shift", "dream_glow", "sharpen",
    "rgb_split", "vhs_scanlines", "crt_tv", "film_grain", "halftone",
    "vignette", "velocity_vignette", "dual_rim_light", "warm_sunbeam", "fog_haze",
    "light_leak_red", "bloom_highlight", "hdr_glow",
    "mirror_h", "mirror_v", "fisheye", "pinch_bulge",
    "letterbox", "pillarbox",
}

# FX that animate over time and therefore prevent an overlay clip from being baked into a single static PNG.
_OVERLAY_DYNAMIC_FX_IDS = {
    "beat_flash", "strobe_flash", "wave_ripple", "film_grain", "lens_flare",
    "camera_shake", "impact_shake", "impact_rgb", "slow_zoom", "slow_zoom_out",
    "pan_left", "pan_right", "orbit_drift", "heartbeat_pulse", "rotate_spin",
    "glitch_slices", "particle_rain", "time_echo",
}


def _is_static_overlay_clip(
    ov,
    t_mid: float,
    joined_out_ids: set,
    joined_in_ids: set,
    joined_spans: list[tuple[int, float, float]],
) -> bool:
    """Returns True if an overlay clip can be pre-rendered ONCE to a full-stage transparent PNG
    and composited natively in FFmpeg without losing preview parity."""
    if ov.media_type not in ("image", "text", "shape", "light", "marker", "placeholder"):
        return False
    if ov.media_type == "text" and str(getattr(ov, "text_anim", "None") or "None") != "None":
        return False
    if getattr(ov, "bones", None):
        return False
    if getattr(ov, "blend_mode", "Normal") != "Normal":
        return False
    kfs = getattr(ov, "keyframes", None) or {}
    if any(bool(v) for k, v in kfs.items() if k != "volume"):
        return False
    for fx in (getattr(ov, "fx_stack", None) or []):
        if fx.get("enabled", True) and fx.get("id") in _OVERLAY_DYNAMIC_FX_IDS:
            return False
    # Solo & joined transitions on the overlay require per-frame compositor
    lt = t_mid - ov.start_sec
    rem = (ov.start_sec + ov.duration_sec) - t_mid
    if getattr(ov, "transition_in", "None") != "None" and ov.clip_id not in joined_in_ids:
        in_d = max(0.05, min(ov.duration_sec * 0.48, float(getattr(ov, "transition_in_dur", getattr(ov, "transition_dur", 0.6)))))
        if lt < in_d:
            return False
    if getattr(ov, "transition_out", "None") != "None" and ov.clip_id not in joined_out_ids:
        out_d = max(0.05, min(ov.duration_sec * 0.48, float(getattr(ov, "transition_out_dur", getattr(ov, "transition_dur", 0.6)))))
        if rem < out_d:
            return False
    for jt, ts, te in joined_spans:
        if jt == ov.track_index and ts <= t_mid <= te:
            return False
    return True


def _plan_export_segments(
    flat_clips: list,
    tracks: list,
    total_dur: float,
    fps: int,
    out_w: int,
    out_h: int,
    apply_to_all: bool,
    color_values: dict | None,
    probe_map: dict,
    min_direct_sec: float = 1.0,
) -> list[dict]:
    """Splits the export timeline into exact integer-frame segments (4-Tier Hybrid Pipeline):
    1. 'gpu_direct': single plain 1.0x full-frame video matching aspect ratio (100% zero-copy VAAPI VRAM)
    2. 'ffmpeg_direct': single video with speed, crop, aspect padding, non-LUT grading, and/or FFmpeg-native Video FX
    3. 'ffmpeg_overlay': Tier 1/2 base video + 1 or more static overlays baked ONCE to a transparent PNG -> native FFmpeg overlay
    4. 'compositor': dynamic segments (2D bone rig, animated text/mograph, Particle Rain, transitions, visual keyframes, 3D LUTs, PiP).
    """
    fps = max(1, int(fps))
    total_frames = max(1, int(round(float(total_dur) * fps)))
    global_has_lut = apply_to_all and _has_cube_lut_dict(color_values)
    global_grade_filter = _grading_to_ffmpeg_filter(color_values) if (apply_to_all and not global_has_lut) else ""
    if global_has_lut:
        return [{"kind": "compositor", "f_start": 0, "f_end": total_frames, "reason": "global 3D LUT (.cube)"}]

    def _tr_vis(tidx: int) -> bool:
        if 0 <= tidx < len(tracks):
            return bool(tracks[tidx].get("visible", True))
        return True

    v_types = ("video", "image", "text", "shape", "marker", "light", "placeholder", "mograph", "adjustment")
    vis_clips = [c for c in flat_clips if c.media_type in v_types and _tr_vis(c.track_index)]

    # Identify joined transitions on each track
    by_track: dict[int, list] = {}
    for c in vis_clips:
        if c.media_type in ("video", "image", "text", "shape", "placeholder", "adjustment"):
            by_track.setdefault(c.track_index, []).append(c)

    joined_out_ids, joined_in_ids = set(), set()
    joined_spans: list[tuple[int, float, float]] = []
    for tidx, clist in by_track.items():
        clist.sort(key=lambda c: c.start_sec)
        for i in range(len(clist) - 1):
            ca, cb = clist[i], clist[i + 1]
            cut_t = ca.start_sec + ca.duration_sec
            if abs(cb.start_sec - cut_t) <= 0.12 and getattr(ca, "transition_out", "None") != "None" and getattr(cb, "transition_in", "None") != "None":
                joined_out_ids.add(ca.clip_id)
                joined_in_ids.add(cb.clip_id)
                d_out = float(getattr(ca, "transition_out_dur", getattr(ca, "transition_dur", 0.6)))
                d_in = float(getattr(cb, "transition_in_dur", getattr(cb, "transition_dur", 0.6)))
                dur = max(0.1, min(ca.duration_sec * 0.9, cb.duration_sec * 0.9, (d_out + d_in) * 0.5))
                joined_spans.append((tidx, cut_t - dur * 0.5, cut_t + dur * 0.5))

    boundaries = {0, total_frames}

    def _add_t(sec: float):
        fi = max(0, min(total_frames, int(round(float(sec) * fps))))
        boundaries.add(fi)

    for c in vis_clips:
        _add_t(c.start_sec)
        _add_t(c.start_sec + c.duration_sec)
        if getattr(c, "transition_in", "None") != "None" and c.clip_id not in joined_in_ids:
            in_d = max(0.05, min(c.duration_sec * 0.48, float(getattr(c, "transition_in_dur", getattr(c, "transition_dur", 0.6)))))
            _add_t(c.start_sec + in_d)
        if getattr(c, "transition_out", "None") != "None" and c.clip_id not in joined_out_ids:
            out_d = max(0.05, min(c.duration_sec * 0.48, float(getattr(c, "transition_out_dur", getattr(c, "transition_dur", 0.6)))))
            _add_t(c.start_sec + c.duration_sec - out_d)
    for _, ts, te in joined_spans:
        _add_t(ts)
        _add_t(te)

    pts = sorted(boundaries)
    out_aspect = float(out_w) / max(1.0, float(out_h))

    def _classify_base_video(c, t_mid: float) -> tuple[str, dict]:
        """Returns (kind, meta) where kind is 'gpu_direct', 'ffmpeg_direct', or 'compositor'."""
        if c.media_type != "video" or not getattr(c, "filepath", ""):
            return "compositor", {"reason": f"{c.media_type} layer"}
        is_pre_rev = bool(getattr(c, "reversed_filepath", "") and c.filepath == getattr(c, "reversed_filepath", ""))
        if getattr(c, "reversed", False) and not is_pre_rev:
            return "compositor", {"reason": "legacy reversed clip"}
        if getattr(c, "bones", None):
            return "compositor", {"reason": "2D bone rig"}
        if getattr(c, "bg_removed", False):
            return "compositor", {"reason": "background removal"}
        if (getattr(c, "chroma_key", None) or {}).get("enabled", False):
            return "compositor", {"reason": "chroma key"}
        if getattr(c, "blend_mode", "Normal") != "Normal":
            return "compositor", {"reason": f"blend mode ({c.blend_mode})"}

        # Ignore audio-only 'volume' keyframes so Auto-Ducking never blocks Direct GPU video export
        kfs = getattr(c, "keyframes", None) or {}
        if any(bool(v) for k, v in kfs.items() if k != "volume"):
            return "compositor", {"reason": "visual keyframes"}

        if (
            abs(float(getattr(c, "pos_x", 0.5)) - 0.5) > 0.002
            or abs(float(getattr(c, "pos_y", 0.5)) - 0.5) > 0.002
            or abs(float(getattr(c, "scale", 1.0)) - 1.0) > 0.002
            or abs(float(getattr(c, "scale_x", 1.0)) - 1.0) > 0.002
            or abs(float(getattr(c, "scale_y", 1.0)) - 1.0) > 0.002
            or abs(float(getattr(c, "rotation", 0.0))) > 0.1
            or float(getattr(c, "opacity", 100.0)) < 99.5
        ):
            return "compositor", {"reason": "clip transform/opacity"}

        # Check Video FX stack: allow FFmpeg-safe static pixel FX natively in C (and sharpen in VAAPI VRAM)
        fx_filters: list[str] = []
        active_fx_ids: list[str] = []
        vaapi_sharpness_flt = ""
        enabled_fxs = [fx for fx in (getattr(c, "fx_stack", None) or []) if fx.get("enabled", True)]
        for fx in enabled_fxs:
            fid = str(fx.get("id", ""))
            if fid not in FFMPEG_SAFE_NATIVE_FX_IDS:
                return "compositor", {"reason": f"video FX ({fid})"}
            flt = fx_to_ffmpeg(fx)
            if not flt:
                return "compositor", {"reason": f"video FX ({fid})"}
            fx_filters.append(flt)
            active_fx_ids.append(fid)
        if len(enabled_fxs) == 1 and active_fx_ids[0] == "sharpen":
            s_int = max(0, min(100, int(enabled_fxs[0].get("intensity", 55) or 0)))
            vaapi_sharpness_flt = f"sharpness_vaapi=sharpness={max(1, min(64, int(round(s_int * 0.64))))}"

        # Solo & joined transitions
        lt = t_mid - c.start_sec
        rem = (c.start_sec + c.duration_sec) - t_mid
        if getattr(c, "transition_in", "None") != "None" and c.clip_id not in joined_in_ids:
            in_d = max(0.05, min(c.duration_sec * 0.48, float(getattr(c, "transition_in_dur", getattr(c, "transition_dur", 0.6)))))
            if lt < in_d:
                return "compositor", {"reason": "transition in"}
        if getattr(c, "transition_out", "None") != "None" and c.clip_id not in joined_out_ids:
            out_d = max(0.05, min(c.duration_sec * 0.48, float(getattr(c, "transition_out_dur", getattr(c, "transition_dur", 0.6)))))
            if rem < out_d:
                return "compositor", {"reason": "transition out"}
        for jt, ts, te in joined_spans:
            if jt == c.track_index and ts <= t_mid <= te:
                return "compositor", {"reason": "joined transition"}

        clip_grade_dict = getattr(c, "color_grading", None) or {}
        if not apply_to_all and _has_cube_lut_dict(clip_grade_dict):
            return "compositor", {"reason": "clip 3D LUT (.cube)"}
        clip_grade_flt = "" if apply_to_all else _grading_to_ffmpeg_filter(clip_grade_dict)
        grade_flt = global_grade_filter if apply_to_all else clip_grade_flt
        eff_grade_dict = color_values if apply_to_all else clip_grade_dict
        vaapi_grade_flt = _grading_to_vaapi_procamp(eff_grade_dict)

        spd = max(0.25, min(4.0, float(getattr(c, "speed", 1.0))))
        crop_vals = (
            max(0.0, min(0.45, float(getattr(c, "crop_left", 0.0)))),
            max(0.0, min(0.45, float(getattr(c, "crop_right", 0.0)))),
            max(0.0, min(0.45, float(getattr(c, "crop_top", 0.0)))),
            max(0.0, min(0.45, float(getattr(c, "crop_bottom", 0.0)))),
        )
        has_crop = any(v > 0.001 for v in crop_vals)

        meta = probe_map.get(c.filepath)
        pad_aspect = False
        same_dims = False
        if meta and meta.get("width") and meta.get("height"):
            sw_m = float(meta["width"]) * (1.0 - crop_vals[0] - crop_vals[1])
            sh_m = float(meta["height"]) * (1.0 - crop_vals[2] - crop_vals[3])
            src_aspect = sw_m / max(1.0, sh_m)
            pad_aspect = abs(src_aspect - out_aspect) > 0.02
            same_dims = (not has_crop) and (int(meta["width"]) == int(out_w)) and (int(meta["height"]) == int(out_h))
        else:
            pad_aspect = True

        # Speed (setpts), basic Exposure/Contrast/Saturation (procamp_vaapi), and Sharpen (sharpness_vaapi)
        # run 100% inside GPU VRAM without downloading frames to system RAM!
        cpu_reasons = []
        if has_crop:
            cpu_reasons.append("crop")
        if pad_aspect:
            cpu_reasons.append("aspect pad")
        if grade_flt and not vaapi_grade_flt:
            cpu_reasons.append("grade: temp/gamma")
        if fx_filters and not vaapi_sharpness_flt:
            cpu_reasons.append("fx: " + ",".join(active_fx_ids))

        needs_cpu_vf = bool(cpu_reasons)
        info = {
            "speed": spd,
            "crop_vals": crop_vals if has_crop else None,
            "pad_aspect": pad_aspect,
            "grade_filter": grade_flt,
            "vaapi_grade_filter": vaapi_grade_flt,
            "vaapi_sharpness_filter": vaapi_sharpness_flt,
            "clip_grade_filter": clip_grade_flt,
            "global_grade_filter": global_grade_filter,
            "fx_filters": fx_filters,
            "same_dims": same_dims,
            "direct_reason": ", ".join(cpu_reasons),
        }
        return ("ffmpeg_direct" if needs_cpu_vf else "gpu_direct"), info

    raw_segs: list[dict] = []
    for i in range(len(pts) - 1):
        f0, f1 = pts[i], pts[i + 1]
        if f1 <= f0:
            continue
        t_mid = (f0 + f1) / (2.0 * fps)
        active = [c for c in vis_clips if c.start_sec <= t_mid <= c.start_sec + c.duration_sec]
        active.sort(key=lambda c: c.track_index, reverse=True)  # bottom-to-top, matching UnifiedCompositor

        if len(active) == 1:
            c = active[0]
            kind, meta_d = _classify_base_video(c, t_mid)
            if kind in ("gpu_direct", "ffmpeg_direct"):
                spd = float(meta_d["speed"])
                src_start = max(0.0, float(c.source_offset) + max(0.0, (f0 / float(fps)) - float(c.start_sec)) * spd)
                raw_segs.append({
                    "kind": kind,
                    "f_start": f0,
                    "f_end": f1,
                    "clip": c,
                    "src_start": src_start,
                    **meta_d,
                })
            else:
                raw_segs.append({"kind": "compositor", "f_start": f0, "f_end": f1, "reason": meta_d.get("reason", "composited")})
        elif len(active) >= 2:
            base_c = active[0]
            overlays = active[1:]
            base_kind, meta_d = _classify_base_video(base_c, t_mid)
            if base_kind in ("gpu_direct", "ffmpeg_direct") and all(
                _is_static_overlay_clip(ov, t_mid, joined_out_ids, joined_in_ids, joined_spans)
                for ov in overlays
            ):
                spd = float(meta_d["speed"])
                src_start = max(0.0, float(base_c.source_offset) + max(0.0, (f0 / float(fps)) - float(base_c.start_sec)) * spd)
                raw_segs.append({
                    "kind": "ffmpeg_overlay",
                    "f_start": f0,
                    "f_end": f1,
                    "clip": base_c,
                    "overlays": list(overlays),
                    "overlay_ids": tuple(ov.clip_id for ov in overlays),
                    "src_start": src_start,
                    **meta_d,
                })
            else:
                rsn = meta_d.get("reason") if base_kind == "compositor" else "dynamic overlapping layers"
                raw_segs.append({"kind": "compositor", "f_start": f0, "f_end": f1, "reason": rsn})
        else:
            raw_segs.append({"kind": "compositor", "f_start": f0, "f_end": f1, "reason": "blank gap"})

    def _can_merge(a: dict, b: dict) -> bool:
        if a["kind"] != b["kind"] or a["f_end"] != b["f_start"]:
            return False
        if a["kind"] == "compositor":
            return True
        if a["clip"].clip_id != b["clip"].clip_id:
            return False
        if a["kind"] == "ffmpeg_overlay":
            return a.get("overlay_ids") == b.get("overlay_ids")
        return True

    merged: list[dict] = []
    for seg in raw_segs:
        if merged and _can_merge(merged[-1], seg):
            merged[-1]["f_end"] = seg["f_end"]
        else:
            merged.append(seg)

    # Demote tiny direct slivers (< min_direct_sec) into compositor to avoid subprocess overhead
    min_frames = int(round(max(0.5, float(min_direct_sec)) * fps))
    final_segs: list[dict] = []
    for seg in merged:
        if seg["kind"] in ("gpu_direct", "ffmpeg_direct", "ffmpeg_overlay") and (seg["f_end"] - seg["f_start"]) < min_frames:
            seg = {"kind": "compositor", "f_start": seg["f_start"], "f_end": seg["f_end"], "reason": "short clip segment"}
        if final_segs and _can_merge(final_segs[-1], seg):
            final_segs[-1]["f_end"] = seg["f_end"]
        else:
            final_segs.append(seg)

    return final_segs or [{"kind": "compositor", "f_start": 0, "f_end": total_frames, "reason": "empty timeline"}]


def _build_direct_segment_cmd(
    filepath: str,
    src_start: float,
    seg_frames: int,
    fps: int,
    out_w: int,
    out_h: int,
    out_path: str,
    vaapi_dev: str | None = None,
    pure_vaapi: bool = True,
    enc_threads: int = 2,
    encoder_kind: str | None = None,
    crf_val: int = 20,
    speed: float = 1.0,
    crop_vals: tuple[float, float, float, float] | None = None,
    pad_aspect: bool = False,
    grade_filter: str = "",
    same_dims: bool = False,
    hwaccel_decode: bool = False,
    fx_filters: list[str] | None = None,
    overlay_png: str | None = None,
    clip_grade_filter: str = "",
    global_grade_filter: str = "",
    vaapi_grade_filter: str = "",
    vaapi_sharpness_filter: str = "",
    pure_cuda: bool = False,
) -> list[str]:
    """Builds a zero-Python FFmpeg segment command with exact frame count and matching concat stream params.
    - Tier 1 VAAPI (Intel/AMD): 100% zero-copy VRAM decode -> setpts -> scale_vaapi -> procamp_vaapi/sharpness_vaapi -> h264_vaapi.
    - Tier 1 CUDA (NVIDIA): 100% zero-copy VRAM decode -> setpts -> scale_cuda -> h264_nvenc.
    - Tier 2 (ffmpeg_direct): native C FFmpeg filters -> VAAPI/NVENC/x264.
    - Tier 3 (ffmpeg_overlay): Tier 1/2 base video + pre-rendered transparent overlay PNG -> native C overlay -> VAAPI/NVENC/x264."""
    src_start = max(0.0, float(src_start))
    seg_frames = max(1, int(seg_frames))
    fps = max(1, int(fps))
    gop = fps * 2
    spd = max(0.25, min(4.0, float(speed)))
    fx_list = [f for f in (fx_filters or []) if f]
    has_overlay = bool(overlay_png)
    has_cpu_only_grade = bool(grade_filter) and not bool(vaapi_grade_filter)
    has_cpu_only_fx = bool(fx_list) and not bool(vaapi_sharpness_filter)
    has_vaapi_blockers = bool(crop_vals) or bool(pad_aspect) or has_cpu_only_grade or has_cpu_only_fx or has_overlay
    has_cuda_blockers = bool(crop_vals) or bool(pad_aspect) or bool(grade_filter) or bool(clip_grade_filter) or bool(global_grade_filter) or bool(fx_list) or has_overlay

    kind = encoder_kind or ("vaapi" if vaapi_dev else "libx264")
    use_pure_vaapi = (kind == "vaapi") and bool(vaapi_dev) and pure_vaapi and (not has_vaapi_blockers)
    use_pure_cuda = (kind == "nvenc") and pure_cuda and (not has_cuda_blockers)

    cmd = ["ffmpeg", "-y", "-loglevel", "warning", "-stats", "-threads", str(enc_threads)]

    if use_pure_vaapi:
        cmd += ["-hwaccel", "vaapi", "-hwaccel_device", vaapi_dev, "-hwaccel_output_format", "vaapi"]
    elif use_pure_cuda:
        cmd += ["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"]
    elif kind == "vaapi" and vaapi_dev and hwaccel_decode:
        cmd += ["-hwaccel", "vaapi", "-hwaccel_device", vaapi_dev, "-vaapi_device", vaapi_dev]
    elif kind == "vaapi" and vaapi_dev:
        cmd += ["-vaapi_device", vaapi_dev]

    if src_start > 0.001:
        cmd += ["-ss", f"{src_start:.3f}", "-i", filepath]
    else:
        cmd += ["-i", filepath]

    if has_overlay:
        cmd += ["-loop", "1", "-i", str(overlay_png)]

    if kind == "vaapi" and vaapi_dev:
        enc = ["-c:v", "h264_vaapi", "-qp", str(int(crf_val)), "-g", str(gop), "-bf", "0"]
    elif kind == "nvenc":
        enc = ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", str(int(crf_val)), "-g", str(gop), "-bf", "0"]
    else:
        enc = ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(int(crf_val)), "-g", str(gop), "-bf", "0"]

    if use_pure_vaapi:
        va_parts = []
        if abs(spd - 1.0) > 0.01:
            va_parts.append(f"setpts=(PTS-STARTPTS)/{spd:.4f}")
        va_parts.append("scale_vaapi=format=nv12" if same_dims else f"scale_vaapi=w={out_w}:h={out_h}:format=nv12")
        if vaapi_grade_filter:
            va_parts.append(vaapi_grade_filter)
        if vaapi_sharpness_filter:
            va_parts.append(vaapi_sharpness_filter)
        va_parts.append("setsar=1")
        vf = ",".join(va_parts)
        cmd += ["-an", "-vf", vf, "-r", str(fps), "-frames:v", str(seg_frames), *enc, "-video_track_timescale", "90000", out_path]
        return cmd

    if use_pure_cuda:
        cu_parts = []
        if abs(spd - 1.0) > 0.01:
            cu_parts.append(f"setpts=(PTS-STARTPTS)/{spd:.4f}")
        cu_parts.append("scale_cuda=format=nv12" if same_dims else f"scale_cuda=w={out_w}:h={out_h}:format=nv12")
        cu_parts.append("setsar=1")
        vf = ",".join(cu_parts)
        cmd += ["-an", "-vf", vf, "-r", str(fps), "-frames:v", str(seg_frames), *enc, "-video_track_timescale", "90000", out_path]
        return cmd

    base_parts = []
    if abs(spd - 1.0) > 0.01:
        base_parts.append(f"setpts=(PTS-STARTPTS)/{spd:.4f}")
    # Drop to the target fps BEFORE crop/scale/FX so CPU filters only touch output frames
    # (a 60 fps source previously ran every filter on 2.5x more frames, then dropped them).
    base_parts.append(f"fps={fps}")
    if crop_vals and any(v > 0.001 for v in crop_vals):
        cl, cr, ct, cb = crop_vals
        w_f = max(0.1, round(1.0 - cl - cr, 4))
        h_f = max(0.1, round(1.0 - ct - cb, 4))
        base_parts.append(f"crop=iw*{w_f}:ih*{h_f}:iw*{cl:.4f}:ih*{ct:.4f}")
    if pad_aspect:
        base_parts.append(f"scale={out_w}:{out_h}:force_original_aspect_ratio=decrease,pad={out_w}:{out_h}:(ow-iw)/2:(oh-ih)/2:black")
    elif not same_dims:
        base_parts.append(f"scale={out_w}:{out_h}")
    base_parts.extend(fx_list)

    if has_overlay:
        # Per-clip grading applies to base video BEFORE overlay; global grading applies AFTER overlay.
        if clip_grade_filter:
            base_parts.append(clip_grade_filter)
        base_parts.append("setsar=1")
        post_parts = []
        if global_grade_filter:
            post_parts.append(global_grade_filter)
        post_parts.append("setsar=1")
        if kind == "vaapi" and vaapi_dev:
            post_parts.append("format=nv12,hwupload")
        else:
            post_parts.append("format=yuv420p")
        fgraph = (
            f"[0:v]{','.join(base_parts)}[vbase];"
            f"[vbase][1:v]overlay=0:0:shortest=1:format=auto,{','.join(post_parts)}[vfinal]"
        )
        cmd += [
            "-an",
            "-filter_complex", fgraph,
            "-map", "[vfinal]",
            "-r", str(fps),
            "-frames:v", str(seg_frames),
            *enc,
            "-video_track_timescale", "90000",
            out_path,
        ]
        return cmd

    eff_grade = grade_filter or global_grade_filter or clip_grade_filter
    if eff_grade:
        base_parts.append(eff_grade)
    base_parts.append("setsar=1")
    if kind == "vaapi" and vaapi_dev:
        base_parts.append("format=nv12,hwupload")
    else:
        base_parts.append("format=yuv420p")
    vf = ",".join(base_parts)
    cmd += [
        "-an",
        "-vf", vf,
        "-r", str(fps),
        "-frames:v", str(seg_frames),
        *enc,
        "-video_track_timescale", "90000",
        out_path,
    ]
    return cmd


class CompositorExportWorker(QThread):
    """Unified Single-Engine Export Worker (Memory-Optimized):
    - Closes finished video decoder subprocesses immediately (caps active decoders to 3)
    - Bypasses & purges preview QImage caches during export so RAM stays flat on 8 GB systems
    - Pre-renders reversed clips in RAM-safe 5s chunks instead of spawning FFmpeg per frame
    - Drains FFmpeg stderr asynchronously to prevent 64 KB pipe deadlocks on long projects"""
    progress = Signal(int)
    log_line = Signal(str)
    finished_ok = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        clips: list,
        tracks: list,
        settings_data: dict,
        output_path: str,
        use_vaapi: bool = True,
        color_values: dict | None = None,
        apply_to_all: bool = True,
        export_preset: str = "project_mp4",
        quality_pct: int = 75,
    ):
        super().__init__()
        self.clips = clips
        self.tracks = tracks
        self.settings_data = dict(settings_data)
        self.output_path = output_path
        self.use_vaapi = bool(use_vaapi)
        self.color_values = dict(color_values or {})
        self.apply_to_all = bool(apply_to_all)
        self.export_preset = str(export_preset or "project_mp4")
        self.quality_pct = max(10, min(100, int(quality_pct)))
        self._proc = None
        self._cancelled = False

    def cancel(self):
        self._cancelled = True
        if self._proc and self._proc.poll() is None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=1.5)
            except Exception as exc:
                _log.debug("FFmpeg terminate fallback to kill: %s", exc)
                try:
                    self._proc.kill()
                except OSError as kill_exc:
                    _log.debug("FFmpeg kill note: %s", kill_exc)

    def run(self):
        from compositor import UnifiedCompositor, clear_compositor_caches
        from media_engine import extract_video_frame, probe_media

        clear_compositor_caches()

        preset_info = EXPORT_PRESET_BY_ID.get(self.export_preset, EXPORT_PRESETS[0])
        w = int(preset_info["width"]) if preset_info.get("width") else int(self.settings_data["width"])
        h = int(preset_info["height"]) if preset_info.get("height") else int(self.settings_data["height"])
        if self.export_preset == "gif":
            proj_w = max(2, int(self.settings_data["width"]))
            proj_h = max(2, int(self.settings_data["height"]))
            w = min(proj_w, 720)
            h = max(2, int(round(w * (proj_h / float(proj_w)))))
            w -= w % 2
            h -= h % 2
        fps = int(preset_info["fps"]) if preset_info.get("fps") else max(1, int(self.settings_data["fps"]))
        crf_val = quality_pct_to_crf(self.quality_pct)
        enc_kind, hw_vaapi_dev = select_video_encoder(self.settings_data, use_hw_override=self.use_vaapi)
        active_enc = [enc_kind, hw_vaapi_dev]
        enc_threads = 0

        flat = _flatten_clips(self.clips)
        total_dur = max([c.start_sec + c.duration_sec for c in flat], default=5.0)
        total_frames = max(1, int(round(total_dur * fps)))

        clip_end_map: dict[str, float] = {
            c.clip_id: float(c.start_sec + c.duration_sec) for c in flat
        }

        probe_cache: dict[str, dict] = {}
        image_cache: dict[str, QImage] = {}
        video_readers: dict[str, _SequentialVideoReader] = {}
        reversed_paths: dict[str, str] = {}
        tmp_dir = Path(tempfile.mkdtemp(prefix="slicut_exp_", dir=_pick_temp_root(int(total_dur * 6 * 1048576) + 512 * 1048576)))
        cur_frame_idx = [0]
        stderr_lines: deque[str] = deque(maxlen=200)
        audio_thread: threading.Thread | None = None
        audio_result: list[str | None] = [None]
        audio_error: list[Exception | None] = [None]

        def _get_scaled_dims(fp: str) -> tuple[int, int]:
            meta = probe_cache.get(fp)
            if meta is None:
                meta = probe_media(fp)
                probe_cache[fp] = meta
            sw, sh = meta.get("width", w), meta.get("height", h)
            scale_f = min(1.0, float(w) / max(1.0, float(sw)), float(h) / max(1.0, float(sh)))
            rw = max(2, int(round(sw * scale_f)))
            rh = max(2, int(round(sh * scale_f)))
            return rw - (rw % 2), rh - (rh % 2)

        def _evict_finished_readers(t_now: float):
            for cid in list(video_readers.keys()):
                if t_now > clip_end_map.get(cid, 0.0) + 0.5:
                    reader = video_readers.pop(cid)
                    reader.close()

        def _enforce_reader_cap():
            while len(video_readers) >= MAX_OPEN_VIDEO_READERS:
                oldest_cid = min(video_readers.keys(), key=lambda k: video_readers[k].last_used_frame)
                video_readers.pop(oldest_cid).close()

        # Pre-render any reversed video clips safely in 5-second chunks before piping starts
        for c in flat:
            if self._cancelled:
                break
            is_pre_rev = bool(getattr(c, "reversed_filepath", "") and c.filepath == getattr(c, "reversed_filepath", ""))
            if c.media_type == "video" and c.filepath and getattr(c, "reversed", False) and not is_pre_rev:
                self.log_line.emit(f"Pre-rendering reversed clip safely in chunks: {c.name}...")
                rw, rh = _get_scaled_dims(c.filepath)
                spd = max(0.25, min(4.0, getattr(c, "speed", 1.0)))
                rev_mp4 = _prepare_reversed_video_file(
                    c.filepath, c.source_offset, c.duration_sec * spd, fps, rw, rh, tmp_dir, c.clip_id,
                    cancel_check=lambda: self._cancelled,
                )
                if rev_mp4:
                    reversed_paths[c.clip_id] = rev_mp4

        def frame_provider(clip, src_time: float) -> QImage | None:
            fp = clip.filepath
            if not fp:
                return None
            if clip.media_type == "image":
                if fp not in image_cache:
                    im = QImage(fp)
                    if not im.isNull():
                        if im.width() > w * 2:
                            im = im.scaledToWidth(w * 2, Qt.SmoothTransformation)
                        image_cache[fp] = im
                return image_cache.get(fp)

            # Legacy reversed clip (not yet pre-rendered into Media Bin)
            is_pre_rev = bool(getattr(clip, "reversed_filepath", "") and clip.filepath == getattr(clip, "reversed_filepath", ""))
            if getattr(clip, "reversed", False) and not is_pre_rev:
                rev_fp = reversed_paths.get(clip.clip_id)
                if rev_fp:
                    spd = max(0.25, min(4.0, getattr(clip, "speed", 1.0)))
                    fwd_time = max(0.0, (clip.source_offset + clip.duration_sec * spd) - src_time)
                    reader = video_readers.get(clip.clip_id)
                    if reader is None:
                        _enforce_reader_cap()
                        rw, rh = _get_scaled_dims(fp)
                        reader = _SequentialVideoReader(rev_fp, 0.0, clip.duration_sec * spd, fps, rw, rh, vaapi_device=hw_vaapi_dev)
                        video_readers[clip.clip_id] = reader
                    reader.last_used_frame = cur_frame_idx[0]
                    img = reader.read_frame_at(fwd_time)
                    if img is not None and not img.isNull():
                        return img
                return extract_video_frame(fp, src_time, non_blocking=False)

            reader = video_readers.get(clip.clip_id)
            if reader is None:
                _enforce_reader_cap()
                rw, rh = _get_scaled_dims(fp)
                spd = max(0.25, min(4.0, getattr(clip, "speed", 1.0)))
                reader = _SequentialVideoReader(fp, clip.source_offset, clip.duration_sec * spd, fps, rw, rh, vaapi_device=hw_vaapi_dev)
                video_readers[clip.clip_id] = reader
            reader.last_used_frame = cur_frame_idx[0]
            img = reader.read_frame_at(src_time)
            return img if (img is not None and not img.isNull()) else extract_video_frame(fp, src_time, non_blocking=False)

        def raw_frame_provider(clip, src_time: float) -> tuple[int, int, bytes] | None:
            fp = clip.filepath
            if not fp or clip.media_type != "video":
                return None
            is_pre_rev = bool(getattr(clip, "reversed_filepath", "") and clip.filepath == getattr(clip, "reversed_filepath", ""))
            if getattr(clip, "reversed", False) and not is_pre_rev:
                rev_fp = reversed_paths.get(clip.clip_id)
                if not rev_fp:
                    return None
                spd = max(0.25, min(4.0, getattr(clip, "speed", 1.0)))
                fwd_time = max(0.0, (clip.source_offset + clip.duration_sec * spd) - src_time)
                reader = video_readers.get(clip.clip_id)
                if reader is None:
                    _enforce_reader_cap()
                    rw, rh = _get_scaled_dims(fp)
                    reader = _SequentialVideoReader(rev_fp, 0.0, clip.duration_sec * spd, fps, rw, rh, vaapi_device=hw_vaapi_dev)
                    video_readers[clip.clip_id] = reader
                reader.last_used_frame = cur_frame_idx[0]
                return reader.read_raw_frame_at(fwd_time)

            reader = video_readers.get(clip.clip_id)
            if reader is None:
                _enforce_reader_cap()
                rw, rh = _get_scaled_dims(fp)
                spd = max(0.25, min(4.0, getattr(clip, "speed", 1.0)))
                reader = _SequentialVideoReader(fp, clip.source_offset, clip.duration_sec * spd, fps, rw, rh, vaapi_device=hw_vaapi_dev)
                video_readers[clip.clip_id] = reader
            reader.last_used_frame = cur_frame_idx[0]
            return reader.read_raw_frame_at(src_time)

        def _track_visible(tidx: int) -> bool:
            if 0 <= tidx < len(self.tracks):
                return bool(self.tracks[tidx].get("visible", True))
            return True

        def _clip_has_audio(c) -> bool:
            if not c.filepath or not Path(c.filepath).exists():
                self.log_line.emit(f"Warning: Skipping missing media file for clip '{c.name}': {c.filepath}")
                return False
            if c.media_type == "audio":
                return True
            meta = probe_cache.get(c.filepath)
            if meta is None:
                meta = probe_media(c.filepath)
                probe_cache[c.filepath] = meta
            return bool(meta.get("has_audio", False))

        audio_clips = [
            c for c in flat
            if c.media_type in ("audio", "video") and not getattr(c, "muted", False)
            and _track_visible(c.track_index)
            and _clip_has_audio(c)
        ]

        def _run_audio_premix_bg():
            try:
                audio_result[0] = _premix_audio_tracks(
                    audio_clips,
                    total_dur,
                    tmp_dir,
                    log_cb=self.log_line.emit,
                    cancel_check=lambda: self._cancelled,
                )
            except Exception as exc:
                audio_error[0] = exc

        def _wait_audio_premix() -> str | None:
            if audio_thread is not None:
                audio_thread.join()
            if audio_error[0] is not None:
                raise audio_error[0]
            return audio_result[0]

        mixed_audio_wav = None
        if audio_clips and not self._cancelled:
            if self.export_preset in ("audio_mp3", "audio_wav"):
                self.log_line.emit(f"Pre-mixing {len(audio_clips)} audio clip(s) at 48kHz stereo (volumes, fades & Audio FX)...")
                try:
                    mixed_audio_wav = _premix_audio_tracks(
                        audio_clips,
                        total_dur,
                        tmp_dir,
                        log_cb=self.log_line.emit,
                        cancel_check=lambda: self._cancelled,
                    )
                except Exception as aud_exc:
                    shutil.rmtree(tmp_dir, ignore_errors=True)
                    self.failed.emit(str(aud_exc))
                    return
            else:
                self.log_line.emit(f"Pre-mixing {len(audio_clips)} audio clip(s) in parallel with video render...")
                audio_thread = threading.Thread(target=_run_audio_premix_bg, daemon=True)
                audio_thread.start()

        if self.export_preset in ("audio_mp3", "audio_wav"):
            try:
                if self._cancelled:
                    self.failed.emit("Export cancelled.")
                    return
                if not mixed_audio_wav or not Path(mixed_audio_wav).exists():
                    self.failed.emit("No active audio tracks found on the timeline to export.")
                    return
                self.progress.emit(65)
                if self.export_preset == "audio_wav":
                    self.log_line.emit("Finalizing lossless 48kHz WAV...")
                    shutil.copy2(mixed_audio_wav, self.output_path)
                    self.progress.emit(100)
                    self.finished_ok.emit(self.output_path)
                    return
                else:
                    self.log_line.emit("Encoding Audio-Only MP3 (320 kbps)...")
                    mp3_cmd = ["ffmpeg", "-y", "-v", "error", "-threads", "0", "-i", mixed_audio_wav, "-c:a", "libmp3lame", "-b:a", "320k", self.output_path]
                    rc_a, err_a = _run_cancellable_ffmpeg(mp3_cmd, cancel_check=lambda: self._cancelled)
                    if self._cancelled:
                        self.failed.emit("Export cancelled.")
                    elif rc_a == 0 and Path(self.output_path).exists():
                        self.progress.emit(100)
                        self.finished_ok.emit(self.output_path)
                    else:
                        self.failed.emit(f"MP3 encode failed: {err_a[-300:]}")
                    return
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)
                gc.collect()

        # Pre-probe unique video files so Smart-Segment planner can verify aspect ratios
        for c in flat:
            if c.media_type == "video" and c.filepath and c.filepath not in probe_cache:
                probe_cache[c.filepath] = probe_media(c.filepath)

        segments = _plan_export_segments(
            flat,
            self.tracks,
            total_dur,
            fps,
            w,
            h,
            self.apply_to_all,
            self.color_values,
            probe_cache,
            min_direct_sec=1.0,
        )
        direct_frames = sum(s["f_end"] - s["f_start"] for s in segments if s["kind"] in ("gpu_direct", "ffmpeg_direct", "ffmpeg_overlay"))
        use_hybrid = direct_frames > 0 and self.export_preset not in ("gif", "transparent_webm")

        comp = UnifiedCompositor(self.settings_data, color_values=self.color_values, apply_to_all=self.apply_to_all)
        joined_out_ids, joined_in_ids = comp.joined_edge_ids(self.clips, self.tracks)
        gop = fps * 2

        gpu_comp_box: list = [None]
        gpu_init_tried = [False]

        def _ensure_gpu_compositor():
            if gpu_init_tried[0]:
                return gpu_comp_box[0]
            gpu_init_tried[0] = True
            if not bool(self.settings_data.get("use_gpu_compositor", True)):
                return None
            try:
                from gpu_compositor import GpuCompositor, MODERNGL_AVAILABLE
                if not MODERNGL_AVAILABLE:
                    return None
                gc_inst = GpuCompositor(
                    self.settings_data,
                    w,
                    h,
                    color_values=self.color_values,
                    apply_to_all=self.apply_to_all,
                )
                gpu_comp_box[0] = gc_inst
                self.log_line.emit(f"GPU Shader Compositor active: {gc_inst.renderer_name} (ModernGL headless EGL)")
                return gc_inst
            except Exception as gpu_exc:
                _log.warning("GPU Shader Compositor unavailable; falling back to CPU: %s", gpu_exc)
                self.log_line.emit(f"GPU Shader Compositor unavailable ({gpu_exc}) — using CPU UnifiedCompositor.")
                return None

        def _drain_stderr(pipe):
            try:
                for raw_ln in iter(pipe.readline, b""):
                    txt = raw_ln.decode("utf-8", errors="replace").rstrip()
                    if txt:
                        stderr_lines.append(txt)
            except Exception as exc:
                _log.debug("FFmpeg stderr drain stopped: %s", exc)

        def _render_compositor_range(
            f_start: int,
            f_end: int,
            seg_out_path: str,
            include_audio_wav: str | None,
            done_before: int,
            max_pct: int,
            for_concat: bool,
        ) -> int:
            seg_frames = max(1, f_end - f_start)
            cur_kind, cur_vaapi = active_enc[0], active_enc[1]
            seg_cmd = ["ffmpeg", "-y", "-loglevel", "warning", "-threads", str(enc_threads)]
            if cur_kind == "vaapi" and cur_vaapi:
                seg_cmd += ["-vaapi_device", cur_vaapi]
            seg_cmd += [
                "-f", "rawvideo",
                "-pix_fmt", "rgba",
                "-s", f"{w}x{h}",
                "-r", str(fps),
                "-i", "-",
            ]
            if include_audio_wav:
                seg_cmd += ["-i", include_audio_wav]

            if cur_kind == "vaapi" and cur_vaapi:
                vf_g = "[0:v]setsar=1,format=nv12,hwupload[vfinal]"
                v_enc = ["-c:v", "h264_vaapi", "-qp", str(int(crf_val)), "-g", str(gop), "-bf", "0"]
            elif cur_kind == "nvenc":
                vf_g = "[0:v]setsar=1,format=yuv420p[vfinal]"
                v_enc = ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", str(int(crf_val)), "-g", str(gop), "-bf", "0"]
            else:
                vf_g = "[0:v]setsar=1,format=yuv420p[vfinal]"
                v_enc = ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(int(crf_val)), "-g", str(gop), "-bf", "0"]

            seg_cmd += ["-filter_complex", vf_g, "-map", "[vfinal]"]
            if include_audio_wav:
                seg_cmd += ["-map", "1:a", "-c:a", "aac", "-b:a", "192k"]
            else:
                seg_cmd += ["-an"]
            seg_cmd += v_enc
            if for_concat:
                seg_cmd += ["-video_track_timescale", "90000"]
            else:
                seg_cmd += ["-movflags", "+faststart", "-max_muxing_queue_size", "1024", "-t", f"{total_dur:.3f}"]
            seg_cmd.append(seg_out_path)

            frame_queue: queue.Queue = queue.Queue(maxsize=2)
            writer_error: list[Exception] = []

            def _stdin_writer(stdin_pipe):
                try:
                    while True:
                        payload = frame_queue.get()
                        if payload is None:
                            break
                        try:
                            stdin_pipe.write(payload)
                        except BrokenPipeError as exc:
                            writer_error.append(exc)
                            break
                        finally:
                            del payload
                except Exception as exc:
                    writer_error.append(exc)
                finally:
                    try:
                        stdin_pipe.close()
                    except OSError as exc:
                        _log.debug("FFmpeg stdin close note: %s", exc)

            self._proc = subprocess.Popen(
                seg_cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
            st_thr = threading.Thread(target=_drain_stderr, args=(self._proc.stderr,), daemon=True)
            st_thr.start()
            wr_thr = threading.Thread(target=_stdin_writer, args=(self._proc.stdin,), daemon=True)
            wr_thr.start()

            def _safe_queue_put(item) -> bool:
                while True:
                    if self._cancelled or writer_error or (self._proc and self._proc.poll() is not None):
                        return False
                    try:
                        frame_queue.put(item, timeout=0.2)
                        return True
                    except queue.Full:
                        continue

            expected_bytes = w * h * 4
            row_bytes = w * 4
            gc_eng = _ensure_gpu_compositor()
            reusable_canvas = None if gc_eng is not None else QImage(w, h, QImage.Format_RGBA8888)

            for rel_idx in range(seg_frames):
                if self._cancelled or writer_error or (self._proc and self._proc.poll() is not None):
                    break
                f_idx = f_start + rel_idx
                cur_frame_idx[0] = f_idx
                t_now = f_idx / float(fps)

                if rel_idx % 15 == 0:
                    _evict_finished_readers(t_now)

                raw_payload = None
                if gc_eng is not None:
                    try:
                        raw_payload = gc_eng.render_frame_bytes(
                            self.clips,
                            self.tracks,
                            t_now,
                            frame_provider=frame_provider,
                            raw_frame_provider=raw_frame_provider,
                            transparent_bg=False,
                            joined_out_ids=joined_out_ids,
                            joined_in_ids=joined_in_ids,
                        )
                    except Exception as gpu_rt_exc:
                        _log.warning("GPU compositor runtime error; switching to CPU fallback: %s", gpu_rt_exc)
                        self.log_line.emit(f"GPU compositor runtime error ({gpu_rt_exc}) — switching to CPU fallback...")
                        try:
                            gc_eng.release()
                        except Exception as rel_exc:
                            _log.debug("GPU compositor release note: %s", rel_exc)
                        gpu_comp_box[0] = None
                        gc_eng = None
                        reusable_canvas = QImage(w, h, QImage.Format_RGBA8888)

                if raw_payload is None:
                    if reusable_canvas is None:
                        reusable_canvas = QImage(w, h, QImage.Format_RGBA8888)
                    joined_map = comp.active_joined_transitions(self.clips, self.tracks, t_now)
                    fast_img = comp.try_fast_path_single_video(
                        self.clips, self.tracks, t_now, w, h,
                        frame_provider=frame_provider,
                        joined_out_ids=joined_out_ids,
                        joined_in_ids=joined_in_ids,
                        joined_map=joined_map,
                    )
                    if fast_img is not None:
                        rgba_img = fast_img if fast_img.format() == QImage.Format_RGBA8888 else fast_img.convertToFormat(QImage.Format_RGBA8888)
                    else:
                        rgba_img = comp.render_frame_qimage(
                            self.clips, self.tracks, t_now, w, h,
                            frame_provider=frame_provider, is_export=True, reuse_buf=reusable_canvas,
                        )

                    if rgba_img.bytesPerLine() == row_bytes:
                        raw_payload = memoryview(rgba_img.constBits())[:expected_bytes].tobytes()
                    else:
                        raw_payload = b"".join(memoryview(rgba_img.constScanLine(y))[:row_bytes].tobytes() for y in range(h))
                    rgba_img = None

                if not _safe_queue_put(raw_payload):
                    break

                if rel_idx % max(1, fps // 2) == 0:
                    pct = min(max_pct, int(((done_before + rel_idx) / float(total_frames)) * max_pct))
                    self.progress.emit(pct)

            if not _safe_queue_put(None):
                try:
                    frame_queue.get_nowait()
                except queue.Empty as emp_exc:
                    _log.debug("frame_queue drain note: %s", emp_exc)
                try:
                    frame_queue.put(None, timeout=0.5)
                except queue.Full as full_exc:
                    _log.debug("frame_queue sentinel note: %s", full_exc)
            wr_thr.join(timeout=15.0)
            rc = self._proc.wait()
            st_thr.join(timeout=2.0)
            if rc != 0 and not self._cancelled and active_enc[0] != "libx264":
                self.log_line.emit(f"Hardware encoder ({active_enc[0]}) failed — falling back automatically to software libx264...")
                active_enc[0] = "libx264"
                active_enc[1] = None
                return _render_compositor_range(f_start, f_end, seg_out_path, include_audio_wav, done_before, max_pct, for_concat)
            return rc

        def _bake_static_overlays_png(seg: dict, seg_idx: int) -> str | None:
            overlays = seg.get("overlays") or []
            if not overlays:
                return None
            out_png = tmp_dir / f"seg_ov_{seg_idx:03d}.png"
            t_sample = (seg["f_start"] + seg["f_end"]) / (2.0 * float(fps))
            ov_buf = QImage(w, h, QImage.Format_RGBA8888)
            ov_buf.fill(Qt.transparent)
            p = QPainter(ov_buf)
            p.setRenderHint(QPainter.Antialiasing)
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            stage_r = QRectF(0, 0, w, h)
            for ov in overlays:
                comp.draw_clip(
                    p, stage_r, ov, t_sample,
                    force_transition=("None", 1.0),
                    fast_trans=False,
                    frame_provider=frame_provider,
                    is_export=True,
                )
            p.end()
            if ov_buf.save(str(out_png), "PNG") and out_png.exists():
                return str(out_png)
            return None

        def _render_direct_segment(seg: dict, seg_out_path: str, done_before: int, max_pct: int, seg_idx: int = 0) -> int:
            seg_frames = max(1, seg["f_end"] - seg["f_start"])
            frame_re = re.compile(r"frame=\s*(\d+)")
            cur_kind, cur_vaapi = active_enc[0], active_enc[1]
            is_pure = (seg["kind"] == "gpu_direct")
            overlay_png = None
            if seg["kind"] == "ffmpeg_overlay":
                overlay_png = _bake_static_overlays_png(seg, seg_idx)
                if not overlay_png:
                    return 1
            if cur_kind == "vaapi" and cur_vaapi:
                if is_pure:
                    attempts = [("vaapi", True, False, False), ("vaapi", False, True, False), ("vaapi", False, False, False), ("libx264", False, False, False)]
                else:
                    attempts = [("vaapi", False, True, False), ("vaapi", False, False, False), ("libx264", False, False, False)]
            elif cur_kind == "nvenc":
                if is_pure:
                    attempts = [("nvenc", False, False, True), ("nvenc", False, False, False), ("libx264", False, False, False)]
                else:
                    attempts = [("nvenc", False, False, False), ("libx264", False, False, False)]
            else:
                attempts = [("libx264", False, False, False)]

            for idx_a, (try_kind, pure_vaapi, hw_dec, pure_cuda) in enumerate(attempts):
                if self._cancelled:
                    return -1
                d_cmd = _build_direct_segment_cmd(
                    seg["clip"].filepath,
                    seg["src_start"],
                    seg_frames,
                    fps,
                    w,
                    h,
                    seg_out_path,
                    vaapi_dev=(cur_vaapi if try_kind == "vaapi" else None),
                    pure_vaapi=pure_vaapi,
                    enc_threads=enc_threads,
                    encoder_kind=try_kind,
                    crf_val=crf_val,
                    speed=float(seg.get("speed", 1.0)),
                    crop_vals=seg.get("crop_vals"),
                    pad_aspect=bool(seg.get("pad_aspect", False)),
                    grade_filter=str(seg.get("grade_filter", "") or ""),
                    same_dims=bool(seg.get("same_dims", False)),
                    hwaccel_decode=hw_dec,
                    fx_filters=seg.get("fx_filters"),
                    overlay_png=overlay_png,
                    clip_grade_filter=str(seg.get("clip_grade_filter", "") or ""),
                    global_grade_filter=str(seg.get("global_grade_filter", "") or ""),
                    vaapi_grade_filter=str(seg.get("vaapi_grade_filter", "") or ""),
                    vaapi_sharpness_filter=str(seg.get("vaapi_sharpness_filter", "") or ""),
                    pure_cuda=pure_cuda,
                )
                self._proc = subprocess.Popen(
                    d_cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    text=True,
                    errors="replace",
                )
                attempt_err: deque[str] = deque(maxlen=12)
                last_tick = [time.monotonic()]
                last_frame = [-1]
                stalled = [False]
                done_evt = threading.Event()

                def _watchdog(p=self._proc, tick=last_tick, flag=stalled, ev=done_evt):
                    while not ev.wait(5.0):
                        if p.poll() is not None:
                            return
                        if time.monotonic() - tick[0] > STALL_TIMEOUT_SEC:
                            flag[0] = True
                            try:
                                p.kill()
                            except OSError:
                                pass
                            return

                threading.Thread(target=_watchdog, daemon=True).start()
                buf = ""
                err_fd = self._proc.stderr.fileno()
                while True:
                    try:
                        chunk_b = os.read(err_fd, 4096)
                    except OSError:
                        break
                    if not chunk_b:
                        break
                    buf += chunk_b.decode("utf-8", errors="replace")
                    parts = re.split(r"[\r\n]+", buf)
                    buf = parts.pop()
                    for raw_ln in parts:
                        ln = raw_ln.strip()
                        if not ln:
                            continue
                        m = frame_re.search(ln)
                        if m:
                            cur_f = min(seg_frames, int(m.group(1)))
                            pct = min(max_pct, int(((done_before + cur_f) / float(total_frames)) * max_pct))
                            self.progress.emit(pct)
                            if cur_f != last_frame[0]:
                                last_frame[0] = cur_f
                                last_tick[0] = time.monotonic()
                        elif "frame=" not in ln:
                            stderr_lines.append(ln)
                            attempt_err.append(ln)
                rc = self._proc.wait()
                done_evt.set()
                if rc == 0 and Path(seg_out_path).exists() and Path(seg_out_path).stat().st_size > 100:
                    return 0
                if not self._cancelled:
                    why = f"stalled >{int(STALL_TIMEOUT_SEC)}s and was killed" if stalled[0] else f"exit code {rc}"
                    tail = " | ".join(list(attempt_err)[-6:]) or "no error output"
                    self.log_line.emit(f"[{try_kind}] attempt failed on '{seg['clip'].name}' ({why}): {tail}")
                    _log.warning("Direct segment attempt failed (%s, %s): %s", try_kind, why, "\n".join(attempt_err))
                try:
                    Path(seg_out_path).unlink()  # free temp space (tmpfs) before the next attempt
                except OSError:
                    pass
                if idx_a + 1 < len(attempts) and not self._cancelled:
                    nxt_kind, _, _, _ = attempts[idx_a + 1]
                    if try_kind == "vaapi" and (pure_vaapi or hw_dec):
                        self.log_line.emit(f"VAAPI zero-copy fallback for '{seg['clip'].name}' — retrying with compatible decode -> VAAPI encode...")
                    elif try_kind == "nvenc" and pure_cuda:
                        self.log_line.emit(f"CUDA zero-copy fallback for '{seg['clip'].name}' — retrying with CPU decode -> NVENC encode...")
                    else:
                        self.log_line.emit(f"Encoder ({try_kind}) failed on '{seg['clip'].name}' — falling back to {nxt_kind}...")
                        if nxt_kind == "libx264":
                            active_enc[0] = "libx264"
                            active_enc[1] = None
            return 1

        try:
            if self.export_preset == "transparent_webm":
                self.log_line.emit(f"Transparent Overlay Render (VP9 WebM w/ Alpha, CRF {crf_val}): {w}x{h} @ {fps} FPS ({total_frames} frames)")
                webm_cmd = [
                    "ffmpeg", "-y", "-loglevel", "warning", "-threads", str(enc_threads),
                    "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{w}x{h}", "-r", str(fps), "-i", "-",
                ]
                mixed_audio_wav = _wait_audio_premix()
                if mixed_audio_wav:
                    webm_cmd += ["-i", mixed_audio_wav, "-map", "0:v", "-map", "1:a", "-c:a", "libopus", "-b:a", "160k"]
                else:
                    webm_cmd += ["-map", "0:v", "-an"]
                webm_cmd += [
                    "-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", "-b:v", "0", "-crf", str(crf_val),
                    "-deadline", "realtime", "-cpu-used", "4", "-auto-alt-ref", "0",
                    "-t", f"{total_dur:.3f}", self.output_path,
                ]
                self._proc = subprocess.Popen(webm_cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                st_thr = threading.Thread(target=_drain_stderr, args=(self._proc.stderr,), daemon=True)
                st_thr.start()
                gc_eng = _ensure_gpu_compositor()
                reusable_rgba = None if gc_eng is not None else QImage(w, h, QImage.Format_RGBA8888)
                row_b = w * 4
                exp_b = w * h * 4
                for f_idx in range(total_frames):
                    if self._cancelled:
                        break
                    cur_frame_idx[0] = f_idx
                    t_now = f_idx / float(fps)
                    if f_idx % 15 == 0:
                        _evict_finished_readers(t_now)
                    payload = None
                    if gc_eng is not None:
                        try:
                            payload = gc_eng.render_frame_bytes(
                                self.clips,
                                self.tracks,
                                t_now,
                                frame_provider=frame_provider,
                                raw_frame_provider=raw_frame_provider,
                                transparent_bg=True,
                                joined_out_ids=joined_out_ids,
                                joined_in_ids=joined_in_ids,
                            )
                        except Exception as gpu_rt_exc:
                            _log.warning("GPU compositor WebM runtime error; switching to CPU fallback: %s", gpu_rt_exc)
                            try:
                                gc_eng.release()
                            except Exception as rel_exc:
                                _log.debug("GPU compositor WebM release note: %s", rel_exc)
                            gpu_comp_box[0] = None
                            gc_eng = None
                            reusable_rgba = QImage(w, h, QImage.Format_RGBA8888)
                    if payload is None:
                        if reusable_rgba is None:
                            reusable_rgba = QImage(w, h, QImage.Format_RGBA8888)
                        frame_img = comp.render_frame_qimage(
                            self.clips, self.tracks, t_now, w, h,
                            frame_provider=frame_provider, is_export=True, reuse_buf=reusable_rgba, transparent_bg=True,
                        )
                        if frame_img.bytesPerLine() == row_b:
                            payload = bytes(frame_img.constBits())[:exp_b]
                        else:
                            payload = b"".join(bytes(frame_img.constScanLine(y))[:row_b] for y in range(h))
                    try:
                        self._proc.stdin.write(payload)
                    except BrokenPipeError:
                        break
                    if f_idx % max(1, fps // 2) == 0:
                        self.progress.emit(min(98, int((f_idx / float(total_frames)) * 98)))
                try:
                    self._proc.stdin.close()
                except OSError:
                    pass
                rc = self._proc.wait()
                st_thr.join(timeout=2.0)
            elif self.export_preset == "gif":
                self.log_line.emit(f"Animated GIF Render (2-Pass Palette): {w}x{h} @ {fps} FPS ({total_frames} frames)")
                gif_tmp = tmp_dir / "gif_stage.mp4"
                rc = _render_compositor_range(0, total_frames, str(gif_tmp), None, 0, 82, for_concat=False)
                if rc == 0 and not self._cancelled and gif_tmp.exists():
                    self.log_line.emit("Generating optimal 256-color GIF palette...")
                    self.progress.emit(88)
                    pal_png = tmp_dir / "palette.png"
                    rc1, _ = _run_cancellable_ffmpeg(
                        ["ffmpeg", "-y", "-v", "error", "-threads", "0", "-i", str(gif_tmp), "-vf", f"fps={fps},scale={w}:-1:flags=lanczos,palettegen", str(pal_png)],
                        cancel_check=lambda: self._cancelled,
                    )
                    if rc1 == 0 and pal_png.exists() and not self._cancelled:
                        self.progress.emit(94)
                        rc2, _ = _run_cancellable_ffmpeg(
                            ["ffmpeg", "-y", "-v", "error", "-threads", "0", "-i", str(gif_tmp), "-i", str(pal_png),
                             "-lavfi", f"fps={fps},scale={w}:-1:flags=lanczos[x];[x][1:v]paletteuse=dither=bayer:bayer_scale=3",
                             self.output_path],
                            cancel_check=lambda: self._cancelled,
                        )
                        rc = rc2
                    else:
                        rc = rc1
            elif not use_hybrid:
                mode_lbl = (
                    f"VAAPI ({active_enc[1]})" if active_enc[0] == "vaapi"
                    else ("NVIDIA NVENC" if active_enc[0] == "nvenc" else "Software x264")
                )
                reasons = sorted({str(s.get("reason", "composited")) for s in segments if s.get("reason")})
                rsn_str = f" [reason: {', '.join(reasons[:3])}]" if reasons else ""
                self.log_line.emit(f"Unified Compositor Render ({mode_lbl}, RGB24 Fast-Path, CRF {crf_val}): {w}x{h} @ {fps} FPS ({total_frames} frames){rsn_str}")
                mixed_audio_wav = _wait_audio_premix()
                rc = _render_compositor_range(0, total_frames, self.output_path, mixed_audio_wav, 0, 98, for_concat=False)
            else:
                gpu_pct = (direct_frames / float(total_frames)) * 100.0
                mode_lbl = (
                    f"Pure-GPU VAAPI ({active_enc[1]})" if active_enc[0] == "vaapi"
                    else ("NVIDIA NVENC" if active_enc[0] == "nvenc" else "Direct FFmpeg x264")
                )
                self.log_line.emit(
                    f"Hybrid Smart-Segment Render ({mode_lbl}): {len(segments)} segment(s) — "
                    f"{gpu_pct:.1f}% Direct GPU, {100.0 - gpu_pct:.1f}% Compositor ({w}x{h} @ {fps} FPS)"
                )
                seg_files: list[Path] = []
                done_frames = 0
                rc = 0

                for s_idx, seg in enumerate(segments):
                    if self._cancelled:
                        rc = -1
                        break
                    seg_out = tmp_dir / f"seg_{s_idx:03d}.mp4"
                    s_len = seg["f_end"] - seg["f_start"]
                    t0_s = seg["f_start"] / float(fps)
                    t1_s = seg["f_end"] / float(fps)

                    if seg["kind"] in ("gpu_direct", "ffmpeg_direct", "ffmpeg_overlay"):
                        if seg["kind"] == "gpu_direct":
                            seg_tag = "Pure-GPU CUDA" if active_enc[0] == "nvenc" else "Pure-GPU VAAPI"
                        elif seg["kind"] == "ffmpeg_overlay":
                            seg_tag = f"Native FFmpeg+GPU Overlay ({len(seg.get('overlays') or [])} static layer(s))"
                        else:
                            dr = seg.get("direct_reason", "")
                            seg_tag = f"Native FFmpeg+GPU ({dr})" if dr else "Native FFmpeg+GPU"
                        self.log_line.emit(
                            f"  [{s_idx + 1}/{len(segments)}] {seg_tag} segment: {t0_s:.2f}s -> {t1_s:.2f}s ({s_len} frames, '{seg['clip'].name}')"
                        )
                        # Close any open readers before direct encode to free RAM
                        for r in video_readers.values():
                            r.close()
                        video_readers.clear()
                        rc = _render_direct_segment(seg, str(seg_out), done_frames, 95, seg_idx=s_idx)
                        if rc != 0 and not self._cancelled:
                            self.log_line.emit("  Direct segment fallback -> rendering via Unified Compositor...")
                            rc = _render_compositor_range(seg["f_start"], seg["f_end"], str(seg_out), None, done_frames, 95, for_concat=True)
                    else:
                        rsn = seg.get("reason", "composited")
                        self.log_line.emit(
                            f"  [{s_idx + 1}/{len(segments)}] Compositor segment ({rsn}): {t0_s:.2f}s -> {t1_s:.2f}s ({s_len} frames)"
                        )
                        rc = _render_compositor_range(seg["f_start"], seg["f_end"], str(seg_out), None, done_frames, 95, for_concat=True)

                    if rc != 0:
                        break
                    seg_files.append(seg_out)
                    done_frames += s_len
                    self.progress.emit(min(95, int((done_frames / float(total_frames)) * 95)))

                if rc == 0 and not self._cancelled and seg_files:
                    self.log_line.emit(f"Lossless concat & audio mux ({len(seg_files)} segment(s))...")
                    self.progress.emit(97)
                    concat_list = tmp_dir / "concat_list.txt"
                    with open(concat_list, "w", encoding="utf-8") as fh:
                        for sf in seg_files:
                            fh.write(f"file '{_concat_escape(sf)}'\n")

                    mixed_audio_wav = _wait_audio_premix()
                    mux_cmd = ["ffmpeg", "-y", "-loglevel", "warning", "-f", "concat", "-safe", "0", "-i", str(concat_list)]
                    if mixed_audio_wav:
                        mux_cmd += ["-i", mixed_audio_wav, "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k"]
                    else:
                        mux_cmd += ["-map", "0:v", "-c:v", "copy"]
                    mux_cmd += ["-movflags", "+faststart", "-t", f"{total_dur:.3f}", self.output_path]

                    self._proc = subprocess.Popen(mux_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                    st_thr = threading.Thread(target=_drain_stderr, args=(self._proc.stderr,), daemon=True)
                    st_thr.start()
                    rc = self._proc.wait()
                    st_thr.join(timeout=2.0)

            if self._cancelled:
                try:
                    if Path(self.output_path).exists():
                        Path(self.output_path).unlink()
                except OSError as exc:
                    _log.debug("Could not remove partial export %s: %s", self.output_path, exc)
                self.failed.emit("Export cancelled.")
            elif rc == 0:
                self.progress.emit(100)
                self.finished_ok.emit(self.output_path)
            else:
                try:
                    if Path(self.output_path).exists():
                        Path(self.output_path).unlink()
                except OSError as exc:
                    _log.debug("Could not remove partial export %s: %s", self.output_path, exc)
                if stderr_lines:
                    self.log_line.emit("\n".join(stderr_lines))
                self.failed.emit(f"FFmpeg exited with code {rc}. Check the log above.")
        except Exception as exc:
            _log.exception("CompositorExportWorker error")
            if stderr_lines:
                self.log_line.emit("\n".join(stderr_lines))
            self.failed.emit(str(exc))
        finally:
            if audio_thread is not None and audio_thread.is_alive():
                audio_thread.join(timeout=3.0)
            for r in video_readers.values():
                r.close()
            video_readers.clear()
            if gpu_comp_box[0] is not None:
                try:
                    gpu_comp_box[0].release()
                except Exception as exc:
                    _log.debug("GPU compositor release note: %s", exc)
                gpu_comp_box[0] = None
            image_cache.clear()
            clear_compositor_caches()
            shutil.rmtree(tmp_dir, ignore_errors=True)
            gc.collect()


class ReverseClipWorker(QThread):
    """Pre-renders a video clip in reverse at full source resolution in RAM-safe 5-second chunks
    and saves it to ~/.config/slicut/generated/reversed/ so the timeline & Media Bin play it at 60fps GPU speed."""
    status_update = Signal(str)
    finished_rev = Signal(object, str, tuple)  # clip, reversed_mp4_path, (clip_id, dur, offset)
    failed = Signal(object, str)

    def __init__(self, clip, fps: int = 30):
        super().__init__()
        self.clip = clip
        self.fps = max(1, int(fps))
        self._cancelled = False
        self._snapshot = (clip.clip_id, round(float(clip.duration_sec), 3), round(float(clip.source_offset), 3))

    def cancel(self):
        self._cancelled = True

    def run(self):
        from media_engine import probe_media

        src_path = getattr(self.clip, "orig_filepath", "") or self.clip.filepath
        if not src_path or not Path(src_path).exists():
            self.failed.emit(self.clip, "Source video file not found.")
            return

        meta = probe_media(src_path)
        w = max(2, int(meta.get("width", 1920)))
        h = max(2, int(meta.get("height", 1080)))
        w -= w % 2
        h -= h % 2
        has_audio = bool(meta.get("has_audio", False))

        spd = max(0.25, min(4.0, float(getattr(self.clip, "speed", 1.0))))
        src_off = max(0.0, float(getattr(self.clip, "orig_source_offset", self.clip.source_offset)))
        src_dur = max(0.2, min(float(self.clip.duration_sec) * spd, MAX_SAFE_REVERSE_SEC))

        out_dir = Path(CONFIG["GENERATED_DIR"]) / "reversed"
        out_dir.mkdir(parents=True, exist_ok=True)
        stem = re.sub(r"[^a-zA-Z0-9_-]+", "_", Path(src_path).stem)[:28]
        out_mp4 = out_dir / f"{stem}_REV_{self.clip.clip_id}.mp4"
        tmp_dir = Path(tempfile.mkdtemp(prefix="slicut_rev_"))

        try:
            self.status_update.emit(f"Pre-rendering reversed clip '{self.clip.name}' ({src_dur:.1f}s)...")
            chunk_files = []
            offset = 0.0
            idx = 0
            while offset < src_dur - 0.02:
                c_dur = min(REVERSE_CHUNK_SEC, src_dur - offset)
                c_start = max(0.0, src_off + offset)
                c_out = tmp_dir / f"c{idx:03d}.mp4"
                if self._cancelled:
                    self.failed.emit(self.clip, "Reverse cancelled.")
                    return
                # Place -ss and -t BEFORE -i so FFmpeg slices the exact source window BEFORE reverse/areverse!
                cmd = [
                    "ffmpeg", "-y", "-v", "error", "-threads", "0",
                    "-ss", f"{c_start:.3f}",
                    "-t", f"{c_dur:.3f}",
                    "-i", src_path,
                    "-vf", f"fps={self.fps}:round=near,scale={w}:{h},reverse",
                ]
                if has_audio:
                    cmd += ["-af", "areverse", "-c:a", "aac", "-b:a", "192k"]
                else:
                    cmd += ["-an"]
                cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "17", "-pix_fmt", "yuv420p", str(c_out)]
                rc_r, err_r = _run_cancellable_ffmpeg(cmd, cancel_check=lambda: self._cancelled)
                if self._cancelled:
                    self.failed.emit(self.clip, "Reverse cancelled.")
                    return
                if rc_r != 0 or not c_out.exists():
                    self.failed.emit(self.clip, f"Reverse render failed: {err_r[-300:]}")
                    return
                chunk_files.append(c_out)
                offset += c_dur
                idx += 1

            if not chunk_files:
                self.failed.emit(self.clip, "No reversed chunks produced.")
                return

            if len(chunk_files) == 1:
                shutil.move(str(chunk_files[0]), str(out_mp4))
            else:
                list_file = tmp_dir / "list.txt"
                with open(list_file, "w", encoding="utf-8") as fh:
                    for cf in reversed(chunk_files):
                        fh.write(f"file '{_concat_escape(cf)}'\n")
                cat = subprocess.run(
                    ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(list_file), "-c", "copy", str(out_mp4)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                )
                if cat.returncode != 0 or not out_mp4.exists():
                    self.failed.emit(self.clip, "Could not join reversed video chunks.")
                    return

            self.finished_rev.emit(self.clip, str(out_mp4), self._snapshot)
        except Exception as exc:
            _log.exception("ReverseClipWorker error")
            self.failed.emit(self.clip, str(exc))
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
