# slicut/ui/rigging.py
import math
from collections import OrderedDict
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QImage, QPainter
from keyframes import evaluate_property, set_keyframe
from logger import get_logger

_log = get_logger("slicut.rigging")

try:
    import numpy as np
    NUMPY_AVAILABLE = True
except Exception:
    np = None
    NUMPY_AVAILABLE = False

# Articulated Humanoid Skeleton (normalized [0..1] image coordinates)
# (name, parent_idx, x, y, tip_x, tip_y)
HUMANOID_SKELETON = [
    ("Root / Pelvis", -1, 0.50, 0.56, 0.50, 0.44),
    ("Spine / Chest", 0, 0.50, 0.44, 0.50, 0.30),
    ("Head", 1, 0.50, 0.30, 0.50, 0.14),
    ("Left Upper Arm", 1, 0.40, 0.34, 0.28, 0.44),
    ("Left Forearm", 3, 0.28, 0.44, 0.20, 0.56),
    ("Right Upper Arm", 1, 0.60, 0.34, 0.72, 0.44),
    ("Right Forearm", 5, 0.72, 0.44, 0.80, 0.56),
    ("Left Thigh", 0, 0.44, 0.58, 0.42, 0.75),
    ("Left Shin", 7, 0.42, 0.75, 0.40, 0.92),
    ("Right Thigh", 0, 0.56, 0.58, 0.58, 0.75),
    ("Right Shin", 9, 0.58, 0.75, 0.60, 0.92),
]

_WARP_CACHE: OrderedDict[tuple, QImage] = OrderedDict()
_MAX_WARP_CACHE = 40


def build_default_puppet(clip):
    """Creates a clean 11-bone humanoid skeleton on the clip."""
    clip.bones.clear()
    for idx, (name, par, x, y, tx, ty) in enumerate(HUMANOID_SKELETON):
        clip.bones.append({
            "id": f"b{idx}",
            "name": name,
            "parent": par,
            "rx": round(x, 4),       # Rest head X [0..1]
            "ry": round(y, 4),       # Rest head Y [0..1]
            "rtx": round(tx, 4),     # Rest tip X [0..1]
            "rty": round(ty, 4),     # Rest tip Y [0..1]
            "angle": 0.0,            # Pose local rotation delta (degrees)
            "tx": 0.0,               # Pose local translation X (root/pin drag)
            "ty": 0.0,               # Pose local translation Y
            "radius": 0.22,          # Skinning influence radius
        })


def add_bone_joint(clip, nx: float = None, ny: float = None, name: str = None, parent_idx: int = None) -> dict:
    """Adds a bone either at a clicked canvas point (Edit Rig Mode) or from preset."""
    idx = len(clip.bones)
    if nx is not None and ny is not None:
        par = (idx - 1 if idx > 0 else -1) if parent_idx is None else parent_idx
        if 0 <= par < len(clip.bones):
            pb = _normalize_bone(clip.bones[par], par)
            rx, ry = pb["rtx"], pb["rty"]
            rtx, rty = max(0.02, min(0.98, float(nx))), max(0.02, min(0.98, float(ny)))
        else:
            rx = max(0.05, min(0.95, float(nx)))
            ry = max(0.05, min(0.95, float(ny)))
            rtx, rty = rx, max(0.02, ry - 0.14)
        joint = {
            "id": f"b{idx}",
            "name": name or f"Bone {idx + 1}",
            "parent": par,
            "rx": round(rx, 4),
            "ry": round(ry, 4),
            "rtx": round(rtx, 4),
            "rty": round(rty, 4),
            "angle": 0.0,
            "tx": 0.0,
            "ty": 0.0,
            "radius": 0.22,
        }
        clip.bones.append(joint)
        return joint

    if idx < len(HUMANOID_SKELETON) and name is None and parent_idx is None:
        pname, par, x, y, tx, ty = HUMANOID_SKELETON[idx]
        joint = {
            "id": f"b{idx}",
            "name": pname,
            "parent": par if par < idx else (0 if idx > 0 else -1),
            "rx": round(x, 4),
            "ry": round(y, 4),
            "rtx": round(tx, 4),
            "rty": round(ty, 4),
            "angle": 0.0,
            "tx": 0.0,
            "ty": 0.0,
            "radius": 0.22,
        }
    else:
        par = (0 if idx > 0 else -1) if parent_idx is None else parent_idx
        joint = {
            "id": f"b{idx}",
            "name": name or f"Bone {idx + 1}",
            "parent": par,
            "rx": 0.50,
            "ry": 0.50,
            "rtx": 0.50,
            "rty": 0.36,
            "angle": 0.0,
            "tx": 0.0,
            "ty": 0.0,
            "radius": 0.22,
        }
    clip.bones.append(joint)
    return joint


