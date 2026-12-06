# slicut/chroma_key.py
from collections import OrderedDict
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage

try:
    import numpy as np
    NUMPY_AVAILABLE = True
except Exception:
    np = None
    NUMPY_AVAILABLE = False

CHROMA_DEFAULTS = {
    "enabled": True,
    "color": "#00FF00",
    "mode": "yuv",
    "similarity": 0.28,
    "blend": 0.10,
    "spill": 0.35,
    "invert": False,
}

_KEY_CACHE: OrderedDict[tuple, QImage] = OrderedDict()
_MAX_KEY_CACHE = 64


def normalize_chroma_cfg(raw: dict | None) -> dict:
    cfg = dict(CHROMA_DEFAULTS)
    if isinstance(raw, dict):
        cfg.update(raw)
    return cfg


def apply_chroma_key_qimage(
    img: QImage,
    cfg: dict,
    cache_id: tuple | None = None,
    preview_max_w: int = 720,
) -> QImage:
    """Applies fast, cached any-color chroma/color keying with edge feathering and spill suppression."""
    if not cfg or not cfg.get("enabled", True) or img.isNull():
        return img

    color_str = str(cfg.get("color", "#00FF00"))
    mode = str(cfg.get("mode", "yuv"))
    sim = round(max(0.01, min(0.85, float(cfg.get("similarity", 0.28)))), 2)
    blend = round(max(0.0, min(0.50, float(cfg.get("blend", 0.10)))), 2)
    spill = round(max(0.0, min(1.0, float(cfg.get("spill", 0.35)))), 2)
    invert = bool(cfg.get("invert", False))

    key = None
    if cache_id is not None:
        key = (cache_id, color_str, mode, sim, blend, spill, invert, preview_max_w)
        if key in _KEY_CACHE:
            _KEY_CACHE.move_to_end(key)
            return _KEY_CACHE[key]

    work = img
    if preview_max_w > 0 and work.width() > preview_max_w:
        work = work.scaledToWidth(preview_max_w, Qt.FastTransformation)

    rgba = work.convertToFormat(QImage.Format_RGBA8888)
    w, h = rgba.width(), rgba.height()

    if not NUMPY_AVAILABLE:
        return rgba

    kc = QColor(color_str)
    kr, kg, kb = kc.red() / 255.0, kc.green() / 255.0, kc.blue() / 255.0

    ptr = rgba.bits()
    arr = np.frombuffer(ptr, dtype=np.uint8).reshape((h, w, 4)).copy()
    r = arr[:, :, 0].astype(np.float32) * (1.0 / 255.0)
    g = arr[:, :, 1].astype(np.float32) * (1.0 / 255.0)
    b = arr[:, :, 2].astype(np.float32) * (1.0 / 255.0)
    a = arr[:, :, 3].astype(np.float32) * (1.0 / 255.0)

    if mode == "yuv":
        u = -0.168736 * r - 0.331264 * g + 0.500000 * b
        v = 0.500000 * r - 0.418688 * g - 0.081312 * b
        ku = -0.168736 * kr - 0.331264 * kg + 0.500000 * kb
        kv = 0.500000 * kr - 0.418688 * kg - 0.081312 * kb
        y = 0.299 * r + 0.587 * g + 0.114 * b
        ky = 0.299 * kr + 0.587 * kg + 0.114 * kb
        chroma_dist = np.sqrt((u - ku) ** 2 + (v - kv) ** 2) * 1.45
        luma_weight = 0.75 if (abs(ku) < 0.04 and abs(kv) < 0.04) else 0.18
        dist = np.sqrt(chroma_dist ** 2 + (luma_weight * (y - ky)) ** 2)
    else:
        dist = np.sqrt((r - kr) ** 2 + (g - kg) ** 2 + (b - kb) ** 2) * 0.57735

    if blend > 0.001:
        matte = np.clip((dist - sim) / blend, 0.0, 1.0)
    else:
        matte = (dist >= sim).astype(np.float32)

    if invert:
        matte = 1.0 - matte

    if spill > 0.01 and not invert:
        edge_mask = np.clip(1.0 - np.clip((dist - sim) / max(0.18, blend + 0.15), 0.0, 1.0), 0.0, 1.0) * spill
        if kg >= kr and kg >= kb and kg > 0.25:
            g = g - np.maximum(0.0, g - np.maximum(r, b)) * edge_mask
        elif kr >= kg and kr >= kb and kr > 0.25:
            r = r - np.maximum(0.0, r - np.maximum(g, b)) * edge_mask
        elif kb >= kr and kb >= kg and kb > 0.25:
            b = b - np.maximum(0.0, b - np.maximum(r, g)) * edge_mask

    arr[:, :, 0] = np.clip(r * 255.0, 0, 255).astype(np.uint8)
    arr[:, :, 1] = np.clip(g * 255.0, 0, 255).astype(np.uint8)
    arr[:, :, 2] = np.clip(b * 255.0, 0, 255).astype(np.uint8)
    arr[:, :, 3] = np.clip(a * matte * 255.0, 0, 255).astype(np.uint8)

    out = QImage(arr.data, w, h, w * 4, QImage.Format_RGBA8888).copy()
    if key is not None:
        _KEY_CACHE[key] = out
        if len(_KEY_CACHE) > _MAX_KEY_CACHE:
            _KEY_CACHE.popitem(last=False)
    return out


def chroma_key_to_ffmpeg(cfg: dict) -> str:
    if not cfg or not cfg.get("enabled", True):
        return ""
    hx = str(cfg.get("color", "#00FF00")).lstrip("#")
    if len(hx) != 6:
        hx = "00FF00"
    sim = max(0.01, min(0.85, float(cfg.get("similarity", 0.28))))
    blend = max(0.0, min(0.50, float(cfg.get("blend", 0.10))))
    spill = max(0.0, min(1.0, float(cfg.get("spill", 0.35))))
    mode = cfg.get("mode", "yuv")

    flt = "chromakey" if mode == "yuv" else "colorkey"
    parts = [f"format=yuva420p,{flt}=0x{hx.upper()}:{sim:.2f}:{blend:.2f}"]

    if spill > 0.05:
        kc = QColor("#" + hx)
        if kc.green() >= kc.red() and kc.green() >= kc.blue() and kc.green() > 80:
            amt = round(-0.22 * spill, 2)
            parts.append(f"colorbalance=gs={amt}:gm={amt}")
        elif kc.blue() >= kc.red() and kc.blue() >= kc.green() and kc.blue() > 80:
            amt = round(-0.22 * spill, 2)
            parts.append(f"colorbalance=bs={amt}:bm={amt}")
        elif kc.red() >= kc.green() and kc.red() >= kc.blue() and kc.red() > 80:
            amt = round(-0.22 * spill, 2)
            parts.append(f"colorbalance=rs={amt}:rm={amt}")
    return ",".join(parts)
