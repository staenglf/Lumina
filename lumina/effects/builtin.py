"""Built-in effects. Each one is a GLSL snippet plus parameter specs (see base.py)."""

from lumina.core.params import BoolParam, ChoiceParam, ColorParam, FloatParam, IntParam
from lumina.effects.base import EffectDefinition, register_effect
from lumina.effects.builtin_more import EXTRA_EFFECTS, strobe_rate_hz  # noqa: F401  (re-export)

COLOR = "Color"
FX = "Visual"
BLUR = "Blur & Sharpen"
STYLIZE = "Stylize"

BUILTIN_EFFECTS = [
    # ------------------------------------------------------------ color
    EffectDefinition(
        "brightness", "Brightness", COLOR,
        params=(FloatParam("amount", "Brightness", 0.0, -1.0, 1.0),),
        glsl="""
vec4 effect(sampler2D t, vec2 uv) {
    vec4 c = texture(t, uv);
    c.rgb = clamp(c.rgb + p_amount, 0.0, 1.0);
    return c;
}"""),
    EffectDefinition(
        "contrast", "Contrast", COLOR,
        params=(FloatParam("amount", "Contrast", 1.0, 0.0, 3.0),),
        glsl="""
vec4 effect(sampler2D t, vec2 uv) {
    vec4 c = texture(t, uv);
    c.rgb = clamp((c.rgb - 0.5) * p_amount + 0.5, 0.0, 1.0);
    return c;
}"""),
    EffectDefinition(
        "saturation", "Saturation", COLOR,
        params=(FloatParam("amount", "Saturation", 1.0, 0.0, 3.0),),
        glsl="""
vec4 effect(sampler2D t, vec2 uv) {
    vec4 c = texture(t, uv);
    c.rgb = clamp(mix(vec3(luma(c.rgb)), c.rgb, p_amount), 0.0, 1.0);
    return c;
}"""),
    EffectDefinition(
        "hue", "Hue Rotate", COLOR,
        params=(FloatParam("shift", "Hue Shift", 0.0, -180.0, 180.0, 1.0, "°"),
                FloatParam("speed", "Rotate Speed", 0.0, -360.0, 360.0, 1.0, "°/s")),
        glsl="""
vec4 effect(sampler2D t, vec2 uv) {
    vec4 c = texture(t, uv);
    vec3 hsv = rgb2hsv(c.rgb);
    hsv.x = fract(hsv.x + (p_shift + p_speed * mod(u_time, 3600.0)) / 360.0);
    c.rgb = hsv2rgb(hsv);
    return c;
}"""),
    EffectDefinition(
        "gamma", "Gamma", COLOR,
        params=(FloatParam("gamma", "Gamma", 1.0, 0.1, 4.0),),
        glsl="""
vec4 effect(sampler2D t, vec2 uv) {
    vec4 c = texture(t, uv);
    c.rgb = pow(max(c.rgb, 0.0), vec3(1.0 / p_gamma));
    return c;
}"""),
    EffectDefinition(
        "rgb_adjust", "RGB Adjust", COLOR,
        params=(
            FloatParam("red", "Red", 1.0, 0.0, 2.0),
            FloatParam("green", "Green", 1.0, 0.0, 2.0),
            FloatParam("blue", "Blue", 1.0, 0.0, 2.0),
            FloatParam("offset", "Offset", 0.0, -0.5, 0.5),
        ),
        glsl="""
vec4 effect(sampler2D t, vec2 uv) {
    vec4 c = texture(t, uv);
    c.rgb = clamp(c.rgb * vec3(p_red, p_green, p_blue) + p_offset, 0.0, 1.0);
    return c;
}"""),
    EffectDefinition(
        "invert", "Invert RGB", COLOR,
        params=(FloatParam("amount", "Amount", 1.0), BoolParam("red", "Red", True),
                BoolParam("green", "Green", True), BoolParam("blue", "Blue", True)),
        glsl="""
vec4 effect(sampler2D t, vec2 uv) {
    vec4 c = texture(t, uv);
    vec3 inv = vec3(p_red != 0 ? 1.0 - c.r : c.r, p_green != 0 ? 1.0 - c.g : c.g, p_blue != 0 ? 1.0 - c.b : c.b);
    c.rgb = mix(c.rgb, inv, p_amount);
    return c;
}"""),
    EffectDefinition(
        "grayscale", "Grayscale", COLOR,
        params=(FloatParam("amount", "Amount", 1.0),),
        glsl="""
vec4 effect(sampler2D t, vec2 uv) {
    vec4 c = texture(t, uv);
    c.rgb = mix(c.rgb, vec3(luma(c.rgb)), p_amount);
    return c;
}"""),
    EffectDefinition(
        "colorize", "Colorize", COLOR,
        params=(ColorParam("color", "Color", (1.0, 0.45, 0.15)), FloatParam("amount", "Amount", 1.0)),
        glsl="""
vec4 effect(sampler2D t, vec2 uv) {
    vec4 c = texture(t, uv);
    float l = luma(c.rgb);
    vec3 duo = l < 0.5 ? mix(vec3(0.0), p_color, l * 2.0) : mix(p_color, vec3(1.0), (l - 0.5) * 2.0);
    c.rgb = mix(c.rgb, duo, p_amount);
    return c;
}"""),
    # ------------------------------------------------------------ blur / sharpen
    EffectDefinition(
        "blur", "Blur", BLUR, passes=2,
        params=(FloatParam("radius", "Radius", 6.0, 0.0, 60.0, 0.5, "px"),),
        glsl="""
vec4 effect(sampler2D t, vec2 uv) {
    if (p_radius < 0.01) return texture(t, uv);
    vec2 dir = (u_pass == 0 ? vec2(u_texel.x, 0.0) : vec2(0.0, u_texel.y)) * (p_radius / 8.0);
    vec4 acc = vec4(0.0);
    float wsum = 0.0;
    for (int i = -8; i <= 8; i++) {
        float x = float(i);
        float w = exp(-x * x / 24.0);
        vec4 s = texture(t, uv + dir * x);
        acc += vec4(s.rgb * s.a, s.a) * w;      // premultiplied: transparent pixels add no colour (dark fringes)
        wsum += w;
    }
    return acc.a > 1e-5 ? vec4(acc.rgb / acc.a, acc.a / wsum) : vec4(0.0);
}"""),
    EffectDefinition(
        "sharpen", "Sharpen", BLUR,
        params=(FloatParam("amount", "Amount", 1.0, 0.0, 5.0), FloatParam("radius", "Radius", 1.0, 0.5, 4.0, 0.1, "px")),
        glsl="""
vec4 effect(sampler2D t, vec2 uv) {
    vec4 c = texture(t, uv);
    vec2 o = u_texel * p_radius;
    vec3 n = texture(t, uv + vec2(o.x, 0)).rgb + texture(t, uv - vec2(o.x, 0)).rgb
           + texture(t, uv + vec2(0, o.y)).rgb + texture(t, uv - vec2(0, o.y)).rgb;
    c.rgb = clamp(c.rgb + (c.rgb - n * 0.25) * p_amount, 0.0, 1.0);
    return c;
}"""),
    # ------------------------------------------------------------ visual
    EffectDefinition(
        "noise", "Noise", FX,
        params=(FloatParam("amount", "Amount", 0.2), BoolParam("mono", "Monochrome", True), BoolParam("animated", "Animated", True)),
        glsl="""
vec4 effect(sampler2D t, vec2 uv) {
    vec4 c = texture(t, uv);
    float seed = p_animated != 0 ? floor(u_time * 30.0) : 0.0;
    vec2 p = floor(uv * u_resolution) + seed * vec2(17.13, 31.71);
    vec3 n = p_mono != 0 ? vec3(hash12(p)) : vec3(hash12(p), hash12(p + 7.3), hash12(p + 13.7));
    c.rgb = clamp(c.rgb + (n - 0.5) * p_amount, 0.0, 1.0);
    return c;
}"""),
    EffectDefinition(
        "pixelate", "Pixelate", STYLIZE,
        params=(FloatParam("size", "Cell Size", 16.0, 1.0, 200.0, 1.0, "px"),),
        glsl="""
vec4 effect(sampler2D t, vec2 uv) {
    vec2 cell = max(p_size, 1.0) * u_texel;
    return texture(t, (floor(uv / cell) + 0.5) * cell);
}"""),
    EffectDefinition(
        "posterize", "Posterize", STYLIZE,
        params=(IntParam("levels", "Levels", 6, 2, 32),),
        glsl="""
vec4 effect(sampler2D t, vec2 uv) {
    vec4 c = texture(t, uv);
    float l = float(p_levels);
    c.rgb = floor(c.rgb * l) / (l - 1.0);
    c.rgb = clamp(c.rgb, 0.0, 1.0);
    return c;
}"""),
    EffectDefinition(
        "edge", "Edge Detection", STYLIZE,
        description="Sobel edges. 'Draw on Image' paints the edges in Edge Color over the picture "
                    "(cartoon outlines); Width samples further apart for thicker lines.",
        params=(FloatParam("strength", "Strength", 1.5, 0.0, 6.0), FloatParam("mix", "Original Mix", 0.0),
                BoolParam("invert", "Invert", False), BoolParam("color", "Keep Color", False),
                ColorParam("edge_color", "Edge Color", (1.0, 1.0, 1.0)),
                FloatParam("width", "Width", 1.0, 0.5, 12.0, 0.1, "px"),
                BoolParam("overlay", "Draw on Image", False)),
        glsl="""
// transparent neighbours count as "same as here": their hidden colour must not draw edges
float edge_luma(sampler2D t, vec2 uv, float here) {
    vec4 n = texture(t, uv);
    return mix(here, luma(n.rgb), n.a);
}
vec4 effect(sampler2D t, vec2 uv) {
    vec2 o = u_texel * p_width;
    vec4 c = texture(t, uv);
    float lc = luma(c.rgb);
    float tl = edge_luma(t, uv + vec2(-o.x, -o.y), lc);
    float tc = edge_luma(t, uv + vec2(0.0, -o.y), lc);
    float tr = edge_luma(t, uv + vec2(o.x, -o.y), lc);
    float ml = edge_luma(t, uv + vec2(-o.x, 0.0), lc);
    float mr = edge_luma(t, uv + vec2(o.x, 0.0), lc);
    float bl = edge_luma(t, uv + vec2(-o.x, o.y), lc);
    float bc = edge_luma(t, uv + vec2(0.0, o.y), lc);
    float br = edge_luma(t, uv + vec2(o.x, o.y), lc);
    float gx = -tl - 2.0 * ml - bl + tr + 2.0 * mr + br;
    float gy = -tl - 2.0 * tc - tr + bl + 2.0 * bc + br;
    float e = clamp(length(vec2(gx, gy)) * p_strength, 0.0, 1.0);
    if (p_invert != 0) e = 1.0 - e;
    if (p_overlay != 0) {
        c.rgb = mix(c.rgb, mix(p_edge_color, c.rgb, p_mix), e);
        return c;
    }
    vec3 edge = (p_color != 0 ? c.rgb : p_edge_color) * e;
    c.rgb = mix(edge, c.rgb, p_mix);
    return c;
}"""),
    EffectDefinition(
        "threshold", "Threshold", STYLIZE,
        params=(FloatParam("level", "Level", 0.5), FloatParam("softness", "Softness", 0.02, 0.0, 0.5),
                ColorParam("dark", "Dark", (0.0, 0.0, 0.0)), ColorParam("light", "Light", (1.0, 1.0, 1.0))),
        glsl="""
vec4 effect(sampler2D t, vec2 uv) {
    vec4 c = texture(t, uv);
    float l = luma(c.rgb);
    float s = smoothstep(p_level - p_softness - 1e-4, p_level + p_softness + 1e-4, l);
    c.rgb = mix(p_dark, p_light, s);
    return c;
}"""),
    EffectDefinition(
        "rgb_split", "RGB Split", FX,
        params=(FloatParam("amount", "Amount", 8.0, 0.0, 80.0, 0.5, "px"), FloatParam("angle", "Angle", 0.0, 0.0, 360.0, 1.0, "°"),
                ChoiceParam("mode", "Mode", ("Linear", "Radial (Chromatic)"), 0)),
        glsl="""
vec4 effect(sampler2D t, vec2 uv) {
    vec2 off;
    if (p_mode == 1) {
        off = (uv - 0.5) * p_amount * 4.0 * u_texel;
    } else {
        float a = radians(p_angle);
        off = vec2(cos(a), sin(a)) * p_amount * u_texel;
    }
    vec4 c = texture(t, uv);
    return merge_rgb(texture(t, uv + off), c, texture(t, uv - off), c.a);
}"""),
    EffectDefinition(
        "vignette", "Vignette", FX,
        params=(FloatParam("amount", "Amount", 0.8), FloatParam("radius", "Radius", 0.75, 0.0, 1.5),
                FloatParam("softness", "Softness", 0.45, 0.01, 1.0)),
        glsl="""
vec4 effect(sampler2D t, vec2 uv) {
    vec4 c = texture(t, uv);
    float d = distance(uv, vec2(0.5)) * 1.41421;
    float v = smoothstep(p_radius, p_radius - p_softness, d);
    c.rgb *= mix(1.0, v, p_amount);
    return c;
}"""),
]


def register_builtin_effects() -> None:
    for definition in BUILTIN_EFFECTS + EXTRA_EFFECTS:
        register_effect(definition, replace=True)
