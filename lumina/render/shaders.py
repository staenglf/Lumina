"""GLSL sources for the render pipeline.

Coordinate convention: textures store image row 0 (top of the picture) at
v = 0. Inside offscreen framebuffers we draw with ndc = uv * 2 - 1, so image
space (y down) maps directly to framebuffer rows. Only when presenting to a
window do we flip (u_flip = 1).
"""

from __future__ import annotations

from lumina.core.params import BOOL, CHOICE, COLOR, FILE, FLOAT, INT
from lumina.effects.base import EffectDefinition

QUAD_VS = """#version 330 core
out vec2 v_uv;
uniform int u_flip;
const vec2 P[4] = vec2[4](vec2(0.0, 0.0), vec2(1.0, 0.0), vec2(0.0, 1.0), vec2(1.0, 1.0));
void main() {
    v_uv = P[gl_VertexID];
    vec2 ndc = v_uv * 2.0 - 1.0;
    if (u_flip == 1) ndc.y = -ndc.y;
    gl_Position = vec4(ndc, 0.0, 1.0);
}
"""

# Converts the uploaded source (planar YUV 4:2:0, NV12, RGBA/BGRA) into an RGBA framebuffer.
CONVERT_FS = """#version 330 core
in vec2 v_uv;
out vec4 fragColor;
uniform int u_mode;          // 0 = RGBA (BGRA uploads are swizzled by GL), 1 = YUV420, 2 = NV12, 3 = RGBX
uniform sampler2D u_tex0;
uniform sampler2D u_tex1;
uniform sampler2D u_tex2;
uniform vec4 u_coef;          // y_scale, r_v, g_u, g_v
uniform vec2 u_coef2;         // b_u, y_offset
uniform int u_premul;         // 1 = premultiplied output (cross-fades, see UNPREMULTIPLY_FS)
void main() {
    if (u_mode == 0 || u_mode == 3) {
        fragColor = texture(u_tex0, v_uv);
        if (u_mode == 3) fragColor.a = 1.0;
        if (u_premul == 1) fragColor.rgb *= fragColor.a;
        return;
    }
    float y = (texture(u_tex0, v_uv).r - u_coef2.y) * u_coef.x;
    float u, v;
    if (u_mode == 2) {
        vec2 uv = texture(u_tex1, v_uv).rg;
        u = uv.r - 0.5;
        v = uv.g - 0.5;
    } else {
        u = texture(u_tex1, v_uv).r - 0.5;
        v = texture(u_tex2, v_uv).r - 0.5;
    }
    vec3 rgb = vec3(y + u_coef.y * v, y + u_coef.z * u + u_coef.w * v, y + u_coef2.x * u);
    fragColor = vec4(clamp(rgb, 0.0, 1.0), 1.0);
}
"""

# Back to straight alpha after a premultiplied cross-fade.
UNPREMULTIPLY_FS = """#version 330 core
in vec2 v_uv;
out vec4 fragColor;
uniform sampler2D u_tex;
void main() {
    vec4 c = texture(u_tex, v_uv);
    fragColor = c.a > 1e-5 ? vec4(min(c.rgb / c.a, 1.0), c.a) : vec4(0.0);
}
"""

BLEND_FUNCS = """
vec3 blend_mode(int m, vec3 b, vec3 s) {
    if (m == 1) return min(b + s, 1.0);                                   // Add
    if (m == 2) return b * s;                                             // Multiply
    if (m == 3) return 1.0 - (1.0 - b) * (1.0 - s);                       // Screen
    if (m == 4) return mix(2.0 * b * s, 1.0 - 2.0 * (1.0 - b) * (1.0 - s), step(0.5, b)); // Overlay
    if (m == 5) return abs(b - s);                                        // Difference
    if (m == 6) return max(b, s);                                         // Lighten
    if (m == 7) return min(b, s);                                         // Darken
    if (m == 8) return 1.0 - abs(1.0 - b - s);                            // Negate
    if (m == 9) return b + s - 2.0 * b * s;                               // Exclusion
    return s;                                                             // Normal
}
vec4 blend_over(vec4 base, vec4 src, float opacity, int mode) {
    float a = src.a * opacity;
    vec3 rgb = mix(base.rgb, blend_mode(mode, base.rgb, src.rgb), a);
    return vec4(rgb, a + base.a * (1.0 - a));
}
"""

