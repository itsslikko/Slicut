# slicut/audio_fx.py

# ============================================================================
# TOP CONFIGURATION BLOCK: STUDIO AUDIO FX LIBRARY (28 EFFECTS)
# ============================================================================
AUDIO_FX_CATEGORIES = [
    "All",
    "Voice & Clarity",
    "EQ & Tone",
    "Dynamics & Space",
    "Creative & Pitch",
    "Effects & Retro",
]

AUDIO_FX_CATALOG = [
    # --- Voice & Clarity (5) ---
    {"id": "voice_cleanup", "name": "Voice Cleanup (HPF + Presence)", "category": "Voice & Clarity", "default": 60},
    {"id": "noise_reduce", "name": "FFT Background Noise Reduction", "category": "Voice & Clarity", "default": 55},
    {"id": "de_esser", "name": "De-Esser (Smooth Harsh S/T)", "category": "Voice & Clarity", "default": 50},
    {"id": "bass_cut", "name": "Deep Voice Bass Cut (110Hz)", "category": "Voice & Clarity", "default": 65},
    {"id": "breath_air", "name": "Crisp Vocal Air & Clarity", "category": "Voice & Clarity", "default": 55},

    # --- EQ & Tone (6) ---
    {"id": "bass_boost", "name": "Sub-Bass Punch (+EQ 90Hz)", "category": "EQ & Tone", "default": 60},
    {"id": "treble_crisp", "name": "Treble Air & Crispness (+8kHz)", "category": "EQ & Tone", "default": 55},
    {"id": "warm_radio", "name": "Podcast / Radio Warmth EQ", "category": "EQ & Tone", "default": 65},
    {"id": "lofi_phone", "name": "Lo-Fi / Telephone Filter", "category": "EQ & Tone", "default": 70},
    {"id": "underwater", "name": "Underwater / Muffled Room", "category": "EQ & Tone", "default": 65},
    {"id": "vinyl_vintage", "name": "Vintage Megaphone / Old Radio", "category": "EQ & Tone", "default": 65},

    # --- Dynamics & Space (6) ---
    {"id": "compressor", "name": "Dynamics Compressor (-18 dB)", "category": "Dynamics & Space", "default": 55},
    {"id": "loudnorm", "name": "Broadcast Loudness Normalize", "category": "Dynamics & Space", "default": 75},
    {"id": "cinematic_reverb", "name": "Cinematic Hall Reverb", "category": "Dynamics & Space", "default": 50},
    {"id": "stadium_reverb", "name": "Stadium / Arena Echo", "category": "Dynamics & Space", "default": 60},
    {"id": "echo_delay", "name": "Clean Studio Echo / Delay", "category": "Dynamics & Space", "default": 55},
    {"id": "stereo_widen", "name": "Stereo Extra-Wide", "category": "Dynamics & Space", "default": 60},

    # --- Creative & Pitch (6) ---
    {"id": "abrupt_echo", "name": "Abrupt Music Stop + Echo Tail", "category": "Creative & Pitch", "default": 65},
    {"id": "pitch_up", "name": "Pitch Shift Up (+2 Semitones)", "category": "Creative & Pitch", "default": 50},
    {"id": "pitch_down", "name": "Pitch Shift Down (-2 Semitones)", "category": "Creative & Pitch", "default": 50},
    {"id": "chipmunk", "name": "Chipmunk High Voice (+6 Semi)", "category": "Creative & Pitch", "default": 60},
    {"id": "deep_monster", "name": "Deep Monster Voice (-5 Semi)", "category": "Creative & Pitch", "default": 60},
    {"id": "vibrato_wobble", "name": "Vibrato Pitch Wobble", "category": "Creative & Pitch", "default": 50},

    # --- Effects & Retro (5) ---
    {"id": "robot_vocoder", "name": "Robot / Metallic Ring", "category": "Effects & Retro", "default": 65},
    {"id": "overdrive_distort", "name": "Bass Overdrive / Distortion", "category": "Effects & Retro", "default": 55},
    {"id": "chorus_wide", "name": "Stereo Chorus Ensemble", "category": "Effects & Retro", "default": 55},
    {"id": "phaser_swirl", "name": "Space Phaser Swirl", "category": "Effects & Retro", "default": 60},
    {"id": "tremolo_pulse", "name": "Tremolo Volume Pulse", "category": "Effects & Retro", "default": 55},
]

