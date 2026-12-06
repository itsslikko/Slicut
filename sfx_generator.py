# slicut/sfx_generator.py
import math
import random
import struct
import time
import wave
from pathlib import Path
from config import CONFIG

SFX_PRESETS = [
    ("whoosh", "Whoosh (0.55s)"),
    ("pop", "Crisp Pop (0.14s)"),
    ("sub_drop", "Sub-Bass Drop (1.1s)"),
    ("riser", "Tension Riser (1.4s)"),
    ("tick", "Beat Tick (0.08s)"),
    ("impact_hit", "Impact Hit (0.65s)"),
]


def generate_sfx_wav(kind: str) -> str:
    """Synthesizes a crisp offline 44.1kHz mono WAV SFX."""
    out_dir = Path(CONFIG["GENERATED_DIR"]) / "sfx"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"sfx_{kind}_{int(time.time() * 1000) % 1000000}.wav"

    sr = 44100
    samples = []

    if kind == "whoosh":
        dur = 0.55
        n = int(sr * dur)
        lp = 0.0
        for i in range(n):
            t = i / sr
            p = t / dur
            env = math.sin(p * math.pi) ** 1.6
            cutoff = 0.04 + 0.35 * math.sin(p * math.pi)
            noise = random.uniform(-1.0, 1.0)
            lp = lp + cutoff * (noise - lp)
            tone = math.sin(2.0 * math.pi * (140.0 + 420.0 * math.sin(p * math.pi)) * t) * 0.18
            samples.append(max(-0.98, min(0.98, (lp * 1.6 + tone) * env * 0.85)))

    elif kind == "pop":
        dur = 0.14
        n = int(sr * dur)
        phase = 0.0
        for i in range(n):
            t = i / sr
            p = t / dur
            freq = 680.0 * math.exp(-p * 4.5) + 140.0
            phase += 2.0 * math.pi * freq / sr
            env = math.exp(-p * 9.0) * min(1.0, p * 40.0)
            samples.append(max(-0.98, min(0.98, math.sin(phase) * env * 0.92)))

    elif kind == "sub_drop":
        dur = 1.1
        n = int(sr * dur)
        phase = 0.0
        for i in range(n):
            t = i / sr
            p = t / dur
            freq = 120.0 * math.exp(-p * 2.2) + 34.0
            phase += 2.0 * math.pi * freq / sr
            env = min(1.0, t * 80.0) * math.exp(-p * 2.4)
            sig = math.tanh(math.sin(phase) * 1.8) * env
            samples.append(max(-0.98, min(0.98, sig * 0.92)))

    elif kind == "riser":
        dur = 1.4
        n = int(sr * dur)
        phase = 0.0
        lp = 0.0
        for i in range(n):
            t = i / sr
            p = t / dur
            freq = 160.0 + (p ** 2.2) * 1400.0
            phase += 2.0 * math.pi * freq / sr
            noise = random.uniform(-1.0, 1.0)
            lp = lp + (0.05 + 0.35 * p) * (noise - lp)
            env = (p ** 1.8) * (1.0 if p < 0.96 else max(0.0, (1.0 - p) / 0.04))
            sig = (math.sin(phase) * 0.55 + lp * 0.65) * env
            samples.append(max(-0.98, min(0.98, sig * 0.85)))

    elif kind == "tick":
        dur = 0.08
        n = int(sr * dur)
        for i in range(n):
            t = i / sr
            p = t / dur
            env = math.exp(-p * 18.0)
            sig = (math.sin(2.0 * math.pi * 1850.0 * t) * 0.7 + random.uniform(-0.3, 0.3)) * env
            samples.append(max(-0.98, min(0.98, sig * 0.9)))

    else:  # impact_hit
        dur = 0.65
        n = int(sr * dur)
        phase = 0.0
        for i in range(n):
            t = i / sr
            p = t / dur
            freq = 155.0 * math.exp(-p * 5.0) + 38.0
            phase += 2.0 * math.pi * freq / sr
            punch = math.sin(phase) * math.exp(-p * 3.8)
            crack = random.uniform(-1.0, 1.0) * math.exp(-p * 26.0) * 0.75
            sig = math.tanh((punch + crack) * 1.7) * min(1.0, t * 250.0)
            samples.append(max(-0.98, min(0.98, sig * 0.95)))

    with wave.open(str(out_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        frames = bytearray()
        for s in samples:
            frames.extend(struct.pack("<h", int(s * 32767)))
        wf.writeframes(bytes(frames))

    return str(out_path)
