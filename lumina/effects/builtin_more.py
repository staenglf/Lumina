"""Additional built-in effects (keying, color, stylize, time, glitch, distort, geometry).

All effects are single GLSL fragment programs on the GPU. Time-based effects use
`u_time` (seconds) or `u_beat` (global BPM clock), so they are frame-rate
independent. Effects with state use the engine hooks documented in base.py:
Trails (feedback), Delay RGB (history ring), Strobe (prepare() + safety limit),
LUT (FILE parameter with the "cube_lut" resource loader).
"""

from __future__ import annotations

from lumina.core.params import BoolParam, ChoiceParam, ColorParam, FileParam, FloatParam, IntParam
from lumina.effects.base import EffectDefinition

COLOR = "Color"
KEY = "Key & Mask"
STYLIZE = "Stylize"
TIME = "Time"
GLITCH = "Glitch"
DISTORT = "Distort"
GEOMETRY = "Geometry"
FX_VISUAL = "Visual"

WRAP_MODES = ("Clamp", "Transparent", "Repeat", "Mirror")

# ---------------------------------------------------------------- GLSL helpers
WRAP_GLSL = """
vec4 sample_wrap(sampler2D t, vec2 uv, int mode) {
    if (mode == 1) {
        if (uv.x < 0.0 || uv.y < 0.0 || uv.x > 1.0 || uv.y > 1.0) return vec4(0.0);
        return texture(t, uv);
    }
    if (mode == 2) return texture(t, fract(uv));
    if (mode == 3) return texture(t, 1.0 - abs(mod(uv, 2.0) - 1.0));
    return texture(t, clamp(uv, 0.0, 1.0));
}
vec2 aspect() { return vec2(u_resolution.x / u_resolution.y, 1.0); }
mat2 rot2(float a) { float c = cos(a), s = sin(a); return mat2(c, s, -s, c); }
"""

NOISE_GLSL = """
float vnoise(vec2 p) {
    vec2 i = floor(p), f = fract(p);
    f = f * f * (3.0 - 2.0 * f);
    float a = hash12(i), b = hash12(i + vec2(1.0, 0.0));
    float c = hash12(i + vec2(0.0, 1.0)), d = hash12(i + vec2(1.0, 1.0));
    return mix(mix(a, b, f.x), mix(c, d, f.x), f.y);
}
float fbm(vec2 p) {
    float s = 0.0, a = 0.5;
    for (int i = 0; i < 4; i++) { s += a * vnoise(p); p = p * 2.03 + 1.7; a *= 0.5; }
    return s;
}
"""

# ---------------------------------------------------------------- strobe timing (CPU side)
STROBE_DIVISIONS = ("1/16", "1/8", "1/4", "1/2", "1/1", "2 Beats", "4 Beats")
_DIV_BEATS = {"1/16": 0.25, "1/8": 0.5, "1/4": 1.0, "1/2": 2.0, "1/1": 4.0, "2 Beats": 2.0, "4 Beats": 4.0}
# note: musical divisions of a 4/4 bar; "1/4" = one flash per beat


def strobe_rate_hz(values: dict, bpm: float) -> float:
    """Requested flash frequency of a Strobe effect (before the safety limit)."""
    if int(values.get("sync", 0)) == 0:
        div = STROBE_DIVISIONS[int(values.get("division", 3)) % len(STROBE_DIVISIONS)]
        return max(bpm, 1.0) / 60.0 / _DIV_BEATS[div]
    return float(values.get("rate", 1.0))


def _strobe_prepare(values: dict, ctx: dict) -> dict:
    bpm = ctx.get("bpm", 120.0)
    hz = strobe_rate_hz(values, bpm)
    limit = max(0.1, float(ctx.get("strobe_limit_hz", 3.0)))
    duty = float(values.get("duty", 0.5))
    if hz > limit:
        phase = (ctx.get("t", 0.0) * limit) % 1.0            # safety: never faster than the limit
    elif int(values.get("sync", 0)) == 0:
        div = STROBE_DIVISIONS[int(values.get("division", 3)) % len(STROBE_DIVISIONS)]
        phase = (ctx.get("beat", 0.0) / _DIV_BEATS[div]) % 1.0
    else:
        phase = (ctx.get("t", 0.0) * hz) % 1.0
    return {"u_flash": 1.0 if phase < duty else 0.0}


def _delay_prepare(values: dict, ctx: dict) -> dict:
    # delay is given in 1/60 s frames: fewer rendered frames back at lower render rates
    d = max(1, int(round(int(values.get("delay", 4)) / max(ctx.get("rate", 1.0), 1e-3))))
    return {"_hist": [d, 2 * d]}


DELAY_HISTORY = 25          # frames kept per clip (max delay 12 frames for the blue channel)

