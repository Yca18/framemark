"""Segment-manifest verification during playback, shared by framemark-player and framemark-viewer.

For the segment styles (``dctmark``, ``edgestrip``, ``phash``) the signatures live in a
:class:`~framemark.segments.SegmentManifest`.  It is verified once up front; each frame
then costs an edge-strip tag read, a dctmark soft-bit push and a pHash comparison.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np

from . import dctmark, edgestrip
from .keys import CreatorPublicKey
from .segments import CROPPED, NO_MATCH, OK, PARTIAL, FrameCheck, SegmentManifest, SegmentStreamVerifier


@dataclass
class SegmentFrame:
    check: FrameCheck
    marker_kind: str | None      # "edgestrip" / "dctmark" when that tag decoded, else None
    detail: str                  # status-bar text, e.g. "frame 120 via segment-tag"

    @property
    def unread(self) -> bool:
        """Not in the manifest: counted like an unreadable frame, not as tampering."""
        return self.check.status == NO_MATCH

    @property
    def partial(self) -> bool:
        """Matches except where something is drawn over the edges (v3 tiles): amber, not green."""
        return self.check.partial

    @property
    def cropped(self) -> bool:
        """A vertical or square cut of the signed picture (v4 crop hashes): amber, not green."""
        return self.check.cropped

    @property
    def invalid(self) -> bool:
        return not self.check.valid and not self.unread and not self.partial and not self.cropped

    @property
    def debug_label(self) -> str:
        c = self.check
        return f"{c.status}  frame {c.frame_number}  d={c.distance}  {c.method}"


class SegmentPlayback:
    """Verify *manifest* against *public_key* (or its own key when None) and check frames.

    ``valid`` is False when the manifest itself does not verify; ``error`` then holds the
    status-bar text and callers fall back to the per-frame marker path.
    """

    def __init__(self, manifest: SegmentManifest, public_key: CreatorPublicKey | None = None) -> None:
        self.manifest = manifest
        self.creator_id = manifest.creator_id
        self.public_key = public_key or CreatorPublicKey.from_base64(manifest.public_key_b64)
        result = manifest.verify(public_key)
        self.valid = result.valid
        self.error = "" if result.valid else "manifest: " + "; ".join(result.errors[:2])
        self._sv = SegmentStreamVerifier(manifest) if result.valid else None
        self._acc = dctmark.TagAccumulator()

    def check_rgb(self, rgb: np.ndarray) -> SegmentFrame:
        """Check one decoded frame (RGB, any resolution). Bars are cropped off first."""
        rgb = self._sv.crop(rgb)
        tag, seg_tag = edgestrip.decode_tag_rgb(rgb), False
        kind = "edgestrip" if tag is not None else None
        if tag is None:
            tag, seg_tag = self._acc.push_rgb(rgb), True
            kind = "dctmark" if tag is not None else None
        fc = self._sv.check(np.ascontiguousarray(rgb), tag, segment_tag=seg_tag, cropped=True)
        if fc.valid:
            detail = f"frame {fc.frame_number} via {fc.method}"
        elif fc.cropped:
            detail = f"frame {fc.frame_number}, cropped (a vertical or square cut of the signed picture)"
        elif fc.partial:
            detail = (f"frame {fc.frame_number} matches except where something is drawn over it "
                      f"({fc.tile_share:.0%} of tiles)")
        elif fc.status == NO_MATCH:
            detail = "frame not in signed manifest"
        else:
            detail = f"{fc.status} at frame {fc.frame_number}"
        return SegmentFrame(fc, kind, detail)

    @property
    def crop_text(self) -> str:
        """"cropped N px bars (…)" once bars are found, else ""."""
        return self._sv.crop_text if self._sv is not None else ""

    def check_bgr(self, bgr: np.ndarray) -> SegmentFrame:
        return self.check_rgb(bgr[:, :, ::-1])

    @property
    def foreign_frames(self) -> int:
        """Frames so far whose tag belongs to another video or signer."""
        return self._sv.foreign if self._sv is not None else 0

    @property
    def foreign_marks(self) -> bool:
        """Report "also carries another framemark signature" (amber)."""
        return self._sv is not None and self._sv.foreign_marks

    def finish(self) -> bool:
        """True if playback reached the last signed frame (False: the end was trimmed)."""
        return self._sv.finish()


def end_text(reached_end: bool | None) -> str:
    """End-of-video wording for a segment video."""
    if reached_end is True:
        return "reached last signed frame"
    if reached_end is False:
        return "TRIMMED (last signed frame not seen)"
    return ""


def lookup_for_playback(video_path, *, sources: list[str], public_key: CreatorPublicKey | None = None,
                        identity_check=None, http_get=None, cache_dir=None) -> SegmentManifest | None:
    """No local manifest: fetch one by the in-picture video tag (``manifest_lookup``) for the
    player and viewer.  Only with something to check a fetched key against (``public_key`` or
    an identity check such as ``--registry``), and only a manifest whose key that check accepts,
    so fetching never makes playback's verdict weaker.  None if nothing qualifies."""
    if public_key is None and identity_check is None:
        return None
    from .identity import DomainVerifyStatus, run_identity_check
    from .manifest_lookup import default_http_get, lookup_manifest

    accepted = (DomainVerifyStatus.VERIFIED, DomainVerifyStatus.VERIFIED_AT_SIGNING, DomainVerifyStatus.WARNING)

    def key_ok(m: SegmentManifest) -> bool:
        if public_key is not None:
            return m.public_key_b64 == public_key.to_base64()
        try:
            r = run_identity_check(identity_check, m.creator_id,
                                   CreatorPublicKey.from_base64(m.public_key_b64), m)
        except Exception:      # an unreachable or failing check trusts nothing
            return False
        return r.status in accepted

    chars = 4
    ask = getattr(getattr(identity_check, "client", None), "lookup_chars", None)
    if public_key is None and callable(ask):
        try:     # k-anonymous buckets sized from the resolver's local log copy (#26)
            chars = ask()
        except Exception:
            chars = 4
    m, _, _ = lookup_manifest(video_path, sources, http_get=http_get or default_http_get,
                              key_ok=key_ok, cache_dir=cache_dir, chars=chars)
    return m