# Places a layer (with fit transform) over the accumulated composition.
COMPOSITE_FS = """#version 330 core
in vec2 v_uv;
out vec4 fragColor;
uniform sampler2D u_base;
uniform sampler2D u_src;
uniform vec2 u_scale;
uniform float u_opacity;
uniform int u_mode;
""" + BLEND_FUNCS + """
void main() {
    vec4 b = texture(u_base, v_uv);
    vec2 suv = (v_uv - 0.5) * u_scale + 0.5;
    vec4 s = texture(u_src, suv);
    if (any(lessThan(suv, vec2(0.0))) || any(greaterThan(suv, vec2(1.0)))) s = vec4(0.0);
    fragColor = blend_over(b, s, u_opacity, u_mode);
}
"""

# Layer canvas: draws the layer's clip(s) with their transforms into a composition-sized,
# transparent framebuffer. Two inputs (A, B) are used for transitions and the crossfader.
LAYER_FS = """#version 330 core
in vec2 v_uv;
out vec4 fragColor;
uniform sampler2D u_texA;
uniform sampler2D u_texB;
uniform mat3 u_invA;          // composition uv -> clip uv
uniform mat3 u_invB;
uniform int u_hasA;
uniform int u_hasB;
uniform float u_wA;           // weights (include the clip opacity)
uniform float u_wB;
uniform int u_mode;           // 0 = weighted mix, 1 = fade through colour, 2 = dissolve
uniform float u_progress;
uniform vec3 u_color;
float hash12(vec2 p) {
    vec3 p3 = fract(vec3(p.xyx) * 0.1031);
    p3 += dot(p3, p3.yzx + 33.33);
    return fract((p3.x + p3.y) * p3.z);
}
vec4 sample_clip(sampler2D t, mat3 inv, int has) {
    if (has == 0) return vec4(0.0);
    vec3 p = inv * vec3(v_uv, 1.0);
    vec2 uv = p.xy / p.z;
    if (any(lessThan(uv, vec2(0.0))) || any(greaterThan(uv, vec2(1.0)))) return vec4(0.0);
    vec4 c = texture(t, uv);
    return vec4(c.rgb * c.a, c.a);   // premultiplied
}
void main() {
    vec4 a = sample_clip(u_texA, u_invA, u_hasA);
    vec4 b = sample_clip(u_texB, u_invB, u_hasB);
    vec4 r;
    if (u_mode == 1) {
        float q = u_progress < 0.5 ? u_progress * 2.0 : (1.0 - u_progress) * 2.0;
        vec4 base = u_progress < 0.5 ? a * u_wA : b * u_wB;
        r = mix(base, vec4(u_color, 1.0), q);
    } else if (u_mode == 2) {
        r = hash12(floor(gl_FragCoord.xy)) < u_progress ? b * u_wB : a * u_wA;
    } else {
        r = a * u_wA + b * u_wB;
    }
    r = clamp(r, 0.0, 1.0);
    fragColor = r.a > 1e-5 ? vec4(r.rgb / r.a, r.a) : vec4(0.0);
}
"""

# Copies a texture into a tap framebuffer (recording / NDI), optionally swapping R and B.
TAP_FS = """#version 330 core
in vec2 v_uv;
out vec4 fragColor;
uniform sampler2D u_tex;
uniform int u_swap_rb;
uniform int u_opaque;
void main() {
    vec4 c = texture(u_tex, v_uv);
    if (u_opaque == 1) c = vec4(c.rgb * c.a, 1.0);
    fragColor = u_swap_rb == 1 ? c.bgra : c;
}
"""

# RGB -> NV12 (BT.709, limited range) for encoders. Render target is (w, h*3/2); only the red
# channel is read back. Rows 0..h-1: luma; rows h..: interleaved U/V of 2x2 blocks.
TAP_NV12_FS = """#version 330 core
out vec4 fragColor;
uniform sampler2D u_tex;
uniform vec2 u_size;          // output image size (w, h)
uniform int u_opaque;
vec3 src(vec2 uv) {
    vec4 c = texture(u_tex, uv);
    return u_opaque == 1 ? c.rgb * c.a : c.rgb;
}
void main() {
    ivec2 p = ivec2(gl_FragCoord.xy);
    int h = int(u_size.y);
    float v;
    if (p.y < h) {
        vec3 c = src((vec2(p) + 0.5) / u_size);
        v = (16.0 + 219.0 * dot(c, vec3(0.2126, 0.7152, 0.0722))) / 255.0;
    } else {
        ivec2 q = ivec2(p.x / 2, p.y - h);
        vec3 c = src(vec2(2 * q + 1) / u_size);          // centre of the 2x2 block (bilinear average)
        float u = dot(c, vec3(-0.114572, -0.385428, 0.5));
        float w = dot(c, vec3(0.5, -0.454153, -0.045847));
        v = (128.0 + 224.0 * ((p.x & 1) == 0 ? u : w)) / 255.0;
    }
    fragColor = vec4(v, 0.0, 0.0, 1.0);
}
"""

