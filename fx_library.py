# slicut/fx_library.py
from chroma_key import chroma_key_to_ffmpeg

FX_CATEGORIES = [
    "All",
    "Velocity & Impact",
    "Camera & Motion",
    "Color & Film",
    "Blur & Focus",
    "Glitch & Retro",
    "Lighting & Atmosphere",
    "Distortion & Transform",
    "Framing & Keying",
]

VIDEO_FX_CATALOG = [
    # --- Velocity & Impact (6) ---
    {"id": "beat_flash", "name": "Beat Exposure Flash", "category": "Velocity & Impact", "default": 75, "accent": "#FFFFFF"},
    {"id": "impact_rgb", "name": "Impact Shake + RGB Split", "category": "Velocity & Impact", "default": 70, "accent": "#FF1E1E"},
    {"id": "hdr_glow", "name": "HDR / CC Glow", "category": "Velocity & Impact", "default": 65, "accent": "#F59E0B"},
    {"id": "dir_blur", "name": "Directional Speed Blur", "category": "Velocity & Impact", "default": 60, "accent": "#E53935"},
    {"id": "time_echo", "name": "Time-Echo Ghosting", "category": "Velocity & Impact", "default": 55, "accent": "#EF4444"},
    {"id": "velocity_vignette", "name": "Anamorphic Speed Vignette", "category": "Velocity & Impact", "default": 70, "accent": "#DC2626"},

    # --- Camera & Motion (8) ---
    {"id": "slow_zoom", "name": "Slow Zoom Push", "category": "Camera & Motion", "default": 40, "accent": "#E53935"},
    {"id": "slow_zoom_out", "name": "Slow Zoom Out", "category": "Camera & Motion", "default": 40, "accent": "#E53935"},
    {"id": "camera_shake", "name": "Handheld Shake", "category": "Camera & Motion", "default": 45, "accent": "#F59E0B"},
    {"id": "impact_shake", "name": "Impact Punch Shake", "category": "Camera & Motion", "default": 75, "accent": "#FF1E1E"},
    {"id": "pan_left", "name": "Pan Left Drift", "category": "Camera & Motion", "default": 45, "accent": "#10B981"},
    {"id": "pan_right", "name": "Pan Right Drift", "category": "Camera & Motion", "default": 45, "accent": "#10B981"},
    {"id": "orbit_drift", "name": "2.5D Orbit Drift", "category": "Camera & Motion", "default": 50, "accent": "#F59E0B"},
    {"id": "heartbeat_pulse", "name": "Heartbeat Pulse", "category": "Camera & Motion", "default": 55, "accent": "#E53935"},
    {"id": "particle_rain", "name": "Particle Rain / Multiply", "category": "Camera & Motion", "default": 50, "accent": "#10B981"},

    # --- Color & Film (10) ---
    {"id": "bw", "name": "Black & White", "category": "Color & Film", "default": 100, "accent": "#A0A6B4"},
    {"id": "sepia", "name": "Sepia Tone", "category": "Color & Film", "default": 70, "accent": "#C28E5C"},
    {"id": "vintage_90s", "name": "Vintage 90s Film", "category": "Color & Film", "default": 60, "accent": "#D97706"},
    {"id": "cyber_neon", "name": "Cyber Crimson Neon", "category": "Color & Film", "default": 65, "accent": "#EF4444"},
    {"id": "warm_sunset", "name": "Warm Sunset Grade", "category": "Color & Film", "default": 55, "accent": "#F97316"},
    {"id": "cold_steel", "name": "Cool Steel Desat", "category": "Color & Film", "default": 65, "accent": "#94A3B8"},
    {"id": "invert_colors", "name": "Invert Colors", "category": "Color & Film", "default": 100, "accent": "#F8FAFC"},
    {"id": "posterize", "name": "Posterize Comic", "category": "Color & Film", "default": 50, "accent": "#F59E0B"},
    {"id": "solarize", "name": "Solarize Burn", "category": "Color & Film", "default": 55, "accent": "#EF4444"},
    {"id": "noir_contrast", "name": "High-Contrast Noir", "category": "Color & Film", "default": 75, "accent": "#E2E8F0"},

    # --- Blur & Focus (6) ---
    {"id": "gaussian_blur", "name": "Gaussian Blur", "category": "Blur & Focus", "default": 40, "accent": "#CBD5E1"},
    {"id": "radial_blur", "name": "Radial Zoom Blur", "category": "Blur & Focus", "default": 50, "accent": "#F59E0B"},
    {"id": "motion_blur", "name": "Horizontal Motion Blur", "category": "Blur & Focus", "default": 45, "accent": "#94A3B8"},
    {"id": "tilt_shift", "name": "Tilt-Shift Miniature", "category": "Blur & Focus", "default": 60, "accent": "#10B981"},
    {"id": "dream_glow", "name": "Soft Dream Glow", "category": "Blur & Focus", "default": 50, "accent": "#FDE68A"},
    {"id": "sharpen", "name": "Sharpen / Crisp", "category": "Blur & Focus", "default": 55, "accent": "#E2E8F0"},

    # --- Glitch & Retro (8) ---
    {"id": "rgb_split", "name": "RGB Chromatic Split", "category": "Glitch & Retro", "default": 55, "accent": "#EF4444"},
    {"id": "vhs_scanlines", "name": "VHS Scanlines", "category": "Glitch & Retro", "default": 60, "accent": "#F59E0B"},
    {"id": "glitch_slices", "name": "Digital Glitch Slices", "category": "Glitch & Retro", "default": 65, "accent": "#FF1E1E"},
    {"id": "film_grain", "name": "35mm Film Grain", "category": "Glitch & Retro", "default": 45, "accent": "#9CA3AF"},
    {"id": "crt_tv", "name": "CRT Retro Monitor", "category": "Glitch & Retro", "default": 60, "accent": "#10B981"},
    {"id": "pixelate", "name": "Pixelate / Mosaic", "category": "Glitch & Retro", "default": 50, "accent": "#F59E0B"},
    {"id": "halftone", "name": "Halftone Dots", "category": "Glitch & Retro", "default": 50, "accent": "#E5E7EB"},
    {"id": "strobe_flash", "name": "Beat Strobe Flash", "category": "Glitch & Retro", "default": 50, "accent": "#FFFFFF"},

    # --- Lighting & Atmosphere (7) ---
    {"id": "vignette", "name": "Cinema Vignette", "category": "Lighting & Atmosphere", "default": 60, "accent": "#64748B"},
    {"id": "dual_rim_light", "name": "Dual Rim Light", "category": "Lighting & Atmosphere", "default": 60, "accent": "#EF4444"},
    {"id": "warm_sunbeam", "name": "Warm Sunbeam Glow", "category": "Lighting & Atmosphere", "default": 55, "accent": "#F59E0B"},
    {"id": "fog_haze", "name": "Atmospheric Fog Haze", "category": "Lighting & Atmosphere", "default": 40, "accent": "#CBD5E1"},
    {"id": "light_leak_red", "name": "Crimson Light Leak", "category": "Lighting & Atmosphere", "default": 60, "accent": "#DC2626"},
    {"id": "lens_flare", "name": "Anamorphic Lens Flare", "category": "Lighting & Atmosphere", "default": 55, "accent": "#FDE047"},
    {"id": "bloom_highlight", "name": "Bloom Highlights", "category": "Lighting & Atmosphere", "default": 50, "accent": "#FEF08A"},

    # --- Distortion & Transform (7) ---
    {"id": "mirror_h", "name": "Mirror Horizontal", "category": "Distortion & Transform", "default": 100, "accent": "#10B981"},
    {"id": "mirror_v", "name": "Mirror Vertical", "category": "Distortion & Transform", "default": 100, "accent": "#10B981"},
    {"id": "kaleidoscope", "name": "Kaleidoscope 4-Way", "category": "Distortion & Transform", "default": 65, "accent": "#F59E0B"},
    {"id": "fisheye", "name": "Fisheye Lens", "category": "Distortion & Transform", "default": 50, "accent": "#EF4444"},
    {"id": "wave_ripple", "name": "Wave Ripple", "category": "Distortion & Transform", "default": 50, "accent": "#34D399"},
    {"id": "pinch_bulge", "name": "Center Punch Bulge", "category": "Distortion & Transform", "default": 50, "accent": "#F97316"},
    {"id": "rotate_spin", "name": "Continuous Spin", "category": "Distortion & Transform", "default": 35, "accent": "#E53935"},

    # --- Framing & Keying (8) ---
    {"id": "chroma_green", "name": "Chroma Key (Any Color)", "category": "Framing & Keying", "default": 55, "accent": "#22C55E"},
    {"id": "chroma_black", "name": "Luma Key (Black Screen)", "category": "Framing & Keying", "default": 45, "accent": "#94A3B8"},
    {"id": "letterbox", "name": "Cinema Letterbox (2.35:1)", "category": "Framing & Keying", "default": 55, "accent": "#E2E8F0"},
    {"id": "pillarbox", "name": "Retro Pillar Box (4:3)", "category": "Framing & Keying", "default": 50, "accent": "#CBD5E1"},
    {"id": "rounded_mask", "name": "Rounded Corners Mask", "category": "Framing & Keying", "default": 50, "accent": "#F59E0B"},
    {"id": "circle_mask", "name": "Circle Portrait Mask", "category": "Framing & Keying", "default": 75, "accent": "#EF4444"},
    {"id": "split_left", "name": "Split Screen (Left Half)", "category": "Framing & Keying", "default": 50, "accent": "#10B981"},
    {"id": "drop_shadow", "name": "Floating Border Frame", "category": "Framing & Keying", "default": 60, "accent": "#E53935"},
]

