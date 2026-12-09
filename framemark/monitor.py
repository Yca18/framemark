"""
framemark-monitor — local video player with real-time frame authentication overlay.

Usage:
    framemark-debugger
    framemark-debugger --video signed.mp4 --key creator.pub.pem

Architecture:
    Reader thread  → raw_queue  → Worker thread → display_queue → Main thread (tkinter)

The worker handles all QR decoding and PIL rendering so the main thread only
converts the pre-rendered PIL image to ImageTk and updates the canvas.
"""

from __future__ import annotations

import argparse
import collections
import queue
import sys
import threading
import time
import tkinter as tk
from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog, messagebox

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageTk

from . import chromawave, pixelcode
from .exceptions import QRDecodeError
from .frame import VideoSeal
from .identity import (DomainVerifyResult, DomainVerifyStatus, describe_identity, run_identity_check,
                       verify_domain_key)
from .keys import CreatorPublicKey
from .qr import decode_qr_payload, extract_qr_region
from .sdk import StreamVerifier

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_MAX_W        = 960   # max display width
_BORDER       = 8     # border thickness in pixels
_STATUS_H     = 72    # status panel height
_RAW_Q_SIZE   = 60    # ~1 s at 60 fps; reader blocks if worker falls behind
_DISP_Q_SIZE  = 30    # half-second buffer; worker blocks if main thread falls behind

_C_VALID      = (34,  197,  94)
_C_INVALID    = (239,  68,  68)
_C_UNREADABLE = (234, 179,   8)
_C_SEAL       = (99,  102, 241)
_C_PENDING    = (71,   85, 105)

_BG          = "#0f1117"
_PANEL_BG    = "#12151f"
_TEXT_DIM    = "#64748b"
_TEXT_BRIGHT = "#e2e8f0"
_ACCENT      = "#a78bfa"


# ---------------------------------------------------------------------------
# Data transferred from worker thread to main thread
# ---------------------------------------------------------------------------

@dataclass
class _FrameItem:
    image:          Image.Image
    state:          str
    label:          str
    content_frames: int
    invalid_count:  int
    unread_count:   int
    creator_id:     str | None
    video_id:       str | None
    seal_valid:     bool | None
    seal_pending:   bool


# ---------------------------------------------------------------------------
# Key resolver
# ---------------------------------------------------------------------------

class _AnyKeyResolver:
    def __init__(self, key: CreatorPublicKey) -> None:
        self._key = key

    def resolve(self, creator_id: str) -> CreatorPublicKey:
        return self._key


# ---------------------------------------------------------------------------
# Identity bar (pure; no display needed, so it is unit-testable)
# ---------------------------------------------------------------------------

# describe_identity() level -> (bar bg, text fg).  Only "verified" is green: stale registry
# data ("unverified") is shown red like any other untrusted key.
_ID_BAR_COLOURS = {
    "checking":   ("#1e293b", "#64748b"),
    "verified":   ("#14532d", "#4ade80"),
    "suspicious": ("#78350f", "#fde68a"),
    "verified_at_signing": ("#78350f", "#fde68a"),
    "warning":    ("#78350f", "#fde68a"),
    "untrusted":  ("#7f1d1d", "#fca5a5"),
    "unverified": ("#7f1d1d", "#fca5a5"),
}


def identity_bar(result: DomainVerifyResult | None, checking: bool,
                 creator_id: str | None = None) -> tuple[str, str, str, str] | None:
    """Return (bg, fg, text, detail) for the identity bar, or None to leave it unchanged.

    ``detail`` is a second, smaller line (the human-readable registry reason) or "".
    """
    if result is None:
        if not checking:
            return None
        return (*_ID_BAR_COLOURS["checking"],
                f"  Verifying publisher identity for {creator_id or '…'}…", "")
    d = describe_identity(result)
    bg, fg = _ID_BAR_COLOURS[d.level]
    if result.source == "registry":
        if d.level == "verified":
            # The verified name may differ from the creator id ("CNN (registry)" for cnn.com).
            cid = "" if d.name.startswith(result.creator_id) else f" ({result.creator_id})"
            return bg, fg, f"  ✓  {d.name}  —  publisher verified{cid}", ""
        icon = {"verified_at_signing": "~", "warning": "⚠"}.get(d.level, "✗")
        return bg, fg, f"  {icon}  {d.name}  —  {d.short}", f"  {d.detail}"
    icon = {"verified": "✓", "suspicious": "⚠"}.get(d.level, "✗")
    return bg, fg, f"  {icon}  {d.name}  —  {d.detail}", ""


