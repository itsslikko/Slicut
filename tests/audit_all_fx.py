# slicut/tests/audit_all_fx.py
"""All-61-FX Parity & Strength Audit + SliCut Project (.slicut.json) Scanner.

Pinpoints:
  1. DROPPED / NO-OP FX — effect had zero pixel difference on GPU vs raw image.
  2. WEAK / MISMATCH FX — effect ran on GPU, but strength/pattern differs from
     CPU preview (including high-res 2560x1440 IMAGE downscaling onto 1280x720).
  3. PASS FX — GPU export matches CPU preview cleanly.

Usage (from your SliCut repo root inside .venv):
    python tests/audit_all_fx.py
    python tests/audit_all_fx.py /path/to/project.bca1.slicut.json
"""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QLinearGradient, QPainter

from compositor import UnifiedCompositor
from fx_library import VIDEO_FX_CATALOG
from gpu_compositor import GpuCompositor, probe_gpu_compositor


@dataclass
class _MockClip:
    clip_id: str
    media_type: str = "image"
    name: str = "test_img.png"
    filepath: str = "mock_img"
    track_index: int = 0
    start_sec: float = 0.0
    duration_sec: float = 10.0
    source_offset: float = 0.0
    speed: float = 1.0
    reversed: bool = False
    pos_x: float = 0.5
    pos_y: float = 0.5
    scale: float = 1.0
    scale_x: float = 1.0
    scale_y: float = 1.0
    rotation: float = 0.0
    opacity: float = 100.0
    blend_mode: str = "Normal"
    crop_left: float = 0.0
    crop_right: float = 0.0
    crop_top: float = 0.0
    crop_bottom: float = 0.0
    transition_in: str = "None"
    transition_out: str = "None"
    transition_dur: float = 0.5
    fx_stack: list = field(default_factory=list)
    keyframes: dict = field(default_factory=dict)
    chroma_key: dict = field(default_factory=dict)
    color_grading: dict = field(default_factory=dict)
    bones: list = field(default_factory=list)
    bg_removed: bool = False


