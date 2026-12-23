"""Effect presets shipped with Lumina.

They are loaded before the user's preset files (a user preset with the same
name wins) and are not written to the preset folder unless the user saves them.

RazziaCam: the three camera looks of the TouchDesigner project "RazziaCam.toe",
rebuilt with Lumina effects (values converted from TD's 640x360 camera to a
~1280x720 working resolution):

* A  Neon edge trails: two layers with the same camera
       layer 1  "RazziaCam A1 - Base"        (blurred camera, blend Normal)
       layer 2  "RazziaCam A2 - Edge Trails" (set the layer blend mode to Negate)
     then "RazziaCam A3 - Color" as *Mix effects* of the A2 clip (inspector: "Mix effects (while
     playing)"), so the gradient over the mix is only active while look A plays.
* B  Comic: posterize, desaturate, brighten, green + black outlines.
* C  Ghost: inverted high-contrast negative, rising trails, horizontal wobble,
     flickering noise bands, teal/violet gradient.
"""

from __future__ import annotations


def _fx(effect: str, **values) -> dict:
    return {"effect": effect, "enabled": True, "values": values}


FACTORY_PRESETS: dict[str, list[dict]] = {
    "RazziaCam A1 - Base": [
        _fx("blur", radius=20.0),
    ],
    "RazziaCam A2 - Edge Trails": [
        _fx("edge", strength=2.0),
        _fx("displace", source=1, amount=25.0, scale=1.0, speed=0.1, wrap=3),
        _fx("trails", amount=0.98, mode=1),
    ],
    "RazziaCam A3 - Color": [
        _fx("gradient_map", mode=1, stops=5, even=False,
            color1=[1.0, 1.0, 1.0], pos1=0.0,
            color2=[0.659, 0.571, 0.0], pos2=0.188,
            color3=[1.0, 0.0, 0.95], pos3=0.36,
            color4=[0.056, 0.0, 0.837], pos4=0.543,
            color5=[0.0, 0.0, 0.0], pos5=0.782),
    ],
    "RazziaCam B - Comic": [
        _fx("posterize", levels=7),
        _fx("saturation", amount=0.3),
        _fx("exposure", stops=0.38),
        _fx("edge", strength=1.0, overlay=True, edge_color=[0.0, 0.5, 0.088], width=3.5),
        _fx("edge", strength=1.5, overlay=True, edge_color=[0.0, 0.0, 0.0], width=1.0),
    ],
    "RazziaCam C - Ghost": [
        _fx("invert"),
        _fx("levels", gamma=0.3),
        _fx("contrast", amount=3.0),
        _fx("trails", amount=0.96, mode=1, drift_y=3.0),
        _fx("displace", source=1, amount=160.0, scale=0.4, speed=0.1, wrap=3, weight_x=1.0, weight_y=0.0),
        _fx("noise_bands", amount=0.6, bands=256.0, speed=10.0, softness=0.3, blend=0),
        _fx("gradient_map", mode=1, stops=3, even=False,
            color1=[0.0, 0.0, 0.0], pos1=0.0,
            color2=[0.0, 0.8, 0.547], pos2=0.543,
            color3=[0.315, 0.2, 0.5], pos3=1.0),
    ],
}