# ---------------------------------------------------------------------------
# Monitor
# ---------------------------------------------------------------------------

class Monitor:
    def __init__(self, root: tk.Tk, identity_check=None) -> None:
        self.root = root
        # (creator_id, key) -> DomainVerifyResult; the trust registry when --registry is given.
        self._identity_check = identity_check or verify_domain_key
        self.root.title("framemark monitor")
        self.root.configure(bg=_BG)
        self.root.resizable(False, False)

        self._cap:        cv2.VideoCapture | None = None
        self._sv:         StreamVerifier   | None = None
        self._public_key: CreatorPublicKey | None = None
        self._playing     = False
        self._delay_ms    = 33

        self._last_video_path: Path | None = None
        self._last_public_key: CreatorPublicKey | None = None

        self._frame_times: collections.deque = collections.deque(maxlen=30)

        # Pipeline
        self._stop_event:    threading.Event  = threading.Event()
        self._raw_queue:     queue.Queue      = queue.Queue()
        self._display_queue: queue.Queue      = queue.Queue()

        # Per-session verification state (written by worker thread)
        self._content_frames  = 0
        self._invalid_count   = 0
        self._unread_count    = 0
        self._creator_id:  str | None  = None
        self._video_id:    str | None  = None
        self._seal:        VideoSeal | None = None
        self._seal_valid:  bool | None = None
        self._flash_t      = 0.0

        # Domain identity (written by domain-check thread)
        self._domain_result:   DomainVerifyResult | None = None
        self._domain_checking  = False

        self._dw = 640
        self._dh = 360
        self._build_ui()

    # -- UI ------------------------------------------------------------------

    def _build_ui(self) -> None:
        header = tk.Frame(self.root, bg="#1a1d27", pady=8)
        header.pack(fill=tk.X)
        tk.Label(
            header, text="framemark monitor", fg=_ACCENT, bg="#1a1d27",
            font=("monospace", 13, "bold"),
        ).pack(side=tk.LEFT, padx=16)
        tk.Button(
            header, text="Open…", command=self._open_dialog,
            bg="#2d2d4e", fg="#94a3b8", relief=tk.FLAT,
            padx=12, pady=3, cursor="hand2",
        ).pack(side=tk.RIGHT, padx=12)
        self._lbl_fps = tk.Label(
            header, text="", font=("monospace", 11),
            bg="#1a1d27", fg=_TEXT_DIM, width=8, anchor=tk.E,
        )
        self._lbl_fps.pack(side=tk.RIGHT, padx=4)
        self._btn_replay = tk.Button(
            header, text="↺ Replay", command=self._replay,
            bg="#2d2d4e", fg="#475569", relief=tk.FLAT,
            padx=12, pady=3, cursor="hand2", state=tk.DISABLED,
        )
        self._btn_replay.pack(side=tk.RIGHT, padx=4)

        # Identity bar — shows publisher domain and step-by-step loading guide.
        self._id_bar = tk.Frame(self.root, bg="#1e293b", height=40)
        self._id_bar.pack(fill=tk.X)
        self._id_bar.pack_propagate(False)
        self._lbl_identity = tk.Label(
            self._id_bar,
            text="  Click Open… to select a signed video",
            font=("monospace", 12, "bold"),
            bg="#1e293b", fg="#475569",
            anchor=tk.W,
        )
        self._lbl_identity.pack(fill=tk.BOTH, expand=True, padx=8)
        # Second line for the human-readable registry reason; packed only when there is one.
        self._lbl_identity_detail = tk.Label(
            self._id_bar, text="", font=("monospace", 10),
            bg="#1e293b", fg="#475569", anchor=tk.W, justify=tk.LEFT,
            wraplength=self._dw,
        )

        self._canvas = tk.Canvas(
            self.root, bg=_BG, highlightthickness=0,
            width=self._dw, height=self._dh,
        )
        self._canvas.pack()
        self._canvas_img = self._canvas.create_image(0, 0, anchor=tk.NW)

        # Warning overlay — sits on top of the canvas, hidden until an invalid frame appears.
        self._warn_frame = tk.Frame(self._canvas, bg="#991b1b", width=self._dw, height=72)
        self._warn_frame.pack_propagate(False)
        tk.Label(
            self._warn_frame,
            text="⚠  This video may not be from a trusted source.",
            bg="#991b1b", fg="#fecaca",
            font=("monospace", 13, "bold"),
            anchor=tk.W, padx=20,
        ).pack(side=tk.LEFT, fill=tk.Y)
        tk.Button(
            self._warn_frame, text="✕  Dismiss",
            command=self._dismiss_warning,
            bg="#7f1d1d", fg="#fca5a5", relief=tk.FLAT,
            padx=16, pady=0, cursor="hand2",
            font=("monospace", 11),
        ).pack(side=tk.RIGHT, padx=16, pady=16)
        self._warn_id = self._canvas.create_window(
            self._dw // 2, self._dh // 2,
            window=self._warn_frame, anchor=tk.CENTER, state="hidden",
        )
        self._warn_dismissed = False

        panel = tk.Frame(self.root, bg=_PANEL_BG, height=_STATUS_H)
        panel.pack(fill=tk.X)
        panel.pack_propagate(False)

        top_row = tk.Frame(panel, bg=_PANEL_BG)
        top_row.pack(fill=tk.X, padx=14, pady=(8, 0))
        self._lbl_state = tk.Label(
            top_row, text="", font=("monospace", 14, "bold"),
            bg=_PANEL_BG, fg="#4ade80",
        )
        self._lbl_state.pack(side=tk.LEFT)
        self._lbl_invalid_count = tk.Label(
            top_row, text="", font=("monospace", 14, "bold"),
            bg=_PANEL_BG, fg="#f87171",
        )
        self._lbl_invalid_count.pack(side=tk.RIGHT)
        self._lbl_meta = tk.Label(
            panel, text="", font=("monospace", 10),
            bg=_PANEL_BG, fg=_TEXT_DIM,
        )
        self._lbl_meta.pack(anchor=tk.W, padx=14)
        self._show_placeholder()

    def _show_placeholder(self) -> None:
        img = Image.new("RGB", (self._dw, self._dh), color="#1a1d27")
        draw = ImageDraw.Draw(img)
        lines = [
            "Click Open… to select a signed framemark video.",
            "The publisher's identity will be verified automatically.",
        ]
        y = self._dh // 2 - 24
        for line in lines:
            draw.text((self._dw // 2 - 170, y), line, fill="#475569")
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

    def load(self, video_path: Path, public_key: CreatorPublicKey | None = None) -> None:
        """Load and play a video.  If *public_key* is None the key is extracted
        from the embedded VideoSeal on frame 0."""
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
        self._warn_frame.configure(width=self._dw)
        self._warn_dismissed = False
        self._canvas.itemconfig(self._warn_id, state="hidden")

        if public_key is not None:
            self._public_key = public_key
            self._sv = StreamVerifier(_AnyKeyResolver(public_key))
        else:
            self._public_key = None
            self._sv = StreamVerifier()   # key will be set from VideoSeal

        self._content_frames = 0
        self._invalid_count  = 0
        self._unread_count   = 0
        self._creator_id     = None
        self._video_id       = None
        self._seal           = None
        self._seal_valid     = None
        self._domain_result  = None
        self._domain_checking = False
        self._playing        = True

        self._frame_times.clear()
        self._lbl_fps.configure(text="")
        self._last_video_path = video_path
        self._btn_replay.configure(state=tk.NORMAL, fg="#94a3b8")
        self._set_identity_bar("#1e293b", "#64748b", "  Loading…")
        self.root.title(f"framemark monitor — {video_path.name}")
        self._start_pipeline()
        self._tick()

    def _show_warning(self) -> None:
        if self._warn_dismissed:
            return
        self._canvas.itemconfig(self._warn_id, state="normal")
        self._canvas.coords(self._warn_id, self._dw // 2, self._dh // 2)
        self._canvas.tag_raise(self._warn_id)

    def _dismiss_warning(self) -> None:
        self._warn_dismissed = True
        self._canvas.itemconfig(self._warn_id, state="hidden")

    def _replay(self) -> None:
        if self._last_video_path:
            self.load(self._last_video_path)

    # -- Pipeline ------------------------------------------------------------

    def _start_pipeline(self) -> None:
        self._stop_event    = threading.Event()
        self._raw_queue     = queue.Queue(maxsize=_RAW_Q_SIZE)
        self._display_queue = queue.Queue(maxsize=_DISP_Q_SIZE)
        threading.Thread(target=self._reader_fn, daemon=True).start()
        threading.Thread(target=self._worker_fn, daemon=True).start()

    def _reader_fn(self) -> None:
        """Reads raw BGR frames from cv2 and puts numpy arrays into raw_queue."""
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

    def _worker_fn(self) -> None:
        """Decodes, verifies signatures, renders frames, feeds display_queue."""
        stop     = self._stop_event
        raw_q    = self._raw_queue
        disp_q   = self._display_queue
        while not stop.is_set():
            try:
                bgr = raw_q.get(timeout=0.05)
            except queue.Empty:
                continue

            if bgr is None:
                # End of video: compute seal, then send sentinel.
                self._finalize_seal()
                disp_q.put(None)
                return

            state, label = self._process(bgr)
            image = self._render(bgr, state, label)
            item = _FrameItem(
                image=image,
                state=state,
                label=label,
                content_frames=self._content_frames,
                invalid_count=self._invalid_count,
                unread_count=self._unread_count,
                creator_id=self._creator_id,
                video_id=self._video_id,
                seal_valid=self._seal_valid,
                seal_pending=self._seal is not None and self._seal_valid is None,
            )
            while not stop.is_set():
                try:
                    disp_q.put(item, timeout=0.05)
                    break
                except queue.Full:
                    continue
        disp_q.put(None)

    def _finalize_seal(self) -> None:
        """Compute end-of-video seal validity (called from worker thread)."""
        if self._seal is not None and self._public_key is not None:
            self._seal_valid = self._seal.verify_standalone(
                self._public_key,
                self._content_frames,
                self._sv.last_chain_hash if self._sv else None,
            )

    # -- Playback loop (main thread) ----------------------------------------

    def _tick(self) -> None:
        if not self._playing:
            return
        try:
            item = self._display_queue.get_nowait()
        except queue.Empty:
            self.root.after(5, self._tick)   # buffer temporarily empty — retry
            return

        if item is None:
            self._on_end()
            return

        now = time.monotonic()
        self._frame_times.append(now)
        if len(self._frame_times) >= 2:
            fps = (len(self._frame_times) - 1) / (self._frame_times[-1] - self._frame_times[0])
            self._lbl_fps.configure(text=f"{fps:.0f} fps")

        self._tk_img = ImageTk.PhotoImage(item.image)
        self._canvas.itemconfig(self._canvas_img, image=self._tk_img)
        self._update_panel(item)
        self.root.after(self._delay_ms, self._tick)

    def _on_end(self) -> None:
        self._playing = False
        seal_txt = ""
        if self._seal_valid is True:
            seal_txt = "  ·  seal ✓"
        elif self._seal_valid is False:
            seal_txt = "  ·  seal ✗ INVALID"

        self._lbl_state.configure(
            text=f"Done — {self._content_frames} frames  ·  {self._unread_count} unreadable{seal_txt}",
            fg="#94a3b8",
        )
        if self._invalid_count > 0:
            self._lbl_invalid_count.configure(text=f"✗ {self._invalid_count} invalid")
        else:
            self._lbl_invalid_count.configure(text="✓ all valid", fg="#4ade80")
        self._lbl_meta.configure(text="")

        if self._seal_valid is False:
            self._show_warning()

    # -- Per-frame processing (worker thread) --------------------------------

    def _process(self, bgr: np.ndarray) -> tuple[str, str]:
        # Try chromawave first — avoids PIL conversion for 99% of frames.
        # QR is only needed for the VideoSeal on frame 0 (or QR-style videos).
        frame_sig = chromawave.decode_from_bgr(bgr)
        if frame_sig is None:
            frame_sig = pixelcode.decode_from_bgr(bgr)

        if frame_sig is not None:
            self._content_frames += 1
            if self._sv is None:
                return "unreadable", "No verifier"
            fr = self._sv.verify_decoded_frame(frame_sig)
            self._maybe_start_domain_check(fr.creator_id)
            self._creator_id = self._creator_id or fr.creator_id
            self._video_id   = self._video_id   or fr.video_id
            if fr.valid:
                return "valid", f"✓  frame {fr.frame_number}"
            self._invalid_count += 1
            reason = fr.reason or "invalid"
            label  = (
                f"✗  publisher changed mid-video  (frame {fr.frame_number})"
                if reason == "creator_mismatch"
                else f"✗  {reason}  (frame {fr.frame_number})"
            )
            return "invalid", label

        # Chromawave failed — convert to PIL and try QR (VideoSeal or QR-style video).
        pil    = Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
        region = extract_qr_region(pil)
        try:
            payload = decode_qr_payload(region)
        except QRDecodeError:
            if self._sv:
                self._sv._prev_hash = None
            self._unread_count += 1
            return "unreadable", "unreadable"

        if isinstance(payload, VideoSeal):
            self._creator_id = self._creator_id or payload.creator_id
            self._video_id   = self._video_id   or payload.video_id
            if self._content_frames == 0:
                self._seal = payload
                if self._sv:
                    pub_key = self._sv.apply_seal(payload)
                    if pub_key is not None and self._public_key is None:
                        self._public_key = pub_key
                self._maybe_start_domain_check(payload.creator_id)
                return "seal", f"SEAL — expects {payload.total_frames} frames · {payload.creator_id}"
            else:
                if self._public_key and self._sv:
                    self._seal_valid = payload.verify_standalone(
                        self._public_key, self._content_frames, self._sv.last_chain_hash
                    )
                return (
                    ("seal_ok"  if self._seal_valid else "seal_bad"),
                    ("SEAL VALID" if self._seal_valid else "SEAL INVALID"),
                )

        # QR-encoded content frame.
        self._content_frames += 1
        if self._sv is None:
            return "unreadable", "No verifier"
        fr = self._sv.verify_decoded_frame(payload)
        self._maybe_start_domain_check(fr.creator_id)
        self._creator_id = self._creator_id or fr.creator_id
        self._video_id   = self._video_id   or fr.video_id
        if fr.valid:
            return "valid", f"✓  frame {fr.frame_number}"
        self._invalid_count += 1
        reason = fr.reason or "invalid"
        label  = (
            f"✗  publisher changed mid-video  (frame {fr.frame_number})"
            if reason == "creator_mismatch"
            else f"✗  {reason}  (frame {fr.frame_number})"
        )
        return "invalid", label

    # -- Rendering (worker thread) ------------------------------------------

    def _render(self, bgr: np.ndarray, state: str, label: str) -> Image.Image:
        small   = cv2.resize(bgr, (self._dw, self._dh), interpolation=cv2.INTER_LINEAR)
        display = Image.fromarray(cv2.cvtColor(small, cv2.COLOR_BGR2RGB))

        color = {
            "valid":      _C_VALID,
            "invalid":    _C_INVALID,
            "unreadable": _C_UNREADABLE,
            "seal":       _C_SEAL,
            "seal_ok":    _C_VALID,
            "seal_bad":   _C_INVALID,
            "pending":    _C_PENDING,
        }.get(state, _C_PENDING)

        if state == "invalid":
            if time.monotonic() - self._flash_t > 0.25:
                self._flash_t = time.monotonic()
            dim = (time.monotonic() - self._flash_t) < 0.125
            color = (120, 20, 20) if dim else _C_INVALID

        draw = ImageDraw.Draw(display)
        b = _BORDER
        w, h = display.size

        for i in range(b):
            draw.rectangle([i, i, w - 1 - i, h - 1 - i], outline=color)

        s = 24
        for cx, cy in [(0, 0), (w - s, 0), (0, h - s), (w - s, h - s)]:
            draw.rectangle([cx, cy, cx + s - 1, cy + s - 1], fill=color)

        tx, ty = b + 6, b + 4
        draw.rectangle([tx - 4, ty - 2, tx + len(label) * 7 + 4, ty + 16], fill=(0, 0, 0, 180))
        draw.text((tx, ty), label, fill=color)

        return display

    def _set_identity_bar(self, bg: str, fg: str, text: str, detail: str = "") -> None:
        self._id_bar.configure(bg=bg)
        self._lbl_identity.configure(bg=bg, fg=fg, text=text)
        self._lbl_identity_detail.configure(bg=bg, fg=fg, text=detail, wraplength=self._dw - 16)
        if detail:
            # Grow the fixed-height bar to fit the (possibly wrapped) reason line.
            self._id_bar.configure(height=40 + self._lbl_identity_detail.winfo_reqheight() + 6)
            self._lbl_identity_detail.pack(fill=tk.X, padx=8, pady=(0, 6))
        else:
            self._id_bar.configure(height=40)
            self._lbl_identity_detail.pack_forget()

    def _refresh_identity_bar(self) -> None:
        """Update identity bar from current identity result (safe to call from any thread via after)."""
        bar = identity_bar(self._domain_result, self._domain_checking, self._creator_id)
        if bar is not None:
            self._set_identity_bar(*bar)

    def _maybe_start_domain_check(self, creator_id: str) -> None:
        if self._domain_checking or self._domain_result is not None:
            return
        if self._public_key is None:
            return
        self._domain_checking = True
        self.root.after(0, self._refresh_identity_bar)
        key = self._public_key

        def _check() -> None:
            try:
                self._domain_result = run_identity_check(self._identity_check, creator_id, key, self._seal)
            except Exception as exc:  # registry unreachable etc.: never leave the bar spinning
                self._domain_result = DomainVerifyResult(DomainVerifyStatus.ERROR, creator_id, message=str(exc))
            self._domain_checking = False
            self.root.after(0, self._refresh_identity_bar)

        threading.Thread(target=_check, daemon=True).start()

    # -- Panel (main thread) ------------------------------------------------

    def _update_panel(self, item: _FrameItem) -> None:
        fg = {
            "valid":      "#4ade80",
            "invalid":    "#f87171",
            "unreadable": "#fbbf24",
            "seal":       "#818cf8",
            "seal_ok":    "#4ade80",
            "seal_bad":   "#f87171",
        }.get(item.state, _TEXT_DIM)
        self._lbl_state.configure(text=item.label, fg=fg)

        if item.invalid_count > 0:
            self._lbl_invalid_count.configure(text=f"✗ {item.invalid_count} invalid")
            self._show_warning()
        else:
            self._lbl_invalid_count.configure(text="")

        if item.unread_count > 0:
            self._show_warning()

        parts = []
        if item.creator_id:
            parts.append(f"creator: {item.creator_id}")
        if item.video_id:
            parts.append(f"video: {item.video_id}")
        parts.append(f"frame: {item.content_frames}")
        if item.unread_count:
            parts.append(f"unreadable: {item.unread_count}")
        if item.seal_valid is True:
            parts.append("seal ✓")
        elif item.seal_valid is False:
            parts.append("seal ✗")
        elif item.seal_pending:
            parts.append("seal: pending")

        self._lbl_meta.configure(text="  ·  ".join(parts))


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="framemark real-time verification monitor")
    parser.add_argument("--video", type=Path, help="Signed video file")
    parser.add_argument("--key",   type=Path, help="Creator public key PEM")
    parser.add_argument("--registry", default=None,
                        help="Trust registry URL: show whether the registry trusts the signing key "
                             "(revoked, expired, stale identity...) instead of a live domain check")
    parser.add_argument("--log-key", default=None, help="Pinned base64 log public key for --registry")
    args = parser.parse_args()

    check = None
    if args.registry:
        from .identity import make_registry_resolver, registry_check_for
        check = registry_check_for(make_registry_resolver(args.registry, args.log_key))
    root = tk.Tk()
    app = Monitor(root, identity_check=check)

    if args.video and args.key:
        try:
            pub_key = CreatorPublicKey.load(args.key)
        except Exception as exc:
            print(f"Error loading key: {exc}", file=sys.stderr)
            sys.exit(1)
        root.after(100, lambda: app.load(args.video, pub_key))

    root.mainloop()


if __name__ == "__main__":
    main()