EXTRA_EFFECTS = [
    # ================================================================ key & mask
    EffectDefinition(
        "chroma_key", "Chroma Key", KEY,
        description="Removes a key color (green/blue screen). Spill suppression removes the color cast.",
        params=(ColorParam("color", "Key Color", (0.0, 1.0, 0.0)),
                FloatParam("tolerance", "Tolerance", 0.25),
                FloatParam("softness", "Softness", 0.1),
                FloatParam("spill", "Spill Suppression", 0.5),
                BoolParam("invert", "Invert Key", False),
                ChoiceParam("view", "View", ("Result", "Matte"), 0)),
        glsl="""
vec2 chroma(vec3 c) { return vec2(dot(c, vec3(-0.1146, -0.3854, 0.5)), dot(c, vec3(0.5, -0.4542, -0.0458))); }
vec4 effect(sampler2D t, vec2 uv) {
    vec4 c = texture(t, uv);
    float d = distance(chroma(c.rgb), chroma(p_color));
    float lo = p_tolerance * 0.5;
    float a = smoothstep(lo, lo + p_softness * 0.5 + 1e-4, d);
    if (p_invert != 0) a = 1.0 - a;
    vec3 kc = p_color - vec3(luma(p_color));
    float kl = length(kc);
    if (kl > 1e-3 && p_spill > 0.0) {
        kc /= kl;
        float s = max(0.0, dot(c.rgb - vec3(luma(c.rgb)), kc));
        c.rgb = clamp(c.rgb - kc * s * p_spill, 0.0, 1.0);
    }
    if (p_view == 1) return vec4(vec3(a * c.a), 1.0);
    c.a *= a;
    return c;
}"""),
    EffectDefinition(
        "auto_mask", "Auto Mask", KEY,
        description="Luma key: makes dark (or bright) areas transparent, e.g. for footage on black.",
        params=(ChoiceParam("mode", "Remove", ("Dark", "Bright"), 0),
                FloatParam("threshold", "Threshold", 0.1),
                FloatParam("softness", "Softness", 0.15),
                BoolParam("view", "Show Matte", False)),
        glsl="""
vec4 effect(sampler2D t, vec2 uv) {
    vec4 c = texture(t, uv);
    float l = max(max(c.r, c.g), c.b) * 0.5 + luma(c.rgb) * 0.5;
    float a = smoothstep(p_threshold, p_threshold + p_softness + 1e-4, l);
    if (p_mode == 1) a = 1.0 - smoothstep(1.0 - p_threshold - p_softness - 1e-4, 1.0 - p_threshold, l);
    if (p_view != 0) return vec4(vec3(a * c.a), 1.0);
    c.a *= a;
    return c;
}"""),
    EffectDefinition(
        "mask_crop", "Mask / Crop", KEY,
        description="Crops the clip (rectangle or ellipse) with optional feathered edges.",
        params=(FloatParam("left", "Left", 0.0), FloatParam("right", "Right", 0.0),
                FloatParam("top", "Top", 0.0), FloatParam("bottom", "Bottom", 0.0),
                FloatParam("feather", "Feather", 0.0, 0.0, 0.5),
                ChoiceParam("shape", "Shape", ("Rectangle", "Ellipse"), 0),
                BoolParam("invert", "Invert", False)),
        glsl="""
vec4 effect(sampler2D t, vec2 uv) {
    vec4 c = texture(t, uv);
    float f = max(p_feather, 1e-4);
    float m;
    if (p_shape == 0) {
        m = smoothstep(p_left, p_left + f, uv.x) * smoothstep(p_right, p_right + f, 1.0 - uv.x)
          * smoothstep(p_top, p_top + f, uv.y) * smoothstep(p_bottom, p_bottom + f, 1.0 - uv.y);
    } else {
        vec2 lo = vec2(p_left, p_top), hi = vec2(1.0 - p_right, 1.0 - p_bottom);
        vec2 rad = max((hi - lo) * 0.5, vec2(1e-4));
        float d = length((uv - (lo + hi) * 0.5) / rad);
        m = 1.0 - smoothstep(1.0 - f * 2.0, 1.0, d);
    }
    if (p_invert != 0) m = 1.0 - m;
    c.a *= m;
    return c;
}"""),
    EffectDefinition(
        "person_cutout", "Person Cutout", KEY, matte=True,
        description="Cuts out people of a live input (camera, GoPro, NDI, folder player) with a neural network. "
                    "Put it first in the chain: the mask belongs to the unprocessed picture, and all effects "
                    "after it only affect the person. File clips pass through unchanged.",
        params=(ChoiceParam("mode", "Show", ("Person", "Mask", "Outline"), 0),
                FloatParam("threshold", "Threshold", 0.5, 0.02, 0.98),
                FloatParam("softness", "Softness", 0.5),
                FloatParam("edge", "Edge Shift", 0.0, -20.0, 20.0, 0.5, "px"),
                FloatParam("smoothing", "Smoothing", 0.2, 0.0, 0.95),
                FloatParam("line_width", "Line Width", 4.0, 1.0, 40.0, 0.5, "px"),
                ColorParam("color", "Mask / Line Color", (1.0, 1.0, 1.0)),
                IntParam("rate", "Mask Rate (max)", 30, 5, 30, "/s"),
                ChoiceParam("on_failure", "On Failure", ("Original", "Nothing"), 0)),
        glsl="""
// mask grown (r > 0) or shrunk (r < 0) by |r| pixels: extremum over a disc
float grown(vec2 uv, float r) {
    float m = texture(u_matte, uv).r;
    if (abs(r) < 0.05) return m;
    for (int ring = 1; ring <= 3; ring++) {
        float d = abs(r) * float(ring) / 3.0;
        for (int i = 0; i < 16; i++) {
            float a = (float(i) + 0.5 * float(ring & 1)) * 0.39269908;
            float n = texture(u_matte, uv + vec2(cos(a), sin(a)) * d * u_texel).r;
            m = r > 0.0 ? max(m, n) : min(m, n);
        }
    }
    return m;
}
float cover(float m) {
    float s = max(p_softness, 0.02) * 0.5;
    return smoothstep(max(p_threshold - s, 0.004), min(p_threshold + s, 1.0), m);
}
vec4 effect(sampler2D t, vec2 uv) {
    vec4 c = texture(t, uv);
    if (u_matte_state == 0) return c;
    if (u_matte_state == 2) return p_on_failure == 0 ? c : vec4(0.0);
    if (p_mode == 2) {
        float w = p_line_width * 0.5;
        return vec4(p_color, cover(grown(uv, p_edge + w)) * (1.0 - cover(grown(uv, p_edge - w))) * c.a);
    }
    float a = cover(grown(uv, p_edge)) * c.a;
    return p_mode == 1 ? vec4(p_color, a) : vec4(c.rgb, a);
}"""),
    # ================================================================ color
    EffectDefinition(
        "levels", "Levels", COLOR,
        params=(FloatParam("in_black", "Input Black", 0.0), FloatParam("in_white", "Input White", 1.0),
                FloatParam("gamma", "Gamma", 1.0, 0.1, 5.0), FloatParam("out_black", "Output Black", 0.0),
                FloatParam("out_white", "Output White", 1.0),
                ChoiceParam("channel", "Channel", ("RGB", "Red", "Green", "Blue"), 0)),
        glsl="""
vec4 effect(sampler2D t, vec2 uv) {
    vec4 c = texture(t, uv);
    vec3 v = clamp((c.rgb - p_in_black) / max(p_in_white - p_in_black, 1e-4), 0.0, 1.0);
    v = pow(v, vec3(1.0 / p_gamma));
    v = mix(vec3(p_out_black), vec3(p_out_white), v);
    if (p_channel == 0) c.rgb = v;
    else if (p_channel == 1) c.r = v.r;
    else if (p_channel == 2) c.g = v.g;
    else c.b = v.b;
    return c;
}"""),
    EffectDefinition(
        "exposure", "Exposure", COLOR,
        params=(FloatParam("stops", "Exposure", 0.0, -5.0, 5.0, 0.05, "EV"),
                FloatParam("offset", "Offset", 0.0, -0.5, 0.5),
                FloatParam("gamma", "Gamma", 1.0, 0.2, 3.0)),
        glsl="""
vec4 effect(sampler2D t, vec2 uv) {
    vec4 c = texture(t, uv);
    c.rgb = clamp(c.rgb * exp2(p_stops) + p_offset, 0.0, 1.0);
    c.rgb = pow(c.rgb, vec3(1.0 / p_gamma));
    return c;
}"""),
    EffectDefinition(
        "thermal", "Heat / Thermal", COLOR,
        description="Maps brightness to a thermal-camera style palette.",
        params=(ChoiceParam("palette", "Palette", ("Thermal", "Heat (Rainbow)", "Night Vision"), 0),
                FloatParam("contrast", "Contrast", 1.0, 0.0, 3.0), FloatParam("offset", "Offset", 0.0, -0.5, 0.5),
                FloatParam("amount", "Amount", 1.0)),
        glsl="""
vec3 thermal(float x) {
    x = clamp(x, 0.0, 1.0) * 5.0;
    vec3 c0 = vec3(0.0), c1 = vec3(0.1, 0.0, 0.6), c2 = vec3(0.7, 0.0, 0.7);
    vec3 c3 = vec3(1.0, 0.15, 0.0), c4 = vec3(1.0, 0.85, 0.0), c5 = vec3(1.0);
    if (x < 1.0) return mix(c0, c1, x);
    if (x < 2.0) return mix(c1, c2, x - 1.0);
    if (x < 3.0) return mix(c2, c3, x - 2.0);
    if (x < 4.0) return mix(c3, c4, x - 3.0);
    return mix(c4, c5, x - 4.0);
}
vec4 effect(sampler2D t, vec2 uv) {
    vec4 c = texture(t, uv);
    float l = clamp((luma(c.rgb) - 0.5) * p_contrast + 0.5 + p_offset, 0.0, 1.0);
    vec3 m;
    if (p_palette == 0) m = thermal(l);
    else if (p_palette == 1) m = clamp(vec3(1.5 - abs(4.0 * l - 3.0), 1.5 - abs(4.0 * l - 2.0), 1.5 - abs(4.0 * l - 1.0)), 0.0, 1.0);
    else m = vec3(0.15, 1.0, 0.25) * (l * 0.9 + 0.1 * hash12(floor(uv * u_resolution) + floor(u_time * 24.0)));
    c.rgb = mix(c.rgb, m, p_amount);
    return c;
}"""),
    EffectDefinition(
        "lut", "LUT", COLOR,
        description="Applies a 3D color lookup table (.cube file, e.g. exported from DaVinci Resolve).",
        params=(FileParam("lut", "LUT file (.cube)", "Cube LUT (*.cube);;All files (*)", "cube_lut"),
                FloatParam("amount", "Amount", 1.0)),
        glsl="""
vec4 effect(sampler2D t, vec2 uv) {
    vec4 c = texture(t, uv);
    if (p_lut_ok == 0) return c;
    float n = p_lut_info.x;
    vec3 v = clamp(c.rgb, 0.0, 1.0) * (n - 1.0);
    float b0 = floor(v.b);
    float b1 = min(b0 + 1.0, n - 1.0);
    vec2 size = vec2(n * n, n);
    vec3 l0 = texture(p_lut, (vec2(v.r + b0 * n, v.g) + 0.5) / size).rgb;
    vec3 l1 = texture(p_lut, (vec2(v.r + b1 * n, v.g) + 0.5) / size).rgb;
    c.rgb = mix(c.rgb, mix(l0, l1, v.b - b0), p_amount);
    return c;
}"""),
    # ================================================================ stylize
    EffectDefinition(
        "lorez", "LoRez", STYLIZE,
        description="Low resolution + reduced color depth (retro look), optional ordered dithering.",
        params=(FloatParam("resolution", "Horizontal Pixels", 160.0, 8.0, 960.0, 1.0, "px"),
                IntParam("colors", "Levels per Channel", 8, 2, 64), BoolParam("dither", "Dither", True)),
        glsl="""
float bayer4(vec2 p) {
    ivec2 i = ivec2(mod(p, 4.0));
    int idx = i.x + i.y * 4;
    float m[16] = float[16](0.0, 8.0, 2.0, 10.0, 12.0, 4.0, 14.0, 6.0, 3.0, 11.0, 1.0, 9.0, 15.0, 7.0, 13.0, 5.0);
    return (m[idx] + 0.5) / 16.0;
}
vec4 effect(sampler2D t, vec2 uv) {
    vec2 res = vec2(p_resolution, max(1.0, floor(p_resolution * u_resolution.y / u_resolution.x)));
    vec2 cell = floor(uv * res);
    vec4 c = texture(t, (cell + 0.5) / res);
    float l = float(p_colors) - 1.0;
    float d = p_dither != 0 ? (bayer4(cell) - 0.5) : 0.0;
    c.rgb = clamp(floor(c.rgb * l + 0.5 + d) / l, 0.0, 1.0);
    return c;
}"""),
    EffectDefinition(
        "point_grid", "PointGrid", STYLIZE,
        description="Regular grid of points colored by the image.",
        params=(FloatParam("spacing", "Spacing", 16.0, 3.0, 120.0, 1.0, "px"),
                FloatParam("size", "Point Size", 0.45, 0.02, 1.0),
                FloatParam("softness", "Softness", 0.2),
                FloatParam("contrast", "Contrast", 1.0, 0.0, 3.0),
                ColorParam("background", "Background", (0.0, 0.0, 0.0))),
        glsl="""
vec4 effect(sampler2D t, vec2 uv) {
    vec2 px = uv * u_resolution;
    vec2 cell = floor(px / p_spacing);
    vec2 center = (cell + 0.5) * p_spacing;
    vec4 c = texture(t, center / u_resolution);
    c.rgb = clamp((c.rgb - 0.5) * p_contrast + 0.5, 0.0, 1.0);
    float r = p_size * 0.5 * p_spacing;
    float d = length(px - center);
    float m = 1.0 - smoothstep(r * (1.0 - p_softness) - 0.5, r + 0.5, d);
    return vec4(mix(p_background, c.rgb, m), c.a);
}"""),
    EffectDefinition(
        "dots", "Dots", STYLIZE,
        description="Halftone: dot size follows the brightness.",
        params=(FloatParam("size", "Cell Size", 12.0, 3.0, 100.0, 1.0, "px"),
                FloatParam("angle", "Angle", 45.0, 0.0, 90.0, 1.0, "°"),
                FloatParam("contrast", "Contrast", 1.0, 0.0, 3.0),
                BoolParam("color", "Color Dots", True),
                ColorParam("background", "Background", (0.0, 0.0, 0.0))),
        glsl=WRAP_GLSL + """
vec4 effect(sampler2D t, vec2 uv) {
    mat2 r = rot2(radians(p_angle));
    vec2 px = r * (uv * u_resolution);
    vec2 center = (floor(px / p_size) + 0.5) * p_size;
    vec2 suv = (transpose(r) * center) / u_resolution;
    vec4 c = texture(t, clamp(suv, 0.0, 1.0));
    c.rgb = clamp((c.rgb - 0.5) * p_contrast + 0.5, 0.0, 1.0);
    float rad = sqrt(luma(c.rgb)) * 0.71 * p_size;
    float m = 1.0 - smoothstep(rad - 0.75, rad + 0.75, length(px - center));
    vec3 ink = p_color != 0 ? c.rgb : vec3(1.0);
    return vec4(mix(p_background, ink, m), c.a);
}"""),
    EffectDefinition(
        "polka_dot", "PolkaDot", STYLIZE,
        description="Staggered polka-dot pattern colored by the image.",
        params=(FloatParam("spacing", "Spacing", 28.0, 4.0, 160.0, 1.0, "px"),
                FloatParam("size", "Dot Size", 0.7, 0.05, 1.0),
                FloatParam("contrast", "Contrast", 1.2, 0.0, 3.0),
                FloatParam("softness", "Softness", 0.1),
                ColorParam("background", "Background", (0.0, 0.0, 0.0))),
        glsl="""
vec4 effect(sampler2D t, vec2 uv) {
    vec2 px = uv * u_resolution;
    float s = p_spacing;
    vec2 g = vec2(s, s * 0.8660254);
    float row = floor(px.y / g.y);
    float shift = mod(row, 2.0) * 0.5 * s;
    vec2 center = vec2((floor((px.x - shift) / s) + 0.5) * s + shift, (row + 0.5) * g.y);
    vec4 c = texture(t, clamp(center / u_resolution, 0.0, 1.0));
    c.rgb = clamp((c.rgb - 0.5) * p_contrast + 0.5, 0.0, 1.0);
    float r = p_size * 0.5 * s;
    float m = 1.0 - smoothstep(r * (1.0 - p_softness) - 0.5, r + 0.5, length(px - center));
    return vec4(mix(p_background, c.rgb, m), c.a);
}"""),
    # ================================================================ time
    EffectDefinition(
        "trails", "Trails", TIME, feedback=True,
        description="Motion trails: mixes the previous output back in (feedback). Drift, Zoom and Rotate move "
                    "the trail every frame (rising smoke, tunnels), Blur softens it. Per-frame values refer "
                    "to 60 fps and are scaled to the render rate, so the look is the same at 30 fps.",
        params=(FloatParam("amount", "Trail Length", 0.85, 0.0, 0.99),
                ChoiceParam("mode", "Mode", ("Blend", "Lighten", "Add", "Darken"), 1),
                FloatParam("drift_x", "Drift X", 0.0, -20.0, 20.0, 0.1, "px/f"),
                FloatParam("drift_y", "Drift Y", 0.0, -20.0, 20.0, 0.1, "px/f"),
                FloatParam("zoom", "Zoom", 1.0, 0.9, 1.1, 0.001),
                FloatParam("rotate", "Rotate", 0.0, -5.0, 5.0, 0.05, "°/f"),
                FloatParam("blur", "Blur", 0.0, 0.0, 8.0, 0.1, "px")),
        glsl="""
vec4 prev_at(vec2 uv) {
    vec2 asp = vec2(u_resolution.x / u_resolution.y, 1.0);
    vec2 p = (uv - 0.5) * asp;
    float a = radians(p_rotate);
    a *= u_rate;
    p = mat2(cos(a), -sin(a), sin(a), cos(a)) * p / pow(max(p_zoom, 1e-3), u_rate);
    vec2 q = p / asp + 0.5 - vec2(p_drift_x, -p_drift_y) * u_texel * u_rate;
    if (q.x < 0.0 || q.y < 0.0 || q.x > 1.0 || q.y > 1.0) return vec4(0.0);
    if (p_blur <= 0.0) return premul(texture(u_prev, q));
    vec2 o = u_texel * p_blur;
    return (premul(texture(u_prev, q)) * 4.0
            + premul(texture(u_prev, q + vec2(o.x, 0.0))) + premul(texture(u_prev, q - vec2(o.x, 0.0)))
            + premul(texture(u_prev, q + vec2(0.0, o.y))) + premul(texture(u_prev, q - vec2(0.0, o.y)))) / 8.0;
}
vec4 effect(sampler2D t, vec2 uv) {
    vec4 c = premul(texture(t, uv));          // premultiplied: cut-out backgrounds leave no trail
    vec4 prev = prev_at(uv);
    float k = pow(p_amount, u_rate);          // same decay per second at every render rate
    // trails over transparency lose at least one 8-bit step per frame, otherwise they never vanish
    vec4 p = prev * min(k, max(prev.a - 1.0 / 255.0, 0.0) / max(prev.a, 1e-5));
    if (p_mode == 0) return unpremul(c * (1.0 - k) + p);
    if (p_mode == 1) return unpremul(max(c, p));
    if (p_mode == 2) return unpremul(clamp(c + p * 0.5, 0.0, 1.0));
    return unpremul(mix(c, min(c, prev), k));
}"""),
    EffectDefinition(
        "delay_rgb", "Delay RGB", TIME, history=DELAY_HISTORY, history_taps=2, prepare=_delay_prepare,
        description="Red shows the current frame, green and blue earlier frames.",
        params=(IntParam("delay", "Delay", 4, 1, (DELAY_HISTORY - 1) // 2, "frames"),
                FloatParam("amount", "Amount", 1.0)),
        glsl="""
vec4 effect(sampler2D t, vec2 uv) {
    vec4 c = texture(t, uv);
    vec4 d = merge_rgb(c, texture(u_hist0, uv), texture(u_hist1, uv), c.a);
    return unpremul(mix(premul(c), premul(d), p_amount));
}"""),
    EffectDefinition(
        "strobe", "Strobe", TIME, prepare=_strobe_prepare, uniforms=("float u_flash",),
        description="BPM-synced strobe. WARNING: flashing light can trigger seizures in people with "
                    "photosensitive epilepsy. The rate is capped by the strobe safety limit.",
        params=(ChoiceParam("sync", "Timing", ("BPM Sync", "Free (Hz)"), 0),
                ChoiceParam("division", "Division", STROBE_DIVISIONS, 3),
                FloatParam("rate", "Rate", 1.0, 0.1, 20.0, 0.1, "Hz"),
                FloatParam("duty", "On Time", 0.5, 0.05, 0.95),
                ChoiceParam("mode", "Mode", ("Blackout", "Flash Color", "Transparent"), 0),
                ColorParam("color", "Flash Color", (1.0, 1.0, 1.0)),
                FloatParam("amount", "Amount", 0.8)),
        glsl="""
vec4 effect(sampler2D t, vec2 uv) {
    vec4 c = texture(t, uv);
    float f = u_flash * p_amount;
    if (p_mode == 0) c.rgb *= 1.0 - f;
    else if (p_mode == 1) c.rgb = mix(c.rgb, p_color, f);
    else c.a *= 1.0 - f;
    return c;
}"""),
    # ================================================================ glitch
    EffectDefinition(
        "shift_rgb", "Shift RGB", GLITCH,
        description="Moves the red, green and blue channels independently.",
        params=(FloatParam("red_x", "Red X", 10.0, -200.0, 200.0, 1.0, "px"),
                FloatParam("red_y", "Red Y", 0.0, -200.0, 200.0, 1.0, "px"),
                FloatParam("green_x", "Green X", 0.0, -200.0, 200.0, 1.0, "px"),
                FloatParam("green_y", "Green Y", 0.0, -200.0, 200.0, 1.0, "px"),
                FloatParam("blue_x", "Blue X", -10.0, -200.0, 200.0, 1.0, "px"),
                FloatParam("blue_y", "Blue Y", 0.0, -200.0, 200.0, 1.0, "px"),
                ChoiceParam("wrap", "Edges", WRAP_MODES, 0)),
        glsl=WRAP_GLSL + """
vec4 effect(sampler2D t, vec2 uv) {
    vec4 c = texture(t, uv);
    return merge_rgb(sample_wrap(t, uv - vec2(p_red_x, p_red_y) * u_texel, p_wrap),
                     sample_wrap(t, uv - vec2(p_green_x, p_green_y) * u_texel, p_wrap),
                     sample_wrap(t, uv - vec2(p_blue_x, p_blue_y) * u_texel, p_wrap), c.a);
}"""),
    EffectDefinition(
        "shift_glitch", "Shift Glitch", GLITCH,
        description="Random slice displacement. Frequency = pattern changes per second (or per beat).",
        params=(FloatParam("strength", "Strength", 0.15, 0.0, 1.0),
                ChoiceParam("direction", "Direction", ("Horizontal", "Vertical", "Both"), 0),
                FloatParam("intensity", "Intensity", 0.4),
                FloatParam("frequency", "Frequency", 8.0, 0.1, 30.0, 0.1),
                BoolParam("sync", "BPM Sync (per beat)", False),
                IntParam("slices", "Slices", 24, 2, 120),
                BoolParam("rgb", "RGB Split", True)),
        glsl="""
vec4 effect(sampler2D t, vec2 uv) {
    float seed = p_sync != 0 ? floor(u_beat * p_frequency) : floor(u_time * p_frequency);
    seed = mod(seed, 997.0);
    vec2 d = vec2(0.0);
    float row = floor(uv.y * float(p_slices));
    if (p_direction != 1 && hash12(vec2(row, seed)) < p_intensity)
        d.x = (hash12(vec2(row + 13.0, seed + 3.1)) - 0.5) * 2.0 * p_strength;
    float col = floor(uv.x * float(p_slices));
    if (p_direction != 0 && hash12(vec2(col + 57.0, seed)) < p_intensity)
        d.y = (hash12(vec2(col + 91.0, seed + 7.7)) - 0.5) * 2.0 * p_strength;
    vec4 c = texture(t, fract(uv + d));
    if (p_rgb != 0 && (d.x != 0.0 || d.y != 0.0)) {
        c = merge_rgb(texture(t, fract(uv + d * 1.2)), c, texture(t, fract(uv + d * 0.8)), c.a);
    }
    return c;
}"""),
    # ================================================================ distort
    EffectDefinition(
        "displace", "Displace", DISTORT,
        description="Displaces pixels by the image's own brightness or by animated noise.",
        params=(ChoiceParam("source", "Displace By", ("Brightness", "Noise"), 1),
                FloatParam("amount", "Amount", 30.0, 0.0, 400.0, 1.0, "px"),
                FloatParam("angle", "Angle", 45.0, 0.0, 360.0, 1.0, "°"),
                FloatParam("scale", "Noise Scale", 4.0, 0.5, 40.0, 0.1),
                FloatParam("speed", "Speed", 0.3, 0.0, 5.0),
                ChoiceParam("wrap", "Edges", WRAP_MODES, 3),
                FloatParam("weight_x", "Weight X", 1.0, 0.0, 1.0),
                FloatParam("weight_y", "Weight Y", 1.0, 0.0, 1.0)),
        glsl=WRAP_GLSL + NOISE_GLSL + """
vec4 effect(sampler2D t, vec2 uv) {
    vec2 d;
    if (p_source == 0) {
        vec4 here = texture(t, uv);
        float l = (luma(here.rgb) - 0.5) * here.a;      // transparent pixels: no displacement
        float a = radians(p_angle);
        d = vec2(cos(a), sin(a)) * l * 2.0;
    } else {
        vec2 q = uv * aspect() * p_scale + vec2(0.0, u_time * p_speed);
        d = vec2(fbm(q), fbm(q + vec2(5.2, 1.3))) * 2.0 - 1.0;
    }
    return sample_wrap(t, uv + d * vec2(p_weight_x, p_weight_y) * p_amount * u_texel, p_wrap);
}"""),
    EffectDefinition(
        "distortion", "Distortion", DISTORT,
        description="Lens distortion: barrel (positive) or pincushion (negative).",
        params=(FloatParam("amount", "Amount", 0.5, -1.0, 2.0),
                FloatParam("zoom", "Zoom", 1.0, 0.25, 4.0),
                FloatParam("center_x", "Center X", 0.0, -0.5, 0.5),
                FloatParam("center_y", "Center Y", 0.0, -0.5, 0.5),
                ChoiceParam("wrap", "Edges", WRAP_MODES, 1)),
        glsl=WRAP_GLSL + """
vec4 effect(sampler2D t, vec2 uv) {
    vec2 ctr = vec2(0.5) + vec2(p_center_x, p_center_y);
    vec2 p = (uv - ctr) * aspect();
    float r2 = dot(p, p);
    p *= (1.0 + p_amount * r2) / p_zoom;
    return sample_wrap(t, p / aspect() + ctr, p_wrap);
}"""),
    EffectDefinition(
        "wave_warp", "Wave Warp", DISTORT,
        params=(FloatParam("amplitude", "Amplitude", 20.0, 0.0, 300.0, 1.0, "px"),
                FloatParam("wavelength", "Wavelength", 200.0, 8.0, 2000.0, 1.0, "px"),
                FloatParam("speed", "Speed", 1.0, -10.0, 10.0, 0.05),
                ChoiceParam("direction", "Direction", ("Horizontal", "Vertical", "Both"), 0),
                ChoiceParam("shape", "Shape", ("Sine", "Triangle", "Square"), 0),
                BoolParam("sync", "BPM Sync (cycles per beat)", False),
                ChoiceParam("wrap", "Edges", WRAP_MODES, 3)),
        glsl=WRAP_GLSL + """
float wave(float x) {
    if (p_shape == 1) return 1.0 - 4.0 * abs(fract(x / 6.2831853 + 0.25) - 0.5);
    if (p_shape == 2) return sin(x) >= 0.0 ? 1.0 : -1.0;
    return sin(x);
}
vec4 effect(sampler2D t, vec2 uv) {
    float ph = (p_sync != 0 ? u_beat : u_time) * p_speed * 6.2831853;
    vec2 px = uv * u_resolution;
    vec2 d = vec2(0.0);
    if (p_direction != 1) d.x = wave(px.y / p_wavelength * 6.2831853 + ph);
    if (p_direction != 0) d.y = wave(px.x / p_wavelength * 6.2831853 + ph * 1.13);
    return sample_wrap(t, uv + d * p_amplitude * u_texel, p_wrap);
}"""),
    EffectDefinition(
        "goo", "Goo", DISTORT,
        description="Organic, liquid warping (domain-warped noise).",
        params=(FloatParam("amount", "Amount", 40.0, 0.0, 300.0, 1.0, "px"),
                FloatParam("scale", "Scale", 2.5, 0.2, 20.0, 0.1),
                FloatParam("speed", "Speed", 0.25, 0.0, 3.0),
                ChoiceParam("wrap", "Edges", WRAP_MODES, 3)),
        glsl=WRAP_GLSL + NOISE_GLSL + """
vec4 effect(sampler2D t, vec2 uv) {
    vec2 q = uv * aspect() * p_scale;
    float tt = u_time * p_speed;
    vec2 w = vec2(fbm(q + vec2(0.0, tt)), fbm(q + vec2(5.2, 1.3) - vec2(tt, 0.0)));
    vec2 w2 = vec2(fbm(q + 3.0 * w + vec2(1.7, 9.2) + tt * 0.5), fbm(q + 3.0 * w + vec2(8.3, 2.8)));
    return sample_wrap(t, uv + (w2 - 0.5) * 2.0 * p_amount * u_texel, p_wrap);
}"""),
    EffectDefinition(
        "twisted", "Twisted", DISTORT,
        description="Twirls the image around a center.",
        params=(FloatParam("angle", "Angle", 180.0, -1080.0, 1080.0, 1.0, "°"),
                FloatParam("radius", "Radius", 0.5, 0.01, 1.5),
                FloatParam("speed", "Spin", 0.0, -360.0, 360.0, 1.0, "°/s"),
                FloatParam("center_x", "Center X", 0.0, -0.5, 0.5),
                FloatParam("center_y", "Center Y", 0.0, -0.5, 0.5)),
        glsl=WRAP_GLSL + """
vec4 effect(sampler2D t, vec2 uv) {
    vec2 ctr = vec2(0.5) + vec2(p_center_x, p_center_y);
    vec2 p = (uv - ctr) * aspect();
    float r = length(p);
    if (r < p_radius) {
        float k = 1.0 - r / p_radius;
        p = rot2(radians(p_angle + p_speed * u_time) * k * k) * p;
    }
    return sample_wrap(t, p / aspect() + ctr, 3);
}"""),
    # ================================================================ geometry
    EffectDefinition(
        "mirror", "Mirror", GEOMETRY,
        params=(ChoiceParam("mode", "Mode", ("Left → Right", "Right → Left", "Top → Bottom", "Bottom → Top",
                                             "Quad"), 0),
                FloatParam("position", "Axis Position", 0.5, 0.0, 1.0)),
        glsl="""
vec4 effect(sampler2D t, vec2 uv) {
    float a = p_position;
    if ((p_mode == 0 || p_mode == 4) && uv.x > a) uv.x = 2.0 * a - uv.x;
    if (p_mode == 1 && uv.x < a) uv.x = 2.0 * a - uv.x;
    if ((p_mode == 2 || p_mode == 4) && uv.y > a) uv.y = 2.0 * a - uv.y;
    if (p_mode == 3 && uv.y < a) uv.y = 2.0 * a - uv.y;
    return texture(t, clamp(uv, 0.0, 1.0));
}"""),
    EffectDefinition(
        "kaleidoscope", "Kaleidoscope", GEOMETRY,
        params=(IntParam("segments", "Segments", 6, 2, 32),
                FloatParam("rotation", "Rotation", 0.0, -180.0, 180.0, 1.0, "°"),
                FloatParam("speed", "Spin", 0.0, -180.0, 180.0, 1.0, "°/s"),
                FloatParam("zoom", "Zoom", 1.0, 0.1, 4.0),
                FloatParam("center_x", "Center X", 0.0, -0.5, 0.5),
                FloatParam("center_y", "Center Y", 0.0, -0.5, 0.5)),
        glsl=WRAP_GLSL + """
vec4 effect(sampler2D t, vec2 uv) {
    vec2 ctr = vec2(0.5) + vec2(p_center_x, p_center_y);
    vec2 p = (uv - ctr) * aspect();
    float r = length(p) / p_zoom;
    float a = atan(p.y, p.x) + radians(p_rotation + p_speed * u_time);
    float seg = 6.2831853 / float(p_segments);
    a = mod(a, seg);
    a = min(a, seg - a);
    vec2 q = vec2(cos(a), sin(a)) * r;
    return sample_wrap(t, q / aspect() + ctr, 3);
}"""),
    EffectDefinition(
        "tile", "Tile", GEOMETRY,
        params=(FloatParam("tiles_x", "Tiles X", 2.0, 1.0, 16.0, 0.1),
                FloatParam("tiles_y", "Tiles Y", 2.0, 1.0, 16.0, 0.1),
                BoolParam("mirror", "Mirror Alternate", False),
                FloatParam("offset_x", "Offset X", 0.0, -1.0, 1.0),
                FloatParam("offset_y", "Offset Y", 0.0, -1.0, 1.0)),
        glsl=WRAP_GLSL + """
vec4 effect(sampler2D t, vec2 uv) {
    vec2 q = uv * vec2(p_tiles_x, p_tiles_y) + vec2(p_offset_x, p_offset_y);
    return sample_wrap(t, q, p_mirror != 0 ? 3 : 2);
}"""),
    EffectDefinition(
        "slide", "Slide", GEOMETRY,
        description="Scrolls the image endlessly. Speed in frames per second (or per beat).",
        params=(FloatParam("speed_x", "Speed X", 0.1, -2.0, 2.0),
                FloatParam("speed_y", "Speed Y", 0.0, -2.0, 2.0),
                FloatParam("offset_x", "Offset X", 0.0, -1.0, 1.0),
                FloatParam("offset_y", "Offset Y", 0.0, -1.0, 1.0),
                BoolParam("sync", "BPM Sync (per beat)", False),
                ChoiceParam("wrap", "Edges", ("Repeat", "Mirror"), 0)),
        glsl=WRAP_GLSL + """
vec4 effect(sampler2D t, vec2 uv) {
    float tt = p_sync != 0 ? mod(u_beat, 4096.0) : mod(u_time, 4096.0);
    vec2 q = uv - vec2(p_speed_x, p_speed_y) * tt - vec2(p_offset_x, p_offset_y);
    return sample_wrap(t, q, p_wrap == 0 ? 2 : 3);
}"""),
    EffectDefinition(
        "tunnel", "Tunnel", GEOMETRY,
        description="Flies through an endless tunnel textured with the clip.",
        params=(FloatParam("speed", "Speed", 0.3, -3.0, 3.0),
                FloatParam("rotation", "Rotation Speed", 0.0, -1.0, 1.0),
                FloatParam("depth", "Depth", 0.25, 0.02, 2.0),
                IntParam("repeat", "Repeat", 2, 1, 8),
                ChoiceParam("shape", "Shape", ("Round", "Square"), 0),
                FloatParam("fade", "Depth Fade", 0.7),
                FloatParam("center_x", "Center X", 0.0, -0.5, 0.5),
                FloatParam("center_y", "Center Y", 0.0, -0.5, 0.5)),
        glsl=WRAP_GLSL + """
vec4 effect(sampler2D t, vec2 uv) {
    vec2 ctr = vec2(0.5) + vec2(p_center_x, p_center_y);
    vec2 p = (uv - ctr) * aspect();
    float r = p_shape == 0 ? length(p) : max(abs(p.x), abs(p.y));
    float a = fract(atan(p.y, p.x) / 6.2831853 + u_time * p_rotation) - 0.5;
    vec2 q = vec2(abs(a) * 2.0 * float(p_repeat), p_depth / max(r, 1e-3) + u_time * p_speed);
    vec4 c = sample_wrap(t, q, 3);
    c.rgb *= mix(1.0, smoothstep(0.0, 0.45, r), p_fade);
    return c;
}"""),
    EffectDefinition(
        "stingy_sphere", "Stingy Sphere", GEOMETRY,
        description="Wraps the clip around a spinning, lit sphere.",
        params=(FloatParam("radius", "Radius", 0.42, 0.05, 1.0),
                FloatParam("speed", "Spin", 0.1, -2.0, 2.0, 0.01, "rot/s"),
                FloatParam("zoom", "Texture Zoom", 1.0, 0.25, 6.0),
                FloatParam("light", "Lighting", 0.6),
                ChoiceParam("background", "Background", ("Black", "Transparent", "Original"), 0),
                FloatParam("center_x", "Center X", 0.0, -0.5, 0.5),
                FloatParam("center_y", "Center Y", 0.0, -0.5, 0.5)),
        glsl=WRAP_GLSL + """
vec4 effect(sampler2D t, vec2 uv) {
    vec2 ctr = vec2(0.5) + vec2(p_center_x, p_center_y);
    vec2 p = (uv - ctr) * aspect() / p_radius;
    float r2 = dot(p, p);
    vec4 bg = p_background == 0 ? vec4(0.0, 0.0, 0.0, 1.0) : (p_background == 1 ? vec4(0.0) : texture(t, uv));
    if (r2 >= 1.0) return bg;
    vec3 n = vec3(p.x, p.y, sqrt(1.0 - r2));
    float lon = atan(n.x, n.z) / 3.14159265 + u_time * p_speed * 2.0;
    float lat = asin(clamp(n.y, -1.0, 1.0)) / 3.14159265;
    vec4 c = sample_wrap(t, vec2(lon, lat) * p_zoom + 0.5, 3);
    float diff = max(dot(n, normalize(vec3(-0.45, -0.55, 0.75))), 0.0);
    c.rgb *= mix(1.0, 0.2 + 0.95 * diff, p_light);
    float edge = 1.0 - smoothstep(1.0 - 3.0 * u_texel.y / p_radius, 1.0, sqrt(r2));
    return mix(bg, c, edge);
}"""),
    EffectDefinition(
        "transform_fx", "Transform", GEOMETRY,
        description="An additional transform inside the effect chain (applied before the following effects, "
                    "with tiling). The clip transform positions the result in the composition.",
        params=(FloatParam("x", "Position X", 0.0, -1.0, 1.0),
                FloatParam("y", "Position Y", 0.0, -1.0, 1.0),
                FloatParam("scale", "Scale", 1.0, 0.05, 8.0),
                FloatParam("scale_x", "Scale X", 1.0, 0.05, 8.0),
                FloatParam("scale_y", "Scale Y", 1.0, 0.05, 8.0),
                FloatParam("rotation", "Rotation", 0.0, -360.0, 360.0, 1.0, "°"),
                ChoiceParam("wrap", "Edges", WRAP_MODES, 1)),
        glsl=WRAP_GLSL + """
vec4 effect(sampler2D t, vec2 uv) {
    vec2 p = (uv - 0.5 - vec2(p_x, p_y)) * aspect();
    p = rot2(-radians(p_rotation)) * p;
    p /= max(vec2(p_scale * p_scale_x, p_scale * p_scale_y), vec2(1e-4));
    return sample_wrap(t, p / aspect() + 0.5, p_wrap);
}"""),
    # ================================================================ gradient map / noise bands
    EffectDefinition(
        "gradient_map", "Gradient Map", COLOR,
        description="Maps brightness to a color gradient with up to 5 stops. 'RGB Independent' looks up each "
                    "channel separately (like TouchDesigner's Lookup TOP) for psychedelic color mixes.",
        params=(ChoiceParam("mode", "Lookup", ("Luma", "RGB Independent"), 0),
                IntParam("stops", "Stops", 3, 2, 5),
                BoolParam("even", "Even Spacing", True),
                ColorParam("color1", "Color 1", (0.0, 0.0, 0.0)),
                FloatParam("pos1", "Position 1", 0.0),
                ColorParam("color2", "Color 2", (0.85, 0.15, 0.55)),
                FloatParam("pos2", "Position 2", 0.5),
                ColorParam("color3", "Color 3", (1.0, 0.9, 0.35)),
                FloatParam("pos3", "Position 3", 1.0),
                ColorParam("color4", "Color 4", (0.2, 0.6, 1.0)),
                FloatParam("pos4", "Position 4", 1.0),
                ColorParam("color5", "Color 5", (1.0, 1.0, 1.0)),
                FloatParam("pos5", "Position 5", 1.0),
                FloatParam("offset", "Offset", 0.0, -1.0, 1.0),
                FloatParam("speed", "Cycle Speed", 0.0, -2.0, 2.0, 0.01, "/s"),
                BoolParam("wrap", "Wrap Around", False),
                FloatParam("amount", "Amount", 1.0)),
        glsl="""
vec3 gmap(float t) {
    int n = clamp(p_stops, 2, 5);
    vec3 col[5] = vec3[5](p_color1, p_color2, p_color3, p_color4, p_color5);
    float pos[5] = float[5](p_pos1, p_pos2, p_pos3, p_pos4, p_pos5);
    if (p_even != 0) {
        for (int i = 0; i < 5; i++) pos[i] = float(i) / float(n - 1);
    }
    t += p_offset + p_speed * mod(u_time, 3600.0);
    t = p_wrap != 0 ? fract(t) : clamp(t, 0.0, 1.0);
    if (t <= pos[0]) return col[0];
    for (int i = 1; i < 5; i++) {
        if (i >= n) break;
        if (t <= pos[i]) return mix(col[i - 1], col[i], clamp((t - pos[i - 1]) / max(pos[i] - pos[i - 1], 1e-5), 0.0, 1.0));
    }
    return col[n - 1];
}
vec4 effect(sampler2D t, vec2 uv) {
    vec4 c = texture(t, uv);
    vec3 m;
    if (p_mode == 1) m = vec3(gmap(c.r).r, gmap(c.g).g, gmap(c.b).b);
    else m = gmap(luma(c.rgb));
    c.rgb = mix(c.rgb, m, p_amount);
    return c;
}"""),
    EffectDefinition(
        "noise_bands", "Noise Bands", FX_VISUAL,
        description="Animated noise stripes (scan-line flicker) blended over the image.",
        params=(FloatParam("amount", "Amount", 0.6),
                FloatParam("bands", "Bands", 256.0, 2.0, 1080.0, 1.0),
                FloatParam("speed", "Speed", 8.0, 0.0, 60.0, 0.1, "/s"),
                FloatParam("softness", "Softness", 0.5),
                FloatParam("contrast", "Contrast", 1.0, 0.0, 4.0),
                ChoiceParam("blend", "Blend", ("Overlay", "Add", "Multiply", "Screen", "Soft Light"), 0),
                ChoiceParam("direction", "Direction", ("Horizontal", "Vertical"), 0),
                BoolParam("mono", "Monochrome", True),
                BoolParam("sync", "BPM Sync (per beat)", False)),
        glsl="""
vec3 band(float b, float tt) {
    float f = smoothstep(0.0, 1.0, fract(tt));
    vec3 a = vec3(hash12(vec2(b, floor(tt))), hash12(vec2(b + 17.3, floor(tt))), hash12(vec2(b + 41.7, floor(tt))));
    vec3 c = vec3(hash12(vec2(b, floor(tt) + 1.0)), hash12(vec2(b + 17.3, floor(tt) + 1.0)),
                  hash12(vec2(b + 41.7, floor(tt) + 1.0)));
    vec3 v = mix(a, c, f);
    return p_mono != 0 ? vec3(v.x) : v;
}
vec4 effect(sampler2D t, vec2 uv) {
    vec4 c = texture(t, uv);
    float coord = (p_direction == 0 ? uv.y : uv.x) * p_bands;
    float tt = p_sync != 0 ? u_beat : mod(u_time, 3600.0) * p_speed;
    float b = floor(coord);
    float w = smoothstep(1.0 - max(p_softness, 1e-3), 1.0, fract(coord));
    vec3 n = mix(band(b, tt), band(b + 1.0, tt), w);
    n = clamp((n - 0.5) * p_contrast + 0.5, 0.0, 1.0);
    vec3 r;
    if (p_blend == 1) r = min(c.rgb + n - 0.5, 1.0);
    else if (p_blend == 2) r = c.rgb * n * 2.0;
    else if (p_blend == 3) r = 1.0 - (1.0 - c.rgb) * (1.0 - n);
    else if (p_blend == 4) r = mix(2.0 * c.rgb * n + c.rgb * c.rgb * (1.0 - 2.0 * n),
                                  sqrt(c.rgb) * (2.0 * n - 1.0) + 2.0 * c.rgb * (1.0 - n), step(0.5, n));
    else r = mix(2.0 * c.rgb * n, 1.0 - 2.0 * (1.0 - c.rgb) * (1.0 - n), step(0.5, c.rgb));
    c.rgb = mix(c.rgb, clamp(r, 0.0, 1.0), p_amount);
    return c;
}"""),
]

assert len({d.id for d in EXTRA_EFFECTS}) == len(EXTRA_EFFECTS)
