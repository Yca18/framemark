"""Find a segment manifest by the ``video_tag`` decoded from the picture (docs/trust-registry.md §4.14).

Platforms re-encode uploads and strip container metadata, so a re-uploaded copy keeps its
in-picture tag (dctmark / edgestrip) but loses the ``udta`` manifest, and nobody has the
sidecar.  The registry (or any mirror) serves signed manifests by tag at ``/v1/manifests/<tag>``.

Nothing fetched is trusted.  The tag is only 16 bits, so many videos share one, and a hostile
server can serve anything.  :func:`select_manifest` keeps only candidates whose tag matches,
whose signatures verify, whose key the caller's ``key_ok`` accepts, and whose signed pHashes
match the frames actually in the video; the winner then goes through the same full
verification as a sidecar manifest.  Fetching can make a video verifiable; it can never make
verification weaker.

Privacy (roadmap #26): a 16-bit tag only hides a video among the others that share it, and with
a small store that is none.  So a lookup sends ``chars`` hex digits of the tag
(:func:`framemark.buckets.lookup_chars`, from the verified log's anchor count) and asks for the
whole bucket (``/v1/manifest-buckets/<prefix>``, or ``all`` while the store is small); the tag is
matched here.  A proof bundle or sidecar avoids the lookup; a mirror moves it off the registry.

No tag (a vertical crop, or a copy whose tag didn't survive): :func:`lookup_by_frames` asks the
registry's position-free frame index (:mod:`framemark.frame_index`) instead, then fetches the
best candidates by tag and applies the same checks.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path
from typing import Callable

from . import frame_index as fi
from .segments import SegmentManifest, SegmentStreamVerifier, compute_phash, crop_strip

LIST_FORMAT = "framemark-manifest-list/1"
MAX_PAGES = 8
MAX_RESPONSE_BYTES = 64 * 1024 ** 2
SAMPLE_FRAMES = 90
MATCH_RATIO = 0.8
_TAG_RE = re.compile(r"^[0-9a-f]{4}$")
_BUCKET_RE = re.compile(r"^[0-9a-f]{1,3}$")
_BUCKET_AFTER_RE = re.compile(r"^[0-9a-f]{68}$")     # <tag><seal hash>: where a bucket page ends

HttpGet = Callable[[str], "tuple[int, bytes]"]
# (pHash, decoded FrameTag or None, whether the tag is a dctmark segment tag)
Sample = tuple


def tag_hex(tag: int) -> str:
    if not 0 <= tag <= 0xFFFF:
        raise ValueError("video_tag is 16 bits")
    return f"{tag:04x}"


def parse_tag(text: str) -> int | None:
    return int(text, 16) if _TAG_RE.match(text) else None


def tag_path(tag: int) -> str:
    """Path of the tag's manifest list, the same on the registry and on a static mirror."""
    return f"/v1/manifests/{tag_hex(tag)}"


def bucket_path(prefix: str) -> str:
    """Path of a manifest bucket: every tag starting with ``prefix`` (0-3 hex digits; 0 is
    ``all``).  The same on the registry and on a static mirror."""
    if not (prefix == "" or _BUCKET_RE.match(prefix)):
        raise ValueError("a bucket prefix is 0-3 lowercase hex digits")
    return f"/v1/manifest-buckets/{prefix or 'all'}"


def parse_bucket(text: str) -> str | None:
    """The prefix a bucket path segment names ('' for ``all``), or None."""
    if text == "all":
        return ""
    return text if _BUCKET_RE.match(text) else None


