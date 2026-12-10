"""
framemark-player — high-performance cv2-based player (C backend branch).

Replaces tkinter + PIL with OpenCV for all rendering and display:
  - C extension for chromawave decode  (~0.06 ms vs 0.75 ms numpy), falling back
    to numpy-vectorized pixelcode decode (bincount-based) for pixelcode-signed video
  - cv2 drawing for overlay            (~0.25 ms vs 3.66 ms PIL+tkinter)
  - cv2.imshow for display             (GPU-accelerated, no ImageTk overhead)

Verification status is shown in a status bar under the picture, never on it.

Controls:
    Q / Esc   quit
    Space     pause / resume
    R         replay from start
    M         show / hide baked-in markers (debug: outlines + per-frame label)
"""

from __future__ import annotations

import argparse
import os
import threading
import time
from pathlib import Path

import cv2
import numpy as np
from PIL import Image  # only needed for QR fallback (VideoSeal frame)

from .exceptions import QRDecodeError
from .frame import FrameSignature, VideoSeal
from .identity import (DomainVerifyResult, DomainVerifyStatus, derived_note, describe_identity,
                       headline_severity, run_identity_check, verify_domain_key)
from .keys import CreatorPublicKey
from .qr import decode_qr_payload, extract_qr_region
from .sdk import StreamVerifier
from . import chromawave, hud, pixelcode
from .segment_playback import SegmentPlayback, end_text
from .segments import SegmentManifest, find_manifest

_MAX_W = 960
_WIN   = "framemark player"

# BGR colours (cv2 uses BGR)
_C_VALID   = ( 94, 197,  34)
_C_INVALID = ( 68,  68, 239)
_C_WARN    = (  8, 179, 234)
_C_SEAL    = (241, 102,  99)
_C_PENDING = (105,  85,  71)
_BORDER    = 8


# ---------------------------------------------------------------------------
# Overlay helpers (all cv2 — pure C++)
# ---------------------------------------------------------------------------

def _draw_label(frame: np.ndarray, text: str, color: tuple) -> None:
    x, y = _BORDER + 6, _BORDER + 18
    cv2.rectangle(frame, (x - 4, y - 16), (x + len(text) * 8, y + 4), (0, 0, 0), -1)
    cv2.putText(frame, text, (x, y), cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1, cv2.LINE_AA)


def _draw_fps(frame: np.ndarray, fps: float) -> None:
    h, w = frame.shape[:2]
    txt = f"{fps:.0f} fps"
    (tw, _), _ = cv2.getTextSize(txt, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)
    cv2.putText(frame, txt, (w - tw - 12, 20),
                cv2.FONT_HERSHEY_SIMPLEX, 0.5, (100, 100, 100), 1, cv2.LINE_AA)


# ---------------------------------------------------------------------------
# Player
# ---------------------------------------------------------------------------

