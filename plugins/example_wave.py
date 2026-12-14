"""Example effect plugin: animated wave distortion.

Copy this file into %APPDATA%\\Lumina\\plugins (or the `plugins` folder next to
Lumina.exe), adjust it, and restart Lumina. The effect then appears in the
"Add Effect" menu under its category.
"""

from lumina.core.params import FloatParam
from lumina.effects.base import EffectDefinition, register_effect

register_effect(EffectDefinition(
    id="plugin.wave",
    name="Wave",
    category="Distort",
    params=(
        FloatParam("amplitude", "Amplitude", 12.0, 0.0, 100.0, 0.5, "px"),
        FloatParam("frequency", "Frequency", 6.0, 0.5, 40.0),
        FloatParam("speed", "Speed", 1.0, -10.0, 10.0),
    ),
    glsl="""
vec4 effect(sampler2D t, vec2 uv) {
    float phase = uv.y * p_frequency * 6.28318 + u_time * p_speed;
    uv.x += sin(phase) * p_amplitude * u_texel.x;
    return texture(t, uv);
}""",
), replace=True)