@dataclass
class SegmentVideoCheck:
    """Every frame of one video checked against a (pre-verified) segment manifest.

    The one frame loop behind ``framemark verify`` and ``sdk.VideoVerifier.verify_segment_video``
    (and so ``/v1/verify/manifest``), so all three count frames, partials and the median tile
    share the same way (roadmap #18)."""
    checked: int = 0
    counts: dict[str, int] = field(default_factory=dict)
    methods: dict[str, int] = field(default_factory=dict)
    failures: list[tuple[int, FrameCheck]] = field(default_factory=list)   # (frame read, check)
    tile_shares: list[float] = field(default_factory=list)                # one per partial frame
    cropped_frames: int = 0         # v4: frames that are a crop of the signed frame (CROPPED)
    complete: bool = False          # reached the last signed frame
    over_limit: bool = False        # stopped at max_frames: more frames than the manifest allows
    foreign: int = 0
    foreign_marks: bool = False
    crop_text: str = ""

    @property
    def bad(self) -> int:
        """Frames that are neither OK, PARTIAL nor CROPPED."""
        return sum(v for k, v in self.counts.items() if k not in (OK, PARTIAL, CROPPED))

    @property
    def partial_frames(self) -> int:
        return len(self.tile_shares)

    @property
    def tile_share(self) -> float | None:
        """Median share of tiles matched over the partial frames (the upper median), or None."""
        if not self.tile_shares:
            return None
        return sorted(self.tile_shares)[len(self.tile_shares) // 2]

    @property
    def intact(self) -> bool:
        """No bad frame, nothing trimmed from the end, nothing past the limit.  Partial frames
        may remain: an intact video with partial frames is amber, never a plain pass."""
        return self.bad == 0 and self.complete and not self.over_limit and self.checked > 0


def check_segment_video(path: str | Path, manifest: SegmentManifest, *,
                        on_frame: Callable[[SegmentVideoCheck, FrameCheck], None] | None = None,
                        max_frames: int | None = None) -> SegmentVideoCheck:
    """Decode *path* and check each frame against *manifest* (verify the manifest first).
    *on_frame* is called after each frame (the CLI prints from it).  With *max_frames*, decoding
    stops there and the result is not ``intact`` (bounds work for untrusted uploads)."""
    import cv2

    sv = SegmentStreamVerifier(manifest)
    acc = dctmark.TagAccumulator()
    from .frameio import read_bgr

    out = SegmentVideoCheck()
    cap = cv2.VideoCapture(str(path))
    try:
        while True:
            bgr = read_bgr(cap)
            if bgr is None:
                break
            if max_frames is not None and out.checked >= max_frames:
                out.over_limit = True
                break
            rgb = np.ascontiguousarray(sv.crop(bgr[:, :, ::-1]))
            tag, seg_tag = edgestrip.decode_tag_rgb(rgb), False
            if tag is None:
                tag, seg_tag = acc.push_rgb(rgb), True
            r = sv.check(rgb, tag, segment_tag=seg_tag, cropped=True)
            out.counts[r.status] = out.counts.get(r.status, 0) + 1
            out.methods[r.method] = out.methods.get(r.method, 0) + 1
            if r.partial:
                out.tile_shares.append(r.tile_share)  # type: ignore[arg-type]
            elif r.cropped:
                out.cropped_frames += 1
            elif not r.valid:
                out.failures.append((out.checked, r))
            out.checked += 1
            if on_frame is not None:
                on_frame(out, r)
    finally:
        cap.release()
    out.crop_text = sv.crop_text
    out.complete = sv.finish()
    out.foreign, out.foreign_marks = sv.foreign, sv.foreign_marks
    return out
