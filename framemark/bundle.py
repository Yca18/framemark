"""
framemark.bundle — anchor proof bundles for offline verification (docs/trust-registry.md §4.6).

A proof bundle is the anchor receipt plus everything a verifier needs to check the anchor
itself, without asking the registry about this video:

* a signed tree head (``checkpoint``, with any witness cosignatures),
* the anchor entry and its log inclusion proof (``anchor_entry``), and the seal's batch
  proof (``batch_index`` / ``batch_proof``, as in the receipt),
* the creator's chain up to that tree head, each entry with its inclusion proof
  (``entries``), so the verifier can replay key status and identity ``verified_at`` as of the
  anchor.

It is saved next to the manifest as ``clip.anchor.json``, where receipts already went, and
keeps every receipt field at the top level, so readers of the old receipt still work::

    {"format": "framemark-proof-bundle/1", "registry": "...", "creator_id": "example.com",
     "seal_hash": "<hex>", "index": 7, "logged_at": "...", "batch_index": 0,
     "batch_root": "<hex>", "batch_size": 1, "batch_proof": [...],
     "checkpoint": {...}, "anchor_entry": {"index": 7, "leaf_b64": "...", "inclusion_proof": [...]},
     "entries": [{"index": 0, "leaf_b64": "...", "inclusion_proof": [...]}, ...],
     "bundled_at": "..."}

A file without ``format`` is a plain receipt (written before bundles existed); ``framemark
bundle`` upgrades it.  Nothing in a bundle is trusted as is: ``RegistryClient.verify_bundle``
checks the tree head against the pinned log key, every proof, and replays the chain.
"""

from __future__ import annotations

import base64
import gzip
import json
import os
import shutil
import subprocess
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

BUNDLE_FORMAT = "framemark-proof-bundle/1"
RECEIPT_FIELDS = ("seal_hash", "index", "logged_at", "batch_index", "batch_root", "batch_size", "batch_proof")

HttpGet = Callable[[str], "tuple[int, bytes]"]


class BundleError(ValueError):
    """The registry has no anchor to bundle, or a file is not a proof bundle."""


def bundle_path(manifest_path: Path) -> Path:
    """Where the proof bundle (anchor receipt) for a manifest goes: ``clip.manifest.json`` /
    ``clip.segments.json`` → ``clip.anchor.json`` next to it; a video ``clip.mp4`` →
    ``clip.anchor.json``."""
    manifest_path = Path(manifest_path)
    name = manifest_path.name
    for suffix in (".manifest.json", ".segments.json", ".json"):
        if name.endswith(suffix):
            return manifest_path.with_name(name[: -len(suffix)] + ".anchor.json")
    return manifest_path.with_suffix(".anchor.json")


def bundle_candidates(*paths: Path | str | None) -> list[Path]:
    """Files that may hold the bundle for a video or manifest: ``bundle_path`` of each, plus the
    unsigned name for ``clip_signed.mp4`` (per-frame styles keep ``clip.manifest.json`` and
    ``clip.anchor.json`` next to the input video).  Verifiers ignore bundles of other seals."""
    out: list[Path] = []
    for p in paths:
        if not p:
            continue
        p = Path(p)
        for c in (bundle_path(p),
                  p.with_name(p.stem[: -len("_signed")] + ".anchor.json") if p.stem.endswith("_signed") else None):
            if c is not None and c not in out:
                out.append(c)
    return out


def is_bundle(data: object) -> bool:
    return isinstance(data, dict) and data.get("format") == BUNDLE_FORMAT


def load_bundle(path: Path | str) -> dict | None:
    """The proof bundle in ``path``, or None if it is missing, unreadable or a plain receipt."""
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    return data if is_bundle(data) else None


def load_bundles(*paths: Path | str | None, on_note: Callable[[str], None] | None = None) -> list[dict]:
    """Every proof bundle among ``paths`` themselves (any of them may be a bundle file),
    ``bundle_candidates(*paths)``, and the ``udta`` metadata of any of them that is a video.

    A sidecar wins: an embedded bundle of a seal that a sidecar already covers is dropped, and
    ``on_note`` hears about it if the two differ (the sidecar is usually the fresher one)."""
    out: list[dict] = []
    sources: dict[str, Path] = {}
    seen = set()
    for p in [*(Path(p) for p in paths if p and str(p).endswith(".json")), *bundle_candidates(*paths)]:
        if p in seen:
            continue
        seen.add(p)
        b = load_bundle(p)
        if b is not None:
            out.append(b)
            sources.setdefault(str(b.get("seal_hash")), p)
    for p in (Path(p) for p in paths if p and not str(p).endswith(".json")):
        if p in seen or not p.is_file():
            continue
        seen.add(p)
        b = extract_bundle_from_mp4(p)
        if b is None or b in out:
            continue
        side = sources.get(str(b.get("seal_hash")))
        if side is not None:
            if on_note:
                on_note(f"Proof bundle: {p} carries a different bundle in its metadata; "
                        f"using the sidecar {side}")
            continue
        out.append(b)
    return out


