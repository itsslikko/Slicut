# slicut/auto_edit.py
"""Zero-extra-dependency Automated Editing Engine:
- Auto Beat-Marker Detection (FFmpeg PCM + NumPy onset energy flux)
- Auto Silence Remover / Jump-Cut (FFmpeg audio-only -vn silencedetect)
- Auto-Duck Music (keyframeable volume ducking under active voice clips)
"""
import re
import subprocess
from pathlib import Path

try:
    import numpy as np
    NUMPY_AVAILABLE = True
except Exception:
    np = None
    NUMPY_AVAILABLE = False

try:
    from PySide6.QtCore import QThread, Signal
except Exception:
    QThread = object
    Signal = None


# ---------------------------------------------------------------------------
# 1. AUTO BEAT-MARKER DETECTION (FFmpeg + NumPy)
# ---------------------------------------------------------------------------
def detect_beats_from_pcm(
    samples,
    sample_rate: int = 22050,
    sensitivity: float = 0.55,
    min_gap_sec: float = 0.25,
) -> list[float]:
    """Pure NumPy onset-energy beat detector.
    Returns sorted list of beat timestamps (in seconds relative to start of samples)."""
    if not NUMPY_AVAILABLE:
        return []
    arr = np.asarray(samples, dtype=np.float32)
    if arr.size < 512:
        return []

    sr = max(4000, int(sample_rate))
    hop = max(128, int(round(sr * 0.02)))  # 20ms hop (~50 frames/sec)
    n_frames = arr.size // hop
    if n_frames < 4:
        return []

    frames = arr[: n_frames * hop].reshape((n_frames, hop))
    energy = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)

    # Positive onset flux (half-wave rectified energy increase)
    flux = np.zeros_like(energy)
    flux[1:] = np.maximum(0.0, energy[1:] - energy[:-1])

    # Adaptive local threshold using moving average window (~0.8s)
    win = max(5, int(round(0.8 / (hop / float(sr)))))
    if win % 2 == 0:
        win += 1
    kernel = np.ones(win, dtype=np.float32) / float(win)
    local_avg = np.convolve(flux, kernel, mode="same")
    local_std = np.sqrt(np.maximum(0.0, np.convolve((flux - local_avg) ** 2, kernel, mode="same")))

    sens = max(0.05, min(1.0, float(sensitivity)))
    # Higher sensitivity => lower multiplier (more beats); lower sensitivity => stricter (only big drops)
    mult = 2.6 - sens * 1.9
    global_floor = float(np.mean(flux) + np.std(flux) * max(0.25, (1.0 - sens) * 1.2))
    thresh = np.maximum(local_avg + local_std * mult, global_floor)

    min_gap_frames = max(1, int(round(max(0.08, float(min_gap_sec)) / (hop / float(sr)))))
    beats: list[float] = []
    last_idx = -min_gap_frames - 1

    for i in range(1, n_frames - 1):
        if flux[i] > thresh[i] and flux[i] >= flux[i - 1] and flux[i] >= flux[i + 1]:
            if (i - last_idx) >= min_gap_frames:
                beats.append(round((i * hop) / float(sr), 3))
                last_idx = i
    return beats


def detect_beats_from_file(
    filepath: str,
    source_offset: float = 0.0,
    duration_sec: float = 0.0,
    sensitivity: float = 0.55,
    min_gap_sec: float = 0.25,
) -> list[float]:
    """Decodes audio-only mono 22.05kHz PCM via FFmpeg and detects beat timestamps (relative to source_offset)."""
    if not NUMPY_AVAILABLE or not filepath or not Path(filepath).exists():
        return []
    sr = 22050
    cmd = ["ffmpeg", "-v", "error"]
    if source_offset > 0.01:
        cmd += ["-ss", f"{float(source_offset):.3f}"]
    if duration_sec > 0.05:
        cmd += ["-t", f"{float(duration_sec):.3f}"]
    cmd += ["-i", filepath, "-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"]

    proc = subprocess.run(cmd, capture_output=True, timeout=60)
    if proc.returncode != 0 or not proc.stdout:
        return []
    raw = proc.stdout[: len(proc.stdout) - (len(proc.stdout) % 4)]
    if not raw:
        return []
    samples = np.frombuffer(raw, dtype=np.float32)
    return detect_beats_from_pcm(samples, sample_rate=sr, sensitivity=sensitivity, min_gap_sec=min_gap_sec)


# ---------------------------------------------------------------------------
# 2. AUTO SILENCE REMOVER (FFmpeg audio-only -vn silencedetect)
# ---------------------------------------------------------------------------
_SIL_START_RE = re.compile(r"silence_start:\s*([0-9.]+)")
_SIL_END_RE = re.compile(r"silence_end:\s*([0-9.]+)")


