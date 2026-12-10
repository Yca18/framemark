"""How much of a content hash a registry lookup reveals (roadmap #26).

Three lookups send something derived from the video being checked: manifests by ``video_tag``
(:mod:`framemark.manifest_lookup`), "first signed by" fingerprints (:mod:`framemark.fingerprint`)
and the frame index (:mod:`framemark.frame_index`).  Each sends 16-bit buckets, but a bucket
only hides a video among the others in it: with a few hundred signed videos, a 16-bit bucket
almost always holds exactly one, so the lookup names the video.

So the prefix a lookup sends is cut to ``lookup_chars(n)`` hex digits, chosen so that a bucket
is expected to hold about ``BUCKET_TARGET`` signed videos, and the answer is filtered locally.
While the store is small that is 0 digits: the client fetches everything and asks nothing about
the video.  ``n`` must come from data the server can't inflate on the fly: the number of
anchored seals in the client's verified copy of the log (:func:`anchored_seals`): anchor records
are signed by creators and public for good.  With no verified log, the full 16-bit bucket is sent, as before.
"""

from __future__ import annotations

import math
from typing import Iterable

BUCKET_TARGET = 20      # signed videos a lookup bucket is expected to hold
FULL_CHARS = 4          # a 16-bit bucket


def lookup_chars(n: int | None, target: int = BUCKET_TARGET) -> int:
    """Hex digits of a 16-bit bucket to send when about ``n`` videos are signed: 0 (fetch
    everything) while ``n`` < 16 x ``target``, one more digit per 16x growth, at most 4.
    ``None`` (no verified count) sends the full bucket."""
    if n is None:
        return FULL_CHARS
    if n < target * 16:
        return 0
    return max(0, min(FULL_CHARS, int(math.log(n / target, 16))))


def shorten(buckets: Iterable[str], chars: int) -> list[str]:
    """The distinct prefixes of ``chars`` hex digits that cover ``buckets`` (``[""]`` for 0)."""
    return sorted({b[:chars] for b in buckets})


def covers(prefixes: Iterable[str], bucket: str) -> bool:
    return any(bucket.startswith(p) for p in prefixes)


def anchored_seals(leaves: Iterable[bytes]) -> int:
    """Seals anchored in a verified copy of the log: the sum of every ``anchor`` record's
    ``size``.  Anchor records are signed by their creator's key and replayed when the copy is
    verified, so the operator can't pad the count without a creator signing it, in public."""
    import json

    n = 0
    for leaf in leaves:
        try:
            record = json.loads(leaf)["record"]
            if record.get("type") == "anchor":
                n += max(0, int(record["size"]))
        except (KeyError, TypeError, ValueError):
            continue
    return n


MAX_PAGES = 64          # pages a bucketed lookup follows (a server can't make a client loop)
_CURSOR_CHARS = set("0123456789abcdef:")


def fetch_paged(get_json, path: str, params: list[tuple[str, str]], key: str,
                max_pages: int = MAX_PAGES) -> tuple[int, dict | None]:
    """GET ``path`` with ``params``, following the answer's ``next`` cursor (sent back as
    ``after``) for up to ``max_pages`` pages, and join the ``key`` lists.  ``get_json(path)``
    returns (status, parsed JSON).  The first page's status is returned; a later failure keeps
    what was already read (an incomplete answer can only hide a match, never make one)."""
    from urllib.parse import urlencode

    items: list = []
    first: dict | None = None
    after: str | None = None
    for _ in range(max_pages):
        q = params + ([("after", after)] if after else [])
        status, data = get_json(path + "?" + urlencode(q))
        if status != 200 or not isinstance(data, dict):
            if first is None:
                return status, data if isinstance(data, dict) else None
            break
        first = first or data
        page = data.get(key)
        items += page if isinstance(page, list) else []
        nxt = data.get("next")
        if not isinstance(nxt, str) or not 0 < len(nxt) <= 80 or not set(nxt) <= _CURSOR_CHARS or nxt == after:
            break
        after = nxt
    return 200, {**(first or {}), key: items}
