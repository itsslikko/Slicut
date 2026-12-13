# slicut/gpu_compositor.py
"""Headless ModernGL + GLSL 330 GPU Shader Compositor for SliCut (Phase 1).

Replaces the slow per-frame CPU NumPy/QPainter pixel pipeline with GPU fragment
shaders on headless EGL (Fedora/Intel/AMD/NVIDIA) while maintaining 100% parity
with UnifiedCompositor and automatic fallback to CPU if OpenGL/EGL is unavailable.

Coordinate Convention (Zero-Flip Top-Down):
  - Raw RGBA8888 frames (row 0 = top) are uploaded directly to GL textures (v=0 is top).
  - Screen coordinates (0..w, 0..h, Y-down) map to NDC (-1..+1, -1..+1), so FBO row 0
    is the top row of the output image.
  - Reading back FBO bytes produces top-down RGBA8888 directly for FFmpeg / QImage
    with zero vertical flips.
"""
from __future__ import annotations

import math
from collections import OrderedDict
from pathlib import Path

from PySide6.QtCore import Qt, QPointF, QRectF
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen

from compositor import (
    UnifiedCompositor,
    _render_vector_clip_to_qimage,
    _vector_clip_cache_key,
    compute_fit_rect,
    eval_fx_param,
    has_active_grading,
    remove_background_qimage,
    shape_base_size,
)
from logger import get_logger
from motion_graphics import draw_motion_graphic
from transitions_library import TRANSITION_BY_NAME
from ui.rigging import draw_puppet_character

try:
    import numpy as np
    NUMPY_AVAILABLE = True
except Exception:
    np = None
    NUMPY_AVAILABLE = False

try:
    import moderngl
    MODERNGL_AVAILABLE = True
except Exception:
    moderngl = None
    MODERNGL_AVAILABLE = False

_log = get_logger("slicut.gpu_compositor")


# ---------------------------------------------------------------------------
# Shared Fullscreen & Transform Vertex Shaders (GLSL 330 Core)
# ---------------------------------------------------------------------------

_VS_FULLSCREEN = """
#version 330 core
in vec2 in_pos;
in vec2 in_uv;
out vec2 v_uv;
void main() {
    gl_Position = vec4(in_pos, 0.0, 1.0);
    v_uv = in_uv;
}
"""

# Draws a textured quad placed on the stage with center, half-size, rotation, scale, mirror & crop.
# Coordinates are in stage pixels (0..u_stage.x, 0..u_stage.y, Y-down).
_VS_STAGE_QUAD = """
#version 330 core
in vec2 in_pos;   // [-1, +1] unit quad
in vec2 in_uv;    // [0, 1]
uniform vec2 u_stage;      // (stage_w, stage_h)
uniform vec2 u_center;     // (cx, cy) in stage pixels
uniform vec2 u_half_size;  // (bw/2, bh/2) before scale
uniform vec2 u_scale;      // (sx, sy), negative flips axis (mirror)
uniform float u_rot_rad;   // clockwise rotation in radians
uniform vec4 u_crop;       // (left, right, top, bottom) normalized [0..0.45]
out vec2 v_uv;
out vec2 v_stage_uv;

void main() {
    vec2 local = in_pos * u_half_size * u_scale;
    float c = cos(u_rot_rad);
    float s = sin(u_rot_rad);
    vec2 rot_p = vec2(local.x * c - local.y * s, local.x * s + local.y * c);
    vec2 px = u_center + rot_p;
    vec2 ndc = (px / u_stage) * 2.0 - 1.0;
    gl_Position = vec4(ndc, 0.0, 1.0);
    v_stage_uv = px / u_stage;

    float u0 = u_crop.x;
    float u1 = 1.0 - u_crop.y;
    float v0 = u_crop.z;
    float v1 = 1.0 - u_crop.w;
    v_uv = vec2(mix(u0, u1, in_uv.x), mix(v0, v1, in_uv.y));
}
"""


# ---------------------------------------------------------------------------
# Fragment Shaders (GLSL 330 Core)
# ---------------------------------------------------------------------------

_FS_PASSTHROUGH = """
#version 330 core
uniform sampler2D u_tex;
in vec2 v_uv;
out vec4 f_color;
void main() {
    f_color = texture(u_tex, v_uv);
}
"""

# Exact port of chroma_key.py (YUV & RGB modes, similarity, blend, spill, invert)
_FS_CHROMA_KEY = """
#version 330 core
uniform sampler2D u_tex;
uniform vec3 u_key_rgb;
uniform int u_mode_yuv;
uniform float u_sim;
uniform float u_blend;
uniform float u_spill;
uniform int u_invert;
in vec2 v_uv;
out vec4 f_color;

void main() {
    vec4 col = texture(u_tex, v_uv);
    float r = col.r, g = col.g, b = col.b;
    float kr = u_key_rgb.r, kg = u_key_rgb.g, kb = u_key_rgb.b;

    float dist;
    if (u_mode_yuv == 1) {
        float u  = -0.168736 * r  - 0.331264 * g  + 0.500000 * b;
        float v  =  0.500000 * r  - 0.418688 * g  - 0.081312 * b;
        float ku = -0.168736 * kr - 0.331264 * kg + 0.500000 * kb;
        float kv =  0.500000 * kr - 0.418688 * kg - 0.081312 * kb;
        float y  =  0.299 * r  + 0.587 * g  + 0.114 * b;
        float ky =  0.299 * kr + 0.587 * kg + 0.114 * kb;
        float chroma_dist = length(vec2(u - ku, v - kv)) * 1.45;
        float luma_w = (abs(ku) < 0.04 && abs(kv) < 0.04) ? 0.75 : 0.18;
        float dy = luma_w * (y - ky);
        dist = sqrt(chroma_dist * chroma_dist + dy * dy);
    } else {
        dist = length(vec3(r - kr, g - kg, b - kb)) * 0.57735;
    }

    float matte;
    if (u_blend > 0.001) {
        matte = clamp((dist - u_sim) / u_blend, 0.0, 1.0);
    } else {
        matte = (dist >= u_sim) ? 1.0 : 0.0;
    }
    if (u_invert == 1) {
        matte = 1.0 - matte;
    }

    if (u_spill > 0.01 && u_invert == 0) {
        float edge_mask = clamp(1.0 - clamp((dist - u_sim) / max(0.18, u_blend + 0.15), 0.0, 1.0), 0.0, 1.0) * u_spill;
        if (kg >= kr && kg >= kb && kg > 0.25) {
            g = g - max(0.0, g - max(r, b)) * edge_mask;
        } else if (kr >= kg && kr >= kb && kr > 0.25) {
            r = r - max(0.0, r - max(g, b)) * edge_mask;
        } else if (kb >= kr && kb >= kg && kb > 0.25) {
            b = b - max(0.0, b - max(r, g)) * edge_mask;
        }
    }

    f_color = vec4(clamp(vec3(r, g, b), 0.0, 1.0), clamp(col.a * matte, 0.0, 1.0));
}
"""

# Exact port of grade_qimage() + optional hardware 3D LUT texture lookup
_FS_COLOR_GRADE = """
#version 330 core
uniform sampler2D u_tex;
uniform sampler3D u_lut;
uniform int u_use_lut;
uniform float u_lut_intensity;
uniform float u_exposure;     // [-100..100]
uniform float u_contrast;     // [-100..100]
uniform float u_saturation;   // [-100..100]
uniform float u_temperature;  // [-100..100]
uniform float u_gamma;        // [-100..100]
in vec2 v_uv;
out vec4 f_color;

void main() {
    vec4 col = texture(u_tex, v_uv);
    vec3 rgb = col.rgb;

    if (u_use_lut == 1 && u_lut_intensity > 0.001) {
        vec3 lut_rgb = texture(u_lut, clamp(rgb, 0.0, 1.0)).rgb;
        rgb = mix(rgb, lut_rgb, u_lut_intensity);
    }
    if (abs(u_exposure) > 0.01) {
        rgb *= pow(2.0, u_exposure / 100.0);
    }
    if (abs(u_contrast) > 0.01) {
        rgb = (rgb - 0.5) * max(0.0, 1.0 + u_contrast / 100.0) + 0.5;
    }
    if (abs(u_saturation) > 0.01) {
        float lum = dot(rgb, vec3(0.2126, 0.7152, 0.0722));
        rgb = mix(vec3(lum), rgb, max(0.0, 1.0 + u_saturation / 100.0));
    }
    if (abs(u_temperature) > 0.01) {
        float shift = (u_temperature / 100.0) * 0.12;
        rgb.r += shift;
        rgb.b -= shift;
    }
    if (abs(u_gamma) > 0.01) {
        float g = max(0.2, 1.0 + u_gamma / 100.0);
        rgb = pow(clamp(rgb, 0.0, 1.0), vec3(1.0 / g));
    }

    f_color = vec4(clamp(rgb, 0.0, 1.0), col.a);
}
"""

# Separable 1D box blur (premultiplied-alpha safe, matches _np_box_blur_rgba / _np_horiz_blur_rgba)
_FS_BLUR_1D = """
#version 330 core
uniform sampler2D u_tex;
uniform vec2 u_texel_dir;  // (1/w, 0) for horizontal, (0, 1/h) for vertical
uniform int u_radius;      // clamped [1..36]
in vec2 v_uv;
out vec4 f_color;

void main() {
    int r = clamp(u_radius, 1, 36);
    vec4 acc = vec4(0.0);
    for (int i = -36; i <= 36; i++) {
        if (i < -r || i > r) continue;
        vec2 uv = clamp(v_uv + u_texel_dir * float(i), vec2(0.0), vec2(1.0));
        vec4 s = texture(u_tex, uv);
        acc += vec4(s.rgb * s.a, s.a);
    }
    float k = float(2 * r + 1);
    vec4 avg = acc / k;
    float out_a = clamp(avg.a, 0.0, 1.0);
    vec3 out_rgb = (out_a > 0.002) ? (avg.rgb / out_a) : vec3(0.0);
    f_color = vec4(clamp(out_rgb, 0.0, 1.0), out_a);
}
"""

# Combines original + blurred texture for glow/bloom/sharpen/tilt_shift
_FS_BLUR_COMBINE = """
#version 330 core
uniform sampler2D u_orig;
uniform sampler2D u_blur;
uniform int u_mode;   // 0=glow/bloom/hdr, 1=sharpen, 2=tilt_shift
uniform float u_val;  // [0..1]
in vec2 v_uv;
out vec4 f_color;

void main() {
    vec4 base = texture(u_orig, v_uv);
    vec4 blur = texture(u_blur, v_uv);
    vec3 rgb = base.rgb;
    if (u_mode == 0) {
        float mix_amt = 0.25 + u_val * 0.45;
        rgb = clamp(base.rgb * (1.0 + u_val * 0.18) + blur.rgb * mix_amt, 0.0, 1.0);
    } else if (u_mode == 1) {
        float amt = 0.4 + u_val * 1.4;
        rgb = clamp(base.rgb + (base.rgb - blur.rgb) * amt, 0.0, 1.0);
    } else if (u_mode == 2) {
        float yy = v_uv.y * 2.0 - 1.0;
        float band = clamp((abs(yy) - 0.25) / 0.55, 0.0, 1.0);
        rgb = mix(base.rgb, blur.rgb, band);
    }
    f_color = vec4(rgb, base.a);
}
"""