def parse_silencedetect_stderr(stderr_text: str, total_dur: float | None = None) -> list[tuple[float, float]]:
    """Parses FFmpeg silencedetect stderr output into [(silence_start, silence_end), ...]."""
    silences: list[tuple[float, float]] = []
    cur_start: float | None = None
    for line in (stderr_text or "").splitlines():
        ms = _SIL_START_RE.search(line)
        if ms:
            cur_start = float(ms.group(1))
            continue
        me = _SIL_END_RE.search(line)
        if me:
            end_t = float(me.group(1))
            st_t = cur_start if cur_start is not None else 0.0
            if end_t > st_t:
                silences.append((round(st_t, 3), round(end_t, 3)))
            cur_start = None
    if cur_start is not None and total_dur is not None and total_dur > cur_start:
        silences.append((round(cur_start, 3), round(float(total_dur), 3)))
    return silences


def compute_non_silent_segments(
    total_dur: float,
    silences: list[tuple[float, float]],
    pad_sec: float = 0.08,
    min_keep_sec: float = 0.12,
) -> list[tuple[float, float]]:
    """Inverts silence intervals into non-silent speech/audio segments with breathing-room padding."""
    total_dur = max(0.0, float(total_dur))
    if total_dur <= 0.05:
        return []
    if not silences:
        return [(0.0, round(total_dur, 3))]

    pad = max(0.0, float(pad_sec))
    trimmed_silences: list[tuple[float, float]] = []
    for s0, s1 in sorted(silences):
        a = max(0.0, float(s0) + pad)
        b = min(total_dur, float(s1) - pad)
        if b > a + 0.02:
            if trimmed_silences and a <= trimmed_silences[-1][1]:
                trimmed_silences[-1] = (trimmed_silences[-1][0], max(trimmed_silences[-1][1], b))
            else:
                trimmed_silences.append((a, b))

    if not trimmed_silences:
        return [(0.0, round(total_dur, 3))]

    keep: list[tuple[float, float]] = []
    cursor = 0.0
    for s0, s1 in trimmed_silences:
        if s0 - cursor >= min_keep_sec:
            keep.append((round(cursor, 3), round(s0, 3)))
        cursor = max(cursor, s1)
    if total_dur - cursor >= min_keep_sec:
        keep.append((round(cursor, 3), round(total_dur, 3)))
    return keep


def detect_silences_ffmpeg(
    filepath: str,
    source_offset: float = 0.0,
    duration_sec: float = 0.0,
    noise_db: float = -35.0,
    min_silence_sec: float = 0.45,
) -> list[tuple[float, float]]:
    """Runs an ultra-fast audio-only (-vn) FFmpeg silencedetect pass."""
    if not filepath or not Path(filepath).exists():
        return []
    cmd = ["ffmpeg", "-v", "info"]
    if source_offset > 0.01:
        cmd += ["-ss", f"{float(source_offset):.3f}"]
    if duration_sec > 0.05:
        cmd += ["-t", f"{float(duration_sec):.3f}"]
    cmd += [
        "-i", filepath,
        "-vn",
        "-af", f"silencedetect=noise={float(noise_db):.1f}dB:d={max(0.05, float(min_silence_sec)):.2f}",
        "-f", "null", "-",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=60)
    return parse_silencedetect_stderr(proc.stderr, total_dur=(duration_sec if duration_sec > 0 else None))


