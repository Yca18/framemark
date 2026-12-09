import numpy as np
import pytest
from PIL import Image

from framemark import CreatorKey, FrameSigner
from framemark import pixelcode as pc

_W, _H = 960, 540   # above pc.min_usable_pixels() at the validated DELTA/MIN_PIXELS_PER_PAIR


def _smooth_frame(w: int = _W, h: int = _H, seed: int = 0) -> Image.Image:
    """A low-frequency synthetic frame -- locally smooth like real video content,
    unlike literal per-pixel random noise (see scripts/validate_pixelcode.py for why
    that distinction matters: pixelcode's local-pair design relies on true neighbors
    being similar, which real footage is and independent random noise is not)."""
    rng = np.random.default_rng(seed)
    small = rng.integers(0, 255, (h // 16 + 2, w // 16 + 2, 3), dtype=np.uint8)
    return Image.fromarray(small).resize((w, h), Image.BILINEAR)


@pytest.fixture
def frame_sig():
    key = CreatorKey.generate()
    signer = FrameSigner(key, "whitehouse.gov", "vid-pixelcode-test")
    return signer.sign_frame(_smooth_frame(seed=0), frame_number=7, timestamp=7 / 30)


def test_overlay_produces_image_same_size(frame_sig):
    frame = _smooth_frame(seed=1)
    overlaid = pc.overlay_on_frame(frame, frame_sig)
    assert isinstance(overlaid, Image.Image)
    assert overlaid.size == frame.size


def test_roundtrip_numpy_path(frame_sig):
    frame = _smooth_frame(seed=2)
    overlaid = pc.overlay_on_frame(frame, frame_sig)
    assert pc.decode_from_frame(overlaid) == frame_sig


def test_roundtrip_various_payload_sizes():
    """Short and long creator/video ids exercise very different bit patterns."""
    for creator_id, video_id in [
        ("a", "x"),
        ("whitehouse.gov", "vid-001"),
        ("a-very-long-broadcaster-domain-name.example.org", "a1b2c3d4-e5f6-7890-abcd-ef1234567890"),
    ]:
        key = CreatorKey.generate()
        signer = FrameSigner(key, creator_id, video_id)
        sig = signer.sign_frame(_smooth_frame(seed=3), frame_number=12345, timestamp=411.5)
        overlaid = pc.overlay_on_frame(_smooth_frame(seed=4), sig)
        assert pc.decode_from_frame(overlaid) == sig


def test_decode_from_bgr_matches_decode_from_frame(frame_sig):
    frame = _smooth_frame(seed=5)
    overlaid = pc.overlay_on_frame(frame, frame_sig)
    bgr = np.ascontiguousarray(np.array(overlaid.convert("RGB"))[:, :, ::-1])
    assert pc.decode_from_bgr(bgr) == frame_sig
    assert pc.decode_from_bgr(bgr) == pc.decode_from_frame(overlaid)


def test_whole_frame_replacement_fails_crc(frame_sig):
    """pixelcode scatters its mark across every pixel, so (unlike chromawave's small
    corner ring) small/localized damage is tolerated by design -- see
    scripts/validate_pixelcode.py's corruption-threshold findings. Only a large
    fraction of the frame being replaced should defeat decode."""
    frame = _smooth_frame(seed=6)
    overlaid = pc.overlay_on_frame(frame, frame_sig)

    unrelated = np.array(_smooth_frame(seed=999))
    corrupted = np.array(overlaid).copy()
    corrupted[:, :] = unrelated
    assert pc.decode_from_frame(Image.fromarray(corrupted)) is None


def test_small_localized_damage_still_decodes(frame_sig):
    """A small region of damage -- the kind that broke chromawave's corner ring --
    should not break pixelcode, since every bit's samples are scattered across the
    whole frame."""
    frame = _smooth_frame(seed=7)
    overlaid = pc.overlay_on_frame(frame, frame_sig)

    corrupted = np.array(overlaid).copy()
    corrupted[40:120, 40:120] = 255   # an 80x80 patch, same scale as chromawave's old test

    assert pc.decode_from_frame(Image.fromarray(corrupted)) == frame_sig


def test_oversized_payload_raises():
    key = CreatorKey.generate()
    signer = FrameSigner(key, "x" * 250, "y" * 250)
    sig = signer.sign_frame(_smooth_frame(seed=8), frame_number=1, timestamp=0.0)
    with pytest.raises(ValueError):
        pc.overlay_on_frame(_smooth_frame(seed=9), sig)


def test_overlay_raises_on_frame_too_small(frame_sig):
    tiny = Image.new("RGB", (100, 100))
    with pytest.raises(ValueError):
        pc.overlay_on_frame(tiny, frame_sig)


def test_decode_returns_none_below_min_usable_pixels(frame_sig):
    tiny_bgr = np.zeros((100, 100, 3), dtype=np.uint8)
    assert pc.decode_from_bgr(tiny_bgr) is None


def test_mark_is_luma_only_and_bounded_in_magnitude(frame_sig):
    """Every pixel should move by at most DELTA_MAX (overlay_on_frame uses the
    content-adaptive delta map by default, so individual pixels can move by less
    than that, but never more), and only in a flat shift across R, G, B equally
    (chroma-neutral by construction -- see module docstring)."""
    frame = _smooth_frame(seed=10)
    overlaid = pc.overlay_on_frame(frame, frame_sig)

    orig = np.array(frame).astype(np.int16)
    marked = np.array(overlaid).astype(np.int16)
    diff = marked - orig

    assert np.max(np.abs(diff)) <= pc.DELTA_MAX
    # R, G, B channels of a single pixel shift together (same sign/magnitude),
    # except where clipping at 0/255 could truncate one channel but not others.
    not_clipped = (orig > pc.DELTA_MAX).all(axis=-1) & (orig < 255 - pc.DELTA_MAX).all(axis=-1)
    assert np.array_equal(diff[not_clipped][:, 0], diff[not_clipped][:, 1])
    assert np.array_equal(diff[not_clipped][:, 1], diff[not_clipped][:, 2])