def make_bundle(proofs: dict, *, registry: str, receipt: dict | None = None,
                key_id: str | None = None) -> dict:
    """A proof bundle from the body of ``GET /v1/registry/anchors/{seal_hash}`` (or
    ``RegistryLog.anchor_proofs``).  Keeps the anchor at ``receipt["index"]`` if given, else the
    earliest anchor signed by ``key_id`` (else the earliest).  Raises BundleError."""
    anchors = proofs.get("anchors") or []
    chosen = None
    if receipt is not None and receipt.get("index") is not None:
        chosen = next((a for a in anchors if a["index"] == receipt["index"]), None)
    if chosen is None and key_id is not None:
        for a in anchors:
            try:
                kid = json.loads(_b64d(a["leaf_b64"]))["record"].get("key_id")
            except (ValueError, KeyError, TypeError):
                continue
            if kid == key_id:
                chosen = a
                break
    if chosen is None and anchors and key_id is None and receipt is None:
        chosen = anchors[0]
    if chosen is None:
        raise BundleError("the registry has no anchor of this seal to bundle")
    try:
        entry = json.loads(_b64d(chosen["leaf_b64"]))
        record = entry["record"]
    except (ValueError, KeyError, TypeError) as exc:
        raise BundleError(f"malformed anchor entry: {exc}") from exc
    return {
        "format": BUNDLE_FORMAT,
        "registry": registry,
        "creator_id": proofs["creator_id"],
        "seal_hash": proofs["seal_hash"],
        "index": chosen["index"],
        "logged_at": entry.get("logged_at"),
        "batch_index": chosen["batch_index"],
        "batch_root": record.get("root"),
        "batch_size": record.get("size"),
        "batch_proof": list(chosen["batch_proof"]),
        "checkpoint": proofs["checkpoint"],
        "anchor_entry": {"index": chosen["index"], "leaf_b64": chosen["leaf_b64"],
                         "inclusion_proof": list(chosen["inclusion_proof"])},
        "entries": list(proofs["entries"]),
        "bundled_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
    }


def fetch_bundle(registry: str, creator_id: str, seal_hash_hex: str, *, http_get: HttpGet,
                 receipt: dict | None = None, key_id: str | None = None) -> dict:
    """Fetch this seal's anchor proofs from the registry and build a bundle (``make_bundle``).

    This asks the registry about the seal, so it is for the creator (who just anchored it), not
    for verifiers.  The bundle is not verified here; ``RegistryClient.verify_bundle`` does that.
    Raises BundleError (not anchored, bad answer) or OSError (registry unreachable)."""
    url = (f"{registry.rstrip('/')}/v1/registry/anchors/{seal_hash_hex}"
           f"?creator_id={urllib.parse.quote(creator_id)}")
    status, body = http_get(url)
    if status == 404:
        raise BundleError(f"the registry has no anchor of seal {seal_hash_hex[:16]}… by {creator_id}")
    if status >= 500:
        raise OSError(f"registry returned HTTP {status}")
    if status != 200:
        raise BundleError(f"anchor lookup failed (HTTP {status})")
    try:
        proofs = json.loads(body)
    except ValueError as exc:
        raise BundleError("the registry returned invalid JSON") from exc
    return make_bundle(proofs, registry=registry, receipt=receipt, key_id=key_id)


def write_bundle(path: Path, bundle: dict) -> None:
    Path(path).write_text(json.dumps(bundle, indent=2) + "\n")


def _b64d(s: str) -> bytes:
    from .translog import b64d
    return b64d(s)



# ---------------------------------------------------------------------------
# The bundle inside the MP4 (udta metadata), as well as the sidecar
# ---------------------------------------------------------------------------

# Distinct from segments.MP4_METADATA_KEY ("framemark_segments").
MP4_BUNDLE_KEY = "framemark_proof_bundle"
# ffmpeg gets the value as one ``-metadata`` argument, and Linux caps a single argument at
# 128 KiB (MAX_ARG_STRLEN); an udta string atom has a 32-bit size, so argv is the real limit.
# gzip+base64 keeps a chain of a few hundred entries well below this; past it, sidecar only.
MAX_EMBEDDED_CHARS = 120_000


def bundle_to_compact(bundle: dict) -> str:
    """gzip+base64 of the bundle's compact JSON (the form stored in ``udta``)."""
    raw = json.dumps(bundle, separators=(",", ":")).encode()
    return base64.b64encode(gzip.compress(raw, mtime=0)).decode("ascii")