# ---------------------------------------------------------------------------
# 3. AUTO-DUCK MUSIC (Keyframeable Volume Envelope Generator)
# ---------------------------------------------------------------------------
def compute_ducking_keyframes(
    music_clip,
    voice_clips: list,
    duck_volume: float = 25.0,
    normal_volume: float | None = None,
    ramp_sec: float = 0.25,
) -> list[dict]:
    """Generates smooth volume keyframes on music_clip so it dips whenever any clip in voice_clips is active.
    Returns a sorted list of keyframe dicts [{'t': ..., 'v': ..., 'ease': ..., 'bezier': ...}]."""
    m_start = float(music_clip.start_sec)
    m_dur = max(0.1, float(music_clip.duration_sec))
    m_end = m_start + m_dur
    norm_v = float(music_clip.volume) if normal_volume is None else float(normal_volume)
    duck_v = max(0.0, min(norm_v, float(duck_volume)))
    ramp = max(0.05, min(1.5, float(ramp_sec)))

    # Collect & merge overlapping voice intervals clipped to music_clip's span
    spans: list[tuple[float, float]] = []
    for vc in (voice_clips or []):
        if vc is music_clip or getattr(vc, "muted", False):
            continue
        vs = max(m_start, float(vc.start_sec))
        ve = min(m_end, float(vc.start_sec) + float(vc.duration_sec))
        if ve > vs + 0.02:
            spans.append((vs - m_start, ve - m_start))

    if not spans:
        return []

    spans.sort()
    merged: list[tuple[float, float]] = [spans[0]]
    for s0, s1 in spans[1:]:
        # Merge voice spans separated by less than 2*ramp so music doesn't pump awkwardly
        if s0 <= merged[-1][1] + ramp * 2.0:
            merged[-1] = (merged[-1][0], max(merged[-1][1], s1))
        else:
            merged.append((s0, s1))

    def _pt(t_val: float, v_val: float) -> dict:
        return {
            "t": round(max(0.0, min(m_dur, t_val)), 3),
            "v": round(v_val, 2),
            "ease": "Smooth (Ease In-Out)",
            "bezier": [0.42, 0.0, 0.58, 1.0],
        }

    kfs: list[dict] = []
    if merged[0][0] > ramp + 0.02:
        kfs.append(_pt(0.0, norm_v))

    for s0, s1 in merged:
        pre = max(0.0, s0 - ramp)
        post = min(m_dur, s1 + ramp)
        if pre > 0.005:
            kfs.append(_pt(pre, norm_v))
        kfs.append(_pt(s0, duck_v))
        kfs.append(_pt(s1, duck_v))
        if post < m_dur - 0.005:
            kfs.append(_pt(post, norm_v))

    if merged[-1][1] + ramp < m_dur - 0.02:
        kfs.append(_pt(m_dur, norm_v))

    # Deduplicate near-identical timestamps
    dedup: list[dict] = []
    for kf in sorted(kfs, key=lambda x: x["t"]):
        if dedup and abs(dedup[-1]["t"] - kf["t"]) <= 0.015:
            dedup[-1] = kf
        else:
            dedup.append(kf)
    return dedup


# ---------------------------------------------------------------------------
# BACKGROUND QT WORKERS
# ---------------------------------------------------------------------------
if Signal is not None:
    class BeatDetectWorker(QThread):
        finished_beats = Signal(object, list)  # clip, list[float] timeline timestamps
        failed = Signal(str)

        def __init__(self, clip, sensitivity: float = 0.55, min_gap_sec: float = 0.25):
            super().__init__()
            self.clip = clip
            self.sensitivity = float(sensitivity)
            self.min_gap_sec = float(min_gap_sec)

        def run(self):
            try:
                spd = max(0.25, float(getattr(self.clip, "speed", 1.0)))
                src_dur = float(self.clip.duration_sec) * spd
                rel_beats = detect_beats_from_file(
                    self.clip.filepath,
                    source_offset=float(self.clip.source_offset),
                    duration_sec=src_dur,
                    sensitivity=self.sensitivity,
                    min_gap_sec=self.min_gap_sec,
                )
                tl_beats = [
                    round(float(self.clip.start_sec) + (t / spd), 3)
                    for t in rel_beats
                    if 0.0 <= (t / spd) <= float(self.clip.duration_sec)
                ]
                self.finished_beats.emit(self.clip, tl_beats)
            except Exception as exc:
                self.failed.emit(str(exc))

    class SilenceDetectWorker(QThread):
        finished_segments = Signal(object, list, int)  # clip, keep_segments[(s0, s1)], n_silences
        failed = Signal(str)

        def __init__(self, clip, noise_db: float = -35.0, min_silence_sec: float = 0.45, pad_sec: float = 0.08):
            super().__init__()
            self.clip = clip
            self.noise_db = float(noise_db)
            self.min_silence_sec = float(min_silence_sec)
            self.pad_sec = float(pad_sec)

        def run(self):
            try:
                spd = max(0.25, float(getattr(self.clip, "speed", 1.0)))
                src_dur = float(self.clip.duration_sec) * spd
                silences = detect_silences_ffmpeg(
                    self.clip.filepath,
                    source_offset=float(self.clip.source_offset),
                    duration_sec=src_dur,
                    noise_db=self.noise_db,
                    min_silence_sec=self.min_silence_sec,
                )
                keep = compute_non_silent_segments(src_dur, silences, pad_sec=self.pad_sec)
                # Convert source-relative keep segments to clip-local timeline seconds
                tl_keep = [(round(a / spd, 3), round(b / spd, 3)) for a, b in keep]
                self.finished_segments.emit(self.clip, tl_keep, len(silences))
            except Exception as exc:
                self.failed.emit(str(exc))
