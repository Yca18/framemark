"""Signing a video in a segment style (dctmark / edgestrip / phash), without the CLI.

The CLI (``framemark sign``) and hosted signing (``api/processor.py``) both sign through
:func:`sign_segment_video`, so a hosted job produces exactly what the CLI does: a tagged
video whose manifest can be found by its in-picture ``video_tag`` after a re-encode strips
the container metadata (docs/trust-registry.md §4.14).  One pass: mark each frame, pHash the
*published* pixels, then sign one segment per ``segment_frames`` frames.

Frames are marked in parallel (roadmap #21, step 2).  A frame's marked pixels and hashes
depend only on (frame, index, ``video_tag``), so worker processes mark frames in
any order and the parent writes them to the one ffmpeg encoder in frame order.  Frames travel
through a shared-memory ring, not pickles: a 1080p frame is 6 MB, and pickling it cost more
than marking it.  The segment signatures are built at the end from the hashes in order, so
the output is byte-identical to marking frames one by one (``workers=1``;
tests/test_signing_speed.py).
"""

from __future__ import annotations

import collections
import os
import subprocess
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass
from multiprocessing import get_context, shared_memory
from pathlib import Path
from typing import Callable, Mapping, Sequence

import cv2
import numpy as np

from . import dctmark, edgestrip
from .exceptions import FramemarkError
from .frametag import FrameTag
from .frameio import read_bgr
from .keys import CreatorKey
from .segments import SegmentManifest, compute_crop_hashes, compute_phash, compute_tile_hashes, embed_in_mp4, signs_crops

TAGGED_STYLES = ("dctmark", "edgestrip")
DEFAULT_SEGMENT_FRAMES = 30
WORKERS_ENV = "FRAMEMARK_SIGN_WORKERS"
# Past ~8 workers the parent (decode, copy, pipe to ffmpeg) and the encoder are the limit at
# 1080p, and each worker holds its own numpy/OpenCV state (docs/verification-markers.md,
# "Signing speed").
MAX_DEFAULT_WORKERS = 8
_AUTO = object()


def sign_workers(workers: int | None = None, *, env: Mapping[str, str] | None = None,
                 cpu_count: object = _AUTO, cap: int = MAX_DEFAULT_WORKERS) -> int:
    """How many processes mark frames: ``workers`` if given, else ``$FRAMEMARK_SIGN_WORKERS``,
    else one per CPU up to ``cap``.  1 means sign in this process, frame by frame."""
    if workers is None:
        env = os.environ if env is None else env
        raw = (env.get(WORKERS_ENV) or "").strip()
        if raw:
            try:
                workers = int(raw)
            except ValueError:
                raise ValueError(f"{WORKERS_ENV} must be a whole number, not {raw!r}") from None
        else:
            if cpu_count is _AUTO:
                count = getattr(os, "process_cpu_count", os.cpu_count)()
            else:
                count = cpu_count
            workers = min(int(count or 1), cap)
    return max(1, int(workers))


# Encoders a signed video may be written with (roadmap #21, step 4). The default is
# libx264 -preset medium -crf 18, unchanged. The others are opt-in and listed only once
# scripts/bench_markers.py showed the mark surviving them as it survives the default
# (docs/verification-markers.md, "Encoders"). The marked pixels and the signed hashes are the
# same whatever the encoder; only the encoded file differs.
X264_PRESETS = ("ultrafast", "superfast", "veryfast", "faster", "fast", "medium")
ENCODERS = ("libx264", "videotoolbox")
# VideoToolbox -q:v. At 65 and 75 (about x264 CRF 18's file size at 75) fewer tags survived
# a CRF 35 or 360p re-encode than with x264; at 85 as many did, for ~3x the file size.
VIDEOTOOLBOX_QUALITY = 85


def encoder_args(encoder: str = "libx264", preset: str = "medium") -> list[str]:
    """ffmpeg video-codec arguments for ``encoder`` (and, for libx264, ``preset``)."""
    if encoder == "libx264":
        if preset not in X264_PRESETS:
            raise ValueError(f"x264 preset {preset!r} is not one of {', '.join(X264_PRESETS)}")
        return ["-c:v", "libx264", "-preset", preset, "-crf", "18"]
    if encoder == "videotoolbox":
        return ["-c:v", "h264_videotoolbox", "-q:v", str(VIDEOTOOLBOX_QUALITY)]
    raise ValueError(f"unknown encoder {encoder!r}; use one of {', '.join(ENCODERS)}")