def bundle_from_compact(text: str) -> dict | None:
    try:
        data = json.loads(gzip.decompress(base64.b64decode(text, validate=True)))
    except (ValueError, OSError, EOFError):
        return None
    return data if is_bundle(data) else None


def embed_bundle_in_mp4(video: Path | str, bundle: dict, *,
                        on_warning: Callable[[str], None] | None = None) -> bool:
    """Write ``bundle`` into ``video``'s metadata in place, by a stream-copy remux (no re-encode;
    other streams and tags are kept).  False, with a warning, if it is too big or ffmpeg fails:
    the sidecar still holds it."""
    video = Path(video)
    blob = bundle_to_compact(bundle)
    if len(blob) > MAX_EMBEDDED_CHARS:
        if on_warning:
            on_warning(f"The proof bundle is too big for {video.name}'s metadata ({len(blob)} characters, "
                       f"limit {MAX_EMBEDDED_CHARS}); it is in the sidecar only. Keep the sidecar with the video.")
        return False
    if shutil.which("ffmpeg") is None:
        if on_warning:
            on_warning("ffmpeg not found: the proof bundle is in the sidecar only.")
        return False
    tmp = video.with_name(f".{video.stem}.bundle-tmp{video.suffix}")
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(video), "-map", "0", "-c", "copy",
                        "-map_metadata", "0", "-movflags", "use_metadata_tags",
                        "-metadata", f"{MP4_BUNDLE_KEY}={blob}", str(tmp)], capture_output=True, text=True)
    if r.returncode != 0:
        tmp.unlink(missing_ok=True)
        if on_warning:
            on_warning(f"Could not write the proof bundle into {video.name} ({r.stderr.strip()[:200]}); "
                       "it is in the sidecar only.")
        return False
    lost = top_level_boxes(video) - top_level_boxes(tmp)
    if lost:
        # e.g. a C2PA manifest store: ffmpeg doesn't carry boxes it doesn't know through a remux.
        tmp.unlink(missing_ok=True)
        if on_warning:
            on_warning(f"Not writing the proof bundle into {video.name}: the remux would drop its "
                       f"{', '.join(sorted(lost))} box(es); it is in the sidecar only.")
        return False
    os.replace(tmp, video)
    return True


# Top-level boxes ffmpeg rebuilds on every remux; any other one must come through unchanged.
_REBUILT_BOXES = {"ftyp", "moov", "mdat", "free", "skip", "wide", "moof", "mfra", "sidx", "styp"}


def top_level_boxes(path: Path | str) -> set[str]:
    """Top-level MP4 boxes ffmpeg doesn't rebuild itself, as ``type`` or ``uuid:<hex>``, with a
    digest of their contents, so a changed box counts as lost too."""
    import hashlib
    out: set[str] = set()
    with open(path, "rb") as f:
        size_all = os.fstat(f.fileno()).st_size
        pos = 0
        while pos + 8 <= size_all:
            f.seek(pos)
            head = f.read(16)
            size, kind = int.from_bytes(head[:4], "big"), head[4:8].decode("latin-1")
            hdr = 8
            if size == 1:
                size, hdr = int.from_bytes(head[8:16], "big"), 16
            elif size == 0:
                size = size_all - pos
            if size < hdr:
                break
            if kind not in _REBUILT_BOXES:
                f.seek(pos + hdr)
                body = f.read(min(size - hdr, 64 << 20))
                name = f"uuid:{body[:16].hex()}" if kind == "uuid" else kind
                out.add(f"{name} ({hashlib.sha256(body).hexdigest()[:12]})")
            pos += size
    return out


def extract_bundle_from_mp4(video: Path | str) -> dict | None:
    """The proof bundle in ``video``'s metadata, or None.  Not trusted as is (``verify_bundle``)."""
    if shutil.which("ffprobe") is None:
        return None
    r = subprocess.run(["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", str(video)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        return None
    try:
        blob = json.loads(r.stdout).get("format", {}).get("tags", {}).get(MP4_BUNDLE_KEY)
    except ValueError:
        return None
    return bundle_from_compact(blob) if blob else None


def bundle_videos(manifest_path: Path | str) -> list[Path]:
    """Signed videos next to a manifest that its bundle goes into: ``clip.segments.json`` →
    ``clip.mp4``; ``clip.manifest.json`` → ``clip_signed.mp4`` (per-frame output)."""
    p = Path(manifest_path)
    name = p.name
    for suffix in (".manifest.json", ".segments.json"):
        if name.endswith(suffix):
            stem = name[: -len(suffix)]
            return [c for c in (p.with_name(stem + ".mp4"), p.with_name(stem + "_signed.mp4")) if c.is_file()]
    return []
