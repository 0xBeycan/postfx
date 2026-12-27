"""Pipeline orchestration — the processing order is fixed and critical here.

process(): sRGB float [0,1] in, processed sRGB float [0,1] out. The order must
not change (halation must be in linear space, grain in sRGB, etc.).
"""

import numpy as np

from . import color, ops
from .theme import DEFAULTS, load_theme


class SensorNoiseClip:
    """The state a video clip's sensor grain carries from frame to frame.

    Make one per clip and pass it to process(..., clip=) for every frame, in
    order, each frame with its own seed (e.g. base seed + frame index). A sensor
    grain then runs through an AR(1) process in time (ops.sensor_step): its level
    stays the theme's and consecutive frames' grain correlates by the theme's
    grain.rho, so it drifts as a phone's temporal noise reduction leaves it,
    instead of boiling (a fresh draw per frame) or sticking (one draw for all).
    A frame with the previous frame's seed keeps the previous grain (a fixed
    seed is a frozen grain). Other grain kinds ignore it.
    """

    def __init__(self):
        self.fields = None
        self.seed = None

    def step(self, fresh, rho, seed):
        """The fields of the next frame, drawn as `fresh` from `seed`."""
        if self.fields is not None and seed == self.seed and self.fields.shape == fresh.shape:
            return self.fields
        self.fields = ops.sensor_step(self.fields, fresh, rho)
        self.seed = seed
        return self.fields


def process(img, theme, condition=None, strength=1.0, seed=0, clip=None):
    """Apply a theme + condition + global strength to a single image.

    img      : float32 [0,1] sRGB, HxWx3
    theme    : theme dict merged with DEFAULTS (output of theme.load_theme)
    condition: {'grain','chroma_noise','halation'} multipliers, or None
    strength : 0=original, 1=full theme, 1.5=over (linear blend/extrapolate)
    seed     : integer for grain determinism
    clip     : a SensorNoiseClip the caller keeps across a video's frames, or
               None (a still): a sensor grain then drifts in time (AR(1))
    """
    condition = condition or {}
    grain_mul = condition.get("grain", 1.0)
    chroma_mul = condition.get("chroma_noise", 1.0)
    hal_mul = condition.get("halation", 1.0)

    original = img
    t = theme

    # 1. sRGB -> linear
    lin = color.srgb_to_linear(img)

    # 2. White balance (Bradford)
    wb = t["white_balance"]
    lin = color.apply_matrix(lin, color.white_balance_matrix(wb["temp"], wb["tint"]))

    # 3. Exposure
    lin = ops.exposure(lin, t["exposure"]["stops"])

    # 4. Highlight rolloff
    hr = t["highlight_rolloff"]
    lin = ops.highlight_rolloff(lin, hr["knee"], hr["strength"])

    # 5. Lift / Gamma / Gain
    lgg = t["lift_gamma_gain"]
    lin = ops.lift_gamma_gain(lin, lgg["lift"], lgg["gamma"], lgg["gain"])

    # 6. Split toning
    st = t["split_toning"]
    lin = ops.split_toning(lin, st["shadow"], st["highlight"], st["strength"])

    # 7. Tone curve
    tc = t["tone_curve"]
    lin = ops.tone_curve(lin, tc["strength"], tc["pivot"])

    # 8. Vibrance + Saturation
    vs = t["vibrance"]
    lin = ops.vibrance_saturation(lin, vs["vibrance"], vs["saturation"],
                                  vs.get("skin_protect", 0.5))

    # 9. Halation / bloom (in linear space)
    ha = t["halation"]
    lin = ops.halation(lin, ha["threshold"], ha["radius_frac"], ha["tint"],
                       ha["strength"] * hal_mul)

    # 10. Linear -> sRGB
    srgb = color.linear_to_srgb(lin)

    # 10b. Optional creative LUT (.cube), display-referred. Skipped if unset.
    lut_cfg = t.get("lut", {})
    if lut_cfg.get("file"):
        srgb = ops.apply_lut(srgb, ops.load_cube_lut(lut_cfg["file"]),
                             lut_cfg.get("intensity", 1.0))

    # 11. Barrel/pincushion distortion
    srgb = ops.barrel_distortion(srgb, t["distortion"]["k"])

    # 12. Chromatic aberration
    srgb = ops.chromatic_aberration(srgb, t["chromatic_aberration"]["amount"])

    # 13. Vignette
    vg = t["vignette"]
    srgb = ops.vignette(srgb, vg["strength"], vg["feather"], vg.get("roundness", 1.0))

    # 14. Black point lift
    srgb = ops.black_point_lift(srgb, t["black_point"]["lift"])

    # 15. Clarity / local contrast
    cl = t["clarity"]
    srgb = ops.clarity(srgb, cl["amount"], cl["radius_frac"])

    # 16. Grain (condition multipliers here): film grain (luminance-weighted)
    #     or sensor noise (Poisson-Gaussian over the tones, view-scaled)
    gr = t["grain"]
    if gr.get("kind", "film") == "sensor":
        srgb = _sensor_grain(srgb, gr, grain_mul, chroma_mul, seed, clip)
    else:
        srgb = ops.grain(srgb, gr["luma"] * grain_mul, gr["chroma"] * chroma_mul,
                         gr["size"], gr.get("floor", 0.1), seed)

    # 17. Sharpening (+ optional halo)
    sh = t["sharpen"]
    srgb = ops.sharpen(srgb, sh["amount"], sh["radius_frac"], sh.get("halo", 0.0))

    srgb = np.clip(srgb, 0.0, 1.0)

    # Global strength: linearly blend/extrapolate the whole effect vs original.
    # (18. JPEG re-encode is applied in the save step.)
    if strength != 1.0:
        srgb = np.clip(original + float(strength) * (srgb - original), 0.0, 1.0)

    return srgb.astype(np.float32)


def _sensor_grain(srgb, gr, grain_mul, chroma_mul, seed, clip):
    """Step 16 for grain kind 'sensor': the condition's grain multiplier scales
    the level, its chroma_noise multiplier the chroma ratio and the blotches."""
    level = gr["level"] * grain_mul
    blotch = gr["blotch"] * chroma_mul
    if level <= 0 and blotch <= 0:
        return srgb
    h, w = srgb.shape[:2]
    f = ops.sensor_view_scale(gr["device_mp"], h, w)
    fields = ops.sensor_fields(h, w, gr["grain_px"], f, seed)
    if clip is not None:
        fields = clip.step(fields, gr["rho"], seed)
    return ops.sensor_noise(srgb, fields, level, gr["chroma_ratio"] * chroma_mul,
                            blotch, gr["grain_px"], f)


def resolve_theme(theme):
    """If theme is a name/path (str), load it; if already a dict, use as-is."""
    if isinstance(theme, str):
        return load_theme(theme)
    if isinstance(theme, dict) and "name" not in theme:
        # a raw/partial dict was given — fill with defaults
        from .theme import _deep_merge
        merged = _deep_merge(DEFAULTS, theme)
        merged.setdefault("name", "<inline>")
        merged.setdefault("description", "")
        return merged
    return theme