def encoder_available(encoder: str) -> bool:
    """Whether this machine's ffmpeg has ``encoder`` (VideoToolbox: macOS only)."""
    name = encoder_args(encoder)[1]
    try:
        out = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True,
                             text=True, check=False).stdout
    except OSError:
        return False
    return any(line.split()[1:2] == [name] for line in out.splitlines())


def open_ffmpeg_writer(output: Path, width: int, height: int, fps: float,
                       audio_source: Path | None, *, encoder: str = "libx264",
                       preset: str = "medium") -> subprocess.Popen:
    """An ffmpeg process that encodes raw RGB frames from stdin to ``output`` (by default
    libx264, crf 18), copying the audio of ``audio_source`` if given."""
    cmd = ["ffmpeg", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{width}x{height}",
           "-r", str(fps), "-i", "pipe:0"]
    if audio_source:
        cmd += ["-i", str(audio_source), "-map", "0:v", "-map", "1:a?", "-c:a", "copy"]
    cmd += [*encoder_args(encoder, preset), *video_format_args(width, height), str(output)]
    return subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)


def video_format_args(width: int, height: int) -> list[str]:
    """Encode as 4:2:0 (H.264 High) so the signed file plays everywhere. Fed RGB, libx264
    otherwise picks High 4:4:4 Predictive, which QuickTime, Safari, iOS and many browsers and
    TVs can't play. The marks survive it: dctmark is in luma, edgestrip in the frame edge.
    4:2:0 needs even dimensions, so an odd-sized frame keeps 4:4:4 rather than being resized."""
    if width % 2 or height % 2:
        return []
    return ["-pix_fmt", "yuv420p", "-profile:v", "high"]


@dataclass(frozen=True)
class _FrameJob:
    """What a frame's marking depends on, besides the frame and its index."""
    vtag: int
    style: str
    segment_frames: int
    crops: bool = False


def _mark_frame(bgr: np.ndarray, n: int, job: _FrameJob) -> np.ndarray:
    """Frame ``n`` as published: the style's in-picture tag."""
    # cvtColor, not bgr[:, :, ::-1].copy(): a reversed-stride copy of a 1080p frame takes
    # ~8 ms, cvtColor ~0.2 ms (same bytes).
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    marker = {"dctmark": dctmark, "edgestrip": edgestrip}.get(job.style)
    if marker is not None:
        # dctmark carries the *segment* index, constant across the segment, so
        # inter-frame prediction carries it through re-encodes; edgestrip is robust
        # enough to carry the exact frame number.
        value = n // job.segment_frames if job.style == "dctmark" else n
        rgb = marker.embed_bits(rgb, FrameTag(job.vtag, value).to_bits())
    return rgb


# Worker-process state, set once by _init_worker: the job and a view of the shared ring.
_worker: dict = {}


def _init_worker(job: _FrameJob, shm_name: str, shape: tuple[int, ...]) -> None:
    cv2.setNumThreads(1)        # the pool is the parallelism; OpenCV threads would oversubscribe
    shm = shared_memory.SharedMemory(name=shm_name)
    _worker.update(job=job, shm=shm, ring=np.ndarray(shape, dtype=np.uint8, buffer=shm.buf))


def _hashes(rgb: np.ndarray, job: _FrameJob) -> tuple:
    """(pHash, tile hashes, crop hashes or None) of a marked frame."""
    return compute_phash(rgb), compute_tile_hashes(rgb), compute_crop_hashes(rgb) if job.crops else None


def _mark_slot(slot: int, n: int) -> tuple:
    """Mark the BGR frame in ring slot ``slot`` in place (it becomes the RGB output) and return
    its hashes."""
    ring = _worker["ring"]
    rgb = _mark_frame(ring[slot], n, _worker["job"])
    ring[slot] = rgb
    return _hashes(rgb, _worker["job"])