def reset_bone_pose(clip):
    for b in clip.bones:
        b["angle"] = 0.0
        b["tx"] = 0.0
        b["ty"] = 0.0


def clear_warp_cache():
    _WARP_CACHE.clear()


def delete_bone_joint(clip, idx: int):
    if not (0 <= idx < len(clip.bones)):
        return
    removed_parent = clip.bones[idx].get("parent", -1)
    old_len = len(clip.bones)
    clip.bones.pop(idx)
    for b in clip.bones:
        p = b.get("parent", -1)
        if p == idx:
            b["parent"] = removed_parent
        elif p > idx:
            b["parent"] = p - 1
    # Re-index limb keyframes so deleting a bone never shifts animations onto the wrong limb
    kfs = getattr(clip, "keyframes", None)
    if isinstance(kfs, dict):
        for suffix in ("angle", "tx", "ty"):
            kfs.pop(f"limb_{idx}_{suffix}", None)
            for j in range(idx + 1, old_len):
                old_k = f"limb_{j}_{suffix}"
                if old_k in kfs:
                    kfs[f"limb_{j - 1}_{suffix}"] = kfs.pop(old_k)


def _normalize_bone(b: dict, idx: int) -> dict:
    """Normalizes older bone formats into the unified 2D LBS bone format."""
    if "rx" in b and "rtx" in b:
        return b
    px = float(b.get("px", 0.5 + float(b.get("x", 0.0))))
    py = float(b.get("py", 0.5 + float(b.get("y", 0.0))))
    hx = float(b.get("hx", 0.0))
    hy = float(b.get("hy", -0.14))
    return {
        "id": b.get("id", f"b{idx}"),
        "name": b.get("name", f"Bone {idx + 1}"),
        "parent": int(b.get("parent", -1)),
        "rx": max(0.02, min(0.98, px)),
        "ry": max(0.02, min(0.98, py)),
        "rtx": max(0.02, min(0.98, px + hx)),
        "rty": max(0.02, min(0.98, py + hy)),
        "angle": float(b.get("angle", 0.0)),
        "tx": float(b.get("tx", 0.0)),
        "ty": float(b.get("ty", 0.0)),
        "radius": float(b.get("radius", 0.22)),
    }