# FX that require Qt overlay/canvas software rendering (keying, motion transforms, clipping masks)
FX_REQUIRING_SOFTWARE_PREVIEW = {
    "chroma_green", "chroma_black",
    "slow_zoom", "slow_zoom_out", "camera_shake", "impact_shake", "impact_rgb",
    "pan_left", "pan_right", "orbit_drift", "heartbeat_pulse", "particle_rain", "rotate_spin", "glitch_slices",
    "circle_mask", "rounded_mask", "split_left",
}



# FX supported natively at GPU/C speed inside libmpv's lavfi video filter chain
MPV_NATIVE_FX_IDS = {
    "pixelate", "crt_tv", "vhs_scanlines", "bw", "sepia", "invert_colors",
    "noir_contrast", "gaussian_blur", "motion_blur", "dir_blur", "sharpen",
    "rgb_split", "film_grain", "mirror_h", "mirror_v", "fisheye", "pinch_bulge",
    "vintage_90s", "cyber_neon", "warm_sunset", "cold_steel", "posterize",
    "solarize", "hdr_glow", "halftone", "dream_glow", "tilt_shift",
    "vignette", "velocity_vignette", "letterbox", "pillarbox", "fog_haze",
    "light_leak_red", "warm_sunbeam", "bloom_highlight", "dual_rim_light", "time_echo",
}


