# slicut/tests/test_gpu_export.py
"""End-to-end Phase 2 verification: runs CompositorExportWorker with GPU Shader Compositor
on a real 3-second 1080p clip with 4 stacked FX + Color Grading and verifies MP4 output + FPS.

Run from the slicut/ directory (inside your .venv):
    python tests/test_gpu_export.py
"""
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QCoreApplication
from PySide6.QtGui import QGuiApplication

from exporter import CompositorExportWorker


@dataclass
class _MockClip:
    clip_id: str
    media_type: str = "video"
    name: str = "sample.mp4"
    filepath: str = ""
    track_index: int = 1
    start_sec: float = 0.0
    duration_sec: float = 3.0
    source_offset: float = 0.0
    speed: float = 1.0
    reversed: bool = False
    muted: bool = True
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
    waveform: list = field(default_factory=list)


def main():
    _app = QGuiApplication.instance() or QGuiApplication(sys.argv)
    with tempfile.TemporaryDirectory(prefix="slicut_p2_test_") as td:
        td_p = Path(td)
        src_mp4 = td_p / "input_1080p.mp4"
        out_mp4 = td_p / "output_gpu.mp4"

        # Generate a 3-second 1080p@30fps test video via FFmpeg
        subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=30:duration=3",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                str(src_mp4),
            ],
            check=True,
        )

        tracks = [
            {"name": "V2", "type": "video", "visible": True, "locked": False},
            {"name": "V1", "type": "video", "visible": True, "locked": False},
        ]
        # Dynamic FX + transform forces Compositor path (not Direct FFmpeg)
        clip = _MockClip(
            clip_id="c1",
            filepath=str(src_mp4),
            duration_sec=3.0,
            fx_stack=[
                {"id": "gaussian_blur", "intensity": 40, "enabled": True},
                {"id": "dream_glow", "intensity": 55, "enabled": True},
                {"id": "rgb_split", "intensity": 45, "enabled": True},
                {"id": "camera_shake", "intensity": 35, "enabled": True},
            ],
        )
        settings = {"width": 1920, "height": 1080, "fps": 30, "use_vaapi": True, "video_encoder": "auto"}
        color_vals = {"exposure": 8, "contrast": 12, "saturation": 10, "temperature": 6, "gamma": 0}

        worker = CompositorExportWorker(
            clips=[clip],
            tracks=tracks,
            settings_data=settings,
            output_path=str(out_mp4),
            use_vaapi=True,
            color_values=color_vals,
            apply_to_all=True,
            export_preset="project_mp4",
            quality_pct=75,
        )

        logs: list[str] = []
        result = {"ok": False, "err": ""}
        worker.log_line.connect(lambda ln: (logs.append(ln), print("  [LOG]", ln)))
        worker.finished_ok.connect(lambda path: result.update({"ok": True}))
        worker.failed.connect(lambda err: result.update({"err": err}))

        t0 = time.perf_counter()
        # Run worker directly on current thread via run() for simple synchronous CLI testing
        worker.run()
        elapsed = max(1e-6, time.perf_counter() - t0)

        if not result["ok"] or not out_mp4.exists() or out_mp4.stat().st_size < 10_000:
            print(f"\n[FAIL] Export failed: {result['err']}")
            return 1

        gpu_active = any("GPU Shader Compositor active" in ln for ln in logs)
        fps_e2e = 90.0 / elapsed
        print(f"\n[PASS] Exported {out_mp4.stat().st_size / 1024:.1f} KB in {elapsed:.2f}s ({fps_e2e:.1f} FPS end-to-end)")
        print(f"       GPU Shader Compositor used: {gpu_active}")
        return 0 if gpu_active else 2


if __name__ == "__main__":
    raise SystemExit(main())
