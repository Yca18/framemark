"""Reading decoded frames safely (fail closed on anything that isn't a picture).

``cv2.VideoCapture.read`` can report success yet hand back something that isn't an 8-bit
BGR image (seen on CI as a 1x1 object array, which made ``Image.fromarray`` raise in the
middle of ``verify``).  Every reader on the sign, verify and lookup paths goes through
:func:`read_bgr`: a bad frame is skipped and counted, never passed on, and a run of them ends
the stream.  Skipped frames are missing frames to the verifiers, so they can only make a
verdict weaker, never stronger.
"""

from __future__ import annotations

import numpy as np

MAX_BAD_IN_A_ROW = 8


def valid_bgr(frame: object) -> bool:
    return (isinstance(frame, np.ndarray) and frame.dtype == np.uint8 and frame.ndim == 3
            and frame.shape[2] == 3 and frame.shape[0] > 1 and frame.shape[1] > 1)


def read_bgr(cap, stats: dict | None = None) -> np.ndarray | None:
    """The next good frame from ``cap`` (a ``cv2.VideoCapture``), or None at the end.
    ``stats["bad"]`` counts frames that decoded to something that isn't an image."""
    bad = 0
    while bad < MAX_BAD_IN_A_ROW:
        ok, frame = cap.read()
        if not ok:
            return None
        if valid_bgr(frame):
            return frame
        bad += 1
        if stats is not None:
            stats["bad"] = stats.get("bad", 0) + 1
    return None