# Unified single-pass pixel FX shader covering all non-blur pixel FX in compositor.py
_FS_PIXEL_FX = """
#version 330 core
uniform sampler2D u_tex;
uniform int u_fx_id;
uniform float u_val;      // [0..1]
uniform float u_time;     // t_now
uniform float u_lt;       // local clip time
uniform vec2 u_size;      // (w, h)
in vec2 v_uv;
out vec4 f_color;

// Deterministic high-frequency hash for film_grain
float hash12(vec2 p) {
    vec3 p3 = fract(vec3(p.xyx) * 0.1031);
    p3 += dot(p3, p3.yzx + 33.33);
    return fract((p3.x + p3.y) * p3.z);
}

void main() {
    vec4 col = texture(u_tex, v_uv);
    vec3 rgb = col.rgb;
    float a = col.a;
    vec2 px = v_uv * u_size;
    float val = u_val;

    // 1: bw
    if (u_fx_id == 1) {
        float lum = dot(rgb, vec3(0.299, 0.587, 0.114));
        rgb = vec3(lum);
    }
    // 2: noir_contrast
    else if (u_fx_id == 2) {
        float lum = dot(rgb, vec3(0.299, 0.587, 0.114));
        float con = 1.3 + val * 0.8;
        lum = clamp((lum - 0.5) * con + 0.44, 0.0, 1.0);
        rgb = vec3(lum);
    }
    // 3: sepia
    else if (u_fx_id == 3) {
        vec3 sep = vec3(
            dot(rgb, vec3(0.393, 0.769, 0.189)),
            dot(rgb, vec3(0.349, 0.686, 0.168)),
            dot(rgb, vec3(0.272, 0.534, 0.131))
        );
        rgb = mix(rgb, clamp(sep, 0.0, 1.0), val);
    }
    // 4: vintage_90s
    else if (u_fx_id == 4) {
        float lum = dot(rgb, vec3(0.299, 0.587, 0.114));
        rgb = mix(vec3(lum), rgb, 1.0 - val * 0.35);
        rgb = (rgb - 0.5) * (1.0 + val * 0.22) + 0.5 + val * 0.04;
        rgb.r += val * 0.08;
        rgb.b -= val * 0.06;
    }
    // 5: cyber_neon
    else if (u_fx_id == 5) {
        float lum = dot(rgb, vec3(0.299, 0.587, 0.114));
        rgb = mix(vec3(lum), rgb, 1.2 + val * 0.7);
        rgb = (rgb - 0.5) * (1.1 + val * 0.35) + 0.5;
        rgb.r += val * 0.16;
    }
    // 6: warm_sunset / warm_sunbeam
    else if (u_fx_id == 6) {
        rgb.r += val * (42.0 / 255.0);
        rgb.g += val * (16.0 / 255.0);
        rgb.b -= val * (28.0 / 255.0);
    }
    // 7: cold_steel
    else if (u_fx_id == 7) {
        float lum = dot(rgb, vec3(0.299, 0.587, 0.114));
        rgb = mix(vec3(lum), rgb, max(0.15, 1.0 - val * 0.65));
        rgb.b += val * 0.09;
        rgb.r -= val * 0.05;
    }
    // 8: invert_colors
    else if (u_fx_id == 8) {
        rgb = 1.0 - rgb;
    }
    // 9: posterize
    else if (u_fx_id == 9) {
        float levels = max(2.0, floor(8.0 - val * 5.0 + 0.5));
        float step_v = 1.0 / (levels - 1.0);
        rgb = floor(rgb / step_v + 0.5) * step_v;
    }
    // 10: solarize
    else if (u_fx_id == 10) {
        float thresh = (220.0 - val * 130.0) / 255.0;
        rgb = vec3(
            rgb.r > thresh ? 1.0 - rgb.r : rgb.r,
            rgb.g > thresh ? 1.0 - rgb.g : rgb.g,
            rgb.b > thresh ? 1.0 - rgb.b : rgb.b
        );
    }
    // 11: rgb_split, 12: impact_rgb
    else if (u_fx_id == 11 || u_fx_id == 12) {
        float shift = max(2.0, floor(val * 16.0 + 0.5)) / u_size.x;
        float r_ch = texture(u_tex, vec2(fract(v_uv.x - shift), v_uv.y)).r;
        float b_ch = texture(u_tex, vec2(fract(v_uv.x + shift), v_uv.y)).b;
        rgb = vec3(r_ch, rgb.g, b_ch);
        if (u_fx_id == 12) {
            rgb = (rgb - 0.5) * (1.08 + val * 0.25) + 0.5;
        }
    }
    // 13: pixelate
    else if (u_fx_id == 13) {
        float blk = max(3.0, floor(3.0 + val * 26.0 + 0.5));
        vec2 grid = max(vec2(2.0), floor(u_size / blk));
        vec2 cell_sz = floor(u_size / grid);
        vec2 p_uv = (floor(v_uv * grid) * cell_sz + 0.5) / u_size;
        vec4 s = texture(u_tex, clamp(p_uv, vec2(0.0), vec2(1.0)));
        rgb = s.rgb;
        a = s.a;
    }
    // 14: vhs_scanlines
    else if (u_fx_id == 14) {
        float dark = 1.0 - (0.28 + val * 0.45);
        if (mod(floor(px.y), 4.0) < 2.0) {
            rgb *= dark;
        }
    }
    // 15: crt_tv
    else if (u_fx_id == 15) {
        float shift = max(1.0, floor(val * 4.0 + 0.5)) / u_size.x;
        rgb.r = texture(u_tex, vec2(fract(v_uv.x - shift), v_uv.y)).r;
        rgb.b = texture(u_tex, vec2(fract(v_uv.x + shift), v_uv.y)).b;
        float dark = 1.0 - (0.35 + val * 0.45);
        if (mod(floor(px.y), 4.0) < 2.0) {
            rgb *= dark;
        }
        vec2 c = v_uv * 2.0 - 1.0;
        float vig = clamp(1.0 - dot(c, c) * (0.25 + val * 0.35), 0.15, 1.0);
        rgb *= vig;
    }
    // 16: halftone
    else if (u_fx_id == 16) {
        vec2 cell = mod(floor(px), 8.0) - 4.0;
        if (dot(cell, cell) > (6.0 - val * 3.5)) {
            rgb *= (1.0 - (0.22 + val * 0.42));
        }
    }
    // 17: film_grain
    else if (u_fx_id == 17) {
        float seed = floor(u_time * 30.0) * 0.173;
        float n1 = hash12(floor(px) + vec2(seed, seed * 1.37));
        float n2 = hash12(floor(px) + vec2(seed * 2.11, seed * 0.71));
        // Exact unit-variance triangular noise (sqrt(6) ~= 2.4495) matching CPU normal std
        float g_noise = (n1 + n2 - 1.0) * ((8.0 + val * 28.0) / 255.0) * 2.4495;
        rgb += vec3(g_noise);
    }
    // 18: fisheye, 19: pinch_bulge
    else if (u_fx_id == 18 || u_fx_id == 19) {
        vec2 c = v_uv * 2.0 - 1.0;
        float r2 = dot(c, c);
        float factor;
        if (u_fx_id == 18) {
            float k1 = 0.22 + val * 0.85;
            float k2 = k1 * 0.35;
            factor = 1.0 + k1 * r2 + k2 * r2 * r2;
        } else {
            float k1 = -(0.28 + val * 0.92);
            factor = clamp(1.0 + k1 * 0.72 * exp(-r2 * 2.6), 0.22, 1.6);
        }
        vec2 suv = (c * factor) * 0.5 + 0.5;
        if (suv.x < 0.0 || suv.x > 1.0 || suv.y < 0.0 || suv.y > 1.0) {
            rgb = vec3(0.0);
            a = 0.0;
        } else {
            vec4 s = texture(u_tex, suv);
            rgb = s.rgb;
            a = s.a;
        }
    }
    // 20: wave_ripple
    else if (u_fx_id == 20) {
        float amp_uv = max(2.0 / u_size.x, val * 0.045);
        float freq = 10.0 + val * 14.0;
        float sx = clamp(v_uv.x + sin(v_uv.y * freq + u_time * 6.0) * amp_uv, 0.0, 1.0);
        vec4 s = texture(u_tex, vec2(sx, v_uv.y));
        rgb = s.rgb;
        a = s.a;
    }
    // 21: kaleidoscope
    else if (u_fx_id == 21) {
        vec2 kuv = vec2(
            v_uv.x < 0.5 ? v_uv.x : 1.0 - v_uv.x,
            v_uv.y < 0.5 ? v_uv.y : 1.0 - v_uv.y
        );
        vec4 s = texture(u_tex, kuv);
        rgb = s.rgb;
        a = s.a;
    }
    // 22: beat_flash
    else if (u_fx_id == 22) {
        float decay = max(0.0, 1.0 - mod(u_lt, 0.65) / 0.35);
        if (decay > 0.01) {
            rgb += vec3(decay * val * (185.0 / 255.0));
        }
    }
    // 23: strobe_flash
    else if (u_fx_id == 23) {
        if (mod(floor(u_time * 12.0), 2.0) < 0.5) {
            rgb += vec3(val * (165.0 / 255.0));
        }
    }
    // 24: vignette, 25: velocity_vignette
    else if (u_fx_id == 24 || u_fx_id == 25) {
        vec2 c = v_uv * 2.0 - 1.0;
        float r2 = dot(c, c);
        float vig = clamp(1.0 - max(0.0, r2 - 0.3) * (0.45 + val * 0.75), 0.05, 1.0);
        rgb *= vig;
        if (u_fx_id == 25) {
            rgb.r += (1.0 - vig) * val * (75.0 / 255.0);
        }
    }
    // 26: dual_rim_light
    else if (u_fx_id == 26) {
        float lg = max(0.0, 1.0 - v_uv.x * 3.0) * val * (115.0 / 255.0);
        float rg = max(0.0, (v_uv.x - 0.66) * 3.0) * val * (115.0 / 255.0);
        rgb.r += lg + rg;
        rgb.g += rg * 0.65;
    }
    // 27: fog_haze
    else if (u_fx_id == 27) {
        float mix_amt = val * 0.48;
        rgb = mix(rgb, vec3(185.0 / 255.0), mix_amt);
    }
    // 28: light_leak_red
    else if (u_fx_id == 28) {
        float leak = max(0.0, 1.0 - (v_uv.x * 0.8 + v_uv.y * 0.8)) * val * (165.0 / 255.0);
        rgb.r += leak;
        rgb.g += leak * 0.2;
    }
    // 29: lens_flare
    else if (u_fx_id == 29) {
        vec2 c = v_uv * 2.0 - 1.0;
        float cx_f = sin(u_time * 1.5) * 0.35;
        float flare = exp(-((c.x - cx_f) * (c.x - cx_f) * 5.0 + c.y * c.y * 18.0)) * val * (185.0 / 255.0);
        rgb += vec3(flare, flare * 0.88, flare * 0.45);
    }
    // 30: letterbox
    else if (u_fx_id == 30) {
        if (v_uv.y < 0.12 || v_uv.y > 0.88) {
            rgb = vec3(0.0);
        }
    }
    // 31: pillarbox
    else if (u_fx_id == 31) {
        if (v_uv.x < 0.12 || v_uv.x > 0.88) {
            rgb = vec3(0.0);
        }
    }
    // 32: drop_shadow (floating red border frame)
    else if (u_fx_id == 32) {
        float b = max(2.0, min(u_size.x, u_size.y) * 0.018);
        if (px.x < b || px.x > (u_size.x - b) || px.y < b || px.y > (u_size.y - b)) {
            rgb = vec3(229.0 / 255.0, 57.0 / 255.0, 53.0 / 255.0);
            a = 1.0;
        }
    }
    // 33: circle_mask
    else if (u_fx_id == 33) {
        vec2 c = v_uv * 2.0 - 1.0;
        float r = max(0.2, val);
        if (dot(c, c) > r * r) a = 0.0;
    }
    // 34: rounded_mask
    else if (u_fx_id == 34) {
        float rad = max(0.05, val * 0.45);
        vec2 c = abs(v_uv * 2.0 - 1.0);
        vec2 m = max(vec2(0.0), c - vec2(1.0 - rad));
        if (dot(m, m) > rad * rad) a = 0.0;
    }
    // 35: split_left
    else if (u_fx_id == 35) {
        if (v_uv.x >= 0.5) a = 0.0;
    }
    // 36: pixelize dissolve transition
    else if (u_fx_id == 36) {
        float f = max(8.0, floor(10.0 + val * 50.0));
        vec2 p_uv = (floor(v_uv * f) + 0.5) / f;
        vec4 s = texture(u_tex, p_uv);
        rgb = s.rgb;
        a = s.a;
    }

    f_color = vec4(clamp(rgb, 0.0, 1.0), clamp(a, 0.0, 1.0));
}
"""

