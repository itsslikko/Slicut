# slicut/ai_engine.py
import importlib.util
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from PySide6.QtCore import QThread, Signal
from config import CONFIG

PIPER_VOICE_PRESETS = [
    "en_US-ryan-medium",
    "en_US-amy-medium",
    "en_US-lessac-medium",
    "en_GB-alan-medium",
]

OPTIONAL_PACKAGE_PINS = {
    "piper-tts": "piper-tts>=1.2.0,<2.0.0",
    "faster-whisper": "faster-whisper>=1.1.0,<2.0.0",
    "yt-dlp": "yt-dlp>=2025.1.0,<2028.0.0",
}


def resolve_pinned_packages(packages: list[str]) -> list[str]:
    """Maps bare optional package names to version-pinned requirement specs."""
    resolved = []
    for pkg in (packages or []):
        raw = str(pkg or "").strip()
        if not raw:
            continue
        resolved.append(OPTIONAL_PACKAGE_PINS.get(raw.lower(), raw))
    return resolved


def check_ai_environment(settings_data: dict) -> dict:
    piper_bin = settings_data.get("piper_bin", "piper") or "piper"
    piper_model = settings_data.get("piper_model", "")

    has_piper_pkg = importlib.util.find_spec("piper") is not None
    has_piper_bin = bool(shutil.which(piper_bin) or Path(piper_bin).exists())
    piper_ok = has_piper_pkg or has_piper_bin

    model_ok = bool(piper_model and Path(piper_model).exists())

    has_faster_whisper = importlib.util.find_spec("faster_whisper") is not None
    has_whisper_cli = bool(shutil.which("whisper"))
    whisper_ok = has_faster_whisper or has_whisper_cli

    return {
        "piper_installed": piper_ok,
        "piper_model_ready": model_ok,
        "whisper_installed": whisper_ok,
        "faster_whisper": has_faster_whisper,
        "whisper_cli": has_whisper_cli,
    }


def parse_srt_file(srt_path: str) -> list[dict]:
    raw = Path(srt_path).read_text(encoding="utf-8", errors="ignore")
    blocks = re.split(r"\r?\n\r?\n", raw.strip())
    segments = []
    ts_pat = re.compile(r"(\d+):(\d+):(\d+)[,\.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,\.](\d+)")
    for b in blocks:
        lines = [ln.strip() for ln in b.splitlines() if ln.strip()]
        if len(lines) < 2:
            continue
        m = ts_pat.search(lines[1]) or ts_pat.search(lines[0])
        if not m:
            continue
        h1, m1, s1, ms1, h2, m2, s2, ms2 = [int(x) for x in m.groups()]
        start = h1 * 3600 + m1 * 60 + s1 + ms1 / 1000.0
        end = h2 * 3600 + m2 * 60 + s2 + ms2 / 1000.0
        text_lines = lines[2:] if ts_pat.search(lines[1]) else lines[1:]
        text = " ".join(text_lines).strip()
        if text and end > start:
            segments.append({"start": round(start, 2), "end": round(end, 2), "text": text})
    return segments


class PackageInstallWorker(QThread):
    log_line = Signal(str)
    finished_ok = Signal(str)
    failed = Signal(str)

    def __init__(self, packages: list[str], label: str):
        super().__init__()
        self.packages = resolve_pinned_packages(packages)
        self.label = label

    def run(self):
        cmd = [sys.executable, "-m", "pip", "install", "--upgrade"] + self.packages
        self.log_line.emit(f"Running: {' '.join(cmd)}")
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
            for line in proc.stdout:
                self.log_line.emit(line.rstrip())
            rc = proc.wait()
            if rc == 0:
                self.finished_ok.emit(f"{self.label} installed successfully!")
            else:
                self.failed.emit(f"Installation of {self.label} failed (exit code {rc}).")
        except Exception as exc:
            self.failed.emit(str(exc))


class PiperVoiceDownloadWorker(QThread):
    log_line = Signal(str)
    finished_model = Signal(str)
    failed = Signal(str)

    def __init__(self, voice_name: str, voices_dir: str):
        super().__init__()
        self.voice_name = voice_name
        self.voices_dir = Path(voices_dir)

    def run(self):
        self.voices_dir.mkdir(parents=True, exist_ok=True)
        cmd = [
            sys.executable, "-m", "piper.download_voices",
            self.voice_name,
            "--download-dir", str(self.voices_dir),
        ]
        self.log_line.emit(f"Downloading Piper voice '{self.voice_name}'...")
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
            for line in proc.stdout:
                self.log_line.emit(line.rstrip())
            rc = proc.wait()
            onnx_path = self.voices_dir / f"{self.voice_name}.onnx"
            if rc == 0 and onnx_path.exists():
                self.finished_model.emit(str(onnx_path))
            else:
                self.failed.emit(
                    f"Voice download failed (code {rc}). Make sure piper-tts is installed first."
                )
        except Exception as exc:
            self.failed.emit(str(exc))