AUDIO_FX_LIBRARY = [(x["id"], x["name"]) for x in AUDIO_FX_CATALOG]
ECHO_TAIL_FX_IDS = {"echo_delay", "cinematic_reverb", "stadium_reverb", "abrupt_echo", "underwater"}


def volume_pct_to_gain(volume_pct: float) -> float:
    """Matches libmpv's cubic volume curve ((vol/100)^3) so export loudness matches live preview 1:1."""
    v = max(0.0, min(200.0, float(volume_pct))) / 100.0
    if v <= 0.001:
        return 0.0
    return min(4.0, v ** 3)


def _atempo_chain(speed: float) -> list[str]:
    chain = []
    s = max(0.25, min(4.0, float(speed)))
    while s > 2.0:
        chain.append("atempo=2.0")
        s /= 2.0
    while s < 0.5:
        chain.append("atempo=0.5")
        s /= 0.5
    if abs(s - 1.0) > 0.01:
        chain.append(f"atempo={s:.3f}")
    return chain


def single_audio_fx_to_ffmpeg(fx: dict) -> str:
    """Converts a single Audio FX dict into an FFmpeg/libmpv lavfi audio filter string."""
    if not fx or not fx.get("enabled", True):
        return ""
    fid = fx.get("id", "")
    intensity = max(0.0, min(1.0, float(fx.get("intensity", 55)) / 100.0))

    if fid == "voice_cleanup":
        boost = round(1.5 + intensity * 4.0, 1)
        return f"highpass=f=80,equalizer=f=3500:t=q:w=1.2:g={boost}"
    if fid == "noise_reduce":
        nf = int(-15 - intensity * 25)
        return f"afftdn=nf={nf}"
    if fid == "de_esser":
        cut = round(-2.0 - intensity * 6.0, 1)
        return f"equalizer=f=6800:t=q:w=2.0:g={cut}"
    if fid == "bass_cut":
        hz = int(90 + intensity * 90)
        return f"highpass=f={hz}"
    if fid == "breath_air":
        g1 = round(1.5 + intensity * 4.5, 1)
        g2 = round(2.0 + intensity * 5.0, 1)
        return f"equalizer=f=4500:t=q:w=1.2:g={g1},equalizer=f=10000:t=q:w=1.0:g={g2}"
    if fid == "bass_boost":
        gain = round(2.0 + intensity * 9.0, 1)
        return f"equalizer=f=90:t=q:w=1.0:g={gain}"
    if fid == "treble_crisp":
        gain = round(1.5 + intensity * 7.0, 1)
        return f"equalizer=f=8000:t=q:w=1.1:g={gain}"
    if fid == "warm_radio":
        return "highpass=f=180,lowpass=f=3800,acompressor=threshold=-16dB:ratio=4"
    if fid == "lofi_phone":
        return "highpass=f=400,lowpass=f=2400"
    if fid == "underwater":
        lp = int(max(260, 900 - intensity * 550))
        return f"lowpass=f={lp},aecho=0.8:0.75:45:0.35"
    if fid == "vinyl_vintage":
        return "highpass=f=500,lowpass=f=2800,equalizer=f=1400:t=q:w=1.0:g=5"
    if fid == "compressor":
        ratio = round(2.0 + intensity * 5.0, 1)
        return f"acompressor=threshold=-18dB:ratio={ratio}:attack=10:release=100"
    if fid == "loudnorm":
        return "loudnorm=I=-16:TP=-1.5:LRA=11"
    if fid == "cinematic_reverb":
        decay = round(0.25 + intensity * 0.45, 2)
        return f"aecho=0.8:0.88:60|120:{decay}|{decay*0.7:.2f}"
    if fid == "stadium_reverb":
        d1 = round(0.35 + intensity * 0.45, 2)
        d2 = round(0.22 + intensity * 0.35, 2)
        return f"aecho=0.8:0.85:140|280:{d1}|{d2}"
    if fid == "echo_delay":
        ms = int(160 + intensity * 260)
        dec = round(0.30 + intensity * 0.42, 2)
        return f"aecho=0.8:0.88:{ms}:{dec}"
    if fid == "stereo_widen":
        m = round(1.2 + intensity * 1.8, 2)
        return f"aformat=channel_layouts=stereo,extrastereo=m={m}"
    if fid == "abrupt_echo":
        decay = round(0.2 + intensity * 0.55, 2)
        return f"aecho=0.8:0.88:120:{decay}"
    if fid == "pitch_up":
        rate = int(round(48000 * (1.0 + 0.14 * max(0.2, intensity))))
        return f"aresample=48000,asetrate={rate},aresample=48000"
    if fid == "pitch_down":
        rate = int(round(48000 * (1.0 - 0.14 * max(0.2, intensity))))
        return f"aresample=48000,asetrate={rate},aresample=48000"
    if fid == "chipmunk":
        rate = int(round(48000 * (1.28 + 0.28 * intensity)))
        return f"aresample=48000,asetrate={rate},aresample=48000"
    if fid == "deep_monster":
        rate = int(round(48000 * max(0.55, 0.80 - 0.20 * intensity)))
        return f"aresample=48000,asetrate={rate},aresample=48000"
    if fid == "vibrato_wobble":
        f_hz = round(4.0 + intensity * 6.0, 1)
        depth = round(0.25 + intensity * 0.55, 2)
        return f"vibrato=f={f_hz}:d={depth}"
    if fid == "robot_vocoder":
        ms = int(12 + intensity * 18)
        return f"aecho=0.8:0.85:{ms}:0.65,aphaser=in_gain=0.6:out_gain=0.8:delay=3.0:decay=0.5:speed=1.8"
    if fid == "overdrive_distort":
        gain = round(4.0 + intensity * 16.0, 1)
        return f"volume={gain}dB,alimiter=limit=0.85,volume=-4dB"
    if fid == "chorus_wide":
        return "aformat=channel_layouts=stereo,chorus=0.6:0.9:40|55:0.4|0.32:0.25|0.4:2|2.3"
    if fid == "phaser_swirl":
        spd = round(0.4 + intensity * 1.4, 2)
        return f"aphaser=in_gain=0.5:out_gain=0.8:delay=3.0:decay=0.55:speed={spd}"
    if fid == "tremolo_pulse":
        f_hz = round(3.0 + intensity * 10.0, 1)
        d = round(0.35 + intensity * 0.55, 2)
        return f"tremolo=f={f_hz}:d={d}"
    return ""


