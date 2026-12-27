"""Grain kind 'sensor': the YAML surface, the noise model and the video clip's AR(1)."""

import numpy as np
import pytest

from postfx import SensorNoiseClip, load_theme, ops, theme
from postfx.pipeline import process, resolve_theme


def _grey(h=96, w=128, v=ops.SENSOR_MID_GREY):
    return np.full((h, w, 3), v, np.float32)


def _sensor(**grain):
    return resolve_theme({"grain": {"kind": "sensor", **grain}})


def _luma(img):
    return img @ ops.LUMA


def test_unknown_grain_kind_rejected():
    with pytest.raises(ValueError, match="grain.kind"):
        theme.validate({"grain": {"kind": "plastic"}})


def test_film_is_the_default_kind():
    assert theme.DEFAULTS["grain"]["kind"] == "film"
    assert load_theme("portra_400")["grain"]["kind"] == "film"


@pytest.mark.parametrize("name", ["phone_clean", "phone_indoor", "phone_low_light", "phone_video"])
def test_sensor_themes_load_as_sensor(name):
    gr = load_theme(name)["grain"]
    assert gr["kind"] == "sensor" and gr["level"] > 0


def test_level_is_8bit_levels_at_mid_grey():
    """At view scale 1 (device_mp 0) and white noise (grain_px 0), luma sigma at mid grey == level / 255."""
    out = process(_grey(256, 256), _sensor(level=4.0, grain_px=0.0, chroma_ratio=0.0), {}, 1.0, 3)
    assert _luma(out).std() == pytest.approx(4.0 / 255.0, rel=0.03)


def test_noise_fades_to_zero_at_white_and_black_and_is_capped_in_shadows():
    white = _grey(v=1.0)
    fields = ops.sensor_fields(96, 128, 0.0, 1.0, 1)
    assert np.array_equal(ops.sensor_noise(white, fields, level=4.0), white)
    black = _grey(v=0.0)
    assert np.array_equal(ops.sensor_noise(black, fields, level=4.0, blotch=4.0), black)
    tone = ops.sensor_tone(np.array([0.0, 0.02, 0.12, 0.2, ops.SENSOR_MID_GREY, 0.8], np.float32))
    assert tone[0] == 0.0 and tone[1] < 0.2                  # near black stays clean
    assert tone[2] == pytest.approx(ops.SENSOR_SHADOW_CAP)   # the shadows' cap
    assert tone[4] == pytest.approx(1.0, rel=1e-5)
    assert tone[3] > tone[4] > tone[5]     # more sRGB noise in the darks, as the sRGB slope gives


def test_view_scale_lowers_the_level():
    """The same device seen smaller (more device megapixels per frame px) is less noisy."""
    near = process(_grey(), _sensor(level=4.0, device_mp=0.0), {}, 1.0, 2)
    far = process(_grey(), _sensor(level=4.0, device_mp=12.0), {}, 1.0, 2)
    assert _luma(far).std() < _luma(near).std()


def test_condition_multiplies_level():
    t = _sensor(level=2.0, grain_px=0.0)
    one = process(_grey(), t, {"grain": 1.0}, 1.0, 4)
    two = process(_grey(), t, {"grain": 2.0}, 1.0, 4)
    assert _luma(two - _grey()).std() == pytest.approx(2 * _luma(one - _grey()).std(), rel=1e-3)


def test_blotches_only_in_the_shadows():
    fields = ops.sensor_fields(96, 128, 1.0, 1.0, 5)
    mid, dark = _grey(), _grey(v=0.12)
    assert np.array_equal(ops.sensor_noise(mid, fields, level=0.0, blotch=3.0), mid)
    assert np.abs(ops.sensor_noise(dark, fields, level=0.0, blotch=3.0) - dark).max() > 1.0 / 255.0


def test_deterministic_per_seed():
    t = load_theme("phone_low_light")
    a = process(_grey(), t, {}, 1.0, 9)
    assert np.array_equal(a, process(_grey(), t, {}, 1.0, 9))
    assert not np.array_equal(a, process(_grey(), t, {}, 1.0, 10))


def _clip_residuals(t, frames, seed_of):
    clip = SensorNoiseClip()
    src = _grey(128, 128)
    return [_luma(process(src, t, {}, 1.0, seed_of(i), clip=clip) - src) for i in range(frames)]


@pytest.mark.parametrize("rho", [0.5, 0.85])
def test_clip_keeps_level_and_correlates_by_rho(rho):
    t = _sensor(level=4.0, grain_px=1.0, chroma_ratio=0.0, rho=rho)
    res = _clip_residuals(t, 24, lambda i: 100 + i)
    still = _luma(process(_grey(128, 128), t, {}, 1.0, 100) - _grey(128, 128)).std()
    stds = np.array([r.std() for r in res])
    assert np.allclose(stds, still, rtol=0.08)          # the level stays the still's
    corr = [np.corrcoef(a.ravel(), b.ravel())[0, 1] for a, b in zip(res, res[1:])]
    assert np.mean(corr) == pytest.approx(rho, abs=0.03)


def test_clip_with_a_fixed_seed_freezes_the_grain():
    t = _sensor(level=4.0, rho=0.85)
    res = _clip_residuals(t, 4, lambda i: 7)
    assert all(np.array_equal(res[0], r) for r in res[1:])


def test_film_grain_ignores_the_clip(rgb_image):
    t = load_theme("portra_400")
    assert np.array_equal(process(rgb_image, t, {}, 1.0, 3, clip=SensorNoiseClip()),
                          process(rgb_image, t, {}, 1.0, 3))


def test_sensor_step_is_unit_variance_ar1():
    rng = np.random.default_rng(0)
    prev = rng.standard_normal((64, 64, 5)).astype(np.float32)
    fresh = rng.standard_normal((64, 64, 5)).astype(np.float32)
    nxt = ops.sensor_step(prev, fresh, 0.8)
    assert nxt.std() == pytest.approx(1.0, abs=0.03)
    assert np.corrcoef(prev.ravel(), nxt.ravel())[0, 1] == pytest.approx(0.8, abs=0.02)
    assert ops.sensor_step(None, fresh, 0.8) is fresh
