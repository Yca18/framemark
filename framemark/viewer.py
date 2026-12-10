"""
framemark-viewer — lightweight end-user video player with silent authentication.

Nothing is drawn on the picture.  A one-line status bar *below* the video
shows the verification state (signed by / checking / partly unverified /
tampered) and the publisher identity.  Baked-in visible markers (chromawave
seal, edge strip) are painted over for display; press M to show them
(debug "show marker" toggle).

Usage:
    framemark-viewer --video signed.mp4 --key creator.pub.pem
    framemark-viewer --video dctmark.mp4          # segment manifest found automatically
    framemark-viewer --video v.mp4 --segments v.segments.json
    # ⌘O / Ctrl+O to open a new video while running
"""

from __future__ import annotations

import argparse
import os
import queue
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageTk

from . import chromawave, hud, pixelcode
from .exceptions import QRDecodeError
from .frame import VideoSeal
from .identity import (DomainVerifyResult, DomainVerifyStatus, derived_note, describe_identity,
                       headline_severity, run_identity_check, verify_domain_key)
from .keys import CreatorPublicKey
from .qr import decode_qr_payload, extract_qr_region
from .sdk import StreamVerifier
from .segment_playback import SegmentPlayback, end_text
from .segments import SegmentManifest, find_manifest

_MAX_W       = 960
_RAW_Q_SIZE  = 60
_DISP_Q_SIZE = 30
_BG          = "#000000"


class _AnyKeyResolver:
    def __init__(self, key: CreatorPublicKey) -> None:
        self._key = key

    def resolve(self, creator_id: str) -> CreatorPublicKey:
        return self._key


