// framemark.frame_index in JS: find a signed manifest from a video's pixels when no tag decodes
// (a vertical crop, or a copy whose tag didn't survive), through the registry's position-free
// frame index (docs/trust-registry.md §4.15, phase 2). Ported line for line; keep in step with
// framemark/frame_index.py and manifest_lookup.lookup_by_frames.
//
// Privacy (docs/trust-registry.md §4.16): the lookup sends at most MAX_QUERY_PREFIXES buckets,
// cut to as many digits as the store size allows (buckets.mjs, roadmap #26), and only for a
// check the user started (check.checkFrames: never for frames a page sent). The answer is rows
// naming manifests; they are fetched by bucket and checked in full.

import { fetchPaged, shorten } from "./buckets.mjs";
import * as C from "./constants.mjs";
import { cropWindowWidth } from "./verifier.mjs";

export const FORMAT = "framemark-frames/1";
export const FRAME_STEP = 6;
export const PREFIX_BITS = 16;
export const QUERY_FRAMES = 10;
export const CROP_QUERY_SHIFTS = [0, -3, 3];
export const MAX_QUERY_PREFIXES = 32;
export const MAX_ROWS = 2000;
export const MIN_MATCHES = 4;
export const MAX_CANDIDATES = 5;
// manifest_lookup.CROP_ASPECT_MAX: a frame this much narrower than square, or more, is looked
// up as a crop.
export const CROP_ASPECT_MAX = 1.05;
const HASH_BITS = 256;

/** frame_index.prefix: a pHash's bucket, its top PREFIX_BITS bits as 4 hex digits. */
export function prefix(phash, hashBits = HASH_BITS) {
  return (phash >> BigInt(hashBits - PREFIX_BITS)).toString(16).padStart(PREFIX_BITS / 4, "0");
}

/** frame_index.query_positions: k of n captured frames, evenly spread. */
export function queryPositions(n, k = QUERY_FRAMES) {
  if (n <= 0) return [];
  k = Math.min(k, n);
  const s = new Set();
  for (let i = 0; i < k; i++) s.add(Math.floor(((2 * i + 1) * n) / (2 * k)));
  return [...s].sort((a, b) => a - b);
}

export class Query {
  constructor(kind) {
    this.kind = kind;
    this.hits = new Map();          // bucket -> captured frame numbers, in insertion order
  }

  add(bucket, frame) {
    if (!this.hits.has(bucket)) this.hits.set(bucket, []);
    const fs = this.hits.get(bucket);
    if (!fs.includes(frame)) fs.push(frame);
  }

  get buckets() { return [...this.hits.keys()].sort().slice(0, MAX_QUERY_PREFIXES); }
}

/** frame_index.full_query: `phashes` of the captured frames, in order. */
export function fullQuery(phashes) {
  const q = new Query("full");
  for (const i of queryPositions(phashes.length)) q.add(prefix(phashes[i]), i);
  return q;
}

/** frame_index.crop_window_hash: the window `shift` px from the center of a strip, or null. */
export function cropWindowHash(strip, shift = 0) {
  const iw = cropWindowWidth(C.CROP_WORK_HEIGHT);
  const x = Math.floor((strip.width - iw) / 2) + shift;
  if (iw > strip.width || !(x >= 0 && x <= strip.width - iw)) return null;
  return strip.window(x, iw).phash(HASH_BITS);
}

/** frame_index.crop_query: the captured frames' crop strips, in order. */
export function cropQuery(strips) {
  const q = new Query("crop");
  for (const i of queryPositions(strips.length)) {
    for (const s of CROP_QUERY_SHIFTS) {
      const ph = cropWindowHash(strips[i], s);
      if (ph !== null) q.add(prefix(ph), i);
    }
  }
  return q;
}

const HEX64 = /^[0-9a-f]{64}$/, HEX4 = /^[0-9a-f]{4}$/;