# Mapping surface: polygon in normalized canvas coordinates.
SURFACE_VS = """#version 330 core
layout(location = 0) in vec2 a_pos;
void main() { gl_Position = vec4(a_pos * 2.0 - 1.0, 0.0, 1.0); }
"""

SURFACE_FS = """#version 330 core
out vec4 fragColor;
uniform sampler2D u_base;
uniform sampler2D u_src;
uniform vec2 u_size;          // canvas size in px
uniform mat3 u_inv;           // canvas (normalized) -> unit square
uniform vec2 u_scale;         // fit transform
uniform float u_opacity;
uniform int u_mode;
uniform int u_test;
uniform vec3 u_color;
""" + BLEND_FUNCS + """
vec4 test_pattern(vec2 uv) {
    vec2 g = uv * 8.0;
    vec2 fw = fwidth(g) * 1.5;
    vec2 d = abs(fract(g - 0.5) - 0.5) / max(fw, vec2(1e-5));
    float line = 1.0 - clamp(min(d.x, d.y), 0.0, 1.0);
    vec2 e = min(uv, 1.0 - uv) / max(fwidth(uv) * 3.0, vec2(1e-5));
    float border = 1.0 - clamp(min(e.x, e.y), 0.0, 1.0);
    float diag = 1.0 - clamp(min(abs(uv.x - uv.y), abs(uv.x + uv.y - 1.0)) / max(fwidth(uv.x) * 2.0, 1e-5), 0.0, 1.0);
    float checker = mod(floor(g.x) + floor(g.y), 2.0);
    vec3 col = u_color * (0.25 + 0.15 * checker);
    col = mix(col, vec3(1.0), max(max(line * 0.6, border), diag * 0.5));
    return vec4(col, 1.0);
}
void main() {
    vec2 pos = gl_FragCoord.xy / u_size;
    vec3 p = u_inv * vec3(pos, 1.0);
    vec2 uv = p.xy / p.z;
    vec4 s;
    if (u_test == 1) {
        s = test_pattern(uv);
    } else {
        vec2 suv = (uv - 0.5) * u_scale + 0.5;
        s = texture(u_src, suv);
        if (any(lessThan(suv, vec2(0.0))) || any(greaterThan(suv, vec2(1.0)))) s = vec4(0.0);
    }
    vec4 b = texture(u_base, pos);
    fragColor = blend_over(b, s, u_opacity, u_mode);
}
"""

# Displays a texture in a window (letterboxing is done with glViewport).
DISPLAY_FS = """#version 330 core
in vec2 v_uv;
out vec4 fragColor;
uniform sampler2D u_tex;
void main() { fragColor = vec4(texture(u_tex, v_uv).rgb, 1.0); }
"""

