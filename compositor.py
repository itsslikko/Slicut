# slicut/compositor.py
import math
from collections import OrderedDict
from PySide6.QtCore import Qt, QPointF, QRectF
from PySide6.QtGui import (
    QBrush, QColor, QFont, QFontMetrics, QImage, QLinearGradient, QPainter, QPainterPath,
    QPen, QPolygonF, QRadialGradient,
)
from chroma_key import apply_chroma_key_qimage
from kit_manager import apply_cube_lut_rgb
from keyframes import evaluate_property
from media_engine import extract_video_frame, get_transition_frame
from motion_graphics import draw_motion_graphic
from transitions_library import TRANSITION_BY_NAME
from ui.rigging import draw_puppet_character

try:
    import numpy as np
    NUMPY_AVAILABLE = True
except Exception:
    np = None
    NUMPY_AVAILABLE = False

_FX_IMG_CACHE: OrderedDict[tuple, QImage] = OrderedDict()
_MAX_FX_IMG_CACHE = 96

_BG_REM_CACHE: OrderedDict[tuple, QImage] = OrderedDict()
_MAX_BG_REM_CACHE = 48

_GRADE_CACHE: OrderedDict[tuple, QImage] = OrderedDict()
_GRADE_CACHE_LIMIT = 48

_LUMA_MAP_CACHE: OrderedDict[tuple[str, int, int], "np.ndarray"] = OrderedDict()
_SCALED_IMG_CACHE: OrderedDict[tuple[int, int], QImage] = OrderedDict()
_VECTOR_IMG_CACHE: OrderedDict[tuple, QImage] = OrderedDict()
_MAX_VECTOR_IMG_CACHE = 64


def clear_compositor_caches():
    """Frees all preview QImage/NumPy caches to keep export RAM flat on 8 GB systems."""
    _FX_IMG_CACHE.clear()
    _BG_REM_CACHE.clear()
    _GRADE_CACHE.clear()
    _SCALED_IMG_CACHE.clear()
    _VECTOR_IMG_CACHE.clear()
    _LUMA_MAP_CACHE.clear()
    try:
        from chroma_key import _KEY_CACHE
        _KEY_CACHE.clear()
    except Exception:
        pass
    try:
        from ui.rigging import clear_warp_cache
        clear_warp_cache()
    except Exception:
        pass


BLEND_MODES = [
    "Normal",
    "Screen",
    "Add",
    "Multiply",
    "Overlay",
    "Darken",
    "Lighten",
]


def qt_composition_mode(blend_name: str):
    mapping = {
        "Normal": QPainter.CompositionMode_SourceOver,
        "Screen": QPainter.CompositionMode_Screen,
        "Add": QPainter.CompositionMode_Plus,
        "Multiply": QPainter.CompositionMode_Multiply,
        "Overlay": QPainter.CompositionMode_Overlay,
        "Darken": QPainter.CompositionMode_Darken,
        "Lighten": QPainter.CompositionMode_Lighten,
    }
    return mapping.get(str(blend_name or "Normal"), QPainter.CompositionMode_SourceOver)


def eval_fx_param(clip, fx: dict, param: str, default_val: float, lt: float) -> float:
    """Evaluates a keyframeable FX parameter at local clip time lt."""
    base = float(fx.get(param, default_val))
    uid = fx.get("uid") or fx.get("id", "")
    kfs = getattr(clip, "keyframes", {}).get(f"fx_{uid}_{param}", [])
    if not kfs:
        return base
    return float(evaluate_property(base, kfs, lt))


def compute_fit_rect(src_w: float, src_h: float, stage_w: float, stage_h: float) -> tuple[float, float]:
    """Returns aspect-ratio-preserving (width, height) fitted inside (stage_w, stage_h)."""
    if src_w <= 0 or src_h <= 0 or stage_w <= 0 or stage_h <= 0:
        return max(1.0, stage_w), max(1.0, stage_h)
    src_aspect = float(src_w) / float(src_h)
    stage_aspect = float(stage_w) / float(stage_h)
    if src_aspect >= stage_aspect:
        bw = float(stage_w)
        bh = bw / src_aspect
    else:
        bh = float(stage_h)
        bw = bh * src_aspect
    return max(2.0, bw), max(2.0, bh)


def apply_crop_qimage(img: QImage, clip) -> QImage:
    """Applies normalized 4-sided crop (crop_left, crop_right, crop_top, crop_bottom)."""
    if img is None or img.isNull():
        return img
    cl = max(0.0, min(0.45, float(getattr(clip, "crop_left", 0.0))))
    cr = max(0.0, min(0.45, float(getattr(clip, "crop_right", 0.0))))
    ct = max(0.0, min(0.45, float(getattr(clip, "crop_top", 0.0))))
    cb = max(0.0, min(0.45, float(getattr(clip, "crop_bottom", 0.0))))
    if cl <= 0.001 and cr <= 0.001 and ct <= 0.001 and cb <= 0.001:
        return img
    w, h = img.width(), img.height()
    x0 = int(round(w * cl))
    y0 = int(round(h * ct))
    cw = max(4, int(round(w * (1.0 - cl - cr))))
    ch = max(4, int(round(h * (1.0 - ct - cb))))
    return img.copy(x0, y0, min(w - x0, cw), min(h - y0, ch))