def _make_rich_test_image(w: int, h: int) -> QImage:
    """High-detail test frame with gradients, edges, green/black patches, and contrast."""
    img = QImage(w, h, QImage.Format_RGBA8888)
    p = QPainter(img)
    grad = QLinearGradient(0, 0, w, h)
    grad.setColorAt(0.0, QColor(32, 48, 72))
    grad.setColorAt(0.5, QColor(195, 130, 82))
    grad.setColorAt(1.0, QColor(28, 34, 46))
    p.fillRect(0, 0, w, h, grad)

    # Fine checkerboard / grid detail (exposes blur, tilt-shift, sharpen, pixelate, grain)
    step = max(16, w // 32)
    for y in range(0, h, step * 2):
        for x in range(0, w, step * 2):
            p.fillRect(x, y, step // 2, step // 2, QColor(235, 235, 240, 110))

    # Colored patches including pure green & black for chroma/luma key tests
    p.fillRect(int(w * 0.08), int(h * 0.12), int(w * 0.22), int(h * 0.30), QColor(0, 255, 0))
    p.fillRect(int(w * 0.36), int(h * 0.18), int(w * 0.28), int(h * 0.55), QColor(229, 57, 53))
    p.fillRect(int(w * 0.70), int(h * 0.15), int(w * 0.22), int(h * 0.32), QColor(0, 0, 0))
    p.fillRect(int(w * 0.15), int(h * 0.58), int(w * 0.70), int(h * 0.26), QColor(245, 195, 95))
    p.end()
    return img


def _qimg_to_f32(img: QImage) -> np.ndarray:
    rgba = img if img.format() == QImage.Format_RGBA8888 else img.convertToFormat(QImage.Format_RGBA8888)
    w, h = rgba.width(), rgba.height()
    row_b = w * 4
    if rgba.bytesPerLine() == row_b:
        buf = memoryview(rgba.constBits())[: w * h * 4]
        return np.frombuffer(buf, dtype=np.uint8).reshape((h, w, 4)).astype(np.float32)
    rows = [np.frombuffer(memoryview(rgba.constScanLine(y))[:row_b], dtype=np.uint8) for y in range(h)]
    return np.vstack(rows).reshape((h, w, 4)).astype(np.float32)


def _format_tc(sec: float) -> str:
    sec = max(0.0, float(sec))
    m = int(sec // 60)
    s = sec - m * 60
    return f"{m:02d}:{s:05.2f}"


def run_fx_audit() -> dict[str, dict]:
    """Audits every FX in VIDEO_FX_CATALOG:
    - Same-res (1280x720 source -> 1280x720 stage): CPU vs GPU parity.
    - High-res IMAGE (2560x1440 source -> 1280x720 stage): CPU preview (720w) vs GPU export.
    """
    stage_w, stage_h = 1280, 720
    hi_w, hi_h = 2560, 1440
    t_eval = 1.25  # non-zero time so motion/flash/ripple/grain FX are active

    img_1x = _make_rich_test_image(stage_w, stage_h)
    img_2x = _make_rich_test_image(hi_w, hi_h)

    tracks = [{"name": "V1", "type": "video", "visible": True, "locked": False}]
    settings = {"width": stage_w, "height": stage_h, "fps": 24}

    cpu_exp = UnifiedCompositor(settings)
    cpu_prev = UnifiedCompositor(settings, interactive_fast=False)
    gpu = GpuCompositor(settings, stage_w, stage_h)

    def prov_1x(_c, _t):
        return img_1x

    def prov_2x(_c, _t):
        return img_2x

    # Baselines (no FX)
    base_clip = _MockClip(clip_id="base", filepath="base")
    base_gpu_1x = _qimg_to_f32(gpu.render_frame_qimage([base_clip], tracks, t_eval, frame_provider=prov_1x))
    base_cpu_1x = _qimg_to_f32(cpu_exp.render_frame_qimage([base_clip], tracks, t_eval, stage_w, stage_h, frame_provider=prov_1x, is_export=True))
    base_prev_2x = _qimg_to_f32(cpu_prev.render_frame_qimage([base_clip], tracks, t_eval, stage_w, stage_h, frame_provider=prov_2x, is_export=False))
    base_gpu_2x = _qimg_to_f32(gpu.render_frame_qimage([base_clip], tracks, t_eval, frame_provider=prov_2x))

    results: dict[str, dict] = {}
    try:
        for idx, meta in enumerate(VIDEO_FX_CATALOG):
            fid = meta["id"]
            fname = meta["name"]
            fx_dict = {"id": fid, "intensity": int(meta.get("default", 60)), "enabled": True}
            if fid == "chroma_green":
                fx_dict.update({"color": "#00FF00", "mode": "yuv", "similarity": 0.28, "blend": 0.10, "spill": 0.35})

            # Evaluate flash/strobe FX on an active beat frame (t=0.05s) instead of an off-beat frame
            t_fx = 0.05 if fid in ("beat_flash", "strobe_flash") else t_eval

            # Unique clip_id per FX so static texture caches never collide
            clip_1x = _MockClip(clip_id=f"fx1x_{idx}_{fid}", filepath=f"f1_{fid}", fx_stack=[fx_dict])
            clip_2x = _MockClip(clip_id=f"fx2x_{idx}_{fid}", filepath=f"f2_{fid}", fx_stack=[fx_dict])

            cpu_1x = _qimg_to_f32(cpu_exp.render_frame_qimage([clip_1x], tracks, t_fx, stage_w, stage_h, frame_provider=prov_1x, is_export=True))
            gpu_1x = _qimg_to_f32(gpu.render_frame_qimage([clip_1x], tracks, t_fx, frame_provider=prov_1x))

            prev_2x = _qimg_to_f32(cpu_prev.render_frame_qimage([clip_2x], tracks, t_fx, stage_w, stage_h, frame_provider=prov_2x, is_export=False))
            gpu_2x = _qimg_to_f32(gpu.render_frame_qimage([clip_2x], tracks, t_fx, frame_provider=prov_2x))

            cpu_effect = float(np.mean(np.abs(cpu_1x - base_cpu_1x)))
            gpu_effect = float(np.mean(np.abs(gpu_1x - base_gpu_1x)))
            mae_1x = float(np.mean(np.abs(cpu_1x - gpu_1x)))

            prev_effect_2x = float(np.mean(np.abs(prev_2x - base_prev_2x)))
            gpu_effect_2x = float(np.mean(np.abs(gpu_2x - base_gpu_2x)))
            strength_ratio_2x = (gpu_effect_2x / prev_effect_2x) if prev_effect_2x > 0.25 else 1.0

            notes = []
            if gpu_effect < 0.05 and cpu_effect < 0.05:
                status = "DROPPED (CPU+GPU)"
                notes.append("not implemented in compositor")
            elif gpu_effect < 0.05 and cpu_effect >= 0.05:
                status = "DROPPED (GPU)"
                notes.append("works on CPU, missing on GPU")
            else:
                # Special handling for stochastic film_grain (compare per-pixel std of delta, not exact pixel match)
                if fid == "film_grain":
                    cpu_std = float(np.std(cpu_1x[..., :3] - base_cpu_1x[..., :3]))
                    gpu_std_1x = float(np.std(gpu_1x[..., :3] - base_gpu_1x[..., :3]))
                    prev_std_2x = float(np.std(prev_2x[..., :3] - base_prev_2x[..., :3]))
                    gpu_std_2x = float(np.std(gpu_2x[..., :3] - base_gpu_2x[..., :3]))
                    ratio_1x = gpu_std_1x / max(1e-4, cpu_std)
                    ratio_2x = gpu_std_2x / max(1e-4, prev_std_2x)
                    if ratio_1x < 0.75 or ratio_2x < 0.65:
                        status = "WEAK / MISMATCH"
                        notes.append(f"grain std 1x={ratio_1x:.2f}x, 2x-img={ratio_2x:.2f}x vs preview")
                    else:
                        status = "PASS"
                else:
                    if mae_1x > 4.0:
                        notes.append(f"1x MAE={mae_1x:.1f}/255")
                    if prev_effect_2x > 0.5 and (strength_ratio_2x < 0.72 or strength_ratio_2x > 1.35):
                        notes.append(f"2x-img strength={strength_ratio_2x:.2f}x vs preview")
                    status = "WEAK / MISMATCH" if notes else "PASS"

            results[fid] = {
                "id": fid,
                "name": fname,
                "status": status,
                "cpu_delta": cpu_effect,
                "gpu_delta": gpu_effect,
                "mae_1x": mae_1x,
                "ratio_2x": strength_ratio_2x,
                "notes": "; ".join(notes),
            }
    finally:
        gpu.release()

    return results


def _flatten_project_clips(raw_clips: list[dict]) -> list[dict]:
    out = []
    for c in raw_clips or []:
        if not isinstance(c, dict):
            continue
        if c.get("media_type") == "compound" and c.get("sub_clips"):
            out.extend(_flatten_project_clips(c["sub_clips"]))
        else:
            out.append(c)
    return out


def scan_project_file(project_path: Path, audit_results: dict[str, dict]) -> None:
    print("\n" + "=" * 78)
    print(f"PROJECT SCAN: {project_path}")
    print("=" * 78)
    if not project_path.exists():
        print(f"  [ERROR] File not found: {project_path}")
        return

    data = json.loads(project_path.read_text(encoding="utf-8"))
    clips = _flatten_project_clips(data.get("clips", []))
    used_fx: dict[str, list[tuple[str, str, str, int]]] = {}
    flagged_clips: list[str] = []

    for c in clips:
        cname = str(c.get("name", "unnamed"))
        mtype = str(c.get("media_type", "?"))
        tc = _format_tc(float(c.get("start_sec", 0.0)))
        for fx in c.get("fx_stack") or []:
            if not fx.get("enabled", True):
                continue
            fid = str(fx.get("id", ""))
            intensity = int(fx.get("intensity", 0) or 0)
            used_fx.setdefault(fid, []).append((tc, cname, mtype, intensity))
            info = audit_results.get(fid)
            if info and info["status"] != "PASS":
                flagged_clips.append(
                    f"  @{tc}  [{mtype.upper():5s}] {cname[:28]:28s} -> {info['name']} ({fid}, int={intensity}) "
                    f"=> {info['status']}" + (f" [{info['notes']}]" if info["notes"] else "")
                )

    print(f"Total clips scanned: {len(clips)} | Unique FX used: {len(used_fx)}")
    print("\nFX Summary in This Project:")
    for fid, occs in sorted(used_fx.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        info = audit_results.get(fid, {"name": fid, "status": "UNKNOWN", "notes": "not in catalog"})
        mark = "OK  " if info["status"] == "PASS" else "WARN"
        note_s = f"  ({info['notes']})" if info.get("notes") else ""
        print(f"  [{mark}] {info['name']:28s} ({fid:18s}) x{len(occs):<3d} -> {info['status']}{note_s}")

    if flagged_clips:
        print(f"\nAffected Clips in Your Timeline ({len(flagged_clips)} hit(s)):")
        for line in flagged_clips:
            print(line)
    else:
        print("\nAll FX used in this project passed the GPU parity audit.")


def main() -> int:
    _app = QGuiApplication.instance() or QGuiApplication(sys.argv)
    ok, info = probe_gpu_compositor()
    print(f"[GPU Probe] available={ok} | {info}")
    if not ok:
        print("ModernGL headless EGL is required to run this audit.")
        return 1

    print(f"\nAuditing all {len(VIDEO_FX_CATALOG)} Video FX (1280x720 1x parity + 2560x1440 IMAGE downscale)...")
    results = run_fx_audit()

    dropped = [r for r in results.values() if r["status"].startswith("DROPPED")]
    weak = [r for r in results.values() if r["status"] == "WEAK / MISMATCH"]
    passed = [r for r in results.values() if r["status"] == "PASS"]

    print("\n" + "=" * 78)
    print(f"AUDIT SUMMARY: {len(passed)} PASS | {len(weak)} WEAK / MISMATCH | {len(dropped)} DROPPED")
    print("=" * 78)

    if dropped:
        print("\n[DROPPED / NO-OP]")
        for r in dropped:
            print(f"  - {r['name']:28s} ({r['id']:18s}) | {r['status']} | {r['notes']}")

    if weak:
        print("\n[WEAK / MISMATCH vs PREVIEW]")
        for r in weak:
            print(f"  - {r['name']:28s} ({r['id']:18s}) | 1x MAE={r['mae_1x']:5.1f} | 2x-img={r['ratio_2x']:.2f}x | {r['notes']}")

    if len(sys.argv) > 1:
        scan_project_file(Path(sys.argv[1]).expanduser(), results)
    else:
        print("\nTip: pass your project file to pinpoint affected clips in your timeline:")
        print("  python tests/audit_all_fx.py ~/Videos/project.bca1.slicut.json")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