def evaluate_puppet(clip, local_t: float) -> list[dict]:
    """Computes Forward Kinematics rest & posed head/tip coordinates and cumulative angles."""
    raw = [_normalize_bone(b, i) for i, b in enumerate(clip.bones)]
    results = [None] * len(raw)

    def resolve(i: int, depth: int = 0) -> dict:
        if results[i] is not None:
            return results[i]
        b = raw[i]
        # Bone angle is the authored rest/base pose. Keyframes store absolute UI angles;
        # deformation must use the delta from that base pose, otherwise a character
        # whose rig was created over an existing pose is bent even at frame zero.
        angle_track = clip.keyframes.get(f"limb_{i}_angle", [])
        local_ang = evaluate_property(float(b.get("angle", 0.0)), angle_track, local_t)
        ltx = evaluate_property(float(b.get("tx", 0.0)), clip.keyframes.get(f"limb_{i}_tx", []), local_t)
        lty = evaluate_property(float(b.get("ty", 0.0)), clip.keyframes.get(f"limb_{i}_ty", []), local_t)
        par = b["parent"]

        if 0 <= par < len(raw) and par != i and depth < 16:
            p_res = resolve(par, depth + 1)
            p_rad = math.radians(p_res["world_angle"])
            dx = b["rx"] - raw[par]["rx"]
            dy = b["ry"] - raw[par]["ry"]
            wx = p_res["wx"] + dx * math.cos(p_rad) - dy * math.sin(p_rad) + ltx
            wy = p_res["wy"] + dx * math.sin(p_rad) + dy * math.cos(p_rad) + lty
            w_ang = p_res["world_angle"] + local_ang
        else:
            wx = b["rx"] + ltx
            wy = b["ry"] + lty
            w_ang = local_ang

        rad = math.radians(w_ang)
        bdx = b["rtx"] - b["rx"]
        bdy = b["rty"] - b["ry"]
        hx = wx + bdx * math.cos(rad) - bdy * math.sin(rad)
        hy = wy + bdx * math.sin(rad) + bdy * math.cos(rad)

        res = {
            "index": i,
            "name": b["name"],
            "parent": par,
            "rx": b["rx"],
            "ry": b["ry"],
            "rtx": b["rtx"],
            "rty": b["rty"],
            "wx": wx,
            "wy": wy,
            "hx": hx,
            "hy": hy,
            "local_angle": local_ang,
            "world_angle": w_ang,
            "radius": b["radius"],
        }
        results[i] = res
        return res

    for idx in range(len(raw)):
        resolve(idx)
    return results