def sign_segment_video(input_path: Path, output_path: Path | None, key: CreatorKey, creator_id: str,
                       video_id: str, style: str, *, width: int, height: int, fps: float,
                       has_audio: bool, segment_frames: int = DEFAULT_SEGMENT_FRAMES,
                       progress: Callable[[int], None] | None = None,
                       workers: int | None = 1, encoder: str = "libx264",
                       preset: str = "medium", crops: bool | None = None,
                       derived_from: Sequence[SegmentManifest] = (),
                       derived_kind: str = "clip", audio: bool = True) -> SegmentManifest:
    """Sign ``input_path``; write the marked video, with its manifest in the MP4 metadata, to
    ``output_path`` (None: hashes only, nothing written).  Returns the signed manifest.

    ``workers``: processes that mark frames; the output doesn't depend on it.  The default, 1,
    signs in this process.  More spawn worker processes, which re-import the caller's
    ``__main__``: call it from under ``if __name__ == "__main__":`` (the CLI and hosted signing
    pass :func:`sign_workers`).  None means :func:`sign_workers`'s default.
    ``encoder`` / ``preset``: see :func:`encoder_args`; they change the encoded file, not the
    marked pixels or the signed hashes.
    ``crops``: also sign each frame's center crop window (manifest format 4, roadmap #24), so a
    vertical or square re-cut of the video verifies as "cropped" (amber).  None (the default):
    on whenever :func:`~framemark.segments.signs_crops` accepts the frame size (landscape or
    square, at least 720 px tall), else format 3.  True for a frame it refuses is an error.
    ``derived_from``: the signed manifests of videos this one was cut or edited from.  Their
    frames are found in this video's (``derived.find_ranges``) and a signed ``framemark-derived/1``
    record naming them goes into the manifest (``derived_kind``: "clip", "crop", ...; roadmap
    #24).  ValueError, with nothing written, if a source doesn't verify or none of this video's
    frames match it.
    ``audio``: also sign the sound (manifest format 5, roadmap #30): each frame's audio hash
    (``framemark.audio``), or, for a video with no sound or a silent track, that it was signed
    without sound, so sound added later shows.  The soundtrack is copied into the output as it
    is, so these are the hashes of what's published.  False: the sound is left unsigned (3/4)."""
    if crops is None:
        crops = signs_crops(width, height)
    for src in derived_from:
        if not src.verify().valid:
            raise ValueError(f"the source manifest {src.creator_id} / {src.video_id} doesn't verify")
    if crops and not signs_crops(width, height):
        raise ValueError(f"--crops needs a landscape or square video at least 720 px tall, "
                         f"not {width}x{height}")
    encoder_args(encoder, preset)       # fail on a bad choice before starting ffmpeg
    workers = sign_workers(workers)
    tmp_out = output_path.with_suffix(".tmp" + output_path.suffix) if output_path else None
    writer = None if tmp_out is None else open_ffmpeg_writer(
        tmp_out, width, height, fps, audio_source=input_path if has_audio else None,
        encoder=encoder, preset=preset)
    job = _FrameJob(SegmentManifest.build(key, creator_id, video_id, [0]).video_tag, style, segment_frames, crops)

    phashes: list[int] = []
    tiles: list[list[int]] = []    # format v3: lets verifiers tolerate UI drawn over the edges
    crop_hashes: list[tuple[int, list[int]]] = []    # format v4: vertical/square re-cuts

    def emit(rgb: np.ndarray, phash: int, tile: list[int], crop: tuple | None) -> None:
        phashes.append(phash)
        tiles.append(tile)
        if crop is not None:
            crop_hashes.append(crop)
        if writer is not None:
            writer.stdin.write(np.ascontiguousarray(rgb).tobytes())
        if progress is not None:
            progress(1)

    cap = cv2.VideoCapture(str(input_path))
    try:
        if workers <= 1:
            while (bgr := read_bgr(cap)) is not None:
                rgb = _mark_frame(bgr, len(phashes), job)
                emit(rgb, *_hashes(rgb, job))
        elif (first := read_bgr(cap)) is not None:
            _mark_in_pool(cap, first, job, workers, emit)
    finally:
        cap.release()
        if writer is not None:
            writer.stdin.close()
            writer.wait()
    if not phashes:
        raise ValueError(f"{input_path}: no frames")
    audio_values: list[int] | None | bool = False
    if audio:
        from . import audio as fm_audio
        sound = fm_audio.decode(input_path) if has_audio else None
        audio_values = None if fm_audio.is_silent(sound) else fm_audio.frame_values(sound, fps, len(phashes))
    manifest = SegmentManifest.build(key, creator_id, video_id, phashes,
                                     fps=fps, segment_frames=segment_frames, tile_hashes=tiles,
                                     crop_hashes=crop_hashes if crops else None,
                                     source_size=(width, height) if crops else None,
                                     audio=audio_values)
    if derived_from:
        try:
            _attach_derived(manifest, key, derived_from, derived_kind)
        except ValueError:
            if tmp_out is not None:
                tmp_out.unlink(missing_ok=True)
            raise
    if tmp_out is not None:
        embed_in_mp4(tmp_out, manifest, output_path)  # type: ignore[arg-type]
        tmp_out.unlink(missing_ok=True)
    return manifest