# Custom grayscale luma-matte wipe transition
_FS_LUMA_WIPE = """
#version 330 core
uniform sampler2D u_tex;
uniform sampler2D u_luma;
uniform float u_tr_p;
uniform float u_feather;
in vec2 v_uv;
out vec4 f_color;

void main() {
    vec4 col = texture(u_tex, v_uv);
    float lmap = texture(u_luma, v_uv).r;
    float f = max(0.02, u_feather);
    float thresh = u_tr_p * (1.0 + f) - f;
    float matte = clamp((thresh + f - lmap) / f, 0.0, 1.0);
    f_color = vec4(col.rgb, col.a * matte);
}
"""

# Stage compositing shader: handles opacity, transition clipping masks, and all 7 blend modes
# Blend modes: 0=Normal, 1=Screen, 2=Add, 3=Multiply, 4=Overlay, 5=Darken, 6=Lighten
# Transition clip kinds:
#   0=None, 1=wipeleft, 2=wiperight, 3=wipeup, 4=wipedown,
#   5=wipetl, 6=wipetr, 7=wipebl, 8=wipebr, 9=horzopen, 10=vertopen,
#   11=circleopen, 12=rectcrop, 13=radial, 14=hlslice, 15=hrslice,
#   16=vuslice, 17=vdslice, 18=circleclose_inv
_FS_COMPOSITE_BLEND = """
#version 330 core
uniform sampler2D u_src;
uniform sampler2D u_dst;
uniform float u_opacity;
uniform int u_blend_mode;
uniform int u_tr_clip;
uniform float u_tr_p;
uniform vec2 u_stage;
in vec2 v_uv;
in vec2 v_stage_uv;
out vec4 f_color;

float overlay_ch(float b, float s) {
    return (b < 0.5) ? (2.0 * b * s) : (1.0 - 2.0 * (1.0 - b) * (1.0 - s));
}

bool passes_tr_clip(vec2 suv) {
    float p = u_tr_p;
    if (u_tr_clip == 0) return true;
    if (u_tr_clip == 1) return suv.x <= p;
    if (u_tr_clip == 2) return suv.x >= (1.0 - p);
    if (u_tr_clip == 3) return suv.y >= (1.0 - p);
    if (u_tr_clip == 4) return suv.y <= p;
    if (u_tr_clip == 5) return (suv.x <= p && suv.y <= p);
    if (u_tr_clip == 6) return (suv.x >= (1.0 - p) && suv.y <= p);
    if (u_tr_clip == 7) return (suv.x <= p && suv.y >= (1.0 - p));
    if (u_tr_clip == 8) return (suv.x >= (1.0 - p) && suv.y >= (1.0 - p));
    if (u_tr_clip == 9) return abs(suv.x - 0.5) <= (p * 0.5);
    if (u_tr_clip == 10) return abs(suv.y - 0.5) <= (p * 0.5);
    if (u_tr_clip == 11) {
        vec2 d = (suv - 0.5) * u_stage;
        float r = length(u_stage) * 0.6 * max(0.05, p);
        return length(d) <= r;
    }
    if (u_tr_clip == 12) return (abs(suv.x - 0.5) <= p * 0.5 && abs(suv.y - 0.5) <= p * 0.5);
    if (u_tr_clip == 13) {
        vec2 d = suv - 0.5;
        // Clockwise from 12 o'clock (top = -y)
        float ang = atan(d.x, -d.y); // [-pi..pi]
        if (ang < 0.0) ang += 6.283185307;
        return (ang / 6.283185307) <= p;
    }
    if (u_tr_clip == 14 || u_tr_clip == 15) {
        float bands = 6.0;
        float bi = floor(clamp(suv.y, 0.0, 0.9999) * bands);
        float pb = clamp(p * 1.4 - bi * 0.08, 0.0, 1.0);
        return (u_tr_clip == 14) ? (suv.x <= pb) : (suv.x >= (1.0 - pb));
    }
    if (u_tr_clip == 16 || u_tr_clip == 17) {
        float bands = 6.0;
        float bi = floor(clamp(suv.x, 0.0, 0.9999) * bands);
        float pb = clamp(p * 1.4 - bi * 0.08, 0.0, 1.0);
        return (u_tr_clip == 17) ? (suv.y <= pb) : (suv.y >= (1.0 - pb));
    }
    if (u_tr_clip == 18) {
        vec2 d = (suv - 0.5) * u_stage;
        float r = length(u_stage) * 0.6 * max(0.01, 1.0 - p);
        return length(d) <= r;
    }
    return true;
}

void main() {
    vec4 dst = texture(u_dst, v_stage_uv);
    if (v_uv.x < 0.0 || v_uv.x > 1.0 || v_uv.y < 0.0 || v_uv.y > 1.0 || !passes_tr_clip(v_stage_uv)) {
        f_color = dst;
        return;
    }
    vec4 src = texture(u_src, v_uv);
    float sa = clamp(src.a * u_opacity, 0.0, 1.0);
    if (sa <= 0.0005) {
        f_color = dst;
        return;
    }

    vec3 blended;
    if (u_blend_mode == 1) { // Screen
        blended = 1.0 - (1.0 - dst.rgb) * (1.0 - src.rgb);
    } else if (u_blend_mode == 2) { // Add (Plus)
        blended = min(vec3(1.0), dst.rgb + src.rgb);
    } else if (u_blend_mode == 3) { // Multiply
        blended = dst.rgb * src.rgb;
    } else if (u_blend_mode == 4) { // Overlay
        blended = vec3(
            overlay_ch(dst.r, src.r),
            overlay_ch(dst.g, src.g),
            overlay_ch(dst.b, src.b)
        );
    } else if (u_blend_mode == 5) { // Darken
        blended = min(dst.rgb, src.rgb);
    } else if (u_blend_mode == 6) { // Lighten
        blended = max(dst.rgb, src.rgb);
    } else { // Normal
        blended = src.rgb;
    }

    if (u_blend_mode == 2) {
        // Qt CompositionMode_Plus adds premultiplied colors directly
        float out_a = clamp(dst.a + sa, 0.0, 1.0);
        vec3 out_rgb = clamp(dst.rgb * dst.a + src.rgb * sa, 0.0, 1.0);
        f_color = vec4(out_a > 0.001 ? out_rgb / out_a : vec3(0.0), out_a);
        return;
    }

    float out_a = sa + dst.a * (1.0 - sa);
    vec3 out_rgb;
    if (out_a > 0.0005) {
        vec3 c_mix = mix(src.rgb, blended, dst.a);
        out_rgb = (c_mix * sa + dst.rgb * dst.a * (1.0 - sa)) / out_a;
    } else {
        out_rgb = vec3(0.0);
    }
    f_color = vec4(clamp(out_rgb, 0.0, 1.0), clamp(out_a, 0.0, 1.0));
}
"""

# Procedural 2D Light layer shader (exact parity with UnifiedCompositor._draw_light_layer)
_FS_LIGHT_LAYER = """
#version 330 core
uniform sampler2D u_dst;
uniform vec2 u_stage;
uniform vec2 u_light_pos;    // normalized [0..1]
uniform float u_radius_norm; // max(0.12, light_radius)
uniform vec3 u_light_rgb;
uniform float u_intensity;   // [0..100]
uniform int u_is_spotlight;
in vec2 v_uv;
out vec4 f_color;

void main() {
    vec4 dst = texture(u_dst, v_uv);
    vec2 px = v_uv * u_stage;
    vec2 lpx = u_light_pos * u_stage;
    float rad = max(u_stage.x, u_stage.y) * max(0.12, u_radius_norm);
    float t = clamp(length(px - lpx) / max(1.0, rad), 0.0, 1.0);

    float a0 = min(230.0, u_intensity * 2.3) / 255.0;
    float alpha;
    if (u_is_spotlight == 1) {
        float a_mid = min(180.0, u_intensity * 1.6) / 255.0;
        if (t <= 0.55) {
            alpha = mix(a0, a_mid, t / 0.55);
        } else {
            alpha = mix(a_mid, 0.0, (t - 0.55) / 0.45);
        }
    } else {
        alpha = mix(a0, 0.0, t);
    }

    float out_a = alpha + dst.a * (1.0 - alpha);
    vec3 out_rgb = (out_a > 0.0005) ? ((u_light_rgb * alpha + dst.rgb * dst.a * (1.0 - alpha)) / out_a) : vec3(0.0);
    f_color = vec4(clamp(out_rgb, 0.0, 1.0), clamp(out_a, 0.0, 1.0));
}
"""

# Fullscreen solid color overlay (for fadeblack / fadewhite / flashcut)
_FS_SOLID_OVERLAY = """
#version 330 core
uniform sampler2D u_dst;
uniform vec4 u_color;  // (r, g, b, alpha)
in vec2 v_uv;
out vec4 f_color;

void main() {
    vec4 dst = texture(u_dst, v_uv);
    float sa = clamp(u_color.a, 0.0, 1.0);
    float out_a = sa + dst.a * (1.0 - sa);
    vec3 out_rgb = (out_a > 0.0005) ? ((u_color.rgb * sa + dst.rgb * dst.a * (1.0 - sa)) / out_a) : vec3(0.0);
    f_color = vec4(clamp(out_rgb, 0.0, 1.0), clamp(out_a, 0.0, 1.0));
}
"""


# ---------------------------------------------------------------------------
# Shader ID Tables
# ---------------------------------------------------------------------------

_PIXEL_FX_ID_MAP = {
    "bw": 1,
    "noir_contrast": 2,
    "sepia": 3,
    "vintage_90s": 4,
    "cyber_neon": 5,
    "warm_sunset": 6,
    "warm_sunbeam": 6,
    "cold_steel": 7,
    "invert_colors": 8,
    "posterize": 9,
    "solarize": 10,
    "rgb_split": 11,
    "impact_rgb": 12,
    "pixelate": 13,
    "vhs_scanlines": 14,
    "crt_tv": 15,
    "halftone": 16,
    "film_grain": 17,
    "fisheye": 18,
    "pinch_bulge": 19,
    "wave_ripple": 20,
    "kaleidoscope": 21,
    "beat_flash": 22,
    "strobe_flash": 23,
    "vignette": 24,
    "velocity_vignette": 25,
    "dual_rim_light": 26,
    "fog_haze": 27,
    "light_leak_red": 28,
    "lens_flare": 29,
    "letterbox": 30,
    "pillarbox": 31,
    "drop_shadow": 32,
    "circle_mask": 33,
    "rounded_mask": 34,
    "split_left": 35,
}

_BLEND_MODE_MAP = {
    "Normal": 0,
    "Screen": 1,
    "Add": 2,
    "Multiply": 3,
    "Overlay": 4,
    "Darken": 5,
    "Lighten": 6,
}

_TR_CLIP_MAP = {
    "wipeleft": 1, "smoothleft": 1, "revealleft": 1,
    "wiperight": 2, "smoothright": 2, "revealright": 2,
    "wipeup": 3, "smoothup": 3, "revealup": 3,
    "wipedown": 4, "smoothdown": 4, "revealdown": 4,
    "wipetl": 5, "diagtl": 5,
    "wipetr": 6, "diagtr": 6,
    "wipebl": 7, "diagbl": 7,
    "wipebr": 8, "diagbr": 8,
    "horzopen": 9,
    "vertopen": 10,
    "circleopen": 11, "circlecrop": 11, "circleclose": 11,
    "rectcrop": 12,
    "radial": 13,
    "hlslice": 14,
    "hrslice": 15,
    "vuslice": 16,
    "vdslice": 17,
}


