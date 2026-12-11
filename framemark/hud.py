"""
framemark.hud — player-chrome verification status, kept *off* the picture.

The old player drew its verification state on top of the video: a label
block top-left, an identity pill bottom-left, a full-width red banner across
the middle on any failure, plus the chromawave seal already baked into the
corner.  This module moves all of that into a thin status bar rendered
*below* the frame (``compose``), and lets the player hide visible markers
that are baked into the pixels (``hide_markers``) unless the viewer asks to
see them ("show marker" debug toggle, key ``M``).

Everything here is pure numpy/cv2 so it can be unit-tested without a display.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from . import chromawave, edgestrip

BAR_H = 30

# BGR
_COLORS = {
    "verified":   (94, 197, 34),
    "pending":    (160, 140, 120),
    "warning":    (8, 179, 234),
    "noted":      (8, 179, 234),     # amber, like warning: trusted, identity verified at signing
    "lookalike":  (8, 179, 234),     # amber: trusted, but the name looks like another creator's
    "unchecked":  (8, 179, 234),     # amber: intact, but nothing checked who owns the signing key
    "overlaid":   (8, 179, 234),     # amber: matches except where something is drawn over it (v3 tiles)
    "cropped":    (8, 179, 234),     # amber: a vertical or square crop of the signed video (v4)
    "foreign":    (8, 179, 234),     # amber: signed, but also carries another framemark signature
    "claim":      (8, 179, 234),     # amber: signed, but its "derived from" claim is false or edited
    "invalid":    (68, 68, 239),
    "unsigned":   (130, 130, 130),
}
_BG = (24, 24, 24)


@dataclass
class Status:
    state: str = "pending"           # verified | noted | lookalike | unchecked | foreign | claim | pending | warning | invalid | unsigned
    creator: str | None = None
    detail: str = ""                 # short free text, e.g. "frame 120 · tag" or "seal OK"
    identity: str | None = None      # e.g. "Example News (registry) · domain verified" / "key mismatch"
    foreign: bool = False            # frames carry another framemark signature (re-signed copy)
    derived: str | None = None       # "derived from" note, e.g. "Clip of X's video" (framemark.derived)

    @classmethod
    def from_counts(cls, *, checked: int, invalid: int, unread: int, creator: str | None,
                    seal_valid: bool | None = None, identity: str | None = None,
                    detail: str = "", identity_severity: str | None = None,
                    partial: int = 0, foreign: bool = False, cropped: int = 0,
                    derived: str | None = None, derived_amber: bool = False) -> "Status":
        """Summarize running counters into one state.

        * any invalid frame or a failed seal → invalid (sticky)
        * ``identity_severity`` (from ``identity.registry_display``): "invalid" (e.g. the
          trust registry says the key is revoked) → invalid; "warning" (e.g. identity_stale)
          caps an otherwise verified video at warning; "noted" (an anchored video whose identity
          is no longer current) shows it as noted, amber; "lookalike" (the signer's name looks like
          another registered creator's) shows it as lookalike, amber; "unchecked" (nobody checked
          who owns the signing key: ``identity.headline_severity``) shows it as unchecked, amber.
          Untrusted or unchecked is never shown as signed by the creator.
        * ``foreign``: the frames also carry another framemark signature (a re-signed copy:
          docs/threat-model-adoption.md §1).  A verified video shows as foreign, amber; any
          other state is kept, and the note is added to the text.
        * nothing decoded yet → pending (or unsigned once >2 s of frames had nothing)
        * some unreadable frames → warning, unless they are rare (< 5 %)
        * any *partial* frame (segment format v3: matches except where something is drawn over
          its edges) caps an otherwise verified video at overlaid, amber; never green; an
          identity warning still wins
        * any *cropped* frame (segment format v4: a vertical or square crop of the signed
          picture) caps it at cropped, amber, ahead of overlaid; an identity warning still wins
        * ``derived``: the video's "derived from" note (``identity.derived_note``), added to the
          text.  A matching claim leaves the state alone (D9: a neutral note, never extra green);
          with ``derived_amber`` (an edited clip, a false claim) a verified video shows as claim,
          amber, never red (D10)
        """
        if invalid or seal_valid is False or identity_severity == "invalid":
            state = "invalid"
        elif checked == 0:
            state = "unsigned" if unread > 60 else "pending"
        elif unread > 0.05 * (checked + unread):
            state = "warning"
        else:
            state = "verified"
        if state == "verified" and identity_severity == "warning":
            state = "warning"
        elif state == "verified" and identity_severity == "noted":
            state = "noted"
        elif state == "verified" and identity_severity == "lookalike":
            state = "lookalike"
        elif state == "verified" and identity_severity == "unchecked":
            state = "unchecked"
        # After the identity checks: an unchecked or lookalike signer is never shown as "Signed by"
        # (overlaid used to come first and showed "~ Signed by X" for an unchecked signer).
        if state == "verified" and cropped:
            state = "cropped"
        elif state == "verified" and partial:
            state = "overlaid"
        if state == "verified" and foreign:
            state = "foreign"
        if state == "verified" and derived and derived_amber:
            state = "claim"
        return cls(state, creator, detail, identity, foreign, derived)

    def text(self) -> str:
        """Status bar text.  A signature proves who published the frames, not that they are true,
        so a good signature reads "Signed by <creator>", never "Verified" or "authentic"
        (docs/threat-model-adoption.md §1-2)."""
        signed = f"Signed by {self.creator}" if self.creator else "Signed"
        head = {
            "verified":  f"✓ {signed}",
            "noted":     f"~ {signed}, identity verified at signing",
            "lookalike": f"! {signed}",
            "foreign":   f"! {signed}",
            "claim":     f"! {signed}",
            "unchecked": "? Signer not checked",
            "overlaid":  f"~ {signed}, except where something is drawn over it",
            "cropped":   f"~ {signed}, cropped: only the part shown was checked",
            "pending":   "… Checking",
            "warning":   "! Partly unverified",
            "invalid":   "✗ Changed since signing / not from creator",
            "unsigned":  "No framemark signature",
        }[self.state]
        parts = [head]
        if self.creator and self.state not in ("verified", "noted", "lookalike", "foreign", "overlaid",
                                                    "cropped", "claim"):
            parts.append(self.creator)
        if self.foreign:
            parts.append("also carries another framemark signature")
        if self.derived:
            parts.append(self.derived)
        if self.identity:
            parts.append(self.identity)
        if self.detail:
            parts.append(self.detail)
        return "  ·  ".join(parts)

    def ascii_text(self) -> str:
        # cv2.putText only renders ASCII.
        return (self.text().replace("✓", "OK").replace("✗", "X")
                .replace("…", "...").replace("·", "|"))


def compose(frame_bgr: np.ndarray, status: Status) -> np.ndarray:
    """Return frame with a BAR_H status bar appended underneath (frame untouched)."""
    h, w = frame_bgr.shape[:2]
    out = np.empty((h + BAR_H, w, 3), dtype=np.uint8)
    out[:h] = frame_bgr
    out[h:] = _BG
    color = _COLORS[status.state]
    cv2.circle(out, (14, h + BAR_H // 2), 6, color, -1, cv2.LINE_AA)
    cv2.putText(out, status.ascii_text(), (28, h + BAR_H // 2 + 5),
                cv2.FONT_HERSHEY_SIMPLEX, 0.45, (225, 225, 225), 1, cv2.LINE_AA)
    return out


def marker_regions(kind: str | None, w: int, h: int) -> list[tuple[int, int, int, int]]:
    """Pixel boxes (x0, y0, x1, y1) of the *visible* marker for a frame of this size."""
    if kind == "chromawave":
        x0, y0, _x1, _y1 = chromawave.seal_bbox(w, h)
        return [(x0, y0, x0 + chromawave.SEAL_DIAMETER, y0 + chromawave.SEAL_DIAMETER)]
    if kind == "edgestrip":
        return [edgestrip.strip_bbox(w, h)]
    return []


def hide_markers(frame_bgr: np.ndarray, kind: str | None) -> np.ndarray:
    """Cheaply paint over baked-in visible markers so they don't distract.

    Inpaints at 1/4 resolution (≈1 ms for chromawave's 176 px disc) — this is
    a cosmetic display fix, never fed back into verification, which always
    runs on the untouched decoded frame.
    """
    h, w = frame_bgr.shape[:2]
    regions = marker_regions(kind, w, h)
    if not regions:
        return frame_bgr
    out = frame_bgr.copy()
    for x0, y0, x1, y1 in regions:
        pad = 8
        X0, Y0 = max(0, x0 - pad), max(0, y0 - pad)
        X1, Y1 = min(w, x1 + pad), min(h, y1 + pad)
        roi = out[Y0:Y1, X0:X1]
        mask = np.zeros(roi.shape[:2], np.uint8)
        mask[y0 - Y0:y1 - Y0, x0 - X0:x1 - X0] = 255
        if kind == "edgestrip":
            # Bottom strip: just extend the row above it downward.
            row = out[max(0, y0 - 1):y0, x0:x1]
            out[y0:y1, x0:x1] = row if row.size else 0
            continue
        s = 4
        small = cv2.resize(roi, (max(1, roi.shape[1] // s), max(1, roi.shape[0] // s)),
                           interpolation=cv2.INTER_AREA)
        smask = cv2.resize(mask, (small.shape[1], small.shape[0]), interpolation=cv2.INTER_NEAREST)
        filled = cv2.inpaint(small, smask, 3, cv2.INPAINT_TELEA)
        filled = cv2.resize(filled, (roi.shape[1], roi.shape[0]), interpolation=cv2.INTER_LINEAR)
        roi[mask > 0] = filled[mask > 0]
    return out


def outline_markers(frame_bgr: np.ndarray, kind: str | None) -> None:
    """Debug view: outline where the decoded marker lives (in place)."""
    h, w = frame_bgr.shape[:2]
    for x0, y0, x1, y1 in marker_regions(kind, w, h):
        cv2.rectangle(frame_bgr, (x0, y0), (x1 - 1, y1 - 1), (0, 255, 255), 1)
    if kind in ("dctmark", "pixelcode"):
        cv2.putText(frame_bgr, f"{kind}: invisible, whole frame", (8, 18),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 255, 255), 1, cv2.LINE_AA)