def _attach_derived(manifest: SegmentManifest, key: CreatorKey, sources: Sequence[SegmentManifest],
                    kind: str) -> None:
    from .derived import DerivedRecord, Source, attach, find_ranges

    refs = []
    for src in sources:
        ranges = find_ranges(manifest, src)
        if not ranges:
            raise ValueError(f"none of this video's frames match {src.creator_id}'s {src.video_id} "
                             f"(compared by their signed hashes; runs of at least half a second count)")
        refs.append(Source.of(src, ranges))
    attach(manifest, DerivedRecord.sign(key, manifest, refs, kind))


def _mark_in_pool(cap: cv2.VideoCapture, first: np.ndarray, job: _FrameJob, workers: int,
                  emit: Callable[..., None]) -> None:
    """Mark every frame of ``cap`` (starting with ``first``) in a pool of ``workers`` processes,
    calling ``emit`` in frame order.  Each in-flight frame owns one slot of a shared ring: the
    parent copies the decoded frame in, a worker overwrites it with the marked frame, and the
    parent passes it to ``emit`` and reuses the slot."""
    slots = 2 * workers                 # enough for every worker to have its next frame queued
    shape = (slots, *first.shape)
    shm = shared_memory.SharedMemory(create=True, size=int(np.prod(shape)))
    ring = np.ndarray(shape, dtype=np.uint8, buffer=shm.buf)
    pending: collections.deque = collections.deque()    # (slot, future), in frame order
    free = list(range(slots))
    # spawn, not fork: hosted signing runs inside a threaded web server, and forking a
    # threaded process can deadlock the child.
    pool = ProcessPoolExecutor(max_workers=workers, mp_context=get_context("spawn"),
                               initializer=_init_worker, initargs=(job, shm.name, shape))
    try:
        def finish_oldest() -> None:
            slot, future = pending.popleft()
            try:
                hashes = future.result()
            except BrokenProcessPool as exc:
                raise FramemarkError(
                    "a frame-marking worker process died. Calling sign_segment_video with "
                    "workers > 1 from a script? Put the call under "
                    "`if __name__ == \"__main__\":` (workers re-import __main__), or use "
                    "workers=1.") from exc
            emit(ring[slot], *hashes)
            free.append(slot)

        n, bgr = 0, first
        while bgr is not None:
            if bgr.shape != first.shape:
                raise ValueError(f"frame {n} is {bgr.shape[1]}x{bgr.shape[0]}, "
                                 f"not {first.shape[1]}x{first.shape[0]} like the first frame")
            if not free:
                finish_oldest()
            slot = free.pop()
            ring[slot] = bgr
            pending.append((slot, pool.submit(_mark_slot, slot, n)))
            n += 1
            bgr = read_bgr(cap)
        while pending:
            finish_oldest()
    finally:
        for _, future in pending:
            future.cancel()
        pool.shutdown(wait=True, cancel_futures=True)
        del ring
        shm.close()
        shm.unlink()