def _parse_cube_lut(lut_path: str) -> tuple[int, bytes] | None:
    """Parses a standard Adobe .cube 3D LUT file into (size, float32 RGB bytes) for glTexImage3D."""
    p = Path(lut_path)
    if not p.exists():
        return None
    size = 0
    rows: list[tuple[float, float, float]] = []
    try:
        with open(p, "r", encoding="utf-8", errors="ignore") as fh:
            for raw in fh:
                ln = raw.strip()
                if not ln or ln.startswith("#"):
                    continue
                if ln.upper().startswith("LUT_3D_SIZE"):
                    parts = ln.split()
                    if len(parts) >= 2:
                        size = int(parts[1])
                    continue
                if ln[0].isalpha():
                    continue
                parts = ln.split()
                if len(parts) >= 3:
                    rows.append((float(parts[0]), float(parts[1]), float(parts[2])))
    except Exception as exc:
        _log.warning("Failed to parse .cube LUT %s: %s", lut_path, exc)
        return None

    if size <= 1 or len(rows) != size * size * size:
        return None
    if not NUMPY_AVAILABLE:
        return None
    arr = np.asarray(rows, dtype=np.float32)
    # .cube standard stores R fastest, G middle, B slowest -> matches OpenGL 3D texture (x=R, y=G, z=B)
    return size, arr.tobytes()


def _qimage_to_rgba_bytes(img: QImage) -> tuple[int, int, bytes]:
    """Converts any QImage to tightly packed top-down RGBA8888 bytes."""
    rgba = img if img.format() == QImage.Format_RGBA8888 else img.convertToFormat(QImage.Format_RGBA8888)
    w, h = rgba.width(), rgba.height()
    row_b = w * 4
    if rgba.bytesPerLine() == row_b:
        raw = memoryview(rgba.constBits())[: w * h * 4].tobytes()
    else:
        raw = b"".join(memoryview(rgba.constScanLine(y))[:row_b].tobytes() for y in range(h))
    return w, h, raw


def _color_hex_to_rgb01(hex_str: str, default=(1.0, 1.0, 1.0)) -> tuple[float, float, float]:
    c = QColor(hex_str)
    if not c.isValid():
        return default
    return (c.red() / 255.0, c.green() / 255.0, c.blue() / 255.0)


def create_headless_gl_context():
    """Creates a standalone headless ModernGL context (prefers EGL on Linux, falls back to default)."""
    if not MODERNGL_AVAILABLE:
        return None
    for kwargs in ({"standalone": True, "backend": "egl"}, {"standalone": True}):
        try:
            ctx = moderngl.create_context(**kwargs)
            return ctx
        except Exception as exc:
            _log.debug("ModernGL context init (%s) failed: %s", kwargs, exc)
    return None


def probe_gpu_compositor() -> tuple[bool, str]:
    """Quickly checks whether headless ModernGL + GLSL 330 works on this machine."""
    if not MODERNGL_AVAILABLE:
        return False, "moderngl not installed"
    ctx = create_headless_gl_context()
    if ctx is None:
        return False, "could not create headless OpenGL/EGL context"
    try:
        info = f"{ctx.info.get('GL_RENDERER', 'GPU')} (OpenGL {ctx.version_code})"
        ctx.release()
        return True, info
    except Exception as exc:
        try:
            ctx.release()
        except Exception:
            pass
        return False, str(exc)


class _PingPongFBO:
    """Reusable pair of RGBA8 textures + FBOs for zero-allocation multi-pass shaders."""

    def __init__(self, ctx, w: int, h: int):
        self.ctx = ctx
        self.w = int(w)
        self.h = int(h)
        self.tex_a = ctx.texture((self.w, self.h), 4)
        self.tex_b = ctx.texture((self.w, self.h), 4)
        for t in (self.tex_a, self.tex_b):
            t.filter = (moderngl.LINEAR, moderngl.LINEAR)
            t.repeat_x = False
            t.repeat_y = False
        self.fbo_a = ctx.framebuffer(color_attachments=[self.tex_a])
        self.fbo_b = ctx.framebuffer(color_attachments=[self.tex_b])
        self._cur = 0

    @property
    def read_tex(self):
        return self.tex_a if self._cur == 0 else self.tex_b

    @property
    def read_fbo(self):
        return self.fbo_a if self._cur == 0 else self.fbo_b

    @property
    def write_fbo(self):
        return self.fbo_b if self._cur == 0 else self.fbo_a

    def swap(self):
        self._cur = 1 - self._cur

    def clear(self, r=0.0, g=0.0, b=0.0, a=1.0):
        self._cur = 0
        self.fbo_a.use()
        self.ctx.clear(r, g, b, a)
        self.fbo_b.use()
        self.ctx.clear(r, g, b, a)

    def release(self):
        for obj in (self.fbo_a, self.fbo_b, self.tex_a, self.tex_b):
            try:
                obj.release()
            except Exception:
                pass