def fx_to_ffmpeg(fx: dict) -> str:
    if not fx.get("enabled", True):
        return ""
    fid = fx["id"]
    val = max(0.0, min(1.0, fx.get("intensity", 50) / 100.0))

    if fid == "beat_flash":
        return f"eq=brightness={val*0.30:.2f}:contrast={1.0 + val*0.25:.2f}"
    if fid == "impact_rgb":
        px = max(3, int(val * 14))
        return f"rgbashift=rh={px}:bh=-{px},eq=contrast={1.08 + val*0.25:.2f}"
    if fid == "hdr_glow":
        return f"eq=contrast={1.15 + val*0.4:.2f}:saturation={1.1 + val*0.35:.2f}:gamma={1.0 + val*0.18:.2f},unsharp=5:5:{0.6 + val*1.2:.2f}:5:5:0.0"
    if fid == "dir_blur":
        return f"format=yuv420p,avgblur=sizeX={max(2, int(round(val*24)))}:sizeY=1"
    if fid == "time_echo":
        return "tmix=frames=3:weights='1 0.5 0.25'"
    if fid == "velocity_vignette":
        return "vignette=PI/3.2,eq=contrast=1.18"
    if fid == "bw":
        return "hue=s=0"
    if fid == "sepia":
        return "colorchannelmixer=.393:.769:.189:0:.349:.686:.168:0:.272:.534:.131"
    if fid == "vintage_90s":
        return f"eq=contrast={1.0 + val*0.25:.2f}:saturation={1.0 - val*0.3:.2f},colorbalance=rs={val*0.15:.2f}:bs={-val*0.15:.2f}"
    if fid == "cyber_neon":
        return f"eq=contrast={1.1 + val*0.35:.2f}:saturation={1.2 + val*0.5:.2f},colorbalance=rs={val*0.25:.2f}"
    if fid == "warm_sunset":
        return f"colorbalance=rs={val*0.25:.2f}:gs={val*0.08:.2f}:bs={-val*0.22:.2f}"
    if fid == "cold_steel":
        return f"eq=contrast={1.1 + val*0.3:.2f}:saturation={max(0.1, 1.0 - val*0.6):.2f}"
    if fid == "invert_colors":
        return "negate"
    if fid == "posterize":
        return f"eq=contrast={1.3 + val*0.5:.2f}:saturation={1.2 + val*0.5:.2f}"
    if fid == "solarize":
        return "curves=preset=strong_contrast,eq=saturation=1.4"
    if fid == "noir_contrast":
        return f"hue=s=0,eq=contrast={1.3 + val*0.6:.2f}:brightness=-0.06"
    if fid == "gaussian_blur":
        sigma = max(1, int(val * 14))
        return f"gblur=sigma={sigma}"
    if fid == "radial_blur":
        return f"gblur=sigma={max(1, int(val * 8))}"
    if fid == "motion_blur":
        return f"format=yuv420p,avgblur=sizeX={max(2, int(round(val*18)))}:sizeY=1"
    if fid == "tilt_shift":
        return f"eq=saturation={1.15 + val*0.35:.2f}:contrast={1.08 + val*0.2:.2f}"
    if fid == "dream_glow":
        return f"gblur=sigma={max(1, int(val*5))},eq=brightness={val*0.12:.2f}"
    if fid == "sharpen":
        return f"unsharp=5:5:{0.5 + val*1.5:.2f}:5:5:0.0"
    if fid == "rgb_split":
        px = max(2, int(val * 14))
        return f"rgbashift=rh={px}:bh=-{px}"
    if fid == "vhs_scanlines":
        op = round(0.25 + val * 0.45, 2)
        return f"drawgrid=w=0:h=4:t=1:c=black@{op},eq=saturation=0.88:contrast=1.12"
    if fid == "crt_tv":
        op = round(0.35 + val * 0.45, 2)
        px = max(2, int(val * 5))
        return f"rgbashift=rh={px}:bh=-{px},drawgrid=w=0:h=4:t=2:c=black@{op},vignette=PI/3.2,eq=contrast=1.2:saturation=1.22"
    if fid == "film_grain":
        s = max(6, int(val * 32))
        return f"noise=alls={s}:allf=t+u"
    if fid == "pixelate":
        div = max(4, int(4 + val * 28))
        return rf"scale=max(2\,iw/{div}):max(2\,ih/{div}):flags=neighbor,scale=iw*{div}:ih*{div}:flags=neighbor"
    if fid == "halftone":
        return f"drawgrid=w=6:h=6:t=1:c=black@{0.2 + val*0.4:.2f},eq=contrast=1.25"
    if fid == "vignette":
        return "vignette=PI/4"
    if fid == "dual_rim_light":
        return f"colorbalance=rs={val*0.20:.2f}:gs={val*0.05:.2f}"
    if fid == "warm_sunbeam":
        return f"colorbalance=rs={val*0.22:.2f}:gs={val*0.12:.2f}:bs={-val*0.15:.2f}"
    if fid == "fog_haze":
        return f"eq=brightness={val*0.14:.2f}:contrast={max(0.5, 1.0 - val*0.28):.2f}"
    if fid == "light_leak_red":
        return f"colorbalance=rs={val*0.32:.2f}:gs={-val*0.05:.2f}"
    if fid == "lens_flare":
        return f"eq=brightness={val*0.12:.2f}:gamma={1.0 + val*0.2:.2f}"
    if fid == "bloom_highlight":
        return f"eq=brightness={val*0.1:.2f}:contrast={1.1 + val*0.25:.2f}"
    if fid == "mirror_h":
        return "hflip"
    if fid == "mirror_v":
        return "vflip"
    if fid == "fisheye":
        k = round(0.15 + val * 0.45, 2)
        return f"lenscorrection=k1={k}:k2={k*0.5:.2f}"
    if fid == "pinch_bulge":
        k = round(-0.15 - val * 0.40, 2)
        return f"lenscorrection=k1={k}:k2=0"
    if fid == "wave_ripple":
        return f"rgbashift=rv={max(2, int(val*8))}:bv=-{max(2, int(val*8))}"
    if fid == "kaleidoscope":
        return "hflip"
    if fid == "chroma_green":
        return chroma_key_to_ffmpeg(fx)
    if fid == "chroma_black":
        sim = round(0.05 + val * 0.3, 2)
        return f"format=yuva420p,colorkey=0x000000:{sim}:0.1"
    if fid == "letterbox":
        return "drawbox=x=0:y=0:w=iw:h=ih*0.12:color=black@1:t=fill,drawbox=x=0:y=ih*0.88:w=iw:h=ih*0.12:color=black@1:t=fill"
    if fid == "pillarbox":
        return "drawbox=x=0:y=0:w=iw*0.12:h=ih:color=black@1:t=fill,drawbox=x=iw*0.88:y=0:w=iw*0.12:h=ih:color=black@1:t=fill"
    return ""