def default_http_get(url: str) -> tuple[int, bytes]:
    import gzip
    import zlib

    req = urllib.request.Request(url, headers={"Accept": "application/json", "Accept-Encoding": "gzip",
                                               "User-Agent": "framemark-manifest-lookup/1"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = resp.read(MAX_RESPONSE_BYTES + 1)
            if resp.headers.get("Content-Encoding") == "gzip":
                try:   # bounded: a gzip bomb stops at the size limit
                    d = zlib.decompressobj(16 + zlib.MAX_WBITS)
                    body = d.decompress(body, MAX_RESPONSE_BYTES + 1)
                except (zlib.error, gzip.BadGzipFile):
                    return 502, b""
            return resp.status, body
    except urllib.error.HTTPError as exc:
        return exc.code, b""


# ---------------------------------------------------------------------------
# Reading the video
# ---------------------------------------------------------------------------

def sample_video(video: str | Path, max_frames: int = SAMPLE_FRAMES) -> tuple[int | None, list[Sample]]:
    """Decode the first ``max_frames`` frames: the most common decoded ``video_tag`` (None if
    no tag decoded at least twice) and each frame's (pHash, tag, segment_tag)."""
    import cv2

    from .frameio import read_bgr

    from . import dctmark, edgestrip

    acc = dctmark.TagAccumulator()
    samples: list[Sample] = []
    tags: Counter[int] = Counter()
    cap = cv2.VideoCapture(str(video))
    try:
        while len(samples) < max_frames:
            bgr = read_bgr(cap)
            if bgr is None:
                break
            import numpy as np
            rgb = np.ascontiguousarray(bgr[:, :, ::-1])
            tag, seg = edgestrip.decode_tag_rgb(rgb), False
            if tag is None:
                tag, seg = acc.push_rgb(rgb), True
            if tag is not None:
                tags[tag.video_tag] += 1
            samples.append((compute_phash(rgb), tag, seg))
    finally:
        cap.release()
    best = tags.most_common(1)
    return (best[0][0] if best and best[0][1] >= 2 else None), samples


# ---------------------------------------------------------------------------
# Fetching (untrusted)
# ---------------------------------------------------------------------------

def _read(source: str, path: str, http_get: HttpGet) -> dict | None:
    if "://" not in source:            # a mirror directory; any URL goes through http_get
        p = Path(source) / path.lstrip("/")
        try:
            if p.stat().st_size > MAX_RESPONSE_BYTES:
                return None
            body = p.read_bytes()
        except OSError:
            return None
    else:
        try:
            status, body = http_get(source.rstrip("/") + path)
        except OSError:
            return None
        if status != 200 or len(body) > MAX_RESPONSE_BYTES:
            return None
    try:
        page = json.loads(body)
    except ValueError:
        return None
    return page if isinstance(page, dict) and page.get("format") == LIST_FORMAT else None


def parse_candidates(entries: object, tag: int) -> list[SegmentManifest]:
    """Manifests from an untrusted list: unparseable ones and other tags are dropped."""
    out: list[SegmentManifest] = []
    for d in entries if isinstance(entries, list) else []:
        try:
            m = SegmentManifest.from_dict(d)
            if m.video_tag == tag:
                out.append(m)
        except Exception:       # untrusted input: anything malformed is just skipped
            continue
    return out


def fetch_candidates(source: str, tag: int, *, http_get: HttpGet = default_http_get,
                     max_pages: int = MAX_PAGES, chars: int = 4) -> list[SegmentManifest]:
    """Every manifest ``source`` (a registry URL, a mirror URL or a mirror directory) lists
    for ``tag``, following ``next`` for up to ``max_pages`` pages.  Errors give [].  With
    ``chars`` < 4 the request names only that many hex digits of the tag (the whole bucket is
    fetched and filtered here).  A source without buckets gives [] then, never the tag: a
    server can't get the full tag back by pretending not to have buckets."""
    if chars < 4:
        return fetch_bucket(source, tag_hex(tag)[:chars], tag, http_get=http_get) or []
    out: list[SegmentManifest] = []
    path = tag_path(tag)
    for _ in range(max_pages):
        page = _read(source, path, http_get)
        if page is None:
            break
        out += parse_candidates(page.get("manifests"), tag)
        nxt = page.get("next")
        if not isinstance(nxt, str) or not re.fullmatch(r"[0-9a-f]{64}", nxt):
            break
        path = f"{tag_path(tag)}?after={nxt}"
    return out


BUCKET_PAGES = 4096     # a bucket of ~20 videos is a few pages; an unbounded server stops here


def fetch_bucket(source: str, prefix: str, tag: int, *, http_get: HttpGet = default_http_get,
                 max_pages: int = BUCKET_PAGES) -> list[SegmentManifest] | None:
    """The manifests for ``tag`` in the bucket ``prefix`` names, or None if ``source`` has no
    buckets (an older registry)."""
    out: list[SegmentManifest] = []
    path = bucket_path(prefix)
    for n in range(max_pages):
        page = _read(source, path, http_get)
        if page is None:
            return None if n == 0 else out
        out += parse_candidates(page.get("manifests"), tag)
        nxt = page.get("next")
        if not isinstance(nxt, str) or not _BUCKET_AFTER_RE.match(nxt):
            break
        path = f"{bucket_path(prefix)}?after={nxt}"
    return out


# ---------------------------------------------------------------------------
# Choosing (the security boundary)
# ---------------------------------------------------------------------------

def content_score(manifest: SegmentManifest, samples: list[Sample]) -> float:
    """Share of sampled frames that verify against ``manifest``'s signed pHashes."""
    if not samples:
        return 0.0
    sv = SegmentStreamVerifier(manifest)
    ok = sum(sv.check(None, tag, phash=ph, segment_tag=seg).valid  # type: ignore[arg-type]
             for ph, tag, seg in samples)
    return ok / len(samples)


def select_manifest(samples: list[Sample], candidates: list[SegmentManifest], tag: int, *,
                    key_ok: Callable[[SegmentManifest], bool] | None = None,
                    min_ratio: float = MATCH_RATIO) -> SegmentManifest | None:
    """The candidate for these frames, or None.  A candidate must carry ``tag``, verify
    (signatures, chain, seal), match at least ``min_ratio`` of the sampled frames, and pass
    ``key_ok`` (checked last, since it may ask the registry).  The best content match wins."""
    scored = []
    for m in candidates:
        if m.video_tag != tag or not m.verify().valid:
            continue
        score = content_score(m, samples)
        if score >= min_ratio:
            scored.append((score, m))
    scored.sort(key=lambda x: -x[0])
    for _, m in scored:
        if key_ok is None or key_ok(m):
            return m
    return None


# ---------------------------------------------------------------------------
# Cache (untrusted too: it is re-checked on every use)
# ---------------------------------------------------------------------------

def _cache_file(cache_dir: Path, tag: int) -> Path:
    return cache_dir / f"{tag_hex(tag)}.json"


def load_cache(cache_dir: Path | None, tag: int) -> list[SegmentManifest]:
    if cache_dir is None:
        return []
    try:
        return parse_candidates(json.loads(_cache_file(cache_dir, tag).read_text()), tag)
    except (OSError, ValueError):
        return []


def save_cache(cache_dir: Path | None, tag: int, manifests: list[SegmentManifest]) -> None:
    if cache_dir is None:
        return
    cache_dir.mkdir(parents=True, exist_ok=True)
    _cache_file(cache_dir, tag).write_text(json.dumps([m.to_dict() for m in manifests]))


# ---------------------------------------------------------------------------
# No tag: the frame index (roadmap #24)
# ---------------------------------------------------------------------------

FRAMES_PATH = "/v1/fingerprints/frames"
# A frame this much narrower than square, or more, is looked up as a crop.
CROP_ASPECT_MAX = 1.05


def sample_pixels(video: str | Path, max_frames: int = SAMPLE_FRAMES
                  ) -> tuple[list[int], list | None]:
    """The first ``max_frames`` frames' full-frame pHashes, and their crop strips when the
    frames are square or narrower (else None)."""
    import cv2
    import numpy as np

    from .frameio import read_bgr

    phashes: list[int] = []
    strips: list | None = None
    cap = cv2.VideoCapture(str(video))
    try:
        while len(phashes) < max_frames:
            bgr = read_bgr(cap)
            if bgr is None:
                break
            rgb = np.ascontiguousarray(bgr[:, :, ::-1])
            if strips is None and not phashes and rgb.shape[1] < CROP_ASPECT_MAX * rgb.shape[0]:
                strips = []
            phashes.append(compute_phash(rgb))
            if strips is not None:
                strips.append(crop_strip(rgb))
    finally:
        cap.release()
    return phashes, strips


def _get_json(source: str, http_get: HttpGet):
    def get(path: str) -> tuple[int, object]:
        try:
            status, body = http_get(source.rstrip("/") + path)
        except OSError:
            return 0, None
        if status != 200 or len(body) > MAX_RESPONSE_BYTES:
            return status, None
        try:
            return status, json.loads(body)
        except ValueError:
            return 0, None
    return get


def fetch_frame_rows(source: str, query: fi.Query, *, http_get: HttpGet = default_http_get,
                     chars: int = 4) -> list[dict]:
    """The frame index rows ``source`` (a registry URL) has for ``query``'s buckets, asked for
    by ``chars``-digit prefixes (roadmap #26) and filtered here.  A mirror directory has no
    index: []."""
    from .buckets import fetch_paged

    if "://" not in source or not query.buckets:
        return []
    status, data = fetch_paged(_get_json(source, http_get), FRAMES_PATH, fi.lookup_params(query, chars), "rows")
    if status != 200:
        return []
    return fi.parse_rows(data, buckets=set(query.buckets))


def crop_score(manifest: SegmentManifest, strips: list) -> float:
    """Share of crop strips that verify as CROPPED against ``manifest`` (format 4), in order."""
    if not strips or not manifest.has_crops:
        return 0.0
    sv = SegmentStreamVerifier(manifest)
    ok = 0
    for st in strips:
        r = sv.check_crop_strip(st)
        ok += r is not None and r.cropped
    return ok / len(strips)


def lookup_by_frames(video: str | Path, sources: list[str], *, http_get: HttpGet = default_http_get,
                     key_ok: Callable[[SegmentManifest], bool] | None = None,
                     cache_dir: Path | None = None, pixels: tuple[list[int], list | None] | None = None,
                     chars: int = 4) -> tuple[SegmentManifest | None, str | None]:
    """(manifest, source) for a video with no readable tag, from the frame index: crop
    lookup for square or narrower frames, full-frame otherwise.  Candidates are fetched by
    their tag and must verify, match the frames (MATCH_RATIO) and pass ``key_ok``."""
    from .registry import seal_hash

    phashes, strips = pixels if pixels is not None else sample_pixels(video)
    query = fi.crop_query(strips) if strips is not None else fi.full_query(phashes)
    samples = [(p, None, False) for p in phashes]

    def score(m: SegmentManifest) -> float:
        return crop_score(m, strips) if strips is not None else content_score(m, samples)

    for source in sources:
        for cand in fi.rank(query, fetch_frame_rows(source, query, http_get=http_get, chars=chars)):
            fetched = load_cache(cache_dir, cand.video_tag) + fetch_candidates(
                source, cand.video_tag, http_get=http_get, chars=chars)
            for m in fetched:
                if seal_hash(m).hex() != cand.seal_hash or not m.verify().valid:
                    continue
                if score(m) >= MATCH_RATIO and (key_ok is None or key_ok(m)):
                    save_cache(cache_dir, cand.video_tag, [m])
                    return m, source
    return None, None


def lookup_manifest(video: str | Path, sources: list[str], *, http_get: HttpGet = default_http_get,
                    key_ok: Callable[[SegmentManifest], bool] | None = None,
                    cache_dir: Path | None = None,
                    samples: tuple[int | None, list[Sample]] | None = None,
                    chars: int = 4) -> tuple[SegmentManifest | None, str | None, int | None]:
    """(manifest, where it came from, decoded tag).  Tries the cache, then each source.  With
    no tag decoded, the frame index (:func:`lookup_by_frames`); the tag returned is then None.
    ``chars``: how many hex digits of each bucket a lookup sends (``framemark.buckets``; pass
    ``RegistryClient.lookup_chars()``)."""
    tag, frames = samples if samples is not None else sample_video(video)
    if tag is None:
        m, where = lookup_by_frames(video, sources, http_get=http_get, key_ok=key_ok, cache_dir=cache_dir,
                                    chars=chars)
        return m, where, None
    cached = load_cache(cache_dir, tag)
    m = select_manifest(frames, cached, tag, key_ok=key_ok)
    if m is not None:
        return m, "cache", tag
    for source in sources:
        cands = fetch_candidates(source, tag, http_get=http_get, chars=chars)
        m = select_manifest(frames, cands, tag, key_ok=key_ok)
        if m is not None:
            save_cache(cache_dir, tag, [m])
            return m, source, tag
    return None, None, tag
