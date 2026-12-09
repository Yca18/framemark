import numpy as np
import pytest
from PIL import Image, ImageDraw

from framemark import CreatorKey, FrameSigner
from framemark import chromawave as cw


def _random_frame(w: int = 1920, h: int = 1080, seed: int = 0) -> Image.Image:
    rng = np.random.default_rng(seed)
    return Image.fromarray(rng.integers(0, 255, (h, w, 3), dtype=np.uint8))


@pytest.fixture
def frame_sig():
    key = CreatorKey.generate()
    signer = FrameSigner(key, "whitehouse.gov", "vid-chromawave-test")
    return signer.sign_frame(_random_frame(seed=0), frame_number=7, timestamp=7 / 30)


def test_encode_produces_seal_image(frame_sig):
    seal = cw.encode(frame_sig)
    assert isinstance(seal, Image.Image)
    assert seal.size == (cw.SEAL_DIAMETER, cw.SEAL_DIAMETER)


def test_roundtrip_numpy_path(frame_sig, monkeypatch):
    monkeypatch.setattr(cw, "_HAS_C_EXT", False)
    seal = cw.encode(frame_sig)
    recovered = cw.decode(seal)
    assert recovered == frame_sig


def test_roundtrip_various_payload_sizes():
    """Short and long creator/video ids exercise very different bit patterns."""
    for creator_id, video_id in [
        ("a", "x"),
        ("whitehouse.gov", "vid-001"),
        ("a-very-long-broadcaster-domain-name.example.org", "a1b2c3d4-e5f6-7890-abcd-ef1234567890"),
    ]:
        key = CreatorKey.generate()
        signer = FrameSigner(key, creator_id, video_id)
        sig = signer.sign_frame(_random_frame(seed=1), frame_number=12345, timestamp=411.5)
        seal = cw.encode(sig)
        assert cw.decode(seal) == sig


def test_overlay_and_extract_roundtrip(frame_sig):
    frame = _random_frame(seed=2)
    overlaid = cw.overlay_on_frame(frame, frame_sig)
    assert overlaid.size == frame.size

    recovered = cw.decode(cw.extract_strip(overlaid))
    assert recovered == frame_sig
    assert cw.decode_from_frame(overlaid) == frame_sig


def test_decode_from_bgr_c_extension_matches_numpy(frame_sig, monkeypatch):
    if not cw._HAS_C_EXT:
        pytest.skip("C extension not built (run `python setup_ext.py build_ext --inplace`)")

    frame = _random_frame(seed=3)
    overlaid = cw.overlay_on_frame(frame, frame_sig)
    bgr = np.ascontiguousarray(np.array(overlaid.convert("RGB"))[:, :, ::-1])

    monkeypatch.setattr(cw, "_HAS_C_EXT", True)
    c_result = cw.decode_from_bgr(bgr)
    monkeypatch.setattr(cw, "_HAS_C_EXT", False)
    numpy_result = cw.decode_from_bgr(bgr)

    assert c_result == frame_sig
    assert numpy_result == frame_sig
    assert c_result == numpy_result


def test_corrupted_seal_fails_crc(frame_sig):
    frame = _random_frame(seed=4)
    overlaid = cw.overlay_on_frame(frame, frame_sig)

    corrupted = overlaid.copy()
    x0, y0, _x1, _y1 = cw.seal_bbox(frame.width, frame.height)
    draw = ImageDraw.Draw(corrupted)
    draw.rectangle([x0 + 80, y0 + 80, x0 + 160, y0 + 160], fill=(255, 255, 255))

    assert cw.decode_from_frame(corrupted) is None


def test_oversized_payload_raises():
    key = CreatorKey.generate()
    signer = FrameSigner(key, "x" * 250, "y" * 250)
    sig = signer.sign_frame(_random_frame(seed=5), frame_number=1, timestamp=0.0)
    with pytest.raises(ValueError):
        cw.encode(sig)


def test_overlay_raises_on_frame_too_small(frame_sig):
    tiny = Image.new("RGB", (100, 100))
    with pytest.raises(ValueError):
        cw.overlay_on_frame(tiny, frame_sig)
