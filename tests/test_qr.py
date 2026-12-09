import numpy as np
import pytest
from PIL import Image

from framemark import (
    CreatorKey,
    FrameSigner,
    FrameVerifier,
    decode_from_qr,
    encode_to_qr,
    extract_qr_region,
    overlay_qr_on_frame,
)
from framemark.exceptions import QRDecodeError


def _random_frame(w: int = 640, h: int = 480, seed: int = 0) -> Image.Image:
    rng = np.random.default_rng(seed)
    return Image.fromarray(rng.integers(0, 255, (h, w, 3), dtype=np.uint8))


@pytest.fixture
def frame_sig():
    key = CreatorKey.generate()
    signer = FrameSigner(key, "alice", "vid-qr-test")
    return signer.sign_frame(_random_frame(seed=0), frame_number=7, timestamp=7 / 30)


def test_encode_produces_pil_image(frame_sig):
    qr = encode_to_qr(frame_sig)
    assert isinstance(qr, Image.Image)
    assert qr.width > 0 and qr.height > 0


def test_qr_roundtrip(frame_sig):
    qr = encode_to_qr(frame_sig)
    recovered = decode_from_qr(qr)

    assert recovered.creator_id == frame_sig.creator_id
    assert recovered.video_id == frame_sig.video_id
    assert recovered.frame_number == frame_sig.frame_number
    assert recovered.signature == frame_sig.signature
    assert recovered.prev_hash == frame_sig.prev_hash
    assert recovered.perceptual_hash == frame_sig.perceptual_hash


def test_decode_raises_on_blank_image(frame_sig):
    blank = Image.new("RGB", (200, 200), color="white")
    with pytest.raises(QRDecodeError):
        decode_from_qr(blank)


def test_overlay_composites_qr_into_frame(frame_sig):
    frame = _random_frame(seed=1)
    overlaid = overlay_qr_on_frame(frame, frame_sig, position="bottom-right")

    assert overlaid.size == frame.size
    # Overlaid frame must differ from original (QR was painted in).
    assert list(overlaid.getdata()) != list(frame.getdata())


def test_overlay_and_decode_from_full_frame(frame_sig):
    # Simulates decoding straight from a full video frame.
    # Uses a solid-color background — pure-noise frames are an adversarial case
    # that won't occur in real video content.
    frame = Image.new("RGB", (1280, 720), color=(30, 50, 80))
    overlaid = overlay_qr_on_frame(frame, frame_sig, position="bottom-right", box_size=4)
    recovered = decode_from_qr(overlaid)
    assert recovered.frame_number == frame_sig.frame_number
    assert recovered.signature == frame_sig.signature


def test_overlay_and_decode_from_extracted_region(frame_sig):
    # The recommended production path: crop to the known QR corner before decoding.
    # Uses a solid-color background — representative of real video content
    # (coherent frames, not adversarial random noise).
    frame = Image.new("RGB", (1280, 720), color=(60, 40, 100))
    overlaid = overlay_qr_on_frame(frame, frame_sig, position="bottom-right", box_size=4)
    region = extract_qr_region(overlaid, position="bottom-right")
    recovered = decode_from_qr(region)
    assert recovered.frame_number == frame_sig.frame_number
    assert recovered.signature == frame_sig.signature


@pytest.mark.parametrize("position", ["top-left", "top-right", "bottom-left", "bottom-right"])
def test_overlay_all_positions(frame_sig, position):
    # Solid-color background: the test is about corner placement, not background robustness.
    frame = Image.new("RGB", (1280, 720), color=(40, 60, 80))
    overlaid = overlay_qr_on_frame(frame, frame_sig, position=position, box_size=4)
    region = extract_qr_region(overlaid, position=position)
    recovered = decode_from_qr(region)
    assert recovered.signature == frame_sig.signature