EFFECT_HEADER = """#version 330 core
in vec2 v_uv;
out vec4 fragColor;
uniform sampler2D u_tex;
uniform vec2 u_resolution;
uniform vec2 u_texel;
uniform float u_time;
uniform int u_pass;
uniform float u_beat;         // global BPM clock position in beats
uniform float u_bpm;
uniform vec4 u_audio;         // bass, mids, highs, volume (0..1, audio analysis)
uniform float u_rand;         // new random value every frame
uniform float u_rate;         // frame length relative to 60 fps (2.0 at 30 fps): scale per-frame steps
uniform sampler2D u_prev;     // feedback effects: this effect's previous output
uniform sampler2D u_matte;    // matte effects: person mask (red channel)
uniform int u_matte_state;    // 0 = not available here, 1 = valid, 2 = model delivers nothing
// Textures hold straight alpha: the colour of transparent pixels is hidden, not gone (a cut-out background).
// Effects that combine several pixels must weight them by alpha, otherwise that background reappears.
vec4 premul(vec4 c) { return vec4(c.rgb * c.a, c.a); }
vec4 unpremul(vec4 c) { return c.a > 1e-5 ? vec4(c.rgb / c.a, c.a) : vec4(0.0); }
// one colour channel from each of three samples; visible wherever one of them (or `base`) is
vec4 merge_rgb(vec4 r, vec4 g, vec4 b, float base) {
    float a = max(base, max(r.a, max(g.a, b.a)));
    return unpremul(vec4(r.r * r.a, g.g * g.a, b.b * b.a, a));
}
float luma(vec3 c) { return dot(c, vec3(0.2126, 0.7152, 0.0722)); }
vec3 rgb2hsv(vec3 c) {
    vec4 K = vec4(0.0, -1.0 / 3.0, 2.0 / 3.0, -1.0);
    vec4 p = mix(vec4(c.bg, K.wz), vec4(c.gb, K.xy), step(c.b, c.g));
    vec4 q = mix(vec4(p.xyw, c.r), vec4(c.r, p.yzx), step(p.x, c.r));
    float d = q.x - min(q.w, q.y);
    float e = 1.0e-10;
    return vec3(abs(q.z + (q.w - q.y) / (6.0 * d + e)), d / (q.x + e), q.x);
}
vec3 hsv2rgb(vec3 c) {
    vec4 K = vec4(1.0, 2.0 / 3.0, 1.0 / 3.0, 3.0);
    vec3 p = abs(fract(c.xxx + K.xyz) * 6.0 - K.www);
    return c.z * mix(K.xxx, clamp(p - K.xxx, 0.0, 1.0), c.y);
}
float hash12(vec2 p) {
    vec3 p3 = fract(vec3(p.xyx) * 0.1031);
    p3 += dot(p3, p3.yzx + 33.33);
    return fract((p3.x + p3.y) * p3.z);
}
"""

_GLSL_TYPES = {FLOAT: "float", INT: "int", BOOL: "int", CHOICE: "int", COLOR: "vec3", FILE: "sampler2D"}


# Temporal smoothing of a person mask (runs once per new mask, see RenderEngine._smoothed_matte).
MATTE_SMOOTH_FS = """#version 330 core
in vec2 v_uv;
out vec4 fragColor;
uniform sampler2D u_tex;
uniform sampler2D u_prev;
uniform float u_keep;
void main() {
    float m = texture(u_tex, v_uv).r;
    // never read u_prev on the first mask: it is uninitialised memory, and 0.0 * NaN is NaN for good
    if (u_keep > 0.0) {
        float p = texture(u_prev, v_uv).r;
        if (p >= 0.0 && p <= 1.0) m = mix(m, p, u_keep);
    }
    fragColor = vec4(m, 0.0, 0.0, 1.0);
}
"""


def effect_fragment_source(defn: EffectDefinition) -> str:
    lines = []
    for p in defn.params:
        lines.append(f"uniform {_GLSL_TYPES[p.kind]} p_{p.name};")
        if p.kind == FILE:
            lines.append(f"uniform int p_{p.name}_ok;")
            lines.append(f"uniform vec4 p_{p.name}_info;")
    for i in range(defn.history_taps):
        lines.append(f"uniform sampler2D u_hist{i};")
    for decl in defn.uniforms:
        lines.append(f"uniform {decl};")
    uniforms = "\n".join(lines)
    return f"{EFFECT_HEADER}\n{uniforms}\n{defn.glsl}\nvoid main() {{ fragColor = effect(u_tex, v_uv); }}\n"


# YUV -> RGB coefficients: (y_scale, r_v, g_u, g_v), (b_u, y_offset)
YUV_COEFFS = {
    (True, False): ((1.16438, 1.79274, -0.21325, -0.53291), (2.11240, 16 / 255)),   # BT.709 limited
    (True, True): ((1.0, 1.5748, -0.18732, -0.46812), (1.8556, 0.0)),              # BT.709 full
    (False, False): ((1.16438, 1.59603, -0.39176, -0.81297), (2.01723, 16 / 255)),  # BT.601 limited
    (False, True): ((1.0, 1.402, -0.34414, -0.71414), (1.772, 0.0)),               # BT.601 full
}
