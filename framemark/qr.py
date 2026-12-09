import base64
import struct

import cv2
import numpy as np
from PIL import Image, ImageDraw
import qrcode
import qrcode.constants

from .exceptions import QRDecodeError
from .frame import FrameSignature, VideoSeal

_QR_BOX_SIZE = 2
_QR_BORDER = 1
# Size hint for cropping the QR region from a full frame before decoding.
# box_size=2 → ~110px, box_size=3 → ~165px; 300px gives comfortable margin for both.
_QR_REGION_SIZE = 300


def encode_to_qr(frame_sig: FrameSignature, box_size: int = _QR_BOX_SIZE) -> Image.Image:
    # Base64-encode binary payload so all QR decoders can read it as alphanumeric text.
    payload = base64.b64encode(frame_sig.to_bytes()).decode("ascii")
    qr = qrcode.QRCode(
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=box_size,
        border=_QR_BORDER,
    )
    qr.add_data(payload)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    return img.get_image()


_MIN_DECODE_SIZE = 500  # OpenCV QR detection is unreliable below this threshold.


def decode_from_qr(image: Image.Image) -> FrameSignature:
    img = image.convert("RGB")

    # Upscale small images using nearest-neighbour to preserve sharp module edges.
    if min(img.size) < _MIN_DECODE_SIZE:
        scale = _MIN_DECODE_SIZE / min(img.size)
        img = img.resize(
            (int(img.width * scale), int(img.height * scale)),
            Image.NEAREST,
        )

    bgr = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)
    # QRCodeDetectorAruco is significantly more reliable than the basic detector
    # for QR codes with arbitrary binary payloads.
    data, _, _ = cv2.QRCodeDetectorAruco().detectAndDecode(bgr)

    if not data:
        raise QRDecodeError("No QR code found in image")

    try:
        raw = base64.b64decode(data)
    except Exception as exc:
        raise QRDecodeError(f"QR payload is not valid base64: {exc}") from exc

    try:
        return FrameSignature.from_bytes(raw)
    except (ValueError, struct.error) as exc:
        raise QRDecodeError(f"QR payload is not a frame signature: {exc}") from exc


def overlay_qr_on_frame(
    frame: Image.Image,
    frame_sig: FrameSignature,
    position: str = "bottom-right",
    padding: int = 8,
    box_size: int = _QR_BOX_SIZE,
    quiet_zone: int = 6,
) -> Image.Image:
    """Returns a copy of frame with the QR code composited into the specified corner.

    A white quiet_zone border is drawn behind the QR to ensure reliable detection
    even against high-contrast or noisy backgrounds.
    """
    qr = encode_to_qr(frame_sig, box_size=box_size)
    frame = frame.copy().convert("RGB")
    fw, fh = frame.size
    qw, qh = qr.size

    corner_positions = {
        "top-left":     (padding, padding),
        "top-right":    (fw - qw - padding, padding),
        "bottom-left":  (padding, fh - qh - padding),
        "bottom-right": (fw - qw - padding, fh - qh - padding),
    }
    x, y = corner_positions.get(position, corner_positions["bottom-right"])

    # White quiet zone behind the QR so the detector sees clean finder patterns.
    from PIL import ImageDraw
    draw = ImageDraw.Draw(frame)
    draw.rectangle(
        [x - quiet_zone, y - quiet_zone, x + qw + quiet_zone, y + qh + quiet_zone],
        fill="white",
    )

    frame.paste(qr, (x, y))
    return frame


def extract_qr_region(
    frame: Image.Image,
    position: str = "bottom-right",
    size_hint: int = _QR_REGION_SIZE,
    padding: int = 8,
) -> Image.Image:
    """Crop the expected QR corner region from a frame for faster decoding."""
    fw, fh = frame.size
    p = padding
    s = size_hint
    # Crop extends all the way to the frame corner so the quiet zone is never clipped.
    regions = {
        "top-left":     (0,       0,       s + p,  s + p),
        "top-right":    (fw-s-p,  0,       fw,     s + p),
        "bottom-left":  (0,       fh-s-p,  s + p,  fh),
        "bottom-right": (fw-s-p,  fh-s-p,  fw,     fh),
    }
    return frame.crop(regions.get(position, regions["bottom-right"]))


def decode_qr_payload(image: Image.Image) -> "FrameSignature | VideoSeal":
    """Decode any framemark QR payload, returning either a FrameSignature or VideoSeal.

    Raises QRDecodeError if no QR is found or the payload is unrecognised.
    """
    img = image.convert("RGB")
    if min(img.size) < _MIN_DECODE_SIZE:
        scale = _MIN_DECODE_SIZE / min(img.size)
        img = img.resize(
            (int(img.width * scale), int(img.height * scale)),
            Image.NEAREST,
        )

    bgr = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)
    data, _, _ = cv2.QRCodeDetectorAruco().detectAndDecode(bgr)

    if not data:
        raise QRDecodeError("No QR code found in image")

    try:
        raw = base64.b64decode(data)
    except Exception as exc:
        raise QRDecodeError(f"QR payload is not valid base64: {exc}") from exc

    version = raw[0] if raw else 0
    try:
        if version == 1:
            return FrameSignature.from_bytes(raw)
        elif version == 2:
            return VideoSeal.from_bytes(raw)
        else:
            raise QRDecodeError(f"Unknown framemark payload version: {version}")
    except (ValueError, struct.error) as exc:
        raise QRDecodeError(f"Could not decode framemark payload: {exc}") from exc


_SEAL_FRAME_BG = (245, 245, 250)   # near-white with a faint blue tint
_SEAL_LABEL_BG = (30, 30, 50)      # dark bar for the label


def make_seal_frame(
    seal: "VideoSeal",
    width: int,
    height: int,
    position: str = "bottom-right",
    padding: int = 8,
    box_size: int = 5,
    quiet_zone: int = 6,
) -> Image.Image:
    """Generate the VideoSeal frame appended at the end of a signed video.

    The seal QR is placed in the same corner as the per-frame QRs so the
    existing extract_qr_region / decode_qr_payload pipeline finds it
    automatically during visual verification.
    """
    payload = base64.b64encode(seal.to_bytes()).decode("ascii")
    qr = qrcode.QRCode(
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=box_size,
        border=_QR_BORDER,
    )
    qr.add_data(payload)
    qr.make(fit=True)
    qr_img = qr.make_image(fill_color="black", back_color="white").get_image()

    frame = Image.new("RGB", (width, height), color=_SEAL_FRAME_BG)
    draw = ImageDraw.Draw(frame)

    # Label bar across the top
    bar_h = max(28, height // 14)
    draw.rectangle([0, 0, width, bar_h], fill=_SEAL_LABEL_BG)
    label = f"FRAMEMARK SEAL  ·  {seal.creator_id}  ·  {seal.total_frames} frames"
    draw.text((10, bar_h // 2 - 5), label, fill=(180, 180, 220))

    # Place QR in the expected corner with a white quiet zone behind it
    fw, fh = frame.size
    qw, qh = qr_img.size
    corner_positions = {
        "top-left":     (padding, padding),
        "top-right":    (fw - qw - padding, padding),
        "bottom-left":  (padding, fh - qh - padding),
        "bottom-right": (fw - qw - padding, fh - qh - padding),
    }
    x, y = corner_positions.get(position, corner_positions["bottom-right"])
    draw.rectangle(
        [x - quiet_zone, y - quiet_zone, x + qw + quiet_zone, y + qh + quiet_zone],
        fill="white",
    )
    frame.paste(qr_img, (x, y))

    return frame
