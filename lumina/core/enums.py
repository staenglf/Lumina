"""Shared enumerations used by models, renderer and UI.

The order of BLEND_MODES matters: the index is passed to the GLSL compositing
shader (see lumina/render/shaders.py, function `blend_mode`). New modes must be
appended here AND implemented in the shader.
"""

BLEND_MODES: tuple[str, ...] = (
    "Normal",
    "Add",
    "Multiply",
    "Screen",
    "Overlay",
    "Difference",
    "Lighten",
    "Darken",
    "Negate",
    "Exclusion",
)

FIT = "fit"
FILL = "fill"
STRETCH = "stretch"
FIT_MODES: tuple[str, ...] = (FIT, FILL, STRETCH)
FIT_LABELS = {FIT: "Fit", FILL: "Fill", STRETCH: "Stretch"}


def blend_index(name: str) -> int:
    try:
        return BLEND_MODES.index(name)
    except ValueError:
        return 0


def fit_scale(src_w: float, src_h: float, dst_w: float, dst_h: float, mode: str) -> tuple[float, float]:
    """Return the UV scale that maps container UVs to content UVs.

    content_uv = (container_uv - 0.5) * scale + 0.5
    Scale > 1 leaves empty borders (fit), scale < 1 crops (fill).
    """
    if src_w <= 0 or src_h <= 0 or dst_w <= 0 or dst_h <= 0 or mode == STRETCH:
        return 1.0, 1.0
    kx, ky = dst_w / src_w, dst_h / src_h
    k = min(kx, ky) if mode == FIT else max(kx, ky)
    frac_x = src_w * k / dst_w
    frac_y = src_h * k / dst_h
    return 1.0 / frac_x, 1.0 / frac_y


# Clip transitions (index is passed to the layer shader, see render/shaders.LAYER_FS).
CUT = "Cut"
TRANSITIONS: tuple[str, ...] = ("Cut", "Crossfade", "Fade to Black", "Fade to White", "Dissolve")
GLOBAL_TRANSITION = "Global"   # layer setting: use the deck's default transition


def transition_index(name: str) -> int:
    try:
        return TRANSITIONS.index(name)
    except ValueError:
        return 0