class PiperTTSWorker(QThread):
    finished_wav = Signal(str)
    failed = Signal(str)

    def __init__(self, text: str, piper_bin: str, model_path: str, length_scale: float = 1.0):
        super().__init__()
        self.text = text.strip()
        self.piper_bin = piper_bin or "piper"
        self.model_path = model_path
        self.length_scale = length_scale

    def run(self):
        if not self.text:
            self.failed.emit("Enter text to synthesize first.")
            return
        if not self.model_path or not Path(self.model_path).exists():
            self.failed.emit("Piper voice model (.onnx) is missing. Download or select one in Settings -> AI Tools.")
            return

        out_dir = Path(CONFIG["GENERATED_DIR"])
        out_dir.mkdir(parents=True, exist_ok=True)
        out_wav = out_dir / f"piper_tts_{int(time.time())}.wav"

        if shutil.which(self.piper_bin) or Path(self.piper_bin).exists():
            cmd = [
                self.piper_bin,
                "--model", self.model_path,
                "--length_scale", f"{self.length_scale:.2f}",
                "--output_file", str(out_wav),
            ]
        else:
            cmd = [
                sys.executable, "-m", "piper",
                "--model", self.model_path,
                "--length_scale", f"{self.length_scale:.2f}",
                "--output_file", str(out_wav),
            ]

        try:
            proc = subprocess.run(cmd, input=self.text, text=True, capture_output=True)
            if proc.returncode != 0 or not out_wav.exists():
                self.failed.emit(f"Piper TTS error:\n{proc.stderr or proc.stdout}")
                return
            self.finished_wav.emit(str(out_wav))
        except Exception as exc:
            self.failed.emit(str(exc))


class WhisperSTTWorker(QThread):
    finished_segments = Signal(list)
    failed = Signal(str)
    status_update = Signal(str)

    def __init__(self, media_path: str, model_name: str = "base.en", base_offset_sec: float = 0.0):
        super().__init__()
        self.media_path = media_path
        self.model_name = model_name
        self.base_offset_sec = base_offset_sec

    def run(self):
        if not self.media_path or not Path(self.media_path).exists():
            self.failed.emit("Select an audio or video clip on the timeline first.")
            return

        out_dir = Path(CONFIG["GENERATED_DIR"])
        out_dir.mkdir(parents=True, exist_ok=True)
        tmp_wav = out_dir / f"whisper_in_{int(time.time())}.wav"

        self.status_update.emit("Extracting 16kHz audio for Whisper...")
        ex = subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", self.media_path, "-vn", "-ac", "1", "-ar", "16000", str(tmp_wav)],
            capture_output=True,
            text=True,
        )
        if ex.returncode != 0 or not tmp_wav.exists():
            self.failed.emit(f"Could not extract audio from clip:\n{ex.stderr}")
            return

        try:
            from faster_whisper import WhisperModel
            self.status_update.emit(f"Running faster-whisper ({self.model_name})...")
            model = WhisperModel(self.model_name, device="cpu", compute_type="int8")
            segs, _ = model.transcribe(str(tmp_wav), beam_size=3)
            results = []
            for s in segs:
                txt = s.text.strip()
                if txt:
                    results.append({
                        "start": round(self.base_offset_sec + s.start, 2),
                        "end": round(self.base_offset_sec + s.end, 2),
                        "text": txt,
                    })
            self.finished_segments.emit(results)
            return
        except ImportError:
            pass
        except Exception as exc:
            self.failed.emit(f"faster-whisper error: {exc}")
            return

        if shutil.which("whisper"):
            self.status_update.emit(f"Running whisper CLI ({self.model_name})...")
            proc = subprocess.run(
                ["whisper", str(tmp_wav), "--model", self.model_name, "--output_format", "srt", "--output_dir", str(out_dir)],
                capture_output=True,
                text=True,
            )
            srt_path = out_dir / (tmp_wav.stem + ".srt")
            if proc.returncode == 0 and srt_path.exists():
                segs = parse_srt_file(str(srt_path))
                for s in segs:
                    s["start"] = round(self.base_offset_sec + s["start"], 2)
                    s["end"] = round(self.base_offset_sec + s["end"], 2)
                self.finished_segments.emit(segs)
                return

        self.failed.emit("Offline Whisper is not installed. Open Settings -> AI Tools to install faster-whisper.")