/** frame_index.parse_rows: bad rows are dropped (a row only points at a manifest). */
export function parseRows(data, buckets = null) {
  const items = data && data.format === FORMAT && Array.isArray(data.rows) ? data.rows : [];
  const out = [];
  for (const r of items) {
    if (out.length >= MAX_ROWS) break;
    if (!r || typeof r !== "object") continue;
    const seal = String(r.seal_hash ?? "").toLowerCase(), bucket = String(r.prefix ?? "").toLowerCase();
    const tag = r.video_tag, frame = r.frame;
    if (!HEX64.test(seal) || !HEX4.test(bucket) || !Number.isInteger(tag) || tag < 0 || tag > 0xffff
        || !Number.isInteger(frame) || frame < 0) continue;
    if (buckets && !buckets.has(bucket)) continue;
    out.push({ sealHash: seal, videoTag: tag, prefix: bucket, frame, creatorId: String(r.creator_id ?? "") });
  }
  return out;
}

/** frame_index._chain: the longest run of (captured, signed) frame pairs increasing in both,
 * signed gaps plausible for the captured ones (0.5-2x, plus FRAME_STEP of slack). */
function chain(pairs) {
  const seen = new Set();
  const ps = [];
  for (const [q, f] of pairs) {
    const k = `${q},${f}`;
    if (!seen.has(k)) { seen.add(k); ps.push([q, f]); }
  }
  ps.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  const best = ps.map(() => 1);
  for (let j = 0; j < ps.length; j++) {
    const [qj, fj] = ps[j];
    for (let i = 0; i < j; i++) {
      const [qi, fi] = ps[i];
      const dq = qj - qi, df = fj - fi;
      if (dq > 0 && 0.5 * dq - FRAME_STEP <= df && df <= 2 * dq + FRAME_STEP) best[j] = Math.max(best[j], best[i] + 1);
    }
  }
  return best.length ? Math.max(...best) : 0;
}

/** frame_index.rank: manifests hit by MIN_MATCHES query frames in a plausible order, best
 * first, at most MAX_CANDIDATES. */
export function rank(query, rows) {
  const pairs = new Map(), meta = new Map();
  for (const r of rows) {
    for (const q of query.hits.get(r.prefix) ?? []) {
      if (!pairs.has(r.sealHash)) pairs.set(r.sealHash, []);
      pairs.get(r.sealHash).push([q, r.frame]);
      meta.set(r.sealHash, [r.videoTag, r.creatorId]);
    }
  }
  const out = [];
  for (const [seal, ps] of pairs) {
    const n = chain(ps);
    if (n >= MIN_MATCHES) out.push({ sealHash: seal, videoTag: meta.get(seal)[0], creatorId: meta.get(seal)[1], hits: n });
  }
  out.sort((a, b) => b.hits - a.hits || (a.sealHash < b.sealHash ? -1 : a.sealHash > b.sealHash ? 1 : 0));
  return out.slice(0, MAX_CANDIDATES);
}

/** The query for revived frames (capture.revive): a crop query when the frames are square or
 * narrower and carry strips, else a full-frame one. */
export function queryFor(frames) {
  const f0 = frames[0]?.features;
  if (!f0) return null;
  if (f0.strip && f0.width < CROP_ASPECT_MAX * f0.height) return cropQuery(frames.map((f) => f.features.strip));
  return fullQuery(frames.map((f) => f.features.phash(HASH_BITS)));
}

/** The frame index rows the registry has for `query` ([] on any error), asked for by
 * `chars`-digit prefixes (buckets.lookupChars, roadmap #26) and filtered here. */
export async function fetchRows(fetchJson, query, chars = 4) {
  if (!query || !query.buckets.length) return [];
  const params = [["kind", query.kind], ...shorten(query.buckets, chars).map((p) => ["prefix", p])];
  const [status, data] = await fetchPaged(fetchJson, "/v1/fingerprints/frames", params, "rows");
  return status === 200 ? parseRows(data, new Set(query.buckets)) : [];
}