class ViewerSession:
    """Verification state for one video, independent of Tk (so it runs headless).

    Per-frame styles (chromawave, pixelcode, QR) are decoded from each frame.  A segment
    style (dctmark, edgestrip, phash) is verified against its SegmentManifest, given as
    *segments* or found next to / inside the video, exactly as framemark-player does.
    """

    def __init__(self, video_path: Path | None = None, public_key: CreatorPublicKey | None = None,
                 segments: SegmentManifest | None = None, identity_check=None) -> None:
        # (creator_id, key) -> DomainVerifyResult; the trust registry when --registry is given.
        self._identity_check = identity_check or verify_domain_key
        self.public_key = public_key
        self.key_pinned = public_key is not None   # the viewer chose this key (--key)
        self.sv = StreamVerifier(_AnyKeyResolver(public_key)) if public_key is not None else StreamVerifier()

        self.content_frames = 0
        self.invalid_count  = 0
        self.unread_count   = 0
        self.partial_count  = 0
        self.cropped_count  = 0
        self.creator_id: str | None       = None
        self.seal:       VideoSeal | None = None
        self.seal_valid: bool | None      = None
        self.detail = ""
        self.marker_kind: str | None = None
        self.foreign = False     # also carries another framemark signature (re-signed copy)

        self.domain_result:  DomainVerifyResult | None = None
        self.domain_checking = False
        self._domain_thread: threading.Thread | None = None

        if segments is None and video_path is not None:
            segments = find_manifest(video_path)
        self.segments: SegmentPlayback | None = None
        if segments is not None:
            playback = SegmentPlayback(segments, public_key)
            self.creator_id, self.public_key = playback.creator_id, playback.public_key
            if playback.valid:
                self.segments = playback
            else:
                self.invalid_count += 1
                self.detail = playback.error

    # -- per frame -------------------------------------------------------------

    def process(self, bgr: np.ndarray) -> None:
        if self.segments is not None:
            sf = self.segments.check_bgr(bgr)
            self.marker_kind, self.detail = sf.marker_kind, sf.detail
            self.unread_count += sf.unread
            self.invalid_count += sf.invalid
            self.partial_count += sf.partial
            self.cropped_count += sf.cropped
            self.content_frames += not sf.unread
            self.foreign = self.segments.foreign_marks
            if self.creator_id:
                self.maybe_domain_check(self.creator_id)
            return

        # Try chromawave first — avoids PIL conversion for 99% of frames.
        frame_sig = chromawave.decode_from_bgr(bgr)
        self.marker_kind = "chromawave" if frame_sig is not None else None
        if frame_sig is None:
            frame_sig = pixelcode.decode_from_bgr(bgr)
            self.marker_kind = "pixelcode" if frame_sig is not None else None

        if frame_sig is not None:
            self._verify_frame(frame_sig)
            return

        # Chromawave failed — convert to PIL and try QR (VideoSeal or QR-style video).
        pil    = Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
        region = extract_qr_region(pil)
        try:
            payload = decode_qr_payload(region)
        except QRDecodeError:
            payload = None
        if payload is None:
            self.sv._prev_hash = None
            self.unread_count += 1
            return
        self.marker_kind = "qr"

        if isinstance(payload, VideoSeal):
            self.creator_id = self.creator_id or payload.creator_id
            if self.content_frames == 0:
                self.seal = payload
                pub_key = self.sv.apply_seal(payload)
                if pub_key is not None and self.public_key is None:
                    self.public_key = pub_key
                self.maybe_domain_check(payload.creator_id)
            elif self.public_key:
                self.seal_valid = payload.verify_standalone(
                    self.public_key, self.content_frames, self.sv.last_chain_hash
                )
            return

        self._verify_frame(payload)   # QR-encoded content frame

    def _verify_frame(self, frame_sig) -> None:
        self.content_frames += 1
        fr = self.sv.verify_decoded_frame(frame_sig)
        self.foreign = self.sv.foreign_frames > 0
        self.maybe_domain_check(fr.creator_id)
        self.creator_id = self.creator_id or fr.creator_id
        if fr.valid:
            self.detail = f"frame {fr.frame_number}"
        else:
            self.invalid_count += 1
            reason = fr.reason or "invalid"
            self.detail = ("publisher changed" if reason == "creator_mismatch"
                           else f"{reason} at frame {fr.frame_number}")

    def finish(self) -> None:
        """End of video: check the seal (per-frame styles) or for an end-trim (segments)."""
        if self.segments is not None:
            self.seal_valid = self.segments.finish()
            self.detail = end_text(self.seal_valid)
        elif self.seal is not None and self.public_key is not None:
            self.seal_valid = self.seal.verify_standalone(
                self.public_key, self.content_frames, self.sv.last_chain_hash,
            )
            self.detail = "seal OK" if self.seal_valid else "SEAL INVALID"

    # -- status ----------------------------------------------------------------

    def status(self, show_marker: bool = False) -> "hud.Status":
        identity = None
        r = self.domain_result
        if r is not None:
            identity = describe_identity(r).short
        elif self.domain_checking:
            identity = "checking domain…"
        severity = headline_severity(r, key_pinned=self.key_pinned)
        detail = self.detail
        if show_marker:
            detail = f"{detail}  ·  marker shown (M)" if detail else "marker shown (M)"
        note, amber = derived_note(r, self.segments.manifest if self.segments is not None else None)
        return hud.Status.from_counts(
            checked=self.content_frames, invalid=self.invalid_count,
            unread=self.unread_count, creator=self.creator_id,
            seal_valid=self.seal_valid, identity=identity,
            detail=detail, identity_severity=severity, partial=self.partial_count,
            foreign=self.foreign, cropped=self.cropped_count, derived=note, derived_amber=amber,
        )

    # -- domain / registry check -----------------------------------------------

    def maybe_domain_check(self, creator_id: str) -> None:
        if self.domain_checking or self.domain_result is not None:
            return
        if self.public_key is None:
            return
        self.domain_checking = True
        key = self.public_key

        def _check() -> None:
            try:
                seal = self.seal if self.seal is not None else (
                    self.segments.manifest if self.segments is not None else None)
                self.domain_result = run_identity_check(self._identity_check, creator_id, key, seal)
            except Exception as exc:  # never leave the badge on "verifying…" forever
                self.domain_result = DomainVerifyResult(DomainVerifyStatus.ERROR, creator_id, message=str(exc))
            self.domain_checking = False

        self._domain_thread = threading.Thread(target=_check, daemon=True)
        self._domain_thread.start()

    def wait_for_identity(self, timeout: float | None = None) -> None:
        if self._domain_thread is not None:
            self._domain_thread.join(timeout)