def build_mpv_vf_chain(fx_stack: list[dict]) -> str:
    """Builds a live libmpv lavfi filter chain so pixel FX (Mosaic, CRT, Blur, B&W, etc.)
    run at native C/GPU speed with ZERO playback lag even on 4K 30-minute video.
    Combines consecutive lavfi filters into a single graph to avoid redundant pixel conversions."""
    out_filters: list[str] = []
    lavfi_parts: list[str] = []
    needs_yuv420p = False

    def _flush_lavfi():
        nonlocal needs_yuv420p
        if not lavfi_parts:
            return
        chain = list(lavfi_parts)
        if needs_yuv420p and not chain[0].startswith("format="):
            chain.insert(0, "format=yuv420p")
        out_filters.append(f"lavfi=[{','.join(chain)}]")
        lavfi_parts.clear()
        needs_yuv420p = False

    for fx in fx_stack:
        if not fx.get("enabled", True):
            continue
        fid = fx["id"]
        if fid in FX_REQUIRING_SOFTWARE_PREVIEW:
            continue
        val = max(0.0, min(1.0, fx.get("intensity", 50) / 100.0))
        if fid == "mirror_h":
            _flush_lavfi()
            out_filters.append("hflip")
            continue
        if fid == "mirror_v":
            _flush_lavfi()
            out_filters.append("vflip")
            continue
        if fid == "pixelate":
            div = max(4, int(4 + val * 26))
            needs_yuv420p = True
            lavfi_parts.append(
                rf"scale=max(2\,trunc(iw/{div}/2)*2):max(2\,trunc(ih/{div}/2)*2):flags=neighbor,"
                rf"scale=iw*{div}:ih*{div}:flags=neighbor,setsar=1"
            )
        elif fid == "crt_tv":
            op = round(0.35 + val * 0.45, 2)
            px = max(2, int(val * 5))
            needs_yuv420p = True
            lavfi_parts.append(f"rgbashift=rh={px}:bh=-{px},drawgrid=w=0:h=4:t=2:c=black@{op},vignette=PI/3.2,eq=contrast=1.22:saturation=1.22")
        elif fid == "vhs_scanlines":
            op = round(0.25 + val * 0.45, 2)
            needs_yuv420p = True
            lavfi_parts.append(f"drawgrid=w=0:h=4:t=1:c=black@{op},eq=contrast=1.12:saturation=0.85")
        elif fid == "bw":
            lavfi_parts.append("hue=s=0")
        elif fid == "sepia":
            lavfi_parts.append("colorchannelmixer=.393:.769:.189:0:.349:.686:.168:0:.272:.534:.131")
        elif fid == "invert_colors":
            lavfi_parts.append("negate")
        elif fid == "noir_contrast":
            lavfi_parts.append(f"hue=s=0,eq=contrast={1.3 + val*0.6:.2f}:brightness=-0.06")
        elif fid == "gaussian_blur":
            needs_yuv420p = True
            lavfi_parts.append(f"gblur=sigma={max(1, int(val*12))}")
        elif fid == "dir_blur":
            needs_yuv420p = True
            lavfi_parts.append(f"avgblur=sizeX={max(2, int(round(val*24)))}:sizeY=1")
        elif fid == "motion_blur":
            needs_yuv420p = True
            lavfi_parts.append(f"avgblur=sizeX={max(2, int(round(val*18)))}:sizeY=1")
        elif fid == "sharpen":
            needs_yuv420p = True
            lavfi_parts.append(f"unsharp=5:5:{0.5 + val*1.5:.2f}:5:5:0.0")
        elif fid == "rgb_split":
            px = max(2, int(val * 12))
            needs_yuv420p = True
            lavfi_parts.append(f"rgbashift=rh={px}:bh=-{px}")
        elif fid == "film_grain":
            needs_yuv420p = True
            lavfi_parts.append(f"noise=alls={max(6, int(val*28))}:allf=t+u")
        elif fid == "fisheye":
            k = round(0.15 + val * 0.45, 2)
            needs_yuv420p = True
            lavfi_parts.append(f"lenscorrection=k1={k}:k2={k*0.5:.2f}")
        elif fid == "pinch_bulge":
            k = round(-0.15 - val * 0.40, 2)
            needs_yuv420p = True
            lavfi_parts.append(f"lenscorrection=k1={k}:k2=0")
        elif fid in MPV_NATIVE_FX_IDS:
            ff = fx_to_ffmpeg(fx)
            if ff:
                lavfi_parts.append(ff)

    _flush_lavfi()
    return ",".join(out_filters)
