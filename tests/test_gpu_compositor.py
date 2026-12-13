# slicut/tests/test_gpu_compositor.py
"""Phase 1 & Multi-Layer Parity Verification + FPS Benchmark:
CPU UnifiedCompositor vs GPU GpuCompositor.

Includes:
  1. 4-track multi-layer stacking parity test (fullscreen BG + rotated overlay + 2 chroma-keyed layers)
     to verify ping-pong FBO preservation across partial quads and multiple frames.
  2. 1080p 4-FX + Color Grade parity & FPS benchmark.

Run from the SliCut repo root (inside your .venv):
    python tests/test_gpu_compositor.py
"""
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter

from compositor import UnifiedCompositor
from gpu_compositor import GpuCompositor, probe_gpu_compositor


@dataclass
class _MockClip:
    clip_id: str
    media_type: str = "video"
    name: str = "test"
    filepath: str = "mock.mp4"
    track_index: int = 2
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


def _make_bg_frame(w: int, h: int) -> QImage:
    img = QImage(w, h, QImage.Format_RGBA8888)
    img.fill(QColor(220, 130, 70))
    p = QPainter(img)
    p.fillRect(0, 0, w, h // 2, QColor(245, 175, 95))
    p.fillRect(100, 100, w // 3, h // 3, QColor(180, 70, 50))
    p.end()
    return img


def _make_keyed_char(w: int, h: int, body_col: QColor) -> QImage:
    img = QImage(w, h, QImage.Format_RGBA8888)
    img.fill(QColor(0, 255, 0))  # green screen
    p = QPainter(img)
    p.fillRect(w // 4, h // 6, w // 2, int(h * 0.7), body_col)
    p.end()
    return img


def _make_test_frame(w: int, h: int) -> QImage:
    img = QImage(w, h, QImage.Format_RGBA8888)
    img.fill(QColor(24, 30, 42))
    p = QPainter(img)
    p.fillRect(100, 100, w // 3, h // 3, QColor(229, 57, 53))
    p.fillRect(w // 2, h // 3, w // 3, h // 3, QColor(40, 200, 120))
    p.fillRect(w // 4, h // 2, w // 2, h // 4, QColor(245, 158, 11))
    p.end()
    return img


def _test_multilayer_stack(settings: dict) -> bool:
    w, h = 1280, 720
    bg_img = _make_bg_frame(w, h)
    rot_img = _make_test_frame(640, 360)
    char_a = _make_keyed_char(400, 500, QColor(230, 230, 235))
    char_b = _make_keyed_char(400, 500, QColor(229, 57, 53))
    imgs = {"bg": bg_img, "rot": rot_img, "ca": char_a, "cb": char_b}

    tracks = [
        {"name": "V4", "type": "video", "visible": True, "locked": False},
        {"name": "V3", "type": "video", "visible": True, "locked": False},
        {"name": "V2", "type": "video", "visible": True, "locked": False},
        {"name": "V1", "type": "video", "visible": True, "locked": False},
    ]
    clips = [
        _MockClip(clip_id="bg", media_type="image", filepath="bg", track_index=3),
        _MockClip(clip_id="rot", media_type="image", filepath="rot", track_index=2, pos_x=0.68, pos_y=0.62, scale=0.45, rotation=-12.0),
        _MockClip(
            clip_id="ca", media_type="image", filepath="ca", track_index=1, pos_x=0.25, pos_y=0.58, scale=0.55,
            chroma_key={"enabled": True, "color": "#00FF00", "mode": "yuv", "similarity": 0.28, "blend": 0.10, "spill": 0.35},
        ),
        _MockClip(
            clip_id="cb", media_type="image", filepath="cb", track_index=0, pos_x=0.72, pos_y=0.52, scale=0.60,
            chroma_key={"enabled": True, "color": "#00FF00", "mode": "yuv", "similarity": 0.28, "blend": 0.10, "spill": 0.35},
        ),
    ]

    def q_provider(c, _t):
        return imgs[c.filepath]

    cpu = UnifiedCompositor({"width": w, "height": h, "fps": 24})
    gpu = GpuCompositor({"width": w, "height": h, "fps": 24}, w, h)
    try:
        # Render 2 frames in a row to catch any stale-FBO leakage between frames
        cpu_img = cpu.render_frame_qimage(clips, tracks, 1.0, w, h, frame_provider=q_provider, is_export=True)
        _ = gpu.render_frame_qimage(clips, tracks, 0.5, frame_provider=q_provider)
        gpu_img = gpu.render_frame_qimage(clips, tracks, 1.0, frame_provider=q_provider)

        a_cpu = np.frombuffer(cpu_img.constBits(), dtype=np.uint8).reshape((h, w, 4)).astype(np.float32)
        a_gpu = np.frombuffer(gpu_img.constBits(), dtype=np.uint8).reshape((h, w, 4)).astype(np.float32)
        mae = float(np.mean(np.abs(a_cpu - a_gpu)))
        print(f"[Parity 4-Track Stack] BG + Rotated + 2x Chroma Key MAE: {mae:.2f} / 255")
        return mae < 3.0
    finally:
        gpu.release()


def main():
    _app = QGuiApplication.instance() or QGuiApplication(sys.argv)
    ok, info = probe_gpu_compositor()
    print(f"[GPU Probe] available={ok} | {info}")
    if not ok:
        print("Install moderngl first: pip install moderngl")
        return 1

    if not _test_multilayer_stack({}):
        print("[FAIL] 4-Track multi-layer parity check exceeded threshold!")
        return 2

    w, h = 1920, 1080
    test_img = _make_test_frame(w, h)
    raw_bytes = memoryview(test_img.constBits())[: w * h * 4].tobytes()

    tracks = [
        {"name": "V2", "type": "video", "visible": True, "locked": False},
        {"name": "V1", "type": "video", "visible": True, "locked": False},
    ]
    clip = _MockClip(
        clip_id="c1",
        track_index=1,
        fx_stack=[
            {"id": "gaussian_blur", "intensity": 45, "enabled": True},
            {"id": "dream_glow", "intensity": 55, "enabled": True},
            {"id": "vignette", "intensity": 60, "enabled": True},
            {"id": "rgb_split", "intensity": 40, "enabled": True},
        ],
    )
    settings = {"width": w, "height": h, "fps": 30}
    color_vals = {"exposure": 10, "contrast": 15, "saturation": 12, "temperature": 8, "gamma": 0}

    cpu = UnifiedCompositor(settings, color_values=color_vals, apply_to_all=True)
    gpu = GpuCompositor(settings, w, h, color_values=color_vals, apply_to_all=True)

    def q_provider(_clip, _t):
        return test_img

    def raw_provider(_clip, _t):
        return (w, h, raw_bytes)

    cpu_img = cpu.render_frame_qimage([clip], tracks, 1.0, w, h, frame_provider=q_provider, is_export=True)
    gpu_img = gpu.render_frame_qimage([clip], tracks, 1.0, raw_frame_provider=raw_provider)

    a_cpu = np.frombuffer(cpu_img.constBits(), dtype=np.uint8).reshape((h, w, 4)).astype(np.float32)
    a_gpu = np.frombuffer(gpu_img.constBits(), dtype=np.uint8).reshape((h, w, 4)).astype(np.float32)
    mae = float(np.mean(np.abs(a_cpu - a_gpu)))
    print(f"[Parity 4-FX + Grade] 1080p MAE: {mae:.2f} / 255")

    t0 = time.perf_counter()
    for i in range(3):
        cpu.render_frame_qimage([clip], tracks, 1.0 + i * 0.033, w, h, frame_provider=q_provider, is_export=True)
    cpu_fps = 3.0 / max(1e-6, time.perf_counter() - t0)

    t0 = time.perf_counter()
    for i in range(30):
        gpu.render_frame_bytes([clip], tracks, 1.0 + i * 0.033, raw_frame_provider=raw_provider)
    gpu_fps = 30.0 / max(1e-6, time.perf_counter() - t0)

    print("[Benchmark 1080p, 4 stacked FX + Color Grade]")
    print(f"  CPU UnifiedCompositor : {cpu_fps:.2f} FPS")
    print(f"  GPU GpuCompositor     : {gpu_fps:.2f} FPS  ({gpu_fps / max(0.01, cpu_fps):.1f}x speedup)")

    gpu.release()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