class Viewer:
    def __init__(self, root: tk.Tk, identity_check=None) -> None:
        self.root = root
        self._identity_check = identity_check
        self.root.title("framemark viewer")
        self.root.configure(bg=_BG)
        self.root.resizable(False, False)

        self._cap:     cv2.VideoCapture | None = None
        self._session: ViewerSession | None    = None
        self._playing  = False
        self._delay_ms = 33

        self._stop_event:    threading.Event = threading.Event()
        self._raw_queue:     queue.Queue     = queue.Queue()
        self._display_queue: queue.Queue     = queue.Queue()

        self._last_video_path: Path | None = None
        self._show_marker = False

        self._dw = 640
        self._dh = 360
        self._build_ui()

    # -- UI ------------------------------------------------------------------

    def _build_ui(self) -> None:
        self._canvas = tk.Canvas(
            self.root, bg=_BG, highlightthickness=0,
            width=self._dw, height=self._dh,
        )
        self._canvas.pack()
        self._canvas_img = self._canvas.create_image(0, 0, anchor=tk.NW)

        # Status bar — below the picture, never on it.
        self._status = tk.Label(
            self.root, text="", bg="#181818", fg="#e5e5e5", anchor=tk.W,
            padx=10, pady=4, font=("Helvetica", 12),
        )
        self._status.pack(fill=tk.X)
        self.root.bind("<KeyPress-m>", lambda _: self._toggle_marker())

        # Keyboard shortcut to open a new file.
        self.root.bind("<Command-o>", lambda _: self._open_dialog())
        self.root.bind("<Control-o>", lambda _: self._open_dialog())

        self._show_placeholder()

    def _show_placeholder(self) -> None:
        img = Image.new("RGB", (self._dw, self._dh), "#0f1117")
        draw = ImageDraw.Draw(img)
        lines = [
            "Press ⌘O to open a signed video.",
            "The publisher's identity will be verified automatically.",
        ]
        y = self._dh // 2 - 24
        for line in lines:
            draw.text((self._dw // 2 - 170, y), line, fill="#334155")
            y += 20
        self._tk_img = ImageTk.PhotoImage(img)
        self._canvas.itemconfig(self._canvas_img, image=self._tk_img)

    # -- File loading --------------------------------------------------------

    def _open_dialog(self) -> None:
        video_path = filedialog.askopenfilename(
            title="Select the signed video file",
            filetypes=[("Video files", "*.mp4 *.mov *.avi *.mkv"), ("All", "*.*")],
        )
        if not video_path:
            return
        self.load(Path(video_path))

    def load(self, video_path: Path, public_key: CreatorPublicKey | None = None,
             segments: SegmentManifest | None = None) -> None:
        """Load and play a video.  If *public_key* is None the key comes from the
        embedded VideoSeal on frame 0, or from the segment manifest."""
        self._stop_event.set()
        if self._cap:
            self._cap.release()

        self._cap = cv2.VideoCapture(str(video_path))
        if not self._cap.isOpened():
            messagebox.showerror("Error", f"Cannot open: {video_path}")
            return

        fps = self._cap.get(cv2.CAP_PROP_FPS) or 30.0
        self._delay_ms = max(1, int(1000 / fps))

        raw_w = int(self._cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        raw_h = int(self._cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        scale = min(1.0, _MAX_W / raw_w)
        self._dw = int(raw_w * scale)
        self._dh = int(raw_h * scale)
        self._canvas.configure(width=self._dw, height=self._dh)

        self._session = ViewerSession(video_path, public_key, segments=segments,
                                      identity_check=self._identity_check)
        self._playing = True

        self._last_video_path = video_path
        self.root.title(f"framemark viewer — {video_path.name}")
        self._start_pipeline()
        self._tick()

    # -- Pipeline ------------------------------------------------------------

    def _start_pipeline(self) -> None:
        self._stop_event    = threading.Event()
        self._raw_queue     = queue.Queue(maxsize=_RAW_Q_SIZE)
        self._display_queue = queue.Queue(maxsize=_DISP_Q_SIZE)
        threading.Thread(target=self._reader_fn, daemon=True).start()
        threading.Thread(target=self._worker_fn, args=(self._session,), daemon=True).start()

    def _reader_fn(self) -> None:
        stop  = self._stop_event
        cap   = self._cap
        raw_q = self._raw_queue
        while not stop.is_set():
            ret, bgr = cap.read()
            if not ret:
                raw_q.put(None)
                return
            while not stop.is_set():
                try:
                    raw_q.put(bgr, timeout=0.05)
                    break
                except queue.Full:
                    continue
        raw_q.put(None)

    def _worker_fn(self, session: ViewerSession) -> None:
        stop   = self._stop_event
        raw_q  = self._raw_queue
        disp_q = self._display_queue
        while not stop.is_set():
            try:
                bgr = raw_q.get(timeout=0.05)
            except queue.Empty:
                continue
            if bgr is None:
                session.finish()
                disp_q.put(None)
                return
            session.process(bgr)
            display = self._render_frame(bgr, session.marker_kind)
            while not stop.is_set():
                try:
                    disp_q.put(display, timeout=0.05)
                    break
                except queue.Full:
                    continue
        disp_q.put(None)

    def _render_frame(self, bgr: np.ndarray, marker_kind: str | None) -> Image.Image:
        """Resize the frame for display; hide baked-in markers unless toggled on."""
        if self._show_marker:
            bgr = bgr.copy()
            hud.outline_markers(bgr, marker_kind)
        else:
            bgr = hud.hide_markers(bgr, marker_kind)
        small = cv2.resize(bgr, (self._dw, self._dh), interpolation=cv2.INTER_LINEAR)
        return Image.fromarray(cv2.cvtColor(small, cv2.COLOR_BGR2RGB))

    def _toggle_marker(self) -> None:
        self._show_marker = not self._show_marker
        if self._session is not None and not self._playing:
            self._update_status()

    def _update_status(self) -> None:
        if self._session is None:
            return
        st = self._session.status(self._show_marker)
        colors = {"verified": "#22c55e", "noted": "#eab308", "foreign": "#eab308", "overlaid": "#eab308", "cropped": "#eab308", "lookalike": "#eab308", "unchecked": "#eab308", "pending": "#94a3b8", "warning": "#eab308",
                  "invalid": "#ef4444", "unsigned": "#9ca3af"}
        self._status.configure(text=st.text(), fg=colors[st.state])

    # -- Playback (main thread) ----------------------------------------------

    def _tick(self) -> None:
        if not self._playing:
            return
        try:
            item = self._display_queue.get_nowait()
        except queue.Empty:
            self.root.after(5, self._tick)
            return

        if item is None:
            self._on_end()
            return

        self._tk_img = ImageTk.PhotoImage(item)
        self._canvas.itemconfig(self._canvas_img, image=self._tk_img)

        self._update_status()
        self.root.after(self._delay_ms, self._tick)

    def _on_end(self) -> None:
        # Failures (bad seal, trimmed segment video) are surfaced in the status bar (red).
        self._playing = False
        self._refresh_until_identity()

    def _refresh_until_identity(self) -> None:
        # _tick stops at the end of the video; keep the status bar current until a slow
        # identity check (e.g. the trust registry) has answered.
        self._update_status()
        if self._session is not None and self._session.domain_checking and not self._playing:
            self.root.after(200, self._refresh_until_identity)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Arguments, the way `framemark verify` takes them: the video as a plain argument (or
    --video), and the same default registry: FRAMEMARK_REGISTRY_URL, else the production
    registry with its log key pinned (framemark.defaults); FRAMEMARK_REGISTRY_URL=off for none."""
    parser = argparse.ArgumentParser(description="framemark lightweight video viewer")
    parser.add_argument("video_arg", nargs="?", type=Path, metavar="VIDEO", help="Signed video file")
    parser.add_argument("--video", type=Path, default=None, help="Signed video file (same as VIDEO)")
    parser.add_argument("--key",   type=Path, help="Creator public key PEM (default: from the "
                                                   "video's seal or segment manifest)")
    parser.add_argument("--segments", type=Path, default=None,
                        help="SegmentManifest JSON (default: <video>.segments.json or MP4 metadata)")
    parser.add_argument("--registry", default=None,
                        help="Trust registry URL: show whether the registry trusts the signing key")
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
    return args


def main() -> None:
    args = parse_args()

    pub_key = segments = None
    try:
        if args.key:
            pub_key = CreatorPublicKey.load(args.key)
    except Exception as exc:
        sys.exit(f"Error loading key: {exc}")
    try:
        if args.segments:
            segments = SegmentManifest.load(args.segments)
    except Exception as exc:
        sys.exit(f"Error loading segment manifest: {exc}")

    check = None
    if args.registry:
        from .identity import make_registry_check
        from .bundle import load_bundles
        check = make_registry_check(args.registry, args.log_key,
                                    load_bundles(args.bundle or args.video, args.segments))
    if args.video and segments is None:
        from .player import _fetched_manifest
        segments = _fetched_manifest(args, pub_key, check)
    root = tk.Tk()
    app = Viewer(root, identity_check=check)

    if args.video:
        root.after(100, lambda: app.load(args.video, pub_key, segments=segments))

    root.mainloop()


if __name__ == "__main__":
    main()