def build_mpv_af_chain(clip) -> str:
    """Builds a live libmpv lavfi audio filter chain so Audio FX play in real time during Preview."""
    parts = []
    for fx in getattr(clip, "audio_fx_stack", []):
        flt = single_audio_fx_to_ffmpeg(fx)
        if flt:
            parts.append(flt)
    if not parts:
        return ""
    return f"lavfi=[{','.join(parts)}]"


def evaluate_clip_volume_pct(clip, t_now: float) -> float:
    """Evaluates effective clip volume [0..200] at timeline time t_now, combining volume keyframes + fades."""
    from keyframes import evaluate_property

    base_vol = float(getattr(clip, "volume", 100))
    vol_kfs = (getattr(clip, "keyframes", None) or {}).get("volume", [])
    if vol_kfs:
        lt = max(0.0, float(t_now) - float(getattr(clip, "start_sec", 0.0)))
        base_vol = float(evaluate_property(base_vol, vol_kfs, lt))
    fade_mult = compute_fade_volume_multiplier(clip, t_now)
    return max(0.0, min(200.0, base_vol * fade_mult))


def volume_keyframes_to_ffmpeg_expr(clip) -> str:
    """Converts clip.keyframes['volume'] into an FFmpeg piecewise volume expression (cubic-matched to libmpv).
    Returns empty string if clip has no volume keyframes."""
    vol_kfs = (getattr(clip, "keyframes", None) or {}).get("volume", [])
    if not vol_kfs:
        return ""
    kfs = sorted(vol_kfs, key=lambda k: float(k["t"]))
    if len(kfs) == 1:
        g = volume_pct_to_gain(float(kfs[0]["v"]))
        return f"{g:.4f}"

    first_g = volume_pct_to_gain(float(kfs[0]["v"]))
    last_g = volume_pct_to_gain(float(kfs[-1]["v"]))
    first_t = float(kfs[0]["t"])

    expr = f"{last_g:.4f}"
    for i in range(len(kfs) - 2, -1, -1):
        t0 = float(kfs[i]["t"])
        t1 = float(kfs[i + 1]["t"])
        g0 = volume_pct_to_gain(float(kfs[i]["v"]))
        g1 = volume_pct_to_gain(float(kfs[i + 1]["v"]))
        span = max(0.001, t1 - t0)
        seg_expr = f"({g0:.4f}+({g1 - g0:.4f})*((t-{t0:.3f})/{span:.3f}))"
        expr = f"if(between(t,{t0:.3f},{t1:.3f}),{seg_expr},{expr})"

    expr = f"if(lt(t,{first_t:.3f}),{first_g:.4f},{expr})"
    return expr