def remove_background_qimage(img: QImage, tol: int = 32, cache_id: tuple | None = None, max_w: int = 720) -> QImage:
    """Fast offline NumPy border-sampled background removal with soft edge feathering."""
    if img is None or img.isNull() or not NUMPY_AVAILABLE:
        return img
    tol = max(5, min(95, int(tol)))
    key = None
    if cache_id is not None:
        key = (cache_id, img.cacheKey(), tol, max_w)
        if key in _BG_REM_CACHE:
            _BG_REM_CACHE.move_to_end(key)
            return _BG_REM_CACHE[key]

    work = img
    if max_w > 0 and work.width() > max_w:
        work = work.scaledToWidth(max_w, Qt.SmoothTransformation)
    rgba = work.convertToFormat(QImage.Format_RGBA8888)
    w, h = rgba.width(), rgba.height()
    arr = np.frombuffer(rgba.bits(), dtype=np.uint8).reshape((h, w, 4)).copy()
    rgb = arr[:, :, :3].astype(np.float32)

    b = max(2, min(6, min(w, h) // 20))
    top = rgb[:b, :, :].reshape(-1, 3)
    bot = rgb[-b:, :, :].reshape(-1, 3)
    left = rgb[:, :b, :].reshape(-1, 3)
    right = rgb[:, -b:, :].reshape(-1, 3)
    border = np.concatenate([top, bot, left, right], axis=0)

    q_border = (border // 16).astype(np.int32)
    packed = q_border[:, 0] * 256 + q_border[:, 1] * 16 + q_border[:, 2]
    vals, counts = np.unique(packed, return_counts=True)
    top_idx = np.argsort(counts)[::-1][:3]
    bg_colors = []
    for idx in top_idx:
        mask = packed == vals[idx]
        if np.any(mask):
            bg_colors.append(border[mask].mean(axis=0))
    if not bg_colors:
        bg_colors = [border.mean(axis=0)]

    min_dist = np.full((h, w), 9999.0, dtype=np.float32)
    for bgc in bg_colors:
        d = np.sqrt(np.sum((rgb - bgc[None, None, :]) ** 2, axis=2))
        min_dist = np.minimum(min_dist, d)

    thresh = float(tol) * 2.1
    feather = max(8.0, thresh * 0.35)
    matte = np.clip((min_dist - thresh) / feather, 0.0, 1.0)
    arr[:, :, 3] = np.clip(arr[:, :, 3].astype(np.float32) * matte, 0, 255).astype(np.uint8)

    out = QImage(arr.data, w, h, w * 4, QImage.Format_RGBA8888).copy()
    if key is not None:
        _BG_REM_CACHE[key] = out
        if len(_BG_REM_CACHE) > _MAX_BG_REM_CACHE:
            _BG_REM_CACHE.popitem(last=False)
    return out


def has_active_grading(values: dict | None) -> bool:
    if not values:
        return False
    if str(values.get("lut_path", "") or "").strip() and int(values.get("lut_intensity", 100) or 0) > 0:
        return True
    return any(int(values.get(k, 0) or 0) != 0 for k in ("exposure", "contrast", "saturation", "temperature", "gamma"))


def grade_qimage(img: QImage, values: dict, cache_key: tuple, is_export: bool = False) -> QImage:
    """Applies clip-scoped or full-stage color grading + .cube 3D LUT using NumPy."""
    if img is None or img.isNull() or not has_active_grading(values) or not NUMPY_AVAILABLE:
        return img
    lut_path = str(values.get("lut_path", "") or "")
    lut_int = max(0, min(100, int(values.get("lut_intensity", 100) or 0)))
    key = None
    if not is_export:
        key = (
            cache_key, img.cacheKey(),
            int(values.get("exposure", 0) or 0),
            int(values.get("contrast", 0) or 0),
            int(values.get("saturation", 0) or 0),
            int(values.get("temperature", 0) or 0),
            int(values.get("gamma", 0) or 0),
            lut_path, lut_int,
        )
        cached = _GRADE_CACHE.get(key)
        if cached is not None:
            _GRADE_CACHE.move_to_end(key)
            return cached

    rgba = img.convertToFormat(QImage.Format_RGBA8888)
    arr = np.frombuffer(rgba.bits(), dtype=np.uint8).reshape((rgba.height(), rgba.width(), 4)).copy()
    rgb = arr[..., :3].astype(np.float32) / 255.0
    if lut_path and lut_int > 0:
        rgb = apply_cube_lut_rgb(rgb, lut_path, lut_int / 100.0)
    exposure = max(-100, min(100, int(values.get("exposure", 0) or 0)))
    contrast = max(-100, min(100, int(values.get("contrast", 0) or 0)))
    saturation = max(-100, min(100, int(values.get("saturation", 0) or 0)))
    temperature = max(-100, min(100, int(values.get("temperature", 0) or 0)))
    gamma = max(-100, min(100, int(values.get("gamma", 0) or 0)))
    if exposure:
        rgb *= (2.0 ** (exposure / 100.0))
    if contrast:
        rgb = (rgb - 0.5) * max(0.0, 1.0 + contrast / 100.0) + 0.5
    if saturation:
        lum = (rgb[..., 0:1] * 0.2126 + rgb[..., 1:2] * 0.7152 + rgb[..., 2:3] * 0.0722)
        sat = max(0.0, 1.0 + saturation / 100.0)
        rgb = lum + (rgb - lum) * sat
    if temperature:
        shift = temperature / 100.0 * 0.12
        rgb[..., 0] += shift
        rgb[..., 2] -= shift
    if gamma:
        g = max(0.2, 1.0 + gamma / 100.0)
        rgb = np.power(np.clip(rgb, 0.0, 1.0), 1.0 / g)
    arr[..., :3] = np.clip(rgb * 255.0, 0, 255).astype(np.uint8)
    out = QImage(arr.data, rgba.width(), rgba.height(), rgba.width() * 4, QImage.Format_RGBA8888).copy()
    if key is not None:
        _GRADE_CACHE[key] = out
        if len(_GRADE_CACHE) > _GRADE_CACHE_LIMIT:
            _GRADE_CACHE.popitem(last=False)
    return out


def _np_warp_radial(arr: "np.ndarray", k1: float, k2: float = 0.0) -> "np.ndarray":
    """Vectorized radial barrel (fisheye) or center bulge (pinch_bulge) warp."""
    h, w = arr.shape[:2]
    x = np.linspace(-1.0, 1.0, w, dtype=np.float32)
    y = np.linspace(-1.0, 1.0, h, dtype=np.float32)
    xx, yy = np.meshgrid(x, y)
    r2 = xx * xx + yy * yy
    if k1 < 0.0:
        falloff = np.exp(-r2 * 2.6)
        factor = np.clip(1.0 + k1 * 0.72 * falloff, 0.22, 1.6)
    else:
        factor = 1.0 + k1 * r2 + k2 * (r2 * r2)
    sx = np.rint(((xx * factor) * 0.5 + 0.5) * (w - 1)).astype(np.int32)
    sy = np.rint(((yy * factor) * 0.5 + 0.5) * (h - 1)).astype(np.int32)
    valid = (sx >= 0) & (sx < w) & (sy >= 0) & (sy < h)
    sx = np.clip(sx, 0, w - 1)
    sy = np.clip(sy, 0, h - 1)
    out = arr[sy, sx].copy()
    out[~valid] = 0
    return out


def _np_box_blur_rgba(arr: "np.ndarray", radius: int) -> "np.ndarray":
    """Fast separable box blur on RGBA array (premultiplied-safe to avoid black halos)."""
    r = max(1, min(18, int(radius)))
    k = 2 * r + 1
    f = arr.astype(np.float32)
    a = f[:, :, 3:4] / 255.0
    pm = np.concatenate([f[:, :, :3] * a, f[:, :, 3:4]], axis=2)

    pad_x = np.pad(pm, ((0, 0), (r, r), (0, 0)), mode="edge")
    csum_x = np.cumsum(pad_x, axis=1)
    csum_x = np.concatenate([np.zeros((pm.shape[0], 1, 4), dtype=np.float32), csum_x], axis=1)
    blur_x = (csum_x[:, k:, :] - csum_x[:, :-k, :]) / float(k)

    pad_y = np.pad(blur_x, ((r, r), (0, 0), (0, 0)), mode="edge")
    csum_y = np.cumsum(pad_y, axis=0)
    csum_y = np.concatenate([np.zeros((1, pm.shape[1], 4), dtype=np.float32), csum_y], axis=0)
    blur_xy = (csum_y[k:, :, :] - csum_y[:-k, :, :]) / float(k)

    out_a = np.clip(blur_xy[:, :, 3:4], 0.0, 255.0)
    denom = np.maximum(1.0, out_a) / 255.0
    out_rgb = np.where(out_a > 0.5, blur_xy[:, :, :3] / denom, 0.0)
    out = np.concatenate([np.clip(out_rgb, 0, 255), out_a], axis=2)
    return out.astype(np.uint8)


def _np_horiz_blur_rgba(arr: "np.ndarray", radius: int) -> "np.ndarray":
    """Fast 1D horizontal directional speed/motion blur on RGBA array (premultiplied-safe)."""
    r = max(1, min(36, int(radius)))
    k = 2 * r + 1
    f = arr.astype(np.float32)
    a = f[:, :, 3:4] / 255.0
    pm = np.concatenate([f[:, :, :3] * a, f[:, :, 3:4]], axis=2)

    pad_x = np.pad(pm, ((0, 0), (r, r), (0, 0)), mode="edge")
    csum_x = np.cumsum(pad_x, axis=1)
    csum_x = np.concatenate([np.zeros((pm.shape[0], 1, 4), dtype=np.float32), csum_x], axis=1)
    blur_x = (csum_x[:, k:, :] - csum_x[:, :-k, :]) / float(k)

    out_a = np.clip(blur_x[:, :, 3:4], 0.0, 255.0)
    denom = np.maximum(1.0, out_a) / 255.0
    out_rgb = np.where(out_a > 0.5, blur_x[:, :, :3] / denom, 0.0)
    out = np.concatenate([np.clip(out_rgb, 0, 255), out_a], axis=2)
    return out.astype(np.uint8)


def _load_luma_wipe_map(map_path: str, w: int, h: int):
    if not map_path or not NUMPY_AVAILABLE:
        return None
    key = (map_path, w, h)
    if key in _LUMA_MAP_CACHE:
        _LUMA_MAP_CACHE.move_to_end(key)
        return _LUMA_MAP_CACHE[key]
    im = QImage(map_path)
    if im.isNull():
        return None
    gray = im.scaled(w, h, Qt.IgnoreAspectRatio, Qt.SmoothTransformation).convertToFormat(QImage.Format_Grayscale8)
    arr = np.frombuffer(gray.bits(), dtype=np.uint8).reshape((h, gray.bytesPerLine()))[:, :w].astype(np.float32) / 255.0
    _LUMA_MAP_CACHE[key] = arr.copy()
    if len(_LUMA_MAP_CACHE) > 24:
        _LUMA_MAP_CACHE.popitem(last=False)
    return _LUMA_MAP_CACHE[key]


def apply_luma_wipe_qimage(img: QImage, tr_name: str, tr_p: float) -> QImage:
    """Applies a custom grayscale luma-matte wipe transition onto img's alpha channel."""
    meta = TRANSITION_BY_NAME.get(tr_name)
    if not meta or meta.get("kind") != "luma_wipe" or tr_p >= 0.999 or not NUMPY_AVAILABLE:
        return img
    lmap_path = meta.get("luma_map", "")
    rgba = img.convertToFormat(QImage.Format_RGBA8888)
    w, h = rgba.width(), rgba.height()
    lmap = _load_luma_wipe_map(lmap_path, w, h)
    if lmap is None:
        return img
    feather = max(0.02, float(meta.get("feather", 0.12)))
    thresh = tr_p * (1.0 + feather) - feather
    matte = np.clip((thresh + feather - lmap) / feather, 0.0, 1.0)
    arr = np.frombuffer(rgba.bits(), dtype=np.uint8).reshape((h, w, 4)).copy()
    arr[:, :, 3] = np.clip(arr[:, :, 3].astype(np.float32) * matte, 0, 255).astype(np.uint8)
    return QImage(arr.data, w, h, w * 4, QImage.Format_RGBA8888).copy()


def _get_preview_scaled(img: QImage, preview_max_w: int) -> QImage:
    if preview_max_w <= 0 or img.width() <= preview_max_w:
        return img
    sk = (img.cacheKey(), int(preview_max_w))
    cached = _SCALED_IMG_CACHE.get(sk)
    if cached is not None:
        _SCALED_IMG_CACHE.move_to_end(sk)
        return cached
    scaled = img.scaledToWidth(int(preview_max_w), Qt.FastTransformation if preview_max_w <= 480 else Qt.SmoothTransformation)
    _SCALED_IMG_CACHE[sk] = scaled
    if len(_SCALED_IMG_CACHE) > 64:
        _SCALED_IMG_CACHE.popitem(last=False)
    return scaled


def apply_clip_fx_qimage(
    img: QImage,
    clip,
    t_now: float,
    tr_name: str = "None",
    tr_p: float = 1.0,
    frame_bucket: int = 0,
    preview_max_w: int = 720,
    is_export: bool = False,
) -> QImage:
    """Applies all stackable FX strictly to this clip's own image & alpha mask."""
    if img is None or img.isNull():
        return img

    orig_key = img.cacheKey()
    ck = getattr(clip, "chroma_key", None)
    has_legacy_ck = bool(ck and ck.get("enabled", False))
    active_fx = [fx for fx in getattr(clip, "fx_stack", []) if fx.get("enabled", True)]
    _tr_meta = TRANSITION_BY_NAME.get(tr_name, {})
    has_tr_fx = (tr_name == "Pixelize Dissolve" and tr_p < 0.99) or (_tr_meta.get("kind") == "luma_wipe" and tr_p < 0.999)

    if not active_fx and not has_legacy_ck and not has_tr_fx:
        return _get_preview_scaled(img, preview_max_w)

    lt = max(0.0, t_now - getattr(clip, "start_sec", 0.0))

    cache_key = None
    if not is_export:
        time_dependent_ids = {"beat_flash", "strobe_flash", "wave_ripple", "film_grain", "lens_flare"}
        has_time_fx = any(fx.get("id") in time_dependent_ids for fx in active_fx)
        t_quant = int(round(t_now * 16)) if has_time_fx else 0
        fx_intensities = [int(round(eval_fx_param(clip, fx, "intensity", fx.get("intensity", 55), lt))) for fx in active_fx]
        fx_sig = tuple(
            (fx.get("id"), fx_intensities[i], fx.get("color", ""), fx.get("mode", ""),
             round(float(fx.get("similarity", 0.28)), 2), round(float(fx.get("blend", 0.1)), 2),
             round(float(fx.get("spill", 0.35)), 2), bool(fx.get("invert", False)))
            for i, fx in enumerate(active_fx)
        )
        ck_sig = (
            round(float(ck.get("similarity", 0.28)), 2),
            round(float(ck.get("blend", 0.1)), 2),
            round(float(ck.get("spill", 0.35)), 2),
            ck.get("color", ""),
            ck.get("mode", ""),
        ) if has_legacy_ck else None

        cache_key = (getattr(clip, "clip_id", "c"), orig_key, int(preview_max_w), frame_bucket, t_quant, fx_sig, ck_sig, tr_name, round(tr_p, 2))
        if cache_key in _FX_IMG_CACHE:
            _FX_IMG_CACHE.move_to_end(cache_key)
            return _FX_IMG_CACHE[cache_key]

    out = _get_preview_scaled(img, preview_max_w)
    if has_legacy_ck:
        out = apply_chroma_key_qimage(
            out, ck,
            cache_id=(None if is_export else (clip.clip_id, orig_key, frame_bucket, "legacy")),
            preview_max_w=preview_max_w,
        )

    non_ck_fx = []
    for idx, fx in enumerate(active_fx):
        fid = fx["id"]
        if fid == "chroma_green":
            out = apply_chroma_key_qimage(
                out, fx,
                cache_id=(None if is_export else (clip.clip_id, orig_key, frame_bucket, idx)),
                preview_max_w=preview_max_w,
            )
        elif fid == "chroma_black":
            sim = round(0.05 + (fx.get("intensity", 45) / 100.0) * 0.35, 2)
            out = apply_chroma_key_qimage(
                out,
                {"enabled": True, "color": "#000000", "mode": "rgb", "similarity": sim, "blend": 0.08, "spill": 0.0},
                cache_id=(None if is_export else (clip.clip_id, orig_key, frame_bucket, idx)),
                preview_max_w=preview_max_w,
            )
        elif fid == "particle_rain":
            continue
        else:
            non_ck_fx.append(fx)

    if NUMPY_AVAILABLE and non_ck_fx:
        rgba = out.convertToFormat(QImage.Format_RGBA8888)
        w, h = rgba.width(), rgba.height()
        arr = np.frombuffer(rgba.bits(), dtype=np.uint8).reshape((h, w, 4)).copy()

        for fx in non_ck_fx:
            fid = fx["id"]
            ev_int = eval_fx_param(clip, fx, "intensity", fx.get("intensity", 55), lt)
            val = max(0.0, min(1.0, ev_int / 100.0))
            if val <= 0.001 and fid not in ("bw", "invert_colors", "mirror_h", "mirror_v"):
                continue

            if fid == "bw":
                rgb = arr[:, :, :3].astype(np.float32)
                lum = (0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2]).astype(np.uint8)
                arr[:, :, 0] = lum
                arr[:, :, 1] = lum
                arr[:, :, 2] = lum

            elif fid == "noir_contrast":
                rgb = arr[:, :, :3].astype(np.float32) / 255.0
                lum = 0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2]
                con = 1.3 + val * 0.8
                lum = np.clip((lum - 0.5) * con + 0.44, 0.0, 1.0)
                u8 = (lum * 255.0).astype(np.uint8)
                arr[:, :, 0] = u8
                arr[:, :, 1] = u8
                arr[:, :, 2] = u8

            elif fid == "sepia":
                rgb = arr[:, :, :3].astype(np.float32)
                r, g, b = rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2]
                sr = np.clip(r * 0.393 + g * 0.769 + b * 0.189, 0, 255)
                sg = np.clip(r * 0.349 + g * 0.686 + b * 0.168, 0, 255)
                sb = np.clip(r * 0.272 + g * 0.534 + b * 0.131, 0, 255)
                arr[:, :, 0] = (r * (1 - val) + sr * val).astype(np.uint8)
                arr[:, :, 1] = (g * (1 - val) + sg * val).astype(np.uint8)
                arr[:, :, 2] = (b * (1 - val) + sb * val).astype(np.uint8)

            elif fid == "vintage_90s":
                rgb = arr[:, :, :3].astype(np.float32) / 255.0
                lum = (0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2])[..., None]
                rgb = lum + (rgb - lum) * (1.0 - val * 0.35)
                rgb = (rgb - 0.5) * (1.0 + val * 0.22) + 0.5 + val * 0.04
                rgb[:, :, 0] += val * 0.08
                rgb[:, :, 2] -= val * 0.06
                arr[:, :, :3] = np.clip(rgb * 255.0, 0, 255).astype(np.uint8)

            elif fid == "cyber_neon":
                rgb = arr[:, :, :3].astype(np.float32) / 255.0
                lum = (0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2])[..., None]
                rgb = lum + (rgb - lum) * (1.2 + val * 0.7)
                rgb = (rgb - 0.5) * (1.1 + val * 0.35) + 0.5
                rgb[:, :, 0] += val * 0.16
                arr[:, :, :3] = np.clip(rgb * 255.0, 0, 255).astype(np.uint8)

            elif fid in ("warm_sunset", "warm_sunbeam"):
                rgb = arr[:, :, :3].astype(np.float32)
                rgb[:, :, 0] += val * 42.0
                rgb[:, :, 1] += val * 16.0
                rgb[:, :, 2] -= val * 28.0
                arr[:, :, :3] = np.clip(rgb, 0, 255).astype(np.uint8)

            elif fid == "cold_steel":
                rgb = arr[:, :, :3].astype(np.float32) / 255.0
                lum = (0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2])[..., None]
                rgb = lum + (rgb - lum) * max(0.15, 1.0 - val * 0.65)
                rgb[:, :, 2] += val * 0.09
                rgb[:, :, 0] -= val * 0.05
                arr[:, :, :3] = np.clip(rgb * 255.0, 0, 255).astype(np.uint8)

            elif fid == "invert_colors":
                arr[:, :, :3] = 255 - arr[:, :, :3]

            elif fid == "posterize":
                levels = max(2, int(round(8 - val * 5)))
                step = 255.0 / float(levels - 1)
                arr[:, :, :3] = np.clip(np.round(arr[:, :, :3].astype(np.float32) / step) * step, 0, 255).astype(np.uint8)

            elif fid == "solarize":
                thresh = int(220 - val * 130)
                rgb = arr[:, :, :3]
                arr[:, :, :3] = np.where(rgb > thresh, 255 - rgb, rgb)

            elif fid in ("rgb_split", "impact_rgb"):
                px = max(2, int(round(val * 16)))
                r_ch = np.roll(arr[:, :, 0], px, axis=1)
                b_ch = np.roll(arr[:, :, 2], -px, axis=1)
                arr[:, :, 0] = r_ch
                arr[:, :, 2] = b_ch
                if fid == "impact_rgb":
                    rgb = (arr[:, :, :3].astype(np.float32) - 128.0) * (1.08 + val * 0.25) + 128.0
                    arr[:, :, :3] = np.clip(rgb, 0, 255).astype(np.uint8)

            elif fid in ("gaussian_blur", "radial_blur"):
                rad = max(1, int(round(val * 12)))
                arr = _np_box_blur_rgba(arr, rad)

            elif fid in ("dir_blur", "motion_blur"):
                rad = max(2, int(round(val * (24 if fid == "dir_blur" else 18))))
                arr = _np_horiz_blur_rgba(arr, rad)

            elif fid in ("dream_glow", "bloom_highlight", "hdr_glow"):
                blur = _np_box_blur_rgba(arr, max(2, int(round(val * 8)))).astype(np.float32)
                base = arr[:, :, :3].astype(np.float32)
                mix = 0.25 + val * 0.45
                glow = np.clip(base * (1.0 + val * 0.18) + blur[:, :, :3] * mix, 0, 255)
                arr[:, :, :3] = glow.astype(np.uint8)

            elif fid == "sharpen":
                blur = _np_box_blur_rgba(arr, 1).astype(np.float32)
                base = arr[:, :, :3].astype(np.float32)
                amt = 0.4 + val * 1.4
                arr[:, :, :3] = np.clip(base + (base - blur[:, :, :3]) * amt, 0, 255).astype(np.uint8)

            elif fid == "tilt_shift":
                blur = _np_box_blur_rgba(arr, max(2, int(round(val * 9))))
                yy = np.linspace(-1.0, 1.0, h, dtype=np.float32)[:, None, None]
                band = np.clip((np.abs(yy) - 0.25) / 0.55, 0.0, 1.0)
                arr[:, :, :3] = np.clip(
                    arr[:, :, :3].astype(np.float32) * (1.0 - band) + blur[:, :, :3].astype(np.float32) * band,
                    0, 255,
                ).astype(np.uint8)

            elif fid == "pixelate":
                blk = max(3, int(round(3 + val * 26)))
                small_h = max(2, h // blk)
                small_w = max(2, w // blk)
                yi = (np.arange(h) * small_h // h) * (h // small_h)
                xi = (np.arange(w) * small_w // w) * (w // small_w)
                yi = np.clip(yi, 0, h - 1)
                xi = np.clip(xi, 0, w - 1)
                arr = arr[yi[:, None], xi[None, :]]

            elif fid == "vhs_scanlines":
                dark = 1.0 - (0.28 + val * 0.45)
                rows = (np.arange(h) % 4) < 2
                arr[rows, :, :3] = (arr[rows, :, :3].astype(np.float32) * dark).astype(np.uint8)

            elif fid == "crt_tv":
                px = max(1, int(round(val * 4)))
                arr[:, :, 0] = np.roll(arr[:, :, 0], px, axis=1)
                arr[:, :, 2] = np.roll(arr[:, :, 2], -px, axis=1)
                dark = 1.0 - (0.35 + val * 0.45)
                rows = (np.arange(h) % 4) < 2
                arr[rows, :, :3] = (arr[rows, :, :3].astype(np.float32) * dark).astype(np.uint8)
                x = np.linspace(-1.0, 1.0, w, dtype=np.float32)
                y = np.linspace(-1.0, 1.0, h, dtype=np.float32)
                xx, yy = np.meshgrid(x, y)
                vig = np.clip(1.0 - (xx * xx + yy * yy) * (0.25 + val * 0.35), 0.15, 1.0)[..., None]
                arr[:, :, :3] = (arr[:, :, :3].astype(np.float32) * vig).astype(np.uint8)

            elif fid == "halftone":
                yy, xx = np.meshgrid(np.arange(h), np.arange(w), indexing="ij")
                dots = ((xx % 8 - 4) ** 2 + (yy % 8 - 4) ** 2) > (6.0 - val * 3.5)
                factor = 1.0 - (0.22 + val * 0.42)
                arr[dots, :3] = (arr[dots, :3].astype(np.float32) * factor).astype(np.uint8)

            elif fid == "film_grain":
                rng = np.random.default_rng(int(t_now * 30) + 1337)
                noise = rng.normal(0.0, 8.0 + val * 28.0, size=(h, w, 1)).astype(np.float32)
                arr[:, :, :3] = np.clip(arr[:, :, :3].astype(np.float32) + noise, 0, 255).astype(np.uint8)

            elif fid == "fisheye":
                k1 = 0.22 + val * 0.85
                arr = _np_warp_radial(arr, k1=k1, k2=k1 * 0.35)

            elif fid == "pinch_bulge":
                k1 = -(0.28 + val * 0.92)
                arr = _np_warp_radial(arr, k1=k1, k2=0.0)

            elif fid == "wave_ripple":
                amp_px = max(2.0, val * w * 0.045)
                freq = 10.0 + val * 14.0
                yy = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
                xx = np.arange(w, dtype=np.float32)[None, :]
                shift = np.sin(yy * freq + t_now * 6.0) * amp_px
                sx = np.clip(np.rint(xx + shift).astype(np.int32), 0, w - 1)
                yi = np.arange(h, dtype=np.int32)[:, None]
                arr = arr[yi, sx]

            elif fid == "kaleidoscope":
                hw_k = max(1, w // 2)
                hh_k = max(1, h // 2)
                q = arr[:hh_k, :hw_k]
                top = np.concatenate([q, q[:, ::-1]], axis=1)
                full = np.concatenate([top, top[::-1, :]], axis=0)
                if full.shape[0] < h:
                    full = np.pad(full, ((0, h - full.shape[0]), (0, 0), (0, 0)), mode="edge")
                if full.shape[1] < w:
                    full = np.pad(full, ((0, 0), (0, w - full.shape[1]), (0, 0)), mode="edge")
                arr = full[:h, :w].copy()

            elif fid == "beat_flash":
                decay = max(0.0, 1.0 - (lt % 0.65) / 0.35)
                if decay > 0.01:
                    boost = decay * val * 185.0
                    arr[:, :, :3] = np.clip(arr[:, :, :3].astype(np.float32) + boost, 0, 255).astype(np.uint8)

            elif fid == "strobe_flash":
                if int(t_now * 12) % 2 == 0:
                    boost = val * 165.0
                    arr[:, :, :3] = np.clip(arr[:, :, :3].astype(np.float32) + boost, 0, 255).astype(np.uint8)

            elif fid in ("vignette", "velocity_vignette"):
                x = np.linspace(-1.0, 1.0, w, dtype=np.float32)
                y = np.linspace(-1.0, 1.0, h, dtype=np.float32)
                xx, yy = np.meshgrid(x, y)
                r2 = xx * xx + yy * yy
                vig = np.clip(1.0 - np.maximum(0.0, r2 - 0.3) * (0.45 + val * 0.75), 0.05, 1.0)[..., None]
                rgb = arr[:, :, :3].astype(np.float32) * vig
                if fid == "velocity_vignette":
                    edge = (1.0 - vig[:, :, 0]) * val * 75.0
                    rgb[:, :, 0] = np.clip(rgb[:, :, 0] + edge, 0, 255)
                arr[:, :, :3] = rgb.astype(np.uint8)

            elif fid == "dual_rim_light":
                x = np.linspace(0.0, 1.0, w, dtype=np.float32)[None, :, None]
                left_glow = np.maximum(0.0, 1.0 - x * 3.0) * val * 115.0
                right_glow = np.maximum(0.0, (x - 0.66) * 3.0) * val * 115.0
                rgb = arr[:, :, :3].astype(np.float32)
                rgb[:, :, 0] += left_glow[:, :, 0] + right_glow[:, :, 0]
                rgb[:, :, 1] += right_glow[:, :, 0] * 0.65
                arr[:, :, :3] = np.clip(rgb, 0, 255).astype(np.uint8)

            elif fid == "fog_haze":
                rgb = arr[:, :, :3].astype(np.float32)
                haze = 185.0
                mix = val * 0.48
                arr[:, :, :3] = np.clip(rgb * (1.0 - mix) + haze * mix, 0, 255).astype(np.uint8)

            elif fid == "light_leak_red":
                x = np.linspace(0.0, 1.0, w, dtype=np.float32)[None, :]
                y = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
                leak = np.maximum(0.0, 1.0 - (x * 0.8 + y * 0.8)) * val * 165.0
                rgb = arr[:, :, :3].astype(np.float32)
                rgb[:, :, 0] += leak
                rgb[:, :, 1] += leak * 0.2
                arr[:, :, :3] = np.clip(rgb, 0, 255).astype(np.uint8)

            elif fid == "lens_flare":
                x = np.linspace(-1.0, 1.0, w, dtype=np.float32)[None, :]
                y = np.linspace(-1.0, 1.0, h, dtype=np.float32)[:, None]
                cx_f = math.sin(t_now * 1.5) * 0.35
                flare = np.exp(-((x - cx_f) ** 2 * 5.0 + y ** 2 * 18.0)) * val * 185.0
                rgb = arr[:, :, :3].astype(np.float32)
                rgb[:, :, 0] += flare
                rgb[:, :, 1] += flare * 0.88
                rgb[:, :, 2] += flare * 0.45
                arr[:, :, :3] = np.clip(rgb, 0, 255).astype(np.uint8)

            elif fid == "letterbox":
                bh = max(1, int(h * 0.12))
                arr[:bh, :, :3] = 0
                arr[-bh:, :, :3] = 0

            elif fid == "pillarbox":
                bw = max(1, int(w * 0.12))
                arr[:, :bw, :3] = 0
                arr[:, -bw:, :3] = 0

            elif fid == "drop_shadow":
                b = max(2, int(min(w, h) * 0.018))
                arr[:b, :, :] = [229, 57, 53, 255]
                arr[-b:, :, :] = [229, 57, 53, 255]
                arr[:, :b, :] = [229, 57, 53, 255]
                arr[:, -b:, :] = [229, 57, 53, 255]

            elif fid == "circle_mask":
                x = np.linspace(-1.0, 1.0, w, dtype=np.float32)
                y = np.linspace(-1.0, 1.0, h, dtype=np.float32)
                xx, yy = np.meshgrid(x, y)
                r = max(0.2, val)
                mask = (xx * xx + yy * yy) <= (r * r)
                arr[~mask, 3] = 0

            elif fid == "rounded_mask":
                rad = max(0.05, val * 0.45)
                x = np.abs(np.linspace(-1.0, 1.0, w, dtype=np.float32))[None, :]
                y = np.abs(np.linspace(-1.0, 1.0, h, dtype=np.float32))[:, None]
                cx_m = np.maximum(0.0, x - (1.0 - rad))
                cy_m = np.maximum(0.0, y - (1.0 - rad))
                mask = (cx_m * cx_m + cy_m * cy_m) <= (rad * rad)
                arr[~mask, 3] = 0

            elif fid == "split_left":
                arr[:, w // 2 :, 3] = 0

        out = QImage(arr.data, w, h, w * 4, QImage.Format_RGBA8888).copy()

    if tr_name == "Pixelize Dissolve" and tr_p < 0.99:
        f = max(8, int(10 + tr_p * 50))
        small = out.scaled(f, f, Qt.IgnoreAspectRatio, Qt.FastTransformation)
        out = small.scaled(out.width(), out.height(), Qt.IgnoreAspectRatio, Qt.FastTransformation)
    elif tr_name != "None" and tr_p < 0.999:
        out = apply_luma_wipe_qimage(out, tr_name, tr_p)

    if cache_key is not None:
        _FX_IMG_CACHE[cache_key] = out
        if len(_FX_IMG_CACHE) > _MAX_FX_IMG_CACHE:
            _FX_IMG_CACHE.popitem(last=False)
    return out


def shape_base_size(stage_w: float, stage_h: float, clip) -> tuple[float, float]:
    """Returns exact unscaled (width, height) of a shape clip on stage."""
    if bool(getattr(clip, "shape_fullscreen", False)):
        return max(16.0, float(stage_w)), max(16.0, float(stage_h))
    s = min(stage_w, stage_h) * 0.28
    kind = getattr(clip, "shape_kind", "Rounded Box")
    if kind in ("Rectangle", "Rounded Box", "Arrow"):
        return max(16.0, s * 1.7), max(16.0, s * 1.1)
    return max(16.0, s * 1.4), max(16.0, s * 1.4)


def _vector_clip_cache_key(clip, w: int, h: int, local_t: float) -> tuple:
    mt = clip.media_type
    if mt == "shape":
        return (
            "shape", w, h,
            getattr(clip, "shape_kind", "Rounded Box"),
            getattr(clip, "fill_color", "#E53935"),
            getattr(clip, "stroke_color", "#FFFFFF"),
            int(getattr(clip, "shape_stroke_width", 3)),
            bool(getattr(clip, "shape_no_fill", False)),
            bool(getattr(clip, "shape_fullscreen", False)),
        )
    if mt == "placeholder":
        return (
            "placeholder", w, h,
            getattr(clip, "placeholder_mode", "Grid"),
            getattr(clip, "bg_color", "none"),
            getattr(clip, "name", ""),
        )
    anim = str(getattr(clip, "text_anim", "None") or "None")
    t_quant = 0 if anim == "None" else int(round(max(0.0, float(local_t)) * 30.0))
    return (
        "text", w, h,
        str(getattr(clip, "text_content", "") or ""),
        anim, t_quant,
        round(float(getattr(clip, "duration_sec", 4.0)), 2),
        getattr(clip, "font_family", "Inter") or "Inter",
        int(getattr(clip, "font_size", 38)),
        getattr(clip, "text_overflow", "Auto-Expand"),
        getattr(clip, "fill_color", "#FFFFFF"),
        getattr(clip, "bg_color", "none"),
        getattr(clip, "text_stroke_color", "#000000"),
        int(getattr(clip, "text_stroke_width", 0)),
        str(getattr(clip, "text_glow_color", "none") or "none"),
        int(getattr(clip, "text_glow_radius", 0)),
        str(getattr(clip, "text_gradient_color", "none") or "none"),
        getattr(clip, "text_highlight_color", "#E53935"),
    )


def _render_vector_clip_to_qimage(clip, stage_w: int, stage_h: int, local_t: float = 0.0, is_export: bool = False) -> QImage:
    """Renders text, shape, or placeholder clip into a tight RGBA QImage (cached during preview for stable cacheKey)."""
    w = max(32, int(round(stage_w)))
    h = max(32, int(round(stage_h)))
    v_key = None
    if not is_export:
        v_key = _vector_clip_cache_key(clip, w, h, local_t)
        cached = _VECTOR_IMG_CACHE.get(v_key)
        if cached is not None:
            _VECTOR_IMG_CACHE.move_to_end(v_key)
            return cached
    img = _render_vector_clip_to_qimage_uncached(clip, w, h, local_t)
    if v_key is not None and img is not None and not img.isNull():
        _VECTOR_IMG_CACHE[v_key] = img
        while len(_VECTOR_IMG_CACHE) > _MAX_VECTOR_IMG_CACHE:
            _VECTOR_IMG_CACHE.popitem(last=False)
    return img


def _render_vector_clip_to_qimage_uncached(clip, w: int, h: int, local_t: float = 0.0) -> QImage:

    if clip.media_type == "shape":
        bw, bh = shape_base_size(w, h, clip)
        iw, ih = max(24, int(round(bw))), max(24, int(round(bh)))
        img = QImage(iw, ih, QImage.Format_ARGB32_Premultiplied)
        img.fill(Qt.transparent)
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing)

        no_fill = bool(getattr(clip, "shape_no_fill", False))
        stroke_w = max(0, int(getattr(clip, "shape_stroke_width", 3)))
        scaled_sw = stroke_w * (h / 540.0)
        pad = max(2.0, scaled_sw * 0.6)
        p.setBrush(Qt.NoBrush if no_fill else QBrush(QColor(clip.fill_color)))
        p.setPen(Qt.NoPen if stroke_w <= 0 else QPen(QColor(clip.stroke_color), scaled_sw))
        kind = getattr(clip, "shape_kind", "Rounded Box")
        rect = QRectF(pad, pad, iw - pad * 2, ih - pad * 2)

        if kind == "Rectangle":
            p.drawRect(rect)
        elif kind == "Rounded Box":
            p.drawRoundedRect(rect, min(rect.width(), rect.height()) * 0.14, min(rect.width(), rect.height()) * 0.14)
        elif kind == "Circle":
            p.drawEllipse(rect)
        elif kind == "Triangle":
            p.drawPolygon(QPolygonF([
                QPointF(rect.center().x(), rect.top()),
                QPointF(rect.right(), rect.bottom()),
                QPointF(rect.left(), rect.bottom()),
            ]))
        elif kind == "Star":
            cx, cy = rect.center().x(), rect.center().y()
            r_out = min(rect.width(), rect.height()) * 0.48
            r_in = r_out * 0.42
            pts = [
                QPointF(
                    cx + math.cos(math.radians(i * 36 - 90)) * (r_out if i % 2 == 0 else r_in),
                    cy + math.sin(math.radians(i * 36 - 90)) * (r_out if i % 2 == 0 else r_in),
                )
                for i in range(10)
            ]
            p.drawPolygon(QPolygonF(pts))
        elif kind == "Arrow":
            l, r_, t, b_ = rect.left(), rect.right(), rect.top(), rect.bottom()
            mid_y = rect.center().y()
            shaft_x = l + rect.width() * 0.58
            p.drawPolygon(QPolygonF([
                QPointF(l, mid_y - rect.height() * 0.22),
                QPointF(shaft_x, mid_y - rect.height() * 0.22),
                QPointF(shaft_x, t),
                QPointF(r_, mid_y),
                QPointF(shaft_x, b_),
                QPointF(shaft_x, mid_y + rect.height() * 0.22),
                QPointF(l, mid_y + rect.height() * 0.22),
            ]))
        p.end()
        return img

    img = QImage(w, h, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)

    if clip.media_type == "placeholder":
        mode = getattr(clip, "placeholder_mode", "Grid")
        if mode == "Solid Black":
            p.fillRect(0, 0, w, h, QColor("#000000"))
        elif mode == "Custom Color":
            p.fillRect(0, 0, w, h, QColor(clip.bg_color if clip.bg_color != "none" else "#1E2028"))
        elif mode != "Transparent":
            p.fillRect(0, 0, w, h, QColor("#15171C"))
            p.setPen(QPen(QColor("#282C36"), 1))
            step = max(18, int(36 * (h / 540.0)))
            for x in range(0, w, step):
                p.drawLine(x, 0, x, h)
            for y in range(0, h, step):
                p.drawLine(0, y, w, y)
            p.setPen(QColor("#8A909E"))
            p.setFont(QFont("Inter", max(10, int(12 * (h / 540.0))), QFont.Bold))
            p.drawText(QRectF(0, 0, w, h), Qt.AlignCenter, clip.name)
        p.end()
        return img

    # Text & Caption clip (Unified 14-preset renderer with outline, glow, gradient & word animations)
    raw_text = str(getattr(clip, "text_content", "") or "")
    anim = str(getattr(clip, "text_anim", "None") or "None")
    dur = max(0.25, float(getattr(clip, "duration_sec", 4.0)))
    lt = max(0.0, float(local_t))
    scale_s = h / 540.0

    fam = getattr(clip, "font_family", "Inter") or "Inter"
    px_size = max(12, int(round(getattr(clip, "font_size", 38) * scale_s)))
    mode = getattr(clip, "text_overflow", "Auto-Expand")
    max_w = w * 0.88

    # Handle Typewriter Reveal text slicing
    display_text = raw_text
    if anim == "Typewriter Reveal":
        type_dur = min(max(0.4, dur * 0.72), max(0.5, len(raw_text) * 0.055))
        n_chars = int(round(min(1.0, lt / max(0.05, type_dur)) * len(raw_text)))
        cursor = "|" if int(lt * 4) % 2 == 0 else " "
        display_text = raw_text[:n_chars] + (cursor if n_chars < len(raw_text) else "")

    font = QFont(fam, px_size, QFont.Bold)
    fm = QFontMetrics(font)
    if mode == "Auto-Fit":
        while px_size > 10 and fm.horizontalAdvance(display_text or " ") > max_w - 32:
            px_size -= 2
            font = QFont(fam, px_size, QFont.Bold)
            fm = QFontMetrics(font)

    # Animation transform parameters (scale, offset_y, alpha)
    anim_sc = 1.0
    anim_dy = 0.0
    anim_op = 1.0
    glitch_dx = 0.0
    if anim in ("Pop-In Bounce", "Bounce Pop") and lt < 0.30:
        p_b = lt / 0.30
        anim_sc = 0.35 + 0.78 * math.sin(p_b * math.pi * 0.65)
    elif anim == "Slam-In Zoom" and lt < 0.24:
        p_s = lt / 0.24
        anim_sc = 2.1 - 1.1 * (1.0 - (1.0 - p_s) ** 3)
        anim_op = min(1.0, p_s * 2.0)
    elif anim == "Smooth Fade + Slide Up" and lt < 0.45:
        p_u = 1.0 - (1.0 - lt / 0.45) ** 3
        anim_dy = (1.0 - p_u) * 34.0 * scale_s
        anim_op = p_u
    elif anim == "Fade + Subtle Zoom":
        anim_op = min(1.0, lt / 0.35)
        anim_sc = 0.94 + 0.08 * min(1.0, lt / max(0.5, dur))
    elif anim == "Beat Punch Scale":
        beat_p = (lt % 0.5) / 0.5
        anim_sc = 1.0 + 0.14 * max(0.0, 1.0 - beat_p * 3.0)
    elif anim == "Glitch Flicker":
        if int(lt * 18) % 5 == 0:
            glitch_dx = math.sin(lt * 120.0) * 6.0 * scale_s

    p.translate(w / 2.0, h / 2.0 + anim_dy)
    p.scale(anim_sc, anim_sc)
    p.setOpacity(max(0.0, min(1.0, anim_op)))
    p.setFont(font)

    stroke_w = max(0, int(getattr(clip, "text_stroke_width", 0)))
    stroke_col = QColor(getattr(clip, "text_stroke_color", "#000000") or "#000000")
    glow_col_str = str(getattr(clip, "text_glow_color", "none") or "none")
    glow_rad = max(0, int(getattr(clip, "text_glow_radius", 0)))
    grad_col_str = str(getattr(clip, "text_gradient_color", "none") or "none")
    hl_col = QColor(getattr(clip, "text_highlight_color", "#E53935") or "#E53935")
    fill_col = QColor(getattr(clip, "fill_color", "#FFFFFF") or "#FFFFFF")

    def draw_styled_word(tx: float, ty: float, word: str, custom_fill: QColor | None = None):
        path = QPainterPath()
        path.addText(tx, ty, font, word)
        # Drop shadow
        p.save()
        p.translate(2.5 * scale_s, 2.5 * scale_s)
        p.fillPath(path, QBrush(QColor(0, 0, 0, 185)))
        p.restore()
        # Glitch RGB split
        if anim == "Glitch Flicker":
            p.save()
            p.translate(3.0 * scale_s + glitch_dx, 0)
            p.fillPath(path, QBrush(QColor(255, 30, 30, 165)))
            p.restore()
            p.save()
            p.translate(-3.0 * scale_s - glitch_dx, 0)
            p.fillPath(path, QBrush(QColor(40, 220, 210, 145)))
            p.restore()
        # Outer Glow
        if glow_col_str != "none" and glow_rad > 0:
            pulse = (0.7 + 0.35 * math.sin(lt * 5.0)) if anim == "Pulse Glow" else 1.0
            gc = QColor(glow_col_str)
            for pass_i in (3, 2, 1):
                gc.setAlpha(int(min(180, (35 + pass_i * 22) * pulse)))
                pen_g = QPen(gc, max(2.0, glow_rad * scale_s * (pass_i / 2.2)), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
                p.strokePath(path, pen_g)
        # Outline / Stroke
        if stroke_w > 0:
            pen_s = QPen(stroke_col, max(1.5, stroke_w * scale_s), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
            p.strokePath(path, pen_s)
        # Fill (solid or gradient)
        if custom_fill is not None:
            p.fillPath(path, QBrush(custom_fill))
        elif grad_col_str != "none":
            br_p = path.boundingRect()
            lg = QLinearGradient(br_p.topLeft(), br_p.bottomLeft())
            lg.setColorAt(0.0, fill_col)
            lg.setColorAt(1.0, QColor(grad_col_str))
            p.fillPath(path, QBrush(lg))
        else:
            p.fillPath(path, QBrush(fill_col))

    # Word-by-Word Pop & Karaoke Box active word layouts
    if anim in ("Word-by-Word Pop", "Karaoke Box") and display_text.strip():
        words = display_text.split()
        space_w = fm.horizontalAdvance(" ")
        lines = []
        cur_line = []
        cur_w = 0.0
        for wd in words:
            ww = fm.horizontalAdvance(wd)
            if cur_line and (cur_w + space_w + ww) > max_w * 0.84:
                lines.append(cur_line)
                cur_line = [wd]
                cur_w = ww
            else:
                cur_line.append(wd)
                cur_w = ww if len(cur_line) == 1 else (cur_w + space_w + ww)
        if cur_line:
            lines.append(cur_line)

        line_h = fm.height() * 1.25
        total_h = line_h * len(lines)
        active_idx = min(len(words) - 1, int((lt / max(0.05, dur)) * len(words)))
        word_span = dur / max(1, len(words))

        if clip.bg_color and clip.bg_color != "none":
            max_lw = max(sum(fm.horizontalAdvance(x) for x in ln) + space_w * max(0, len(ln) - 1) for ln in lines)
            p.setBrush(QBrush(QColor(clip.bg_color)))
            p.setPen(Qt.NoPen)
            p.drawRoundedRect(QRectF(-max_lw / 2.0 - 20 * scale_s, -total_h / 2.0 - 12 * scale_s, max_lw + 40 * scale_s, total_h + 24 * scale_s), 10 * scale_s, 10 * scale_s)

        g_idx = 0
        for li, ln in enumerate(lines):
            lw = sum(fm.horizontalAdvance(x) for x in ln) + space_w * max(0, len(ln) - 1)
            cur_x = -lw / 2.0
            base_y = -total_h / 2.0 + li * line_h + fm.ascent()
            for wd in ln:
                ww = fm.horizontalAdvance(wd)
                is_act = (g_idx == active_idx)
                if anim == "Word-by-Word Pop":
                    if g_idx > active_idx:
                        cur_x += ww + space_w
                        g_idx += 1
                        continue
                    w_lt = max(0.0, lt - g_idx * word_span)
                    pop_s = (0.55 + 0.58 * math.sin(min(1.0, w_lt / 0.16) * math.pi * 0.65)) if w_lt < 0.16 else 1.0
                    p.save()
                    p.translate(cur_x + ww / 2.0, base_y - fm.ascent() * 0.4)
                    p.scale(pop_s, pop_s)
                    draw_styled_word(-ww / 2.0, fm.ascent() * 0.4, wd, hl_col if is_act else None)
                    p.restore()
                else:  # Karaoke Box
                    if is_act:
                        pad_x = 8.0 * scale_s
                        pad_y = 4.0 * scale_s
                        p.setPen(Qt.NoPen)
                        p.setBrush(QBrush(hl_col))
                        p.drawRoundedRect(QRectF(cur_x - pad_x, base_y - fm.ascent() - pad_y, ww + pad_x * 2, fm.height() + pad_y * 2), 8 * scale_s, 8 * scale_s)
                    draw_styled_word(cur_x, base_y, wd, None)
                cur_x += ww + space_w
                g_idx += 1
        p.end()
        return img

    # Standard / Block text layout with styled outline, glow, gradient & bar reveals
    if mode == "Auto-Wrap":
        br = fm.boundingRect(QRectF(0, 0, max_w * 0.72, 600).toRect(), Qt.AlignCenter | Qt.TextWordWrap, display_text or " ")
        bw, bh = br.width() + 44 * scale_s, br.height() + 28 * scale_s
    else:
        text_w = fm.horizontalAdvance(display_text or " ")
        if text_w <= max_w - 36:
            bw = max(120.0 * scale_s, text_w + 48.0 * scale_s)
            bh = fm.height() + 28 * scale_s
        else:
            br = fm.boundingRect(QRectF(0, 0, max_w - 32, 600).toRect(), Qt.AlignCenter | Qt.TextWordWrap, display_text or " ")
            bw, bh = br.width() + 44 * scale_s, br.height() + 28 * scale_s

    box = QRectF(-bw / 2.0, -bh / 2.0, bw, bh)
    if anim in ("Slide-In Bar", "Slide Reveal") and lt < 0.45:
        rev = 1.0 - (1.0 - lt / 0.45) ** 3
        p.setClipRect(QRectF(box.left(), box.top() - 10, box.width() * rev, box.height() + 20))

    if clip.bg_color and clip.bg_color != "none":
        p.setBrush(QBrush(QColor(clip.bg_color)))
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(box, 8 * scale_s, 8 * scale_s)
        if anim == "Slide Reveal":
            p.setBrush(QBrush(hl_col))
            p.drawRect(QRectF(box.left(), box.top(), 5 * scale_s, box.height()))

    if anim == "Line Expand":
        lp = min(1.0, lt / 0.45)
        lw_line = bw * lp
        p.setPen(QPen(hl_col, max(2.0, 3.0 * scale_s)))
        p.drawLine(QPointF(-lw_line / 2.0, box.bottom() + 6 * scale_s), QPointF(lw_line / 2.0, box.bottom() + 6 * scale_s))

    raw_lines = display_text.splitlines() if display_text else [""]
    wrapped_lines = []
    for rl in raw_lines:
        if fm.horizontalAdvance(rl) <= max_w - 36 or mode == "Auto-Fit":
            wrapped_lines.append(rl)
        else:
            cur = ""
            for wd in rl.split():
                cand = (cur + " " + wd).strip()
                if cur and fm.horizontalAdvance(cand) > max_w * 0.78:
                    wrapped_lines.append(cur)
                    cur = wd
                else:
                    cur = cand
            if cur:
                wrapped_lines.append(cur)

    lh = fm.height() * 1.18
    tot_lh = lh * len(wrapped_lines)
    for li, ln in enumerate(wrapped_lines):
        lw_i = fm.horizontalAdvance(ln)
        ty_i = -tot_lh / 2.0 + li * lh + fm.ascent()
        draw_styled_word(-lw_i / 2.0 + glitch_dx, ty_i, ln, None)

    p.end()
    return img


def _draw_particle_rain_copies(painter: QPainter, box: QRectF, img: QImage, clip, fx: dict, t_now: float):
    """Renders deterministic multi-copy particle rain / multiply strictly INSIDE the clip's own box."""
    lt = max(0.0, t_now - getattr(clip, "start_sec", 0.0))
    ev_int = eval_fx_param(clip, fx, "intensity", fx.get("intensity", 50), lt)
    val = max(0.0, min(1.0, ev_int / 100.0))
    count = max(2, int(round(eval_fx_param(clip, fx, "count", fx.get("count", max(6, round(8 + val * 44))), lt))))
    speed = max(0.1, float(eval_fx_param(clip, fx, "rain_speed", fx.get("rain_speed", 0.6 + val * 1.4), lt)))
    copy_scale = max(0.05, float(eval_fx_param(clip, fx, "copy_scale", fx.get("copy_scale", 0.30), lt)))
    pattern = str(fx.get("pattern", "Rain Down"))

    bw, bh = compute_fit_rect(img.width(), img.height(), box.width(), box.height())
    pw = max(10.0, bw * copy_scale)
    ph = max(10.0, bh * copy_scale)

    painter.save()
    painter.setClipRect(box, Qt.IntersectClip)

    if pattern == "Grid Tile":
        cols = max(2, int(round(math.sqrt(count * (box.width() / max(1.0, box.height()))))))
        rows = max(2, int(math.ceil(count / float(cols))))
        cw = box.width() / cols
        ch = box.height() / rows
        for r in range(rows):
            for c in range(cols):
                cx = box.x() + (c + 0.5) * cw
                cy = box.y() + (r + 0.5) * ch
                painter.drawImage(QRectF(cx - pw / 2.0, cy - ph / 2.0, pw, ph), img)
        painter.restore()
        return

    phi = 0.61803398875
    sway = min(28.0, box.width() * 0.08)
    for i in range(count):
        seed_x = (i * phi) % 1.0
        seed_y = (i * 0.38196601125) % 1.0
        seed_s = 0.72 + ((i * 0.754877666) % 0.52)
        phase = (seed_y + lt * speed * (0.28 + 0.18 * (i % 3))) % 1.0

        if pattern == "Float Up":
            px = box.x() + seed_x * box.width() + math.sin(lt * 2.2 + i) * sway
            py = box.bottom() + ph * 0.45 - phase * (box.height() + ph)
        elif pattern == "Burst / Explode":
            ang = seed_x * math.pi * 2.0
            dist = phase * math.hypot(box.width(), box.height()) * 0.52
            px = box.center().x() + math.cos(ang) * dist
            py = box.center().y() + math.sin(ang) * dist
        else:  # Rain Down
            px = box.x() + seed_x * box.width() + math.sin(lt * 2.4 + i * 1.3) * sway
            py = box.top() - ph * 0.45 + phase * (box.height() + ph)

        rot = math.sin(lt * 2.0 + i * 0.9) * 28.0 + (lt * 45.0 if i % 2 == 0 else -lt * 35.0)
        painter.save()
        painter.translate(px, py)
        painter.rotate(rot)
        w_i = pw * seed_s
        h_i = ph * seed_s
        painter.drawImage(QRectF(-w_i / 2.0, -h_i / 2.0, w_i, h_i), img)
        painter.restore()

    painter.restore()


class UnifiedCompositor:
    """Single-Engine Compositor shared by BOTH live Preview and full-resolution Export."""

    def __init__(
        self,
        settings_mgr_or_dict,
        color_values: dict | None = None,
        apply_to_all: bool = True,
        proxy_resolver=None,
        interactive_fast: bool = False,
    ):
        self.settings_data = settings_mgr_or_dict.data if hasattr(settings_mgr_or_dict, "data") else dict(settings_mgr_or_dict)
        self.color_values = dict(color_values or {})
        self.apply_to_all = bool(apply_to_all)
        self.proxy_resolver = proxy_resolver
        self.interactive_fast = bool(interactive_fast)

    def _track_visible(self, tracks: list, track_idx: int) -> bool:
        if 0 <= track_idx < len(tracks):
            return bool(tracks[track_idx].get("visible", True))
        return True

    def active_clips_at(self, clips: list, tracks: list, t_now: float):
        """Returns visual & adjustment clips sorted bottom-to-top (highest track_index first)."""
        layers = []
        v_types = ("video", "image", "text", "shape", "marker", "light", "placeholder", "mograph", "adjustment")
        for clip in clips:
            if not self._track_visible(tracks, clip.track_index):
                continue
            if not (clip.start_sec <= t_now <= clip.start_sec + clip.duration_sec):
                continue
            if clip.media_type == "compound" and getattr(clip, "sub_clips", None):
                for sc in clip.sub_clips:
                    if sc.media_type in v_types and sc.start_sec <= t_now <= sc.start_sec + sc.duration_sec:
                        layers.append(sc)
            elif clip.media_type in v_types:
                layers.append(clip)
        layers.sort(key=lambda c: c.track_index, reverse=True)
        return layers

    def eval_transform(self, clip, t_now: float):
        lt = max(0.0, t_now - clip.start_sec)
        x = evaluate_property(clip.pos_x, clip.keyframes.get("pos_x", []), lt)
        y = evaluate_property(clip.pos_y, clip.keyframes.get("pos_y", []), lt)
        sc = evaluate_property(clip.scale, clip.keyframes.get("scale", []), lt)
        sc_x = evaluate_property(getattr(clip, "scale_x", 1.0), clip.keyframes.get("scale_x", []), lt)
        sc_y = evaluate_property(getattr(clip, "scale_y", 1.0), clip.keyframes.get("scale_y", []), lt)
        rot = evaluate_property(clip.rotation, clip.keyframes.get("rotation", []), lt)
        op = evaluate_property(clip.opacity, clip.keyframes.get("opacity", []), lt)
        return x, y, sc, sc_x, sc_y, rot, op

    def joined_edge_ids(self, clips: list, tracks: list) -> tuple[set, set]:
        by_track: dict[int, list] = {}
        for c in clips:
            if not self._track_visible(tracks, c.track_index):
                continue
            if c.media_type in ("video", "image", "text", "shape", "placeholder", "adjustment"):
                by_track.setdefault(c.track_index, []).append(c)
        out_ids, in_ids = set(), set()
        for clist in by_track.values():
            clist.sort(key=lambda c: c.start_sec)
            for i in range(len(clist) - 1):
                ca, cb = clist[i], clist[i + 1]
                if abs(cb.start_sec - (ca.start_sec + ca.duration_sec)) <= 0.12:
                    if ca.transition_out != "None" and cb.transition_in != "None":
                        out_ids.add(ca.clip_id)
                        in_ids.add(cb.clip_id)
        return out_ids, in_ids

    def transition_progress(self, clip, t_now: float, joined_out_ids=None, joined_in_ids=None):
        joined_out_ids = joined_out_ids or set()
        joined_in_ids = joined_in_ids or set()
        lt = t_now - clip.start_sec
        rem = (clip.start_sec + clip.duration_sec) - t_now
        in_dur = max(0.05, min(clip.duration_sec * 0.48, float(getattr(clip, "transition_in_dur", clip.transition_dur))))
        out_dur = max(0.05, min(clip.duration_sec * 0.48, float(getattr(clip, "transition_out_dur", clip.transition_dur))))
        if clip.transition_in != "None" and clip.clip_id not in joined_in_ids and 0.0 <= lt < in_dur:
            return clip.transition_in, max(0.0, min(1.0, lt / in_dur))
        if clip.transition_out != "None" and clip.clip_id not in joined_out_ids and 0.0 <= rem < out_dur:
            return clip.transition_out, max(0.0, min(1.0, rem / out_dur))
        return "None", 1.0

    def active_joined_transitions(self, clips: list, tracks: list, t_now: float) -> dict:
        by_track: dict[int, list] = {}
        for c in clips:
            if not self._track_visible(tracks, c.track_index):
                continue
            if c.media_type in ("video", "image", "text", "shape", "placeholder", "adjustment"):
                by_track.setdefault(c.track_index, []).append(c)
        joined = {}
        for tidx, clist in by_track.items():
            clist.sort(key=lambda c: c.start_sec)
            for i in range(len(clist) - 1):
                ca, cb = clist[i], clist[i + 1]
                cut_t = ca.start_sec + ca.duration_sec
                if abs(cb.start_sec - cut_t) <= 0.12 and ca.transition_out != "None" and cb.transition_in != "None":
                    d_out = float(getattr(ca, "transition_out_dur", ca.transition_dur))
                    d_in = float(getattr(cb, "transition_in_dur", cb.transition_dur))
                    dur = max(0.1, min(ca.duration_sec * 0.9, cb.duration_sec * 0.9, (d_out + d_in) * 0.5))
                    half = dur * 0.5
                    if cut_t - half <= t_now <= cut_t + half:
                        prog = max(0.0, min(1.0, (t_now - (cut_t - half)) / max(0.01, dur)))
                        joined[tidx] = (ca, cb, cb.transition_in, prog)
                        break
        return joined

    def apply_transition_transform(self, painter: QPainter, stage: QRectF, tr_name: str, tr_p: float, sc: float, op: float):
        meta = TRANSITION_BY_NAME.get(tr_name)
        if not meta or tr_p >= 0.999:
            return sc, op, 0.0, 0.0, False
        kind = meta["kind"]
        dx, dy = 0.0, 0.0
        flash_white = False

        if kind in ("fade", "fadeblack", "fadegrays", "distance", "glowfade"):
            op *= tr_p
        elif kind in ("fadewhite", "flashcut"):
            op *= max(0.3, tr_p)
            flash_white = True
        elif kind in ("wipeleft", "smoothleft", "revealleft"):
            painter.setClipRect(QRectF(stage.x(), stage.y(), stage.width() * tr_p, stage.height()), Qt.IntersectClip)
        elif kind in ("wiperight", "smoothright", "revealright"):
            w = stage.width() * tr_p
            painter.setClipRect(QRectF(stage.right() - w, stage.y(), w, stage.height()), Qt.IntersectClip)
        elif kind in ("wipeup", "smoothup", "revealup"):
            h = stage.height() * tr_p
            painter.setClipRect(QRectF(stage.x(), stage.bottom() - h, stage.width(), h), Qt.IntersectClip)
        elif kind in ("wipedown", "smoothdown", "revealdown"):
            painter.setClipRect(QRectF(stage.x(), stage.y(), stage.width(), stage.height() * tr_p), Qt.IntersectClip)
        elif kind in ("wipetl", "diagtl"):
            painter.setClipRect(QRectF(stage.x(), stage.y(), stage.width() * tr_p, stage.height() * tr_p), Qt.IntersectClip)
        elif kind in ("wipetr", "diagtr"):
            w = stage.width() * tr_p
            painter.setClipRect(QRectF(stage.right() - w, stage.y(), w, stage.height() * tr_p), Qt.IntersectClip)
        elif kind in ("wipebl", "diagbl"):
            h = stage.height() * tr_p
            painter.setClipRect(QRectF(stage.x(), stage.bottom() - h, stage.width() * tr_p, h), Qt.IntersectClip)
        elif kind in ("wipebr", "diagbr"):
            w, h = stage.width() * tr_p, stage.height() * tr_p
            painter.setClipRect(QRectF(stage.right() - w, stage.bottom() - h, w, h), Qt.IntersectClip)
        elif kind == "horzopen":
            w = stage.width() * tr_p
            painter.setClipRect(QRectF(stage.center().x() - w / 2, stage.y(), w, stage.height()), Qt.IntersectClip)
        elif kind == "vertopen":
            h = stage.height() * tr_p
            painter.setClipRect(QRectF(stage.x(), stage.center().y() - h / 2, stage.width(), h), Qt.IntersectClip)
        elif kind in ("slideleft", "coverleft", "whipleft"):
            dx = stage.width() * ((1.0 - tr_p) ** 2 if "whip" in kind else (1.0 - tr_p))
        elif kind in ("slideright", "coverright", "whipright"):
            dx = -stage.width() * ((1.0 - tr_p) ** 2 if "whip" in kind else (1.0 - tr_p))
        elif kind in ("slideup", "coverup", "whipup"):
            dy = stage.height() * ((1.0 - tr_p) ** 2 if "whip" in kind else (1.0 - tr_p))
        elif kind in ("slidedown", "coverdown", "whipdown"):
            dy = -stage.height() * ((1.0 - tr_p) ** 2 if "whip" in kind else (1.0 - tr_p))
        elif kind in ("circleopen", "circlecrop", "circleclose"):
            path = QPainterPath()
            r = math.hypot(stage.width(), stage.height()) * 0.6 * max(0.05, tr_p)
            path.addEllipse(stage.center(), r, r)
            painter.setClipPath(path, Qt.IntersectClip)
        elif kind == "rectcrop":
            w, h = stage.width() * tr_p, stage.height() * tr_p
            painter.setClipRect(QRectF(stage.center().x() - w / 2, stage.center().y() - h / 2, w, h), Qt.IntersectClip)
        elif kind == "radial":
            path = QPainterPath()
            path.moveTo(stage.center())
            m = max(stage.width(), stage.height())
            path.arcTo(QRectF(stage.center().x() - m, stage.center().y() - m, m * 2, m * 2), 90, -360.0 * tr_p)
            path.closeSubpath()
            painter.setClipPath(path, Qt.IntersectClip)
        elif kind in ("hlslice", "hrslice", "vuslice", "vdslice"):
            path = QPainterPath()
            bands = 6
            for i in range(bands):
                p_band = max(0.0, min(1.0, tr_p * 1.4 - i * 0.08))
                if kind in ("hlslice", "hrslice"):
                    bh = stage.height() / bands
                    bw = stage.width() * p_band
                    bx = stage.x() if kind == "hlslice" else stage.right() - bw
                    path.addRect(QRectF(bx, stage.y() + i * bh, bw, bh + 1))
                else:
                    bw = stage.width() / bands
                    bh = stage.height() * p_band
                    by = stage.y() if kind == "vdslice" else stage.bottom() - bh
                    path.addRect(QRectF(stage.x() + i * bw, by, bw + 1, bh))
            painter.setClipPath(path, Qt.IntersectClip)
        elif kind in ("squeezeh", "squeezev"):
            sc *= max(0.15, tr_p)
        elif kind in ("zoomin", "zoomblur"):
            sc *= (0.3 + 0.7 * tr_p)
            op *= min(1.0, tr_p * 1.4)
            if kind == "zoomblur":
                flash_white = tr_p < 0.35
        elif kind == "zoomout":
            sc *= (1.6 - 0.6 * tr_p)
            op *= min(1.0, tr_p * 1.4)
        elif kind in ("glitch", "hblur"):
            dx += math.sin(tr_p * 60.0) * (1.0 - tr_p) * 38.0
            op *= min(1.0, 0.4 + tr_p * 0.6)
        return sc, op, dx, dy, flash_white

    def _draw_light_layer(self, painter: QPainter, stage: QRectF, clip):
        lx = stage.x() + stage.width() * clip.light_x
        ly = stage.y() + stage.height() * clip.light_y
        rad = max(stage.width(), stage.height()) * max(0.12, clip.light_radius)
        col = QColor(clip.light_color)
        intensity = max(0, min(100, int(getattr(clip, "light_intensity", 75))))
        grad = QRadialGradient(QPointF(lx, ly), rad)
        col.setAlpha(int(min(230, intensity * 2.3)))
        grad.setColorAt(0.0, col)
        if getattr(clip, "light_style", "Point Glow") == "Spotlight":
            col.setAlpha(int(min(180, intensity * 1.6)))
            grad.setColorAt(0.55, col)
        col.setAlpha(0)
        grad.setColorAt(1.0, col)
        painter.fillRect(stage, grad)

    def _draw_marker_clip(self, painter: QPainter, stage: QRectF, clip):
        strokes = getattr(clip, "strokes", [])
        if not strokes:
            return
        painter.save()
        scale_f = stage.height() / 540.0
        for st in strokes:
            pts = st.get("points", [])
            if len(pts) < 2:
                continue
            col = QColor(st.get("color", "#FF1E1E"))
            col.setAlphaF(max(0.05, min(1.0, float(st.get("alpha", 1.0)))))
            pen = QPen(col, max(2.0, float(st.get("width", 6)) * scale_f), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.NoBrush)
            path = QPainterPath()
            path.moveTo(QPointF(stage.x() + pts[0][0] * stage.width(), stage.y() + pts[0][1] * stage.height()))
            for pt in pts[1:]:
                path.lineTo(QPointF(stage.x() + pt[0] * stage.width(), stage.y() + pt[1] * stage.height()))
            painter.drawPath(path)
        painter.restore()

    def _get_clip_source_image(
        self, clip, t_now: float, stage: QRectF, frame_provider=None, fast_trans: bool = False, is_export: bool = False
    ) -> QImage | None:
        if clip.media_type in ("video", "image"):
            spd = max(0.25, getattr(clip, "speed", 1.0))
            rel_t = max(0.0, (t_now - clip.start_sec) * spd)
            is_prerendered_rev = bool(
                getattr(clip, "reversed_filepath", "") and clip.filepath == getattr(clip, "reversed_filepath", "")
            )
            if getattr(clip, "reversed", False) and not is_prerendered_rev:
                src_time = max(0.0, clip.source_offset + clip.duration_sec * spd - rel_t)
            else:
                src_time = clip.source_offset + rel_t
            if frame_provider is not None:
                return frame_provider(clip, src_time)
            use_fp = clip.filepath
            if not is_export and self.proxy_resolver and clip.media_type == "video":
                use_fp = self.proxy_resolver(clip.filepath)
            if fast_trans:
                return get_transition_frame(use_fp, src_time)
            if is_export:
                req_w = int(round(stage.width()))
            elif self.interactive_fast:
                req_w = int(round(max(320, min(480, stage.width()))))
            else:
                req_w = int(round(max(480, min(1280, stage.width()))))
            return extract_video_frame(use_fp, src_time, non_blocking=(not is_export), width=req_w)
        if clip.media_type in ("text", "shape", "placeholder"):
            return _render_vector_clip_to_qimage(
                clip, stage.width(), stage.height(),
                local_t=max(0.0, t_now - clip.start_sec),
                is_export=is_export,
            )
        return None

    def draw_clip(
        self,
        painter: QPainter,
        stage: QRectF,
        clip,
        t_now: float,
        mpv_is_backing: bool = False,
        mpv_active_clip_id: str | None = None,
        force_transition=None,
        fast_trans: bool = False,
        frame_provider=None,
        is_export: bool = False,
    ):
        lt = max(0.0, t_now - clip.start_sec)
        if clip.media_type == "marker":
            self._draw_marker_clip(painter, stage, clip)
            return
        if clip.media_type == "light":
            self._draw_light_layer(painter, stage, clip)
            return
        if clip.media_type == "mograph":
            draw_motion_graphic(painter, stage, clip, lt)
            return
        if mpv_is_backing and clip.clip_id == mpv_active_clip_id:
            return

        x_norm, y_norm, sc, sc_x, sc_y, rot, op = self.eval_transform(clip, t_now)
        tr_name, tr_p = force_transition if force_transition is not None else self.transition_progress(clip, t_now)

        shake_x, shake_y = 0.0, 0.0
        rain_fx_list = []
        for fx in getattr(clip, "fx_stack", []):
            if not fx.get("enabled", True):
                continue
            fid = fx["id"]
            amp = eval_fx_param(clip, fx, "intensity", fx.get("intensity", 50), lt)
            if fid == "camera_shake":
                shake_x += math.sin(t_now * 28.0) * amp * 0.14
                shake_y += math.cos(t_now * 33.0) * amp * 0.14
            elif fid in ("impact_shake", "impact_rgb"):
                shake_x += math.sin(t_now * 62.0) * amp * 0.28
                shake_y += math.cos(t_now * 57.0) * amp * 0.24
            elif fid == "slow_zoom":
                sc *= (1.0 + lt * amp * 0.002)
            elif fid == "slow_zoom_out":
                sc *= max(0.4, 1.35 - lt * amp * 0.002)
            elif fid == "pan_left":
                shake_x -= lt * amp * 0.4
            elif fid == "pan_right":
                shake_x += lt * amp * 0.4
            elif fid == "orbit_drift":
                shake_x += math.sin(t_now * 1.8) * amp * 0.35
                shake_y += math.cos(t_now * 1.8) * amp * 0.25
            elif fid == "heartbeat_pulse":
                sc *= (1.0 + abs(math.sin(t_now * 5.2)) * (amp * 0.0025))
            elif fid == "rotate_spin":
                rot += lt * amp * 1.8
            elif fid == "glitch_slices":
                shake_x += math.sin(t_now * 90.0) * amp * 0.22
            elif fid == "particle_rain":
                rain_fx_list.append(fx)

        if is_export:
            preview_max_w = 0
        elif self.interactive_fast:
            preview_max_w = min(480, max(280, int(round(stage.width()))))
        else:
            preview_max_w = min(1280, max(360, int(round(stage.width()))))
        img = self._get_clip_source_image(clip, t_now, stage, frame_provider=frame_provider, fast_trans=fast_trans, is_export=is_export)

        if img is not None and not img.isNull():
            bucket = 0 if clip.media_type != "video" else int(round(max(0.0, t_now - clip.start_sec) * 10))
            if clip.media_type in ("video", "image"):
                img = apply_crop_qimage(img, clip)
                if getattr(clip, "bg_removed", False):
                    img = remove_background_qimage(
                        img,
                        tol=int(getattr(clip, "bg_remove_tol", 32)),
                        cache_id=(None if is_export else (clip.clip_id, bucket)),
                        max_w=preview_max_w,
                    )
            img = apply_clip_fx_qimage(
                img, clip, t_now, tr_name, tr_p,
                frame_bucket=bucket,
                preview_max_w=preview_max_w,
                is_export=is_export,
            )
            if not self.apply_to_all and clip.media_type in ("video", "image"):
                img = grade_qimage(img, getattr(clip, "color_grading", {}) or {}, (clip.clip_id, bucket), is_export=is_export)

        painter.save()
        painter.setCompositionMode(qt_composition_mode(getattr(clip, "blend_mode", "Normal")))
        sc, eff_op, tdx, tdy, flash_white = self.apply_transition_transform(
            painter, stage, tr_name, tr_p, sc, max(0.0, min(1.0, op / 100.0))
        )
        painter.setOpacity(max(0.0, min(1.0, eff_op)))

        cx = stage.x() + stage.width() * x_norm + tdx + shake_x
        cy = stage.y() + stage.height() * y_norm + tdy + shake_y
        painter.translate(cx, cy)
        painter.rotate(rot)
        painter.scale(sc * sc_x, sc * sc_y)

        if any(fx["id"] == "mirror_h" and fx.get("enabled", True) for fx in getattr(clip, "fx_stack", [])):
            painter.scale(-1.0, 1.0)
        if any(fx["id"] == "mirror_v" and fx.get("enabled", True) for fx in getattr(clip, "fx_stack", [])):
            painter.scale(1.0, -1.0)

        if img is not None and not img.isNull():
            if clip.media_type in ("video", "image"):
                bw, bh = compute_fit_rect(img.width(), img.height(), stage.width(), stage.height())
            elif clip.media_type == "shape":
                bw, bh = shape_base_size(stage.width(), stage.height(), clip)
            else:
                bw, bh = stage.width(), stage.height()
            target = QRectF(-bw / 2.0, -bh / 2.0, bw, bh)
            if rain_fx_list:
                for rfx in rain_fx_list:
                    _draw_particle_rain_copies(painter, target, img, clip, rfx, t_now)
            elif getattr(clip, "bones", None) and clip.media_type in ("video", "image"):
                draw_puppet_character(painter, target, img, clip, lt, max_preview_w=(0 if is_export else 480))
            else:
                painter.drawImage(target, img)
        elif clip.media_type in ("video", "image"):
            rect = QRectF(-stage.width() / 2.0, -stage.height() / 2.0, stage.width(), stage.height())
            painter.fillRect(rect, QColor("#1A1D24"))
            painter.setPen(QColor("#ECEEF2"))
            painter.drawText(rect, Qt.AlignCenter, clip.name)

        painter.restore()

        if flash_white and tr_p < 0.95:
            painter.fillRect(stage, QColor(255, 255, 255, int((1.0 - tr_p) * 210)))

    def draw_joined_transition(
        self, painter: QPainter, stage: QRectF, ca, cb, tr_name: str, tr_p: float, t_now: float,
        frame_provider=None, is_export: bool = False
    ):
        meta = TRANSITION_BY_NAME.get(tr_name, {"kind": "fade"})
        kind = meta["kind"]
        ta = min(t_now, ca.start_sec + max(0.0, ca.duration_sec - 0.02))
        tb = max(t_now, cb.start_sec)

        if kind == "fadeblack":
            if tr_p < 0.5:
                self.draw_clip(painter, stage, ca, ta, force_transition=("None", 1.0), fast_trans=True, frame_provider=frame_provider, is_export=is_export)
                painter.fillRect(stage, QColor(0, 0, 0, int((tr_p * 2.0) * 255)))
            else:
                self.draw_clip(painter, stage, cb, tb, force_transition=("None", 1.0), fast_trans=True, frame_provider=frame_provider, is_export=is_export)
                painter.fillRect(stage, QColor(0, 0, 0, int((1.0 - (tr_p - 0.5) * 2.0) * 255)))
            return

        if kind in ("fadewhite", "flashcut"):
            if tr_p < 0.5:
                self.draw_clip(painter, stage, ca, ta, force_transition=("None", 1.0), fast_trans=True, frame_provider=frame_provider, is_export=is_export)
                painter.fillRect(stage, QColor(255, 255, 255, int((tr_p * 2.0) * 245)))
            else:
                self.draw_clip(painter, stage, cb, tb, force_transition=("None", 1.0), fast_trans=True, frame_provider=frame_provider, is_export=is_export)
                painter.fillRect(stage, QColor(255, 255, 255, int((1.0 - (tr_p - 0.5) * 2.0) * 245)))
            return

        if kind == "circleclose":
            self.draw_clip(painter, stage, cb, tb, force_transition=("None", 1.0), fast_trans=True, frame_provider=frame_provider, is_export=is_export)
            painter.save()
            path = QPainterPath()
            r = math.hypot(stage.width(), stage.height()) * 0.6 * max(0.01, 1.0 - tr_p)
            path.addEllipse(stage.center(), r, r)
            painter.setClipPath(path, Qt.IntersectClip)
            self.draw_clip(painter, stage, ca, ta, force_transition=("None", 1.0), fast_trans=True, frame_provider=frame_provider, is_export=is_export)
            painter.restore()
            return

        if kind in ("slideleft", "slideright", "slideup", "slidedown", "whipleft", "whipright", "whipup", "whipdown"):
            eased = 1.0 - (1.0 - tr_p) ** 2 if "whip" in kind else tr_p
            dx_a = -stage.width() * eased if "left" in kind else (stage.width() * eased if "right" in kind else 0.0)
            dy_a = -stage.height() * eased if "up" in kind else (stage.height() * eased if "down" in kind else 0.0)
            painter.save()
            painter.translate(dx_a, dy_a)
            self.draw_clip(painter, stage, ca, ta, force_transition=("None", 1.0), fast_trans=True, frame_provider=frame_provider, is_export=is_export)
            painter.restore()
            self.draw_clip(painter, stage, cb, tb, force_transition=(tr_name, tr_p), fast_trans=True, frame_provider=frame_provider, is_export=is_export)
            return

        self.draw_clip(painter, stage, ca, ta, force_transition=("None", 1.0), fast_trans=True, frame_provider=frame_provider, is_export=is_export)
        self.draw_clip(painter, stage, cb, tb, force_transition=(tr_name, tr_p), fast_trans=True, frame_provider=frame_provider, is_export=is_export)

    def _apply_adjustment_on_buffer(
        self, buf: QImage, adj_clip, t_now: float, joined_out_ids: set, joined_in_ids: set, is_export: bool
    ) -> QImage:
        """Applies an Adjustment / Canvas Layer's full FX stack and transitions across the whole stage buffer."""
        tr_name, tr_p = self.transition_progress(adj_clip, t_now, joined_out_ids, joined_in_ids)
        _, _, sc, sc_x, sc_y, rot, op = self.eval_transform(adj_clip, t_now)
        lt = max(0.0, t_now - adj_clip.start_sec)

        shake_x, shake_y = 0.0, 0.0
        for fx in getattr(adj_clip, "fx_stack", []):
            if not fx.get("enabled", True):
                continue
            fid = fx["id"]
            amp = eval_fx_param(adj_clip, fx, "intensity", fx.get("intensity", 50), lt)
            if fid == "camera_shake":
                shake_x += math.sin(t_now * 28.0) * amp * 0.14
                shake_y += math.cos(t_now * 33.0) * amp * 0.14
            elif fid in ("impact_shake", "impact_rgb"):
                shake_x += math.sin(t_now * 62.0) * amp * 0.28
                shake_y += math.cos(t_now * 57.0) * amp * 0.24
            elif fid == "slow_zoom":
                sc *= (1.0 + lt * amp * 0.002)
            elif fid == "slow_zoom_out":
                sc *= max(0.4, 1.35 - lt * amp * 0.002)
            elif fid == "heartbeat_pulse":
                sc *= (1.0 + abs(math.sin(t_now * 5.2)) * (amp * 0.0025))
            elif fid == "rotate_spin":
                rot += lt * amp * 1.8

        # Fixed UnboundLocalError: use buf.width() instead of undefined stage.width()
        processed = apply_clip_fx_qimage(
            buf, adj_clip, t_now, tr_name, tr_p,
            frame_bucket=int(round(t_now * 24)),
            preview_max_w=(0 if is_export else min(1280, max(360, int(buf.width())))),
            is_export=is_export,
        )
        out = QImage(buf.size(), QImage.Format_RGBA8888)
        out.fill(QColor("#000000"))
        p = QPainter(out)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        stage = QRectF(0, 0, out.width(), out.height())

        sc, eff_op, tdx, tdy, flash_white = self.apply_transition_transform(
            p, stage, tr_name, tr_p, sc, max(0.0, min(1.0, op / 100.0))
        )
        p.setOpacity(max(0.0, min(1.0, eff_op)))
        p.translate(stage.center().x() + tdx + shake_x, stage.center().y() + tdy + shake_y)
        p.rotate(rot)
        p.scale(sc * sc_x, sc * sc_y)
        if any(fx["id"] == "mirror_h" and fx.get("enabled", True) for fx in getattr(adj_clip, "fx_stack", [])):
            p.scale(-1.0, 1.0)
        if any(fx["id"] == "mirror_v" and fx.get("enabled", True) for fx in getattr(adj_clip, "fx_stack", [])):
            p.scale(1.0, -1.0)
        p.drawImage(QRectF(-stage.width() / 2.0, -stage.height() / 2.0, stage.width(), stage.height()), processed)
        p.resetTransform()
        if flash_white and tr_p < 0.95:
            p.fillRect(stage, QColor(255, 255, 255, int((1.0 - tr_p) * 210)))
        p.end()
        return out

    def try_fast_path_single_video(
        self,
        clips: list,
        tracks: list,
        t_now: float,
        width: int,
        height: int,
        frame_provider=None,
        joined_out_ids=None,
        joined_in_ids=None,
        joined_map=None,
    ) -> QImage | None:
        """Zero-QPainter fast path for plain full-frame video during export (cuts CPU load significantly)."""
        if frame_provider is None:
            return None
        if self.apply_to_all and has_active_grading(self.color_values):
            return None
        layers = self.active_clips_at(clips, tracks, t_now)
        if len(layers) != 1:
            return None
        c = layers[0]
        if c.media_type != "video" or not c.filepath:
            return None
        if getattr(c, "bones", None) or getattr(c, "bg_removed", False):
            return None
        if getattr(c, "chroma_key", {}).get("enabled", False):
            return None
        if any(fx.get("enabled", True) for fx in getattr(c, "fx_stack", [])):
            return None
        if not self.apply_to_all and has_active_grading(getattr(c, "color_grading", {}) or {}):
            return None
        if getattr(c, "blend_mode", "Normal") != "Normal":
            return None
        if any(float(getattr(c, k, 0.0)) > 0.001 for k in ("crop_left", "crop_right", "crop_top", "crop_bottom")):
            return None
        if joined_map and c.track_index in joined_map:
            return None
        tr_name, tr_p = self.transition_progress(c, t_now, joined_out_ids, joined_in_ids)
        if tr_name != "None" and tr_p < 0.999:
            return None
        x_n, y_n, sc, sc_x, sc_y, rot, op = self.eval_transform(c, t_now)
        if (
            abs(x_n - 0.5) > 0.002 or abs(y_n - 0.5) > 0.002
            or abs(sc - 1.0) > 0.002 or abs(sc_x - 1.0) > 0.002 or abs(sc_y - 1.0) > 0.002
            or abs(rot) > 0.1 or op < 99.5
        ):
            return None

        spd = max(0.25, getattr(c, "speed", 1.0))
        rel_t = max(0.0, (t_now - c.start_sec) * spd)
        is_pre_rev = bool(getattr(c, "reversed_filepath", "") and c.filepath == getattr(c, "reversed_filepath", ""))
        src_time = max(0.0, c.source_offset + c.duration_sec * spd - rel_t) if (getattr(c, "reversed", False) and not is_pre_rev) else (c.source_offset + rel_t)
        img = frame_provider(c, src_time)
        if img is not None and not img.isNull() and img.width() == width and img.height() == height:
            return img
        return None

    def render_frame_qimage(
        self,
        clips: list,
        tracks: list,
        t_now: float,
        width: int,
        height: int,
        frame_provider=None,
        is_export: bool = False,
        reuse_buf: QImage | None = None,
        transparent_bg: bool = False,
    ) -> QImage:
        """Renders the complete timeline frame at t_now into a QImage(width, height, Format_RGBA8888)."""
        w = max(2, int(width))
        h = max(2, int(height))
        if reuse_buf is not None and reuse_buf.width() == w and reuse_buf.height() == h and reuse_buf.format() == QImage.Format_RGBA8888:
            buf = reuse_buf
        else:
            buf = QImage(w, h, QImage.Format_RGBA8888)
        buf.fill(Qt.transparent if transparent_bg else QColor("#000000"))

        layers = self.active_clips_at(clips, tracks, t_now)
        if not layers:
            return buf

        joined_map = self.active_joined_transitions(clips, tracks, t_now)
        joined_out_ids, joined_in_ids = self.joined_edge_ids(clips, tracks)
        stage = QRectF(0, 0, w, h)

        painter = QPainter(buf)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)

        handled_tracks = set()
        for clip in layers:
            if clip.media_type == "adjustment":
                painter.end()
                buf = self._apply_adjustment_on_buffer(buf, clip, t_now, joined_out_ids, joined_in_ids, is_export=is_export)
                painter = QPainter(buf)
                painter.setRenderHint(QPainter.Antialiasing)
                painter.setRenderHint(QPainter.SmoothPixmapTransform)
                continue

            if clip.track_index in joined_map:
                if clip.track_index in handled_tracks:
                    continue
                handled_tracks.add(clip.track_index)
                ca, cb, tr_name, tr_p = joined_map[clip.track_index]
                self.draw_joined_transition(
                    painter, stage, ca, cb, tr_name, tr_p, t_now,
                    frame_provider=frame_provider, is_export=is_export
                )
            else:
                solo_tr = self.transition_progress(clip, t_now, joined_out_ids, joined_in_ids)
                self.draw_clip(
                    painter, stage, clip, t_now,
                    force_transition=solo_tr,
                    fast_trans=(solo_tr[0] != "None" and not is_export),
                    frame_provider=frame_provider,
                    is_export=is_export,
                )

        painter.end()

        if self.apply_to_all and has_active_grading(self.color_values):
            buf = grade_qimage(buf, self.color_values, ("global", int(round(t_now * 24))), is_export=is_export)

        return buf