class GpuCompositor:
    """Headless ModernGL + GLSL 330 GPU Compositor for SliCut Export (and optional Preview).

    Thread Safety:
      OpenGL contexts are thread-affine. Always instantiate and release GpuCompositor
      inside the same thread (e.g. CompositorExportWorker.run()).
    """

    MAX_STATIC_TEX_CACHE = 48
    MAX_CLIP_FBO_CACHE = 6

    def __init__(
        self,
        settings_mgr_or_dict,
        width: int,
        height: int,
        color_values: dict | None = None,
        apply_to_all: bool = True,
        proxy_resolver=None,
        is_preview: bool = False,
        interactive_fast: bool = False,
    ):
        self.width = max(2, int(width))
        self.height = max(2, int(height))
        self.settings_data = (
            settings_mgr_or_dict.data
            if hasattr(settings_mgr_or_dict, "data")
            else dict(settings_mgr_or_dict)
        )
        self.color_values = dict(color_values or {})
        self.apply_to_all = bool(apply_to_all)
        self.proxy_resolver = proxy_resolver
        self.is_preview = bool(is_preview)
        self.interactive_fast = bool(interactive_fast)

        # Share timeline helpers (active_clips_at, eval_transform, joined transitions) with CPU compositor
        self._helper = UnifiedCompositor(
            self.settings_data,
            color_values=self.color_values,
            apply_to_all=self.apply_to_all,
            proxy_resolver=self.proxy_resolver,
            interactive_fast=self.interactive_fast,
        )

        self.ctx = create_headless_gl_context()
        if self.ctx is None:
            raise RuntimeError("Headless ModernGL/EGL context could not be created.")

        self.ctx.disable(moderngl.DEPTH_TEST)
        self.ctx.disable(moderngl.CULL_FACE)
        self.ctx.disable(moderngl.BLEND)  # Blending is done explicitly in _FS_COMPOSITE_BLEND

        self.renderer_name = str(self.ctx.info.get("GL_RENDERER", "GPU"))
        self._compile_programs()
        self._init_geometry()

        # Main stage ping-pong FBOs (output resolution)
        self._stage = _PingPongFBO(self.ctx, self.width, self.height)
        # Extra temp FBO for blur/glow original copy at stage resolution
        self._aux_stage_tex = self.ctx.texture((self.width, self.height), 4)
        self._aux_stage_tex.filter = (moderngl.LINEAR, moderngl.LINEAR)
        self._aux_stage_fbo = self.ctx.framebuffer(color_attachments=[self._aux_stage_tex])

        # Reusable per-dimension clip ping-pong FBOs (LRU capped to keep VRAM flat)
        self._clip_fbos: OrderedDict[tuple[int, int], tuple[_PingPongFBO, object, object]] = OrderedDict()
        # Cached static textures (images, static text/shapes/markers/placeholders)
        self._static_tex_cache: OrderedDict[tuple, object] = OrderedDict()
        # Reusable streaming video upload textures keyed by (w, h)
        self._upload_tex_pool: OrderedDict[tuple[int, int], object] = OrderedDict()
        # 3D LUT texture cache keyed by lut_path
        self._lut_cache: dict[str, object] = {}
        # Luma wipe texture cache keyed by map_path
        self._luma_tex_cache: dict[str, object] = {}

        # Dummy 1x1x1 3D texture so sampler3D is always bound cleanly
        self._dummy_lut = self.ctx.texture3d((1, 1, 1), 3, data=b"\x00\x00\x00", dtype="f1")

        # Reusable readback buffer (PBO)
        self._readback_pbo = self.ctx.buffer(reserve=self.width * self.height * 4)

    def update_state(
        self,
        color_values: dict | None = None,
        apply_to_all: bool = True,
        interactive_fast: bool = False,
    ):
        """Updates per-frame preview state without recreating the OpenGL context or shaders."""
        self.color_values = dict(color_values or {})
        self.apply_to_all = bool(apply_to_all)
        self.interactive_fast = bool(interactive_fast)
        self._helper.color_values = self.color_values
        self._helper.apply_to_all = self.apply_to_all
        self._helper.interactive_fast = self.interactive_fast

    def resize(self, width: int, height: int):
        """Reallocates stage FBOs & readback PBO when preview viewport size or quality changes."""
        nw = max(2, int(width))
        nh = max(2, int(height))
        if nw == self.width and nh == self.height:
            return
        self.width = nw
        self.height = nh
        for obj in (self._stage, self._aux_stage_fbo, self._aux_stage_tex, self._readback_pbo):
            try:
                obj.release()
            except Exception:
                pass
        self._stage = _PingPongFBO(self.ctx, self.width, self.height)
        self._aux_stage_tex = self.ctx.texture((self.width, self.height), 4)
        self._aux_stage_tex.filter = (moderngl.LINEAR, moderngl.LINEAR)
        self._aux_stage_fbo = self.ctx.framebuffer(color_attachments=[self._aux_stage_tex])
        self._readback_pbo = self.ctx.buffer(reserve=self.width * self.height * 4)

    def _compile_programs(self):
        c = self.ctx
        self._prog_pass = c.program(vertex_shader=_VS_FULLSCREEN, fragment_shader=_FS_PASSTHROUGH)
        self._prog_chroma = c.program(vertex_shader=_VS_FULLSCREEN, fragment_shader=_FS_CHROMA_KEY)
        self._prog_grade = c.program(vertex_shader=_VS_FULLSCREEN, fragment_shader=_FS_COLOR_GRADE)
        self._prog_blur1d = c.program(vertex_shader=_VS_FULLSCREEN, fragment_shader=_FS_BLUR_1D)
        self._prog_blur_comb = c.program(vertex_shader=_VS_FULLSCREEN, fragment_shader=_FS_BLUR_COMBINE)
        self._prog_fx = c.program(vertex_shader=_VS_FULLSCREEN, fragment_shader=_FS_PIXEL_FX)
        self._prog_luma = c.program(vertex_shader=_VS_FULLSCREEN, fragment_shader=_FS_LUMA_WIPE)
        self._prog_blend = c.program(vertex_shader=_VS_STAGE_QUAD, fragment_shader=_FS_COMPOSITE_BLEND)
        self._prog_light = c.program(vertex_shader=_VS_FULLSCREEN, fragment_shader=_FS_LIGHT_LAYER)
        self._prog_solid = c.program(vertex_shader=_VS_FULLSCREEN, fragment_shader=_FS_SOLID_OVERLAY)

    def _init_geometry(self):
        # Fullscreen quad: (x, y, u, v) where (-1,-1) has uv=(0,0) [TOP-LEFT in top-down convention]
        quad_data = np.array(
            [
                -1.0, -1.0, 0.0, 0.0,
                 1.0, -1.0, 1.0, 0.0,
                -1.0,  1.0, 0.0, 1.0,
                 1.0,  1.0, 1.0, 1.0,
            ],
            dtype=np.float32,
        )
        self._vbo = self.ctx.buffer(quad_data.tobytes())
        fmt = "2f 2f"
        attrs = ("in_pos", "in_uv")
        self._vao_pass = self.ctx.vertex_array(self._prog_pass, [(self._vbo, fmt, *attrs)])
        self._vao_chroma = self.ctx.vertex_array(self._prog_chroma, [(self._vbo, fmt, *attrs)])
        self._vao_grade = self.ctx.vertex_array(self._prog_grade, [(self._vbo, fmt, *attrs)])
        self._vao_blur1d = self.ctx.vertex_array(self._prog_blur1d, [(self._vbo, fmt, *attrs)])
        self._vao_blur_comb = self.ctx.vertex_array(self._prog_blur_comb, [(self._vbo, fmt, *attrs)])
        self._vao_fx = self.ctx.vertex_array(self._prog_fx, [(self._vbo, fmt, *attrs)])
        self._vao_luma = self.ctx.vertex_array(self._prog_luma, [(self._vbo, fmt, *attrs)])
        self._vao_blend = self.ctx.vertex_array(self._prog_blend, [(self._vbo, fmt, *attrs)])
        self._vao_light = self.ctx.vertex_array(self._prog_light, [(self._vbo, fmt, *attrs)])
        self._vao_solid = self.ctx.vertex_array(self._prog_solid, [(self._vbo, fmt, *attrs)])

    def _get_clip_fbo_bundle(self, w: int, h: int):
        key = (int(w), int(h))
        bundle = self._clip_fbos.get(key)
        if bundle is not None:
            self._clip_fbos.move_to_end(key)
            return bundle
        pp = _PingPongFBO(self.ctx, w, h)
        aux_tex = self.ctx.texture((w, h), 4)
        aux_tex.filter = (moderngl.LINEAR, moderngl.LINEAR)
        aux_tex.repeat_x = False
        aux_tex.repeat_y = False
        aux_fbo = self.ctx.framebuffer(color_attachments=[aux_tex])
        bundle = (pp, aux_tex, aux_fbo)
        self._clip_fbos[key] = bundle
        while len(self._clip_fbos) > self.MAX_CLIP_FBO_CACHE:
            _, old = self._clip_fbos.popitem(last=False)
            old[0].release()
            try:
                old[2].release()
                old[1].release()
            except Exception:
                pass
        return bundle

    def _upload_rgba_bytes(self, w: int, h: int, raw: bytes):
        key = (int(w), int(h))
        tex = self._upload_tex_pool.get(key)
        if tex is None:
            tex = self.ctx.texture((w, h), 4)
            tex.filter = (moderngl.LINEAR, moderngl.LINEAR)
            tex.repeat_x = False
            tex.repeat_y = False
            self._upload_tex_pool[key] = tex
            while len(self._upload_tex_pool) > 8:
                _, old_t = self._upload_tex_pool.popitem(last=False)
                old_t.release()
        else:
            self._upload_tex_pool.move_to_end(key)
        tex.write(raw)
        return tex

    def _get_or_create_static_tex(self, cache_key: tuple, qimg_factory):
        tex = self._static_tex_cache.get(cache_key)
        if tex is not None:
            self._static_tex_cache.move_to_end(cache_key)
            return tex
        img = qimg_factory()
        if img is None or img.isNull():
            return None
        w, h, raw = _qimage_to_rgba_bytes(img)
        tex = self.ctx.texture((w, h), 4, data=raw)
        tex.filter = (moderngl.LINEAR, moderngl.LINEAR)
        tex.repeat_x = False
        tex.repeat_y = False
        self._static_tex_cache[cache_key] = tex
        while len(self._static_tex_cache) > self.MAX_STATIC_TEX_CACHE:
            _, old_t = self._static_tex_cache.popitem(last=False)
            old_t.release()
        return tex

    def _get_lut_texture(self, lut_path: str):
        if not lut_path:
            return None
        if lut_path in self._lut_cache:
            return self._lut_cache[lut_path]
        parsed = _parse_cube_lut(lut_path)
        if parsed is None:
            self._lut_cache[lut_path] = None
            return None
        size, data_bytes = parsed
        tex3d = self.ctx.texture3d((size, size, size), 3, data=data_bytes, dtype="f4")
        tex3d.filter = (moderngl.LINEAR, moderngl.LINEAR)
        tex3d.repeat_x = False
        tex3d.repeat_y = False
        tex3d.repeat_z = False
        self._lut_cache[lut_path] = tex3d
        return tex3d

    def _get_luma_texture(self, map_path: str):
        if not map_path:
            return None
        if map_path in self._luma_tex_cache:
            return self._luma_tex_cache[map_path]
        im = QImage(map_path)
        if im.isNull():
            self._luma_tex_cache[map_path] = None
            return None
        w, h, raw = _qimage_to_rgba_bytes(im)
        tex = self.ctx.texture((w, h), 4, data=raw)
        tex.filter = (moderngl.LINEAR, moderngl.LINEAR)
        tex.repeat_x = False
        tex.repeat_y = False
        self._luma_tex_cache[map_path] = tex
        return tex

    # ------------------------------------------------------------------
    # GPU Shader Passes
    # ------------------------------------------------------------------

    def _blit_copy(self, src_tex, dst_fbo):
        dst_fbo.use()
        self.ctx.viewport = (0, 0, dst_fbo.width, dst_fbo.height)
        src_tex.use(0)
        self._prog_pass["u_tex"].value = 0
        self._vao_pass.render(moderngl.TRIANGLE_STRIP)

    def _run_chroma_key_pass(self, pp: _PingPongFBO, cfg: dict):
        if not cfg or not cfg.get("enabled", True):
            return
        rgb = _color_hex_to_rgb01(str(cfg.get("color", "#00FF00")), (0.0, 1.0, 0.0))
        mode_yuv = 1 if str(cfg.get("mode", "yuv")) == "yuv" else 0
        sim = max(0.01, min(0.85, float(cfg.get("similarity", 0.28))))
        blend = max(0.0, min(0.50, float(cfg.get("blend", 0.10))))
        spill = max(0.0, min(1.0, float(cfg.get("spill", 0.35))))
        invert = 1 if bool(cfg.get("invert", False)) else 0

        pp.write_fbo.use()
        self.ctx.viewport = (0, 0, pp.w, pp.h)
        pp.read_tex.use(0)
        p = self._prog_chroma
        p["u_tex"].value = 0
        p["u_key_rgb"].value = rgb
        p["u_mode_yuv"].value = mode_yuv
        p["u_sim"].value = sim
        p["u_blend"].value = blend
        p["u_spill"].value = spill
        p["u_invert"].value = invert
        self._vao_chroma.render(moderngl.TRIANGLE_STRIP)
        pp.swap()

    def _run_color_grade_pass(self, pp: _PingPongFBO, values: dict):
        if not has_active_grading(values):
            return
        lut_path = str(values.get("lut_path", "") or "").strip()
        lut_int = max(0, min(100, int(values.get("lut_intensity", 100) or 0))) / 100.0
        lut_tex = self._get_lut_texture(lut_path) if (lut_path and lut_int > 0.001) else None

        pp.write_fbo.use()
        self.ctx.viewport = (0, 0, pp.w, pp.h)
        pp.read_tex.use(0)
        (lut_tex if lut_tex is not None else self._dummy_lut).use(1)

        p = self._prog_grade
        p["u_tex"].value = 0
        p["u_lut"].value = 1
        p["u_use_lut"].value = 1 if lut_tex is not None else 0
        p["u_lut_intensity"].value = float(lut_int)
        p["u_exposure"].value = float(max(-100, min(100, int(values.get("exposure", 0) or 0))))
        p["u_contrast"].value = float(max(-100, min(100, int(values.get("contrast", 0) or 0))))
        p["u_saturation"].value = float(max(-100, min(100, int(values.get("saturation", 0) or 0))))
        p["u_temperature"].value = float(max(-100, min(100, int(values.get("temperature", 0) or 0))))
        p["u_gamma"].value = float(max(-100, min(100, int(values.get("gamma", 0) or 0))))
        self._vao_grade.render(moderngl.TRIANGLE_STRIP)
        pp.swap()

    def _run_separable_blur(self, pp: _PingPongFBO, radius: int, horizontal_only: bool = False):
        r = max(1, min(36 if horizontal_only else 18, int(radius)))
        # Normalize texel step to stage resolution so oversized IMAGE textures keep full blur strength
        ref_w = float(min(pp.w, self.width))
        ref_h = float(min(pp.h, self.height))
        p = self._prog_blur1d
        # Horizontal pass
        pp.write_fbo.use()
        self.ctx.viewport = (0, 0, pp.w, pp.h)
        pp.read_tex.use(0)
        p["u_tex"].value = 0
        p["u_texel_dir"].value = (1.0 / max(1.0, ref_w), 0.0)
        p["u_radius"].value = r
        self._vao_blur1d.render(moderngl.TRIANGLE_STRIP)
        pp.swap()

        if not horizontal_only:
            # Vertical pass
            pp.write_fbo.use()
            self.ctx.viewport = (0, 0, pp.w, pp.h)
            pp.read_tex.use(0)
            p["u_tex"].value = 0
            p["u_texel_dir"].value = (0.0, 1.0 / max(1.0, ref_h))
            p["u_radius"].value = r
            self._vao_blur1d.render(moderngl.TRIANGLE_STRIP)
            pp.swap()

    def _run_pixel_fx_pass(self, pp: _PingPongFBO, fx_code: int, val: float, t_now: float, lt: float):
        pp.write_fbo.use()
        self.ctx.viewport = (0, 0, pp.w, pp.h)
        pp.read_tex.use(0)
        p = self._prog_fx
        p["u_tex"].value = 0
        p["u_fx_id"].value = int(fx_code)
        p["u_val"].value = float(val)
        p["u_time"].value = float(t_now)
        p["u_lt"].value = float(lt)
        p["u_size"].value = (float(min(pp.w, self.width)), float(min(pp.h, self.height)))
        self._vao_fx.render(moderngl.TRIANGLE_STRIP)
        pp.swap()

    def _apply_fx_stack_on_pp(
        self,
        pp: _PingPongFBO,
        aux_tex,
        aux_fbo,
        clip,
        t_now: float,
        tr_name: str = "None",
        tr_p: float = 1.0,
    ):
        """Runs chroma key, all video FX, pixelize dissolve, and luma wipes on GPU."""
        lt = max(0.0, t_now - getattr(clip, "start_sec", 0.0))

        # Legacy clip-level chroma key
        ck = getattr(clip, "chroma_key", None)
        if ck and ck.get("enabled", False):
            self._run_chroma_key_pass(pp, ck)

        for fx in getattr(clip, "fx_stack", []):
            if not fx.get("enabled", True):
                continue
            fid = fx.get("id", "")
            if fid == "chroma_green":
                self._run_chroma_key_pass(pp, fx)
                continue
            if fid == "chroma_black":
                sim = round(0.05 + (fx.get("intensity", 45) / 100.0) * 0.35, 2)
                self._run_chroma_key_pass(
                    pp,
                    {"enabled": True, "color": "#000000", "mode": "rgb", "similarity": sim, "blend": 0.08, "spill": 0.0},
                )
                continue
            if fid == "particle_rain":
                continue

            ev_int = eval_fx_param(clip, fx, "intensity", fx.get("intensity", 55), lt)
            val = max(0.0, min(1.0, ev_int / 100.0))
            if val <= 0.001 and fid not in ("bw", "invert_colors", "mirror_h", "mirror_v"):
                continue

            if fid in ("gaussian_blur", "radial_blur"):
                self._run_separable_blur(pp, max(1, int(round(val * 12))), horizontal_only=False)
            elif fid in ("dir_blur", "motion_blur"):
                rad = max(2, int(round(val * (24 if fid == "dir_blur" else 18))))
                self._run_separable_blur(pp, rad, horizontal_only=True)
            elif fid in ("dream_glow", "bloom_highlight", "hdr_glow", "sharpen", "tilt_shift"):
                # Save unblurred copy to aux_fbo, blur pp, then combine
                self._blit_copy(pp.read_tex, aux_fbo)
                if fid == "sharpen":
                    blur_r, mode = 1, 1
                elif fid == "tilt_shift":
                    blur_r, mode = max(2, int(round(val * 9))), 2
                else:
                    blur_r, mode = max(2, int(round(val * 8))), 0
                self._run_separable_blur(pp, blur_r, horizontal_only=False)

                pp.write_fbo.use()
                self.ctx.viewport = (0, 0, pp.w, pp.h)
                aux_tex.use(0)
                pp.read_tex.use(1)
                pc = self._prog_blur_comb
                pc["u_orig"].value = 0
                pc["u_blur"].value = 1
                pc["u_mode"].value = mode
                pc["u_val"].value = float(val)
                self._vao_blur_comb.render(moderngl.TRIANGLE_STRIP)
                pp.swap()
            elif fid in _PIXEL_FX_ID_MAP:
                self._run_pixel_fx_pass(pp, _PIXEL_FX_ID_MAP[fid], val, t_now, lt)

        # Transition-level pixel FX (Pixelize Dissolve & custom Luma-Matte Wipes)
        if tr_name == "Pixelize Dissolve" and tr_p < 0.99:
            self._run_pixel_fx_pass(pp, 36, tr_p, t_now, lt)
        elif tr_name != "None" and tr_p < 0.999:
            meta = TRANSITION_BY_NAME.get(tr_name, {})
            if meta.get("kind") == "luma_wipe":
                ltex = self._get_luma_texture(meta.get("luma_map", ""))
                if ltex is not None:
                    pp.write_fbo.use()
                    self.ctx.viewport = (0, 0, pp.w, pp.h)
                    pp.read_tex.use(0)
                    ltex.use(1)
                    pl = self._prog_luma
                    pl["u_tex"].value = 0
                    pl["u_luma"].value = 1
                    pl["u_tr_p"].value = float(tr_p)
                    pl["u_feather"].value = float(meta.get("feather", 0.12))
                    self._vao_luma.render(moderngl.TRIANGLE_STRIP)
                    pp.swap()

    def _composite_quad_onto_stage(
        self,
        src_tex,
        cx: float,
        cy: float,
        bw: float,
        bh: float,
        sx: float,
        sy: float,
        rot_deg: float,
        opacity: float,
        blend_name: str = "Normal",
        crop_vals: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0),
        tr_clip_code: int = 0,
        tr_p: float = 1.0,
    ):
        # Preserve underlying layers outside this clip's quad (VRAM-to-VRAM glBlitFramebuffer)
        self.ctx.copy_framebuffer(self._stage.write_fbo, self._stage.read_fbo)
        self._stage.write_fbo.use()
        self.ctx.viewport = (0, 0, self.width, self.height)
        src_tex.use(0)
        self._stage.read_tex.use(1)
        p = self._prog_blend
        p["u_src"].value = 0
        p["u_dst"].value = 1
        p["u_stage"].value = (float(self.width), float(self.height))
        p["u_center"].value = (float(cx), float(cy))
        p["u_half_size"].value = (float(bw) * 0.5, float(bh) * 0.5)
        p["u_scale"].value = (float(sx), float(sy))
        p["u_rot_rad"].value = math.radians(float(rot_deg))
        p["u_crop"].value = crop_vals
        p["u_opacity"].value = max(0.0, min(1.0, float(opacity)))
        p["u_blend_mode"].value = _BLEND_MODE_MAP.get(str(blend_name or "Normal"), 0)
        p["u_tr_clip"].value = int(tr_clip_code)
        p["u_tr_p"].value = float(tr_p)
        self._vao_blend.render(moderngl.TRIANGLE_STRIP)
        self._stage.swap()

    def _draw_solid_overlay(self, r: float, g: float, b: float, alpha: float):
        if alpha <= 0.001:
            return
        self._stage.write_fbo.use()
        self.ctx.viewport = (0, 0, self.width, self.height)
        self._stage.read_tex.use(0)
        p = self._prog_solid
        p["u_dst"].value = 0
        p["u_color"].value = (float(r), float(g), float(b), max(0.0, min(1.0, float(alpha))))
        self._vao_solid.render(moderngl.TRIANGLE_STRIP)
        self._stage.swap()

    def _draw_light_layer_gpu(self, clip):
        self._stage.write_fbo.use()
        self.ctx.viewport = (0, 0, self.width, self.height)
        self._stage.read_tex.use(0)
        p = self._prog_light
        p["u_dst"].value = 0
        p["u_stage"].value = (float(self.width), float(self.height))
        p["u_light_pos"].value = (float(getattr(clip, "light_x", 0.5)), float(getattr(clip, "light_y", 0.35)))
        p["u_radius_norm"].value = max(0.12, float(getattr(clip, "light_radius", 0.55)))
        p["u_light_rgb"].value = _color_hex_to_rgb01(str(getattr(clip, "light_color", "#FBBF24")), (1.0, 0.75, 0.14))
        p["u_intensity"].value = float(max(0, min(100, int(getattr(clip, "light_intensity", 75)))))
        p["u_is_spotlight"].value = 1 if getattr(clip, "light_style", "Point Glow") == "Spotlight" else 0
        self._vao_light.render(moderngl.TRIANGLE_STRIP)
        self._stage.swap()

    # ------------------------------------------------------------------
    # Clip Source Acquisition (Raw Bytes / Static Texture Cache / Qt Vector)
    # ------------------------------------------------------------------

    def _render_marker_qimage(self, clip) -> QImage:
        img = QImage(self.width, self.height, QImage.Format_RGBA8888)
        img.fill(Qt.transparent)
        strokes = getattr(clip, "strokes", [])
        if not strokes:
            return img
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing)
        scale_f = self.height / 540.0
        for st in strokes:
            pts = st.get("points", [])
            if len(pts) < 2:
                continue
            col = QColor(st.get("color", "#FF1E1E"))
            col.setAlphaF(max(0.05, min(1.0, float(st.get("alpha", 1.0)))))
            p.setPen(QPen(col, max(2.0, float(st.get("width", 6)) * scale_f), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.setBrush(Qt.NoBrush)
            path = QPainterPath()
            path.moveTo(QPointF(pts[0][0] * self.width, pts[0][1] * self.height))
            for pt in pts[1:]:
                path.lineTo(QPointF(pt[0] * self.width, pt[1] * self.height))
            p.drawPath(path)
        p.end()
        return img

    def _render_mograph_qimage(self, clip, lt: float) -> QImage:
        img = QImage(self.width, self.height, QImage.Format_RGBA8888)
        img.fill(Qt.transparent)
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing)
        draw_motion_graphic(p, QRectF(0, 0, self.width, self.height), clip, lt)
        p.end()
        return img

    def _acquire_clip_texture(self, clip, t_now: float, frame_provider=None, raw_frame_provider=None):
        """Returns (moderngl.Texture, src_w, src_h, already_cropped) for the clip at t_now."""
        mt = clip.media_type
        lt = max(0.0, t_now - clip.start_sec)

        if mt == "marker":
            if self.is_preview:
                strokes = getattr(clip, "strokes", []) or []
                m_sig = tuple(
                    (
                        st.get("color", ""),
                        int(st.get("width", 6)),
                        round(float(st.get("alpha", 1.0)), 2),
                        len(st.get("points", [])),
                        tuple(st["points"][-1]) if st.get("points") else (),
                    )
                    for st in strokes
                )
                m_key = ("marker", clip.clip_id, self.width, self.height, m_sig)
            else:
                m_key = ("marker", clip.clip_id, self.width, self.height)
            tex = self._get_or_create_static_tex(m_key, lambda: self._render_marker_qimage(clip))
            return (tex, self.width, self.height, True) if tex else (None, 0, 0, True)

        if mt == "mograph":
            img = self._render_mograph_qimage(clip, lt)
            w, h, raw = _qimage_to_rgba_bytes(img)
            return self._upload_rgba_bytes(w, h, raw), w, h, True

        if mt in ("shape", "placeholder"):
            v_key = (
                _vector_clip_cache_key(clip, self.width, self.height, 0.0)
                if self.is_preview
                else (mt, clip.clip_id, self.width, self.height)
            )
            tex = self._get_or_create_static_tex(
                v_key,
                lambda: _render_vector_clip_to_qimage(clip, self.width, self.height, local_t=0.0, is_export=(not self.is_preview)),
            )
            return (tex, tex.width, tex.height, True) if tex else (None, 0, 0, True)

        if mt == "text":
            anim = str(getattr(clip, "text_anim", "None") or "None")
            if anim == "None":
                t_key = (
                    _vector_clip_cache_key(clip, self.width, self.height, 0.0)
                    if self.is_preview
                    else ("text", clip.clip_id, self.width, self.height)
                )
                tex = self._get_or_create_static_tex(
                    t_key,
                    lambda: _render_vector_clip_to_qimage(clip, self.width, self.height, local_t=0.0, is_export=(not self.is_preview)),
                )
                return (tex, tex.width, tex.height, True) if tex else (None, 0, 0, True)
            img = _render_vector_clip_to_qimage(clip, self.width, self.height, local_t=lt, is_export=(not self.is_preview))
            w, h, raw = _qimage_to_rgba_bytes(img)
            return self._upload_rgba_bytes(w, h, raw), w, h, True

        if mt == "image":
            has_bg_rem = bool(getattr(clip, "bg_removed", False))
            bg_tol = int(getattr(clip, "bg_remove_tol", 32)) if has_bg_rem else 0
            has_bones = bool(getattr(clip, "bones", None))
            if not has_bones:
                def _load_img():
                    im = frame_provider(clip, 0.0) if frame_provider is not None else QImage(clip.filepath)
                    if im is not None and not im.isNull():
                        if self.is_preview and im.width() > max(self.width * 2, 1920):
                            im = im.scaledToWidth(max(self.width * 2, 1920), Qt.SmoothTransformation)
                        if has_bg_rem:
                            im = remove_background_qimage(
                                im, tol=bg_tol, cache_id=None, max_w=(min(720, self.width) if self.is_preview else 0)
                            )
                    return im
                img_key = ("img", clip.clip_id, clip.filepath, has_bg_rem, bg_tol)
                tex = self._get_or_create_static_tex(img_key, _load_img)
                return (tex, tex.width, tex.height, False) if tex else (None, 0, 0, False)

        # Video (or animated-bone image)
        spd = max(0.25, float(getattr(clip, "speed", 1.0)))
        rel_t = max(0.0, (t_now - clip.start_sec) * spd)
        is_pre_rev = bool(getattr(clip, "reversed_filepath", "") and clip.filepath == getattr(clip, "reversed_filepath", ""))
        src_time = max(0.0, clip.source_offset + clip.duration_sec * spd - rel_t) if (getattr(clip, "reversed", False) and not is_pre_rev) else (clip.source_offset + rel_t)

        # Fast zero-QImage path for raw video frames (used by Phase 2 exporter)
        if (
            mt == "video"
            and raw_frame_provider is not None
            and not getattr(clip, "bg_removed", False)
            and not getattr(clip, "bones", None)
        ):
            res = raw_frame_provider(clip, src_time)
            if res is not None:
                rw, rh, raw_bytes = res
                return self._upload_rgba_bytes(rw, rh, raw_bytes), rw, rh, False

        img = frame_provider(clip, src_time) if frame_provider is not None else self._helper._get_clip_source_image(
            clip, t_now, QRectF(0, 0, self.width, self.height), frame_provider=None, is_export=(not self.is_preview)
        )
        if img is None or img.isNull():
            return None, 0, 0, False

        if getattr(clip, "bg_removed", False):
            img = remove_background_qimage(img, tol=int(getattr(clip, "bg_remove_tol", 32)), cache_id=None, max_w=0)

        if getattr(clip, "bones", None):
            # Warp bone puppet via Qt into a fitted buffer, then upload to GPU for FX/blending
            bw, bh = compute_fit_rect(img.width(), img.height(), self.width, self.height)
            pw, ph = max(2, int(round(bw))), max(2, int(round(bh)))
            buf = QImage(pw, ph, QImage.Format_RGBA8888)
            buf.fill(Qt.transparent)
            p = QPainter(buf)
            p.setRenderHint(QPainter.Antialiasing)
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            draw_puppet_character(p, QRectF(0, 0, pw, ph), img, clip, lt, max_preview_w=0)
            p.end()
            w, h, raw = _qimage_to_rgba_bytes(buf)
            return self._upload_rgba_bytes(w, h, raw), w, h, True

        w, h, raw = _qimage_to_rgba_bytes(img)
        return self._upload_rgba_bytes(w, h, raw), w, h, False

    # ------------------------------------------------------------------
    # Transition Math & Motion FX
    # ------------------------------------------------------------------

    def _compute_transition_params(self, tr_name: str, tr_p: float, sc: float, op: float):
        """Returns (sc, op, dx, dy, flash_white, tr_clip_code)."""
        meta = TRANSITION_BY_NAME.get(tr_name)
        if not meta or tr_p >= 0.999:
            return sc, op, 0.0, 0.0, False, 0
        kind = meta["kind"]
        dx, dy = 0.0, 0.0
        flash_white = False
        tr_clip = _TR_CLIP_MAP.get(kind, 0)

        if kind in ("fade", "fadeblack", "fadegrays", "distance", "glowfade"):
            op *= tr_p
        elif kind in ("fadewhite", "flashcut"):
            op *= max(0.3, tr_p)
            flash_white = True
        elif kind in ("slideleft", "coverleft", "whipleft"):
            dx = self.width * ((1.0 - tr_p) ** 2 if "whip" in kind else (1.0 - tr_p))
        elif kind in ("slideright", "coverright", "whipright"):
            dx = -self.width * ((1.0 - tr_p) ** 2 if "whip" in kind else (1.0 - tr_p))
        elif kind in ("slideup", "coverup", "whipup"):
            dy = self.height * ((1.0 - tr_p) ** 2 if "whip" in kind else (1.0 - tr_p))
        elif kind in ("slidedown", "coverdown", "whipdown"):
            dy = -self.height * ((1.0 - tr_p) ** 2 if "whip" in kind else (1.0 - tr_p))
        elif kind in ("squeezeh", "squeezev"):
            sc *= max(0.15, tr_p)
        elif kind in ("zoomin", "zoomblur"):
            sc *= (0.3 + 0.7 * tr_p)
            op *= min(1.0, tr_p * 1.4)
            if kind == "zoomblur":
                flash_white = tr_p < 0.35
        elif kind == "zoomout":
            sc *= (1.6 - 0.6 * tr_p)
            op *= min(1.0, tr_p * 1.4)
        elif kind in ("glitch", "hblur"):
            dx += math.sin(tr_p * 60.0) * (1.0 - tr_p) * 38.0
            op *= min(1.0, 0.4 + tr_p * 0.6)
        return sc, op, dx, dy, flash_white, tr_clip

    def _draw_particle_rain_gpu(
        self, src_tex, src_w: int, src_h: int, clip, fx: dict, t_now: float,
        cx: float, cy: float, bw: float, bh: float, eff_op: float, blend_name: str,
        tr_clip_code: int, tr_p: float,
    ):
        """GPU-instanced particle rain / multiply copies (matches _draw_particle_rain_copies)."""
        lt = max(0.0, t_now - getattr(clip, "start_sec", 0.0))
        ev_int = eval_fx_param(clip, fx, "intensity", fx.get("intensity", 50), lt)
        val = max(0.0, min(1.0, ev_int / 100.0))
        count = max(2, int(round(eval_fx_param(clip, fx, "count", fx.get("count", max(6, round(8 + val * 44))), lt))))
        speed = max(0.1, float(eval_fx_param(clip, fx, "rain_speed", fx.get("rain_speed", 0.6 + val * 1.4), lt)))
        copy_scale = max(0.05, float(eval_fx_param(clip, fx, "copy_scale", fx.get("copy_scale", 0.30), lt)))
        pattern = str(fx.get("pattern", "Rain Down"))

        fit_w, fit_h = compute_fit_rect(src_w, src_h, bw, bh)
        pw = max(10.0, fit_w * copy_scale)
        ph = max(10.0, fit_h * copy_scale)
        box_x = cx - bw * 0.5
        box_y = cy - bh * 0.5

        if pattern == "Grid Tile":
            cols = max(2, int(round(math.sqrt(count * (bw / max(1.0, bh))))))
            rows = max(2, int(math.ceil(count / float(cols))))
            cw, ch = bw / cols, bh / rows
            for r in range(rows):
                for c in range(cols):
                    self._composite_quad_onto_stage(
                        src_tex, box_x + (c + 0.5) * cw, box_y + (r + 0.5) * ch,
                        pw, ph, 1.0, 1.0, 0.0, eff_op, blend_name, (0.0, 0.0, 0.0, 0.0), tr_clip_code, tr_p,
                    )
            return

        phi = 0.61803398875
        sway = min(28.0, bw * 0.08)
        for i in range(count):
            seed_x = (i * phi) % 1.0
            seed_y = (i * 0.38196601125) % 1.0
            seed_s = 0.72 + ((i * 0.754877666) % 0.52)
            phase = (seed_y + lt * speed * (0.28 + 0.18 * (i % 3))) % 1.0

            if pattern == "Float Up":
                px = box_x + seed_x * bw + math.sin(lt * 2.2 + i) * sway
                py = (box_y + bh) + ph * 0.45 - phase * (bh + ph)
            elif pattern == "Burst / Explode":
                ang = seed_x * math.pi * 2.0
                dist = phase * math.hypot(bw, bh) * 0.52
                px = cx + math.cos(ang) * dist
                py = cy + math.sin(ang) * dist
            else:  # Rain Down
                px = box_x + seed_x * bw + math.sin(lt * 2.4 + i * 1.3) * sway
                py = box_y - ph * 0.45 + phase * (bh + ph)

            rot = math.sin(lt * 2.0 + i * 0.9) * 28.0 + (lt * 45.0 if i % 2 == 0 else -lt * 35.0)
            self._composite_quad_onto_stage(
                src_tex, px, py, pw * seed_s, ph * seed_s, 1.0, 1.0, rot,
                eff_op, blend_name, (0.0, 0.0, 0.0, 0.0), tr_clip_code, tr_p,
            )

    def _draw_clip_gpu(
        self,
        clip,
        t_now: float,
        force_transition=None,
        frame_provider=None,
        raw_frame_provider=None,
        extra_dx: float = 0.0,
        extra_dy: float = 0.0,
        override_tr_clip: int | None = None,
        override_tr_p: float | None = None,
    ):
        if clip.media_type == "light":
            self._draw_light_layer_gpu(clip)
            return

        src_tex, src_w, src_h, already_cropped = self._acquire_clip_texture(
            clip, t_now, frame_provider=frame_provider, raw_frame_provider=raw_frame_provider
        )
        if src_tex is None or src_w <= 0 or src_h <= 0:
            return

        if clip.media_type in ("marker", "mograph"):
            self._composite_quad_onto_stage(
                src_tex, self.width * 0.5, self.height * 0.5,
                float(self.width), float(self.height), 1.0, 1.0, 0.0, 1.0, "Normal",
            )
            return

        lt = max(0.0, t_now - clip.start_sec)
        x_norm, y_norm, sc, sc_x, sc_y, rot, op = self._helper.eval_transform(clip, t_now)
        tr_name, tr_p = force_transition if force_transition is not None else self._helper.transition_progress(clip, t_now)

        shake_x, shake_y = 0.0, 0.0
        rain_fx_list = []
        mirror_h, mirror_v = False, False
        has_gpu_fx = bool((getattr(clip, "chroma_key", None) or {}).get("enabled", False))
        for fx in getattr(clip, "fx_stack", []):
            if not fx.get("enabled", True):
                continue
            fid = fx.get("id", "")
            amp = eval_fx_param(clip, fx, "intensity", fx.get("intensity", 50), lt)
            if fid == "camera_shake":
                shake_x += math.sin(t_now * 28.0) * amp * 0.14
                shake_y += math.cos(t_now * 33.0) * amp * 0.14
            elif fid in ("impact_shake", "impact_rgb"):
                shake_x += math.sin(t_now * 62.0) * amp * 0.28
                shake_y += math.cos(t_now * 57.0) * amp * 0.24
                if fid == "impact_rgb":
                    has_gpu_fx = True
            elif fid == "slow_zoom":
                sc *= (1.0 + lt * amp * 0.002)
            elif fid == "slow_zoom_out":
                sc *= max(0.4, 1.35 - lt * amp * 0.002)
            elif fid == "pan_left":
                shake_x -= lt * amp * 0.4
            elif fid == "pan_right":
                shake_x += lt * amp * 0.4
            elif fid == "orbit_drift":
                shake_x += math.sin(t_now * 1.8) * amp * 0.35
                shake_y += math.cos(t_now * 1.8) * amp * 0.25
            elif fid == "heartbeat_pulse":
                sc *= (1.0 + abs(math.sin(t_now * 5.2)) * (amp * 0.0025))
            elif fid == "rotate_spin":
                rot += lt * amp * 1.8
            elif fid == "glitch_slices":
                shake_x += math.sin(t_now * 90.0) * amp * 0.22
            elif fid == "particle_rain":
                rain_fx_list.append(fx)
            elif fid == "mirror_h":
                mirror_h = not mirror_h
            elif fid == "mirror_v":
                mirror_v = not mirror_v
            else:
                has_gpu_fx = True

        has_clip_grade = (not self.apply_to_all) and clip.media_type in ("video", "image") and has_active_grading(getattr(clip, "color_grading", None))
        tr_meta = TRANSITION_BY_NAME.get(tr_name, {})
        has_tr_fx = (tr_name == "Pixelize Dissolve" and tr_p < 0.99) or (tr_meta.get("kind") == "luma_wipe" and tr_p < 0.999)

        # Run per-clip FX + grading on clip ping-pong FBO only when needed
        active_tex = src_tex
        if has_gpu_fx or has_clip_grade or has_tr_fx:
            pp, aux_tex, aux_fbo = self._get_clip_fbo_bundle(src_w, src_h)
            pp._cur = 0
            self._blit_copy(src_tex, pp.fbo_a)
            if has_gpu_fx or has_tr_fx:
                self._apply_fx_stack_on_pp(pp, aux_tex, aux_fbo, clip, t_now, tr_name=tr_name, tr_p=tr_p)
            if has_clip_grade:
                self._run_color_grade_pass(pp, getattr(clip, "color_grading", {}) or {})
            active_tex = pp.read_tex

        sc, eff_op, tdx, tdy, flash_white, tr_clip_code = self._compute_transition_params(
            tr_name, tr_p, sc, max(0.0, min(1.0, op / 100.0))
        )
        if override_tr_clip is not None:
            tr_clip_code = override_tr_clip
        eff_tr_p = override_tr_p if override_tr_p is not None else tr_p

        if already_cropped or clip.media_type not in ("video", "image"):
            crop_vals = (0.0, 0.0, 0.0, 0.0)
            eff_w, eff_h = float(src_w), float(src_h)
        else:
            cl = max(0.0, min(0.45, float(getattr(clip, "crop_left", 0.0))))
            cr = max(0.0, min(0.45, float(getattr(clip, "crop_right", 0.0))))
            ct = max(0.0, min(0.45, float(getattr(clip, "crop_top", 0.0))))
            cb = max(0.0, min(0.45, float(getattr(clip, "crop_bottom", 0.0))))
            crop_vals = (cl, cr, ct, cb)
            eff_w = max(2.0, src_w * (1.0 - cl - cr))
            eff_h = max(2.0, src_h * (1.0 - ct - cb))

        if clip.media_type in ("video", "image"):
            bw, bh = compute_fit_rect(eff_w, eff_h, self.width, self.height)
        elif clip.media_type == "shape":
            bw, bh = shape_base_size(self.width, self.height, clip)
        else:
            bw, bh = float(self.width), float(self.height)

        cx = self.width * x_norm + tdx + shake_x + extra_dx
        cy = self.height * y_norm + tdy + shake_y + extra_dy
        sx = sc * sc_x * (-1.0 if mirror_h else 1.0)
        sy = sc * sc_y * (-1.0 if mirror_v else 1.0)
        blend_name = str(getattr(clip, "blend_mode", "Normal") or "Normal")

        if rain_fx_list:
            for rfx in rain_fx_list:
                self._draw_particle_rain_gpu(
                    active_tex, int(eff_w), int(eff_h), clip, rfx, t_now,
                    cx, cy, bw * abs(sx), bh * abs(sy), eff_op, blend_name, tr_clip_code, eff_tr_p,
                )
        else:
            self._composite_quad_onto_stage(
                active_tex, cx, cy, bw, bh, sx, sy, rot, eff_op, blend_name, crop_vals, tr_clip_code, eff_tr_p,
            )

        if flash_white and tr_p < 0.95:
            self._draw_solid_overlay(1.0, 1.0, 1.0, (1.0 - tr_p) * (210.0 / 255.0))

    def _draw_joined_transition_gpu(
        self, ca, cb, tr_name: str, tr_p: float, t_now: float, frame_provider=None, raw_frame_provider=None
    ):
        meta = TRANSITION_BY_NAME.get(tr_name, {"kind": "fade"})
        kind = meta["kind"]
        ta = min(t_now, ca.start_sec + max(0.0, ca.duration_sec - 0.02))
        tb = max(t_now, cb.start_sec)

        if kind == "fadeblack":
            if tr_p < 0.5:
                self._draw_clip_gpu(ca, ta, force_transition=("None", 1.0), frame_provider=frame_provider, raw_frame_provider=raw_frame_provider)
                self._draw_solid_overlay(0.0, 0.0, 0.0, tr_p * 2.0)
            else:
                self._draw_clip_gpu(cb, tb, force_transition=("None", 1.0), frame_provider=frame_provider, raw_frame_provider=raw_frame_provider)
                self._draw_solid_overlay(0.0, 0.0, 0.0, 1.0 - (tr_p - 0.5) * 2.0)
            return

        if kind in ("fadewhite", "flashcut"):
            if tr_p < 0.5:
                self._draw_clip_gpu(ca, ta, force_transition=("None", 1.0), frame_provider=frame_provider, raw_frame_provider=raw_frame_provider)
                self._draw_solid_overlay(1.0, 1.0, 1.0, (tr_p * 2.0) * (245.0 / 255.0))
            else:
                self._draw_clip_gpu(cb, tb, force_transition=("None", 1.0), frame_provider=frame_provider, raw_frame_provider=raw_frame_provider)
                self._draw_solid_overlay(1.0, 1.0, 1.0, (1.0 - (tr_p - 0.5) * 2.0) * (245.0 / 255.0))
            return

        if kind == "circleclose":
            self._draw_clip_gpu(cb, tb, force_transition=("None", 1.0), frame_provider=frame_provider, raw_frame_provider=raw_frame_provider)
            self._draw_clip_gpu(
                ca, ta, force_transition=("None", 1.0), frame_provider=frame_provider, raw_frame_provider=raw_frame_provider,
                override_tr_clip=18, override_tr_p=tr_p,
            )
            return

        if kind in ("slideleft", "slideright", "slideup", "slidedown", "whipleft", "whipright", "whipup", "whipdown"):
            eased = 1.0 - (1.0 - tr_p) ** 2 if "whip" in kind else tr_p
            dx_a = -self.width * eased if "left" in kind else (self.width * eased if "right" in kind else 0.0)
            dy_a = -self.height * eased if "up" in kind else (self.height * eased if "down" in kind else 0.0)
            self._draw_clip_gpu(ca, ta, force_transition=("None", 1.0), frame_provider=frame_provider, raw_frame_provider=raw_frame_provider, extra_dx=dx_a, extra_dy=dy_a)
            self._draw_clip_gpu(cb, tb, force_transition=(tr_name, tr_p), frame_provider=frame_provider, raw_frame_provider=raw_frame_provider)
            return

        self._draw_clip_gpu(ca, ta, force_transition=("None", 1.0), frame_provider=frame_provider, raw_frame_provider=raw_frame_provider)
        self._draw_clip_gpu(cb, tb, force_transition=(tr_name, tr_p), frame_provider=frame_provider, raw_frame_provider=raw_frame_provider)

    def _apply_adjustment_layer_gpu(self, adj_clip, t_now: float, joined_out_ids: set, joined_in_ids: set):
        tr_name, tr_p = self._helper.transition_progress(adj_clip, t_now, joined_out_ids, joined_in_ids)
        _, _, sc, sc_x, sc_y, rot, op = self._helper.eval_transform(adj_clip, t_now)
        lt = max(0.0, t_now - adj_clip.start_sec)

        shake_x, shake_y = 0.0, 0.0
        mirror_h, mirror_v = False, False
        for fx in getattr(adj_clip, "fx_stack", []):
            if not fx.get("enabled", True):
                continue
            fid = fx.get("id", "")
            amp = eval_fx_param(adj_clip, fx, "intensity", fx.get("intensity", 50), lt)
            if fid == "camera_shake":
                shake_x += math.sin(t_now * 28.0) * amp * 0.14
                shake_y += math.cos(t_now * 33.0) * amp * 0.14
            elif fid in ("impact_shake", "impact_rgb"):
                shake_x += math.sin(t_now * 62.0) * amp * 0.28
                shake_y += math.cos(t_now * 57.0) * amp * 0.24
            elif fid == "slow_zoom":
                sc *= (1.0 + lt * amp * 0.002)
            elif fid == "slow_zoom_out":
                sc *= max(0.4, 1.35 - lt * amp * 0.002)
            elif fid == "heartbeat_pulse":
                sc *= (1.0 + abs(math.sin(t_now * 5.2)) * (amp * 0.0025))
            elif fid == "rotate_spin":
                rot += lt * amp * 1.8
            elif fid == "mirror_h":
                mirror_h = not mirror_h
            elif fid == "mirror_v":
                mirror_v = not mirror_v

        self._apply_fx_stack_on_pp(self._stage, self._aux_stage_tex, self._aux_stage_fbo, adj_clip, t_now, tr_name=tr_name, tr_p=tr_p)

        needs_xform = (
            abs(sc - 1.0) > 0.001 or abs(sc_x - 1.0) > 0.001 or abs(sc_y - 1.0) > 0.001
            or abs(rot) > 0.05 or op < 99.5 or abs(shake_x) > 0.05 or abs(shake_y) > 0.05
            or mirror_h or mirror_v or (tr_name != "None" and tr_p < 0.999)
        )
        if needs_xform:
            self._blit_copy(self._stage.read_tex, self._aux_stage_fbo)
            self._stage.clear(0.0, 0.0, 0.0, 1.0)
            sc, eff_op, tdx, tdy, flash_white, tr_clip_code = self._compute_transition_params(
                tr_name, tr_p, sc, max(0.0, min(1.0, op / 100.0))
            )
            sx = sc * sc_x * (-1.0 if mirror_h else 1.0)
            sy = sc * sc_y * (-1.0 if mirror_v else 1.0)
            self._composite_quad_onto_stage(
                self._aux_stage_tex,
                self.width * 0.5 + tdx + shake_x,
                self.height * 0.5 + tdy + shake_y,
                float(self.width), float(self.height),
                sx, sy, rot, eff_op, "Normal", (0.0, 0.0, 0.0, 0.0), tr_clip_code, tr_p,
            )
            if flash_white and tr_p < 0.95:
                self._draw_solid_overlay(1.0, 1.0, 1.0, (1.0 - tr_p) * (210.0 / 255.0))

    # ------------------------------------------------------------------
    # Public Frame Render API
    # ------------------------------------------------------------------

    def render_frame_bytes(
        self,
        clips: list,
        tracks: list,
        t_now: float,
        frame_provider=None,
        raw_frame_provider=None,
        transparent_bg: bool = False,
        joined_out_ids: set | None = None,
        joined_in_ids: set | None = None,
    ) -> bytes:
        """Renders the full timeline frame at t_now on the GPU and returns top-down RGBA8888 bytes."""
        self._stage.clear(0.0, 0.0, 0.0, 0.0 if transparent_bg else 1.0)
        layers = self._helper.active_clips_at(clips, tracks, t_now)
        if layers:
            if joined_out_ids is None or joined_in_ids is None:
                joined_out_ids, joined_in_ids = self._helper.joined_edge_ids(clips, tracks)
            joined_map = self._helper.active_joined_transitions(clips, tracks, t_now)

            handled_tracks = set()
            for clip in layers:
                if clip.media_type == "adjustment":
                    self._apply_adjustment_layer_gpu(clip, t_now, joined_out_ids, joined_in_ids)
                    continue
                if clip.track_index in joined_map:
                    if clip.track_index in handled_tracks:
                        continue
                    handled_tracks.add(clip.track_index)
                    ca, cb, tr_name, tr_p = joined_map[clip.track_index]
                    self._draw_joined_transition_gpu(
                        ca, cb, tr_name, tr_p, t_now,
                        frame_provider=frame_provider, raw_frame_provider=raw_frame_provider,
                    )
                else:
                    solo_tr = self._helper.transition_progress(clip, t_now, joined_out_ids, joined_in_ids)
                    self._draw_clip_gpu(
                        clip, t_now, force_transition=solo_tr,
                        frame_provider=frame_provider, raw_frame_provider=raw_frame_provider,
                    )

            if self.apply_to_all and has_active_grading(self.color_values):
                self._run_color_grade_pass(self._stage, self.color_values)

        # Read back top-down RGBA8888 via reusable PBO
        self._stage.read_fbo.read_into(self._readback_pbo, components=4)
        return self._readback_pbo.read()

    def render_frame_qimage(
        self,
        clips: list,
        tracks: list,
        t_now: float,
        frame_provider=None,
        raw_frame_provider=None,
        transparent_bg: bool = False,
    ) -> QImage:
        """Convenience wrapper returning a QImage(Format_RGBA8888) for parity testing or preview."""
        raw = self.render_frame_bytes(
            clips, tracks, t_now,
            frame_provider=frame_provider,
            raw_frame_provider=raw_frame_provider,
            transparent_bg=transparent_bg,
        )
        return QImage(raw, self.width, self.height, self.width * 4, QImage.Format_RGBA8888).copy()

    def release(self):
        """Frees all GPU textures, FBOs, buffers, and the standalone OpenGL context."""
        try:
            self._stage.release()
        except Exception:
            pass
        for obj in (self._aux_stage_fbo, self._aux_stage_tex, self._dummy_lut, self._readback_pbo, self._vbo):
            try:
                obj.release()
            except Exception:
                pass
        for _, bundle in self._clip_fbos.items():
            bundle[0].release()
            try:
                bundle[2].release()
                bundle[1].release()
            except Exception:
                pass
        self._clip_fbos.clear()
        for cache in (self._static_tex_cache, self._upload_tex_pool, self._lut_cache, self._luma_tex_cache):
            for tex in cache.values():
                if tex is not None:
                    try:
                        tex.release()
                    except Exception:
                        pass
            cache.clear()
        for vao in (
            self._vao_pass, self._vao_chroma, self._vao_grade, self._vao_blur1d,
            self._vao_blur_comb, self._vao_fx, self._vao_luma, self._vao_blend,
            self._vao_light, self._vao_solid,
        ):
            try:
                vao.release()
            except Exception:
                pass
        for prog in (
            self._prog_pass, self._prog_chroma, self._prog_grade, self._prog_blur1d,
            self._prog_blur_comb, self._prog_fx, self._prog_luma, self._prog_blend,
            self._prog_light, self._prog_solid,
        ):
            try:
                prog.release()
            except Exception:
                pass
        try:
            self.ctx.release()
        except Exception:
            pass