def compute_fade_volume_multiplier(clip, t_now: float) -> float:
    """Computes real-time [0..1] volume multiplier for Fade In & Fade Out at timeline time t_now."""
    lt = max(0.0, float(t_now) - float(clip.start_sec))
    dur = max(0.05, float(clip.duration_sec))
    rem = max(0.0, dur - lt)
    mult = 1.0
    fi = max(0.0, float(getattr(clip, "fade_in_sec", 0.0)))
    fo = max(0.0, float(getattr(clip, "fade_out_sec", 0.0)))
    if fi > 0.02 and lt < fi:
        mult = min(mult, max(0.0, lt / fi))
    if fo > 0.02 and rem < fo:
        mult = min(mult, max(0.0, rem / fo))
    return max(0.0, min(1.0, mult))


def build_audio_filter_chain(clip, normalize_format: bool = True) -> str:
    """Builds a preview-matched FFmpeg audio filter chain:
    - Resets PTS to 0 so fades work on trimmed clips with source_offset > 0
    - Normalizes to 48kHz stereo float so mixed mono/stereo sources & FX never break amix
    - Uses mpv's cubic volume curve so lowered music/SFX loudness matches preview 1:1
    - Pads trailing silence when echo/reverb FX are present so tails ring out naturally."""
    if getattr(clip, "muted", False):
        return "volume=0"

    filters = ["asetpts=PTS-STARTPTS"]
    if normalize_format:
        filters.append("aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo")

    speed = getattr(clip, "speed", 1.0)
    if abs(speed - 1.0) > 0.01:
        filters.extend(_atempo_chain(speed))
    is_prerendered_rev = bool(getattr(clip, "reversed_filepath", "") and clip.filepath == getattr(clip, "reversed_filepath", ""))
    if getattr(clip, "reversed", False) and not is_prerendered_rev:
        filters.append("areverse")

    vol_expr = volume_keyframes_to_ffmpeg_expr(clip)
    if vol_expr:
        filters.append(f"volume='{vol_expr}':eval=frame")
    else:
        vol_pct = float(getattr(clip, "volume", 100))
        gain = volume_pct_to_gain(vol_pct)
        if abs(gain - 1.0) > 0.005:
            filters.append(f"volume={gain:.4f}")

    # Direct Fade In / Fade Out sliders on clip (now accurate thanks to asetpts=PTS-STARTPTS)
    fade_in = float(getattr(clip, "fade_in_sec", 0.0))
    fade_out = float(getattr(clip, "fade_out_sec", 0.0))
    if fade_in > 0.02:
        filters.append(f"afade=t=in:st=0:d={fade_in:.3f}")
    if fade_out > 0.02:
        st = max(0.0, round(float(clip.duration_sec) - fade_out, 3))
        filters.append(f"afade=t=out:st={st:.3f}:d={fade_out:.3f}")

    active_afx = [fx for fx in getattr(clip, "audio_fx_stack", []) if fx and fx.get("enabled", True)]
    if any(fx.get("id") in ECHO_TAIL_FX_IDS for fx in active_afx):
        filters.append("apad=pad_dur=2.5")

    for fx in active_afx:
        flt = single_audio_fx_to_ffmpeg(fx)
        if flt:
            filters.append(flt)

    return ",".join(filters) if filters else "anull"