def deform_image_with_bones(base_img: QImage, clip, local_t: float, max_preview_w: int = 420) -> QImage:
    """Smooth 2D Linear Blend Skinning (LBS) mesh warp using NumPy inverse-mapping.
    Bends arms, legs, head, and torso seamlessly without rectangular cutout seams."""
    limbs = evaluate_puppet(clip, local_t)
    if not limbs or not NUMPY_AVAILABLE or base_img.isNull():
        return base_img

    # Fast bypass if all bones are still in rest pose
    is_rest = all(
        abs(l["world_angle"]) < 0.15 and abs(l["wx"] - l["rx"]) < 0.001 and abs(l["wy"] - l["ry"]) < 0.001
        for l in limbs
    )
    if is_rest:
        return base_img

    pose_sig = tuple(
        (round(l["wx"], 3), round(l["wy"], 3), round(l["world_angle"], 1), round(l["rx"], 3), round(l["ry"], 3))
        for l in limbs
    )
    use_cache = max_preview_w > 0
    cache_key = (clip.clip_id, base_img.cacheKey(), pose_sig, max_preview_w) if use_cache else None
    if use_cache and cache_key in _WARP_CACHE:
        _WARP_CACHE.move_to_end(cache_key)
        return _WARP_CACHE[cache_key]

    work = base_img
    if max_preview_w > 0 and work.width() > max_preview_w:
        work = work.scaledToWidth(max_preview_w, Qt.FastTransformation)
    rgba = work.convertToFormat(QImage.Format_RGBA8888)
    w, h = rgba.width(), rgba.height()

    src = np.frombuffer(rgba.bits(), dtype=np.uint8).reshape((h, w, 4))

    # Use a denser adaptive control grid. The old fixed 28x28 grid caused visible
    # stair-stepping and broad smears on high-resolution character artwork.
    gw = max(48, min(160, int(w / 8)))
    gh = max(48, min(160, int(h / 8)))
    gx = np.linspace(0.0, 1.0, gw, dtype=np.float32)
    gy = np.linspace(0.0, 1.0, gh, dtype=np.float32)
    uu, vv = np.meshgrid(gx, gy)  # shape (gh, gw)

    src_u = np.zeros_like(uu)
    src_v = np.zeros_like(vv)
    w_sum = np.full_like(uu, 1e-5)

    # Inverse-map each destination grid vertex back to rest image space using smooth bone-segment distance weights
    for l in limbs:
        wx, wy = l["wx"], l["wy"]
        hx, hy = l["hx"], l["hy"]
        rx, ry = l["rx"], l["ry"]
        ang_rad = math.radians(-l["world_angle"])
        ca, sa = math.cos(ang_rad), math.sin(ang_rad)

        # Distance from grid point to POSED bone segment [w -> h]
        vx, vy = hx - wx, hy - wy
        seg_len2 = max(1e-5, vx * vx + vy * vy)
        t_proj = np.clip(((uu - wx) * vx + (vv - wy) * vy) / seg_len2, 0.0, 1.0)
        cx = wx + t_proj * vx
        cy = wy + t_proj * vy
        dist2 = (uu - cx) ** 2 + (vv - cy) ** 2

        # Sharp yet smooth inverse-distance weight
        rad2 = max(0.008, float(l.get("radius", 0.22)) ** 2 * 0.45)
        wt = 1.0 / ((dist2 / rad2 + 0.025) ** 2.2)

        # Transform point back to rest pose of this bone
        dx = uu - wx
        dy = vv - wy
        ru = rx + dx * ca - dy * sa
        rv = ry + dx * sa + dy * ca

        src_u += wt * ru
        src_v += wt * rv
        w_sum += wt

    src_u /= w_sum
    src_v /= w_sum

    # Bilinearly upsample (gh, gw) UV map to full (h, w) pixel grid
    iy_f = np.linspace(0.0, gh - 1.0001, h, dtype=np.float32)
    ix_f = np.linspace(0.0, gw - 1.0001, w, dtype=np.float32)
    iy0 = iy_f.astype(np.int32)
    ix0 = ix_f.astype(np.int32)
    fy = (iy_f - iy0)[:, None]
    fx = (ix_f - ix0)[None, :]

    def upsample(grid):
        g00 = grid[iy0[:, None], ix0[None, :]]
        g10 = grid[iy0[:, None], ix0[None, :] + 1]
        g01 = grid[iy0[:, None] + 1, ix0[None, :]]
        g11 = grid[iy0[:, None] + 1, ix0[None, :] + 1]
        return (g00 * (1 - fx) + g10 * fx) * (1 - fy) + (g01 * (1 - fx) + g11 * fx) * fy

    full_u = upsample(src_u) * (w - 1)
    full_v = upsample(src_v) * (h - 1)

    valid = (full_u >= 0.0) & (full_u <= w - 1.0) & (full_v >= 0.0) & (full_v <= h - 1.0)
    su = np.clip(np.rint(full_u).astype(np.int32), 0, w - 1)
    sv = np.clip(np.rint(full_v).astype(np.int32), 0, h - 1)

    dst = src[sv, su].copy()
    dst[~valid] = 0

    out = QImage(dst.data, w, h, w * 4, QImage.Format_RGBA8888).copy()
    if use_cache and cache_key is not None:
        _WARP_CACHE[cache_key] = out
        if len(_WARP_CACHE) > _MAX_WARP_CACHE:
            _WARP_CACHE.popitem(last=False)
    return out


def draw_puppet_character(painter: QPainter, target: QRectF, base_img: QImage, clip, local_t: float, max_preview_w: int = 480):
    """Renders the smoothly bone-deformed character image onto target rect."""
    warped = deform_image_with_bones(base_img, clip, local_t, max_preview_w=max_preview_w)
    painter.drawImage(target, warped)


def keyframe_bone_pose(clip, local_t: float, ease: str = "Smooth (Ease In-Out)", bezier: tuple = (0.42, 0.0, 0.58, 1.0)):
    """Saves all current bone angles and root translations as keyframes at local_t."""
    for i, b in enumerate(clip.bones):
        set_keyframe(clip.keyframes.setdefault(f"limb_{i}_angle", []), local_t, float(b.get("angle", 0.0)), ease, bezier)
        if abs(float(b.get("tx", 0.0))) > 0.0005 or abs(float(b.get("ty", 0.0))) > 0.0005:
            set_keyframe(clip.keyframes.setdefault(f"limb_{i}_tx", []), local_t, float(b.get("tx", 0.0)), ease, bezier)
            set_keyframe(clip.keyframes.setdefault(f"limb_{i}_ty", []), local_t, float(b.get("ty", 0.0)), ease, bezier)