class Player:
    def __init__(self, video_path: Path, public_key: CreatorPublicKey | None = None,
                 debug: bool = False, segments: SegmentManifest | None = None,
                 show_marker: bool = False, identity_check=None) -> None:
        self._path       = video_path
        # (creator_id, key) -> DomainVerifyResult; the trust registry when --registry is given.
        self._identity_check = identity_check or verify_domain_key
        self._public_key = public_key
        self._debug      = debug
        self._segments   = segments if segments is not None else find_manifest(video_path)
        self._show_marker = show_marker or debug
        self._cap:      cv2.VideoCapture | None = None
        self._fps       = 30.0
        self._dw = self._dh = 0
        self._frame_times: list[float] = []

    def _open(self) -> bool:
        self._cap = cv2.VideoCapture(str(self._path))
        if not self._cap.isOpened():
            print(f"Cannot open: {self._path}")
            return False
        self._fps = self._cap.get(cv2.CAP_PROP_FPS) or 30.0
        raw_w = int(self._cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        raw_h = int(self._cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        scale = min(1.0, _MAX_W / raw_w)
        self._dw = int(raw_w * scale)
        self._dh = int(raw_h * scale)
        return True

    def run(self) -> None:
        while True:
            if not self._open():
                return
            action = self._play_loop()
            self._cap.release()
            if action != "replay":
                break

        cv2.destroyAllWindows()

    def _play_loop(self) -> str:
        """Returns 'quit' or 'replay'.

        Verification state is shown in a status bar *below* the picture
        (framemark.hud) instead of on top of it.  Baked-in visible markers
        (chromawave seal, edge strip) are painted over for display unless the
        "show marker" toggle (M / --show-marker) is on, which instead outlines
        them and adds the per-frame debug label.
        """
        sv            = StreamVerifier()
        content_frames = 0
        invalid_count  = 0
        unread_count   = 0
        partial_count  = 0
        cropped_count  = 0
        seal:          VideoSeal | None          = None
        seal_valid:    bool | None               = None
        creator_id:    str | None                = None
        pub_key:       CreatorPublicKey | None   = self._public_key
        domain_result: DomainVerifyResult | None = None
        domain_checking = False
        paused         = False
        frame_number   = 0
        marker_kind:   str | None = None
        detail         = ""
        self._frame_times.clear()

        # Segment-manifest mode (dctmark / edgestrip / no marker): verify the
        # manifest once up front, then each frame is a cheap tag/pHash check.
        seg_sv: SegmentPlayback | None = None
        if self._segments is not None:
            playback = SegmentPlayback(self._segments, pub_key)
            creator_id, pub_key = playback.creator_id, playback.public_key
            if playback.valid:
                seg_sv = playback
            else:
                invalid_count += 1
                detail = playback.error

        def _foreign() -> bool:
            """The frames also carry another framemark signature (a re-signed copy)."""
            return seg_sv.foreign_marks if seg_sv is not None else sv.foreign_frames > 0

        def _start_domain_check(cid: str, key: CreatorPublicKey) -> None:
            nonlocal domain_result, domain_checking
            if domain_checking or domain_result is not None:
                return
            domain_checking = True
            def _check():
                nonlocal domain_result, domain_checking
                try:
                    domain_result = run_identity_check(
                        self._identity_check, cid, key,
                        seal if seal is not None else self._segments)
                except Exception as exc:  # never leave the pill on "checking..." forever
                    domain_result = DomainVerifyResult(DomainVerifyStatus.ERROR, cid, message=str(exc))
                domain_checking = False
            threading.Thread(target=_check, daemon=True).start()

        cv2.namedWindow(_WIN, cv2.WINDOW_NORMAL)
        cv2.resizeWindow(_WIN, self._dw, self._dh + hud.BAR_H)

        while True:
            t0 = time.perf_counter()

            if not paused:
                ret, bgr_orig = self._cap.read()
                if not ret:
                    break

                debug_label = ""
                if seg_sv is not None:
                    sf = seg_sv.check_bgr(bgr_orig)
                    marker_kind, detail, debug_label = sf.marker_kind, sf.detail, sf.debug_label
                    content_frames += 1
                    unread_count += sf.unread
                    invalid_count += sf.invalid
                    partial_count += sf.partial
                    cropped_count += sf.cropped
                    if pub_key is not None and creator_id:
                        _start_domain_check(creator_id, pub_key)
                else:
                    # Decode from original resolution — chromawave cells are exactly
                    # 4px wide at source, and pixelcode's bit/pair LUT is seeded by
                    # exact (width, height); resizing first breaks both.
                    frame_sig = chromawave.decode_from_bgr(bgr_orig)
                    marker_kind = "chromawave" if frame_sig is not None else None
                    if frame_sig is None:
                        frame_sig = pixelcode.decode_from_bgr(bgr_orig)
                        marker_kind = "pixelcode" if frame_sig is not None else None

                    if frame_sig is None:
                        # QR fallback (VideoSeal frame or QR-style video)
                        pil    = Image.fromarray(cv2.cvtColor(bgr_orig, cv2.COLOR_BGR2RGB))
                        region = extract_qr_region(pil)
                        try:
                            payload = decode_qr_payload(region)
                        except QRDecodeError:
                            payload = None
                        if payload is None:
                            sv._prev_hash = None
                            unread_count += 1
                            debug_label = "UNREADABLE"
                        elif isinstance(payload, VideoSeal):
                            seal       = payload
                            creator_id = creator_id or payload.creator_id
                            marker_kind = "qr"
                            if content_frames == 0:
                                extracted = sv.apply_seal(payload)
                                if extracted is not None and pub_key is None:
                                    pub_key = extracted
                            detail = f"seal expects {payload.total_frames} frames"
                            debug_label = f"SEAL  {payload.creator_id}"
                        else:
                            frame_sig = payload
                            marker_kind = "qr"

                    if frame_sig is not None:
                        content_frames += 1
                        fr = sv.verify_decoded_frame(frame_sig)
                        creator_id = creator_id or fr.creator_id
                        if pub_key is not None:
                            _start_domain_check(creator_id or "", pub_key)
                        if fr.valid:
                            detail = f"frame {fr.frame_number}"
                            debug_label = f"OK  frame {fr.frame_number}  {marker_kind}"
                        else:
                            invalid_count += 1
                            reason = fr.reason or "invalid"
                            detail = ("publisher changed" if reason == "creator_mismatch"
                                      else f"{reason} at frame {fr.frame_number}")
                            debug_label = f"INVALID  {reason}  frame {fr.frame_number}"

                # -- Rendering: picture first, then chrome underneath --
                view = bgr_orig
                if not self._show_marker:
                    view = hud.hide_markers(view, marker_kind)
                bgr = np.ascontiguousarray(cv2.resize(view, (self._dw, self._dh),
                                                       interpolation=cv2.INTER_LINEAR))
                if self._show_marker:
                    sx = self._dw / bgr_orig.shape[1]
                    if marker_kind in ("chromawave", "edgestrip"):
                        for x0, y0, x1, y1 in hud.marker_regions(marker_kind, *bgr_orig.shape[1::-1]):
                            cv2.rectangle(bgr, (int(x0 * sx), int(y0 * sx)),
                                          (int(x1 * sx) - 1, int(y1 * sx) - 1), (0, 255, 255), 1)
                    else:
                        hud.outline_markers(bgr, marker_kind)
                    if debug_label:
                        _draw_label(bgr, debug_label, (0, 255, 255))
                    if self._debug:
                        now = time.perf_counter()
                        self._frame_times.append(now)
                        if len(self._frame_times) > 30:
                            self._frame_times.pop(0)
                        if len(self._frame_times) >= 2:
                            displayed_fps = (len(self._frame_times) - 1) / (
                                self._frame_times[-1] - self._frame_times[0]
                            )
                            _draw_fps(bgr, displayed_fps)

                status = hud.Status.from_counts(
                    checked=content_frames - unread_count if seg_sv is not None else content_frames,
                    invalid=invalid_count, unread=unread_count, partial=partial_count, cropped=cropped_count, creator=creator_id,
                    seal_valid=seal_valid, identity=_identity_text(domain_result, domain_checking),
                    detail=detail, identity_severity=_identity_severity(domain_result, self._public_key is not None),
                    foreign=_foreign(), **_derived(domain_result, self._segments),
                )
                cv2.imshow(_WIN, hud.compose(bgr, status))
                frame_number += 1

            # Frame pacing
            elapsed_ms = (time.perf_counter() - t0) * 1000
            delay      = max(1, int(1000 / self._fps - elapsed_ms))
            key        = cv2.waitKey(delay if not paused else 50) & 0xFF

            if key in (ord('q'), 27):   # Q or Esc
                return "quit"
            if key == ord('r'):
                return "replay"
            if key == ord(' '):
                paused = not paused
            if key == ord('m'):
                self._show_marker = not self._show_marker

        # End of video — check seal / end-trim
        if seg_sv is not None:
            seal_valid = seg_sv.finish()
        elif seal is not None and pub_key is not None:
            seal_valid = seal.verify_standalone(pub_key, content_frames, sv.last_chain_hash)

        summary = f"Done  {content_frames} frames  invalid={invalid_count}  unread={unread_count}"
        if seal_valid is True:
            summary += "  seal OK" if seg_sv is None else "  " + end_text(True)
        elif seal_valid is False:
            summary += "  SEAL INVALID" if seg_sv is None else "  " + end_text(False)
        print(f"\n{summary}")
        print(f"C extension: {'yes' if chromawave._HAS_C_EXT else 'no (numpy fallback)'}")

        # Hold final frame (with final status) until keypress.  Redrawn when the identity
        # check finishes after the last frame (slow registry, short video).
        def _draw_final() -> None:
            ret_bgr = np.zeros((self._dh, self._dw, 3), np.uint8)
            final = hud.Status.from_counts(
                checked=max(1, content_frames - unread_count), invalid=invalid_count,
                unread=unread_count, partial=partial_count, cropped=cropped_count, creator=creator_id, seal_valid=seal_valid,
                identity=_identity_text(domain_result, domain_checking), detail=summary,
                identity_severity=_identity_severity(domain_result, self._public_key is not None),
                foreign=_foreign(), **_derived(domain_result, self._segments),
            )
            cv2.putText(ret_bgr, "end of video  (R replay, Q quit)", (20, self._dh // 2),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, (160, 160, 160), 1, cv2.LINE_AA)
            cv2.imshow(_WIN, hud.compose(ret_bgr, final))

        drawn_result = domain_result
        if self._dw:
            _draw_final()
        while True:
            if self._dw and domain_result is not drawn_result:
                drawn_result = domain_result
                _draw_final()
            key = cv2.waitKey(50) & 0xFF
            if key in (ord('q'), 27):
                return "quit"
            if key == ord('r'):
                return "replay"


def _identity_text(result: DomainVerifyResult | None, checking: bool) -> str | None:
    if result is None:
        return "checking identity..." if checking else None
    return describe_identity(result).short


def _derived(result: DomainVerifyResult | None, manifest: SegmentManifest | None) -> dict:
    """``hud.Status.from_counts`` arguments for the video's "derived from" note, if any."""
    note, amber = derived_note(result, manifest)
    return {"derived": note, "derived_amber": amber}


def _identity_severity(result: DomainVerifyResult | None, key_pinned: bool = False) -> str | None:
    """Headline severity: an untrusted or unchecked key is never shown as verified
    (``identity.headline_severity``)."""
    return headline_severity(result, key_pinned=key_pinned)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def _fetched_manifest(args, public_key, check) -> SegmentManifest | None:
    """No --segments and nothing next to or inside the video: look the manifest up by its
    in-picture tag (``segment_playback.lookup_for_playback``), from --manifest-mirror and
    --registry.  The fetched list is cached under FRAMEMARK_HOME."""
    if find_manifest(args.video) is not None:
        return None
    sources = [s for s in (args.manifest_mirror, args.registry) if s]
    if not sources:
        return None
    from .segment_playback import lookup_for_playback
    home = Path(os.environ.get("FRAMEMARK_HOME", "~/.framemark")).expanduser()
    m = lookup_for_playback(args.video, sources=sources, public_key=public_key, identity_check=check,
                            cache_dir=home / "cache" / "manifests")
    if m is not None:
        print(f"Manifest fetched by video tag ({m.creator_id} / {m.video_id}); verified locally.")
    return m


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Arguments, the way `framemark verify` takes them: the video as a plain argument (or
    --video), and the same default registry: FRAMEMARK_REGISTRY_URL, else the production
    registry with its log key pinned (framemark.defaults); FRAMEMARK_REGISTRY_URL=off for none."""
    parser = argparse.ArgumentParser(description="framemark high-performance cv2 player")
    parser.add_argument("video_arg", nargs="?", type=Path, metavar="VIDEO", help="Signed video file")
    parser.add_argument("--video", type=Path, default=None, help="Signed video file (same as VIDEO)")
    parser.add_argument("--key",   type=Path, default=None,  help="Creator public key PEM")
    parser.add_argument("--debug", action="store_true",
                         help="Show per-frame labels, marker outlines and the fps counter")
    parser.add_argument("--show-marker", action="store_true",
                         help="Start with baked-in markers visible (toggle with M)")
    parser.add_argument("--segments", type=Path, default=None,
                         help="SegmentManifest JSON (default: <video>.segments.json or MP4 metadata)")
    parser.add_argument("--registry", default=None,
                         help="Trust registry URL: show whether the registry trusts the signing key "
                              "(revoked, expired, stale identity...) instead of a live domain check")
    parser.add_argument("--log-key", default=None,
                        help="Pinned base64 log public key for --registry (default: FRAMEMARK_LOG_PUBLIC_KEY, "
                             "or the built-in key for the production registry)")
    parser.add_argument("--bundle", type=Path, default=None,
                        help="Proof bundle of the video's anchor (default: <video>.anchor.json if present). "
                             "Checked instead of asking the registry about this video, and offline "
                             "(needs --log-key) when the registry can't be reached")
    parser.add_argument("--manifest-mirror", default=os.environ.get("FRAMEMARK_MANIFEST_MIRROR"),
                        help="With no sidecar or metadata manifest, fetch one by the in-picture video tag "
                             "from this URL or directory (then --registry). Verified like any other.")
    args = parser.parse_args(argv)
    if args.video_arg and args.video and args.video_arg != args.video:
        parser.error("give the video once: as VIDEO or with --video, not both")
    args.video = args.video or args.video_arg
    from .defaults import default_registry, pinned_log_key
    if args.registry is None:
        args.registry = default_registry()
    if args.log_key is None:
        args.log_key = pinned_log_key(args.registry)
    if args.video is None:
        parser.error("give the video to play: framemark-player VIDEO")
    return args


def main() -> None:
    args = parse_args()

    pub_key = None
    if args.key:
        pub_key = CreatorPublicKey.load(args.key)

    segments = SegmentManifest.load(args.segments) if args.segments else None
    check = None
    if args.registry:
        from .identity import make_registry_check
        from .bundle import load_bundles
        check = make_registry_check(args.registry, args.log_key,
                                    load_bundles(args.bundle or args.video, args.segments))
    segments = segments or _fetched_manifest(args, pub_key, check)
    Player(args.video, pub_key, debug=args.debug, segments=segments,
           show_marker=args.show_marker, identity_check=check).run()


if __name__ == "__main__":
    main()
