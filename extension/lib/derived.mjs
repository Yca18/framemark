// framemark.derived: check a video's signed "derived from" record (framemark-derived/1, roadmap
// #24; public docs/trust-registry.md §4.17). Keep in step with framemark/derived.py:
// tests/test_extension_derived.py checks both give the same answer for every outcome.
//
// The record is Y's statement that frames of Y's video came from X's (named by video_tag and
// seal hash). It is checked by comparing the two manifests' signed hashes, never pixels: a
// matching claim is a neutral note (D9), an edited or false one amber, never red (D10).

import { canonicalJson, concat, ed25519Verify, enc, hex, unb64, unhex } from "./crypto.mjs";
import { hamming, tileVerdict } from "./stream.mjs";
import { sealDigestOf } from "./sync.mjs";

export const FORMAT = "framemark-derived/1";
export const SIG_DOMAIN = enc.encode("framemark-derived/1\u0000");
export const KIND_LABELS = Object.freeze({
  clip: "Clip of {x}'s video",
  crop: "Crop of {x}'s video",
  edit: "Edit of {x}'s video",
  compilation: "Compilation using {x}'s video",
  reaction: "Reaction to {x}'s video",
});
export const MAX_SOURCES = 16;
export const MAX_RANGES = 512;
export const MATCH_SHARE = 0.8;
export const INVALID_LABEL = "Carries a \"derived from\" record that doesn't verify";
// Worst first, as derived._SEVERITY.
const SEVERITY = ["invalid", "mismatch", "edited", "unchecked", "match"];
const AMBER = ["edited", "mismatch", "invalid"];

const isDict = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
const isInt = (n) => Number.isSafeInteger(n);
const worst = (statuses) => statuses.reduce((a, b) => (SEVERITY.indexOf(b) < SEVERITY.indexOf(a) ? b : a));

function span(v, what) {
  if (!Array.isArray(v) || v.length !== 2 || !v.every(isInt)) throw new Error(`${what} must be [first, last] frame numbers`);
  const [a, b] = v;
  if (a < 0 || b < a) throw new Error(`${what} [${a}, ${b}] is not a range of frames`);
  return [a, b];
}

/** DerivedRecord.from_dict: the record, or throws for anything malformed. */
export function parseRecord(d) {
  if (!isDict(d) || d.format !== FORMAT) throw new Error(`not a ${FORMAT} record`);
  const own = d.derived;
  if (!isDict(own) || typeof own.creator_id !== "string" || typeof own.video_id !== "string"
      || typeof own.seal_hash !== "string" || !/^[0-9a-f]{64}$/.test(own.seal_hash)) {
    throw new Error("the derived video needs a creator_id, video_id and seal_hash");
  }
  if (!Object.hasOwn(KIND_LABELS, d.kind)) throw new Error("bad kind");
  if (!Array.isArray(d.sources) || d.sources.length < 1 || d.sources.length > MAX_SOURCES) {
    throw new Error(`a record names 1 to ${MAX_SOURCES} sources`);
  }
  if (typeof d.signature !== "string" || !/^[0-9a-f]{128}$/.test(d.signature)) {
    throw new Error("a record needs a 64-byte hex signature");
  }
  const sources = d.sources.map((s) => {
    if (!isDict(s) || typeof s.creator_id !== "string" || !s.creator_id) throw new Error("a source needs a creator_id");
    if (typeof s.video_tag !== "string" || !/^[0-9a-f]{4}$/.test(s.video_tag)) throw new Error("bad video_tag");
    if (typeof s.seal_hash !== "string" || !/^[0-9a-f]{64}$/.test(s.seal_hash)) throw new Error("bad seal_hash");
    if (!Array.isArray(s.ranges) || s.ranges.length < 1 || s.ranges.length > MAX_RANGES) {
      throw new Error(`a source needs 1 to ${MAX_RANGES} ranges`);
    }
    const ranges = s.ranges.map((r) => {
      if (!isDict(r)) throw new Error("a range must be an object");
      const dr = span(r.derived, "derived range"), sr = span(r.source, "source range");
      if (dr[1] - dr[0] !== sr[1] - sr[0]) throw new Error("a range's derived and source frames must be the same length");
      return { derived: dr, source: sr };
    });
    return { creatorId: s.creator_id, videoTag: parseInt(s.video_tag, 16), sealHash: s.seal_hash, ranges };
  });
  return { creatorId: own.creator_id, videoId: own.video_id, sealHash: own.seal_hash, kind: d.kind, sources,
    signature: unhex(d.signature), raw: d };
}

/** DerivedRecord.errors: why the record isn't Y's statement about `manifest` ([] if it is). */
export async function recordErrors(rec, manifest) {
  const errs = [];
  if (rec.creatorId !== manifest.creatorId || rec.videoId !== manifest.videoId
      || rec.sealHash !== hex(await sealDigestOf(manifest))) {
    errs.push("record is bound to another video");
  }
  const body = Object.fromEntries(Object.entries(rec.raw).filter(([k]) => k !== "signature"));
  let ok = false;
  try {
    ok = await ed25519Verify(unb64(manifest.publicKeyB64), rec.signature,
      concat(SIG_DOMAIN, enc.encode(canonicalJson(body))));
  } catch {
    ok = false;
  }
  if (!ok) errs.push("record: bad signature");
  for (const s of rec.sources) {
    for (const r of s.ranges) if (r.derived[1] >= manifest.totalFrames) errs.push("record: range outside the video");
  }
  return errs;
}

function frame(d, i, s, j) {
  if (hamming(d.ph[i], s.ph[j]) <= s.m.threshold) return "match";
  if (d.tiles.length && s.tiles.length && d.m.tileGrid === s.m.tileGrid && d.m.tileBits === s.m.tileBits) {
    const thr = s.m.tileThreshold;
    const hits = d.tiles[i].map((t, k) => hamming(t, s.tiles[j][k]) <= thr);
    if (tileVerdict(hits, s.m.tileGrid).partial) return "edited";
  }
  return null;
}

/** derived.compare: "match", "edited" or "mismatch" for one range. */
export function compare(derived, source, range) {
  if (derived.hashBits !== source.hashBits || range.derived[1] >= derived.totalFrames
      || range.source[1] >= source.totalFrames) return "mismatch";
  const d = { m: derived, ph: derived.allPhashes(), tiles: derived.allTiles() };
  const s = { m: source, ph: source.allPhashes(), tiles: source.allTiles() };
  const n = range.derived[1] - range.derived[0] + 1;
  let full = 0, edited = 0;
  for (let k = 0; k < n; k++) {
    const hit = frame(d, range.derived[0] + k, s, range.source[0] + k);
    if (hit === "match") full++;
    if (hit !== null) edited++;
  }
  const need = MATCH_SHARE * n;
  if (full >= need) return "match";
  return edited >= need ? "edited" : "mismatch";
}

/** SourceCheck.label */
export function sourceLabel(creatorId, status, kind) {
  const what = (KIND_LABELS[kind] ?? KIND_LABELS.clip).replaceAll("{x}", creatorId);
  if (status === "match") return what;
  if (status === "edited") return `Edited ${what[0].toLowerCase()}${what.slice(1)}`;
  if (status === "mismatch") return `Claims to use ${creatorId}'s video; the frames don't match it`;
  return `Says it uses ${creatorId}'s video (not checked)`;
}

function result(status, kind, sources, errors = []) {
  const out = { format: FORMAT, status, kind, level: AMBER.includes(status) ? "noted" : "neutral",
    label: status === "invalid" ? INVALID_LABEL : sources.map((s) => s.label).join("; "), sources };
  if (errors.length) out.errors = errors;
  return out;
}

/**
 * derived.check, returning DerivedCheck.to_dict() (or null when the manifest has no record).
 * fetch(videoTag, sealHashHex) -> a SegmentManifest or null (untrusted); keyOk(manifest) ->
 * whether its key passes the same check as any signer's.
 */
export async function checkDerived(manifest, { fetch, keyOk }) {
  if (!manifest.derived) return null;
  let rec;
  try {
    rec = parseRecord(manifest.derived);
  } catch (e) {
    return result("invalid", "clip", [], [String(e.message ?? e)]);
  }
  const errs = await recordErrors(rec, manifest);
  if (errs.length) return result("invalid", rec.kind, [], errs);
  const sources = [];
  for (const src of rec.sources) {
    let sm = null;
    try {
      sm = fetch ? await fetch(src.videoTag, src.sealHash) : null;
    } catch {
      sm = null;
    }
    let status = "unchecked";
    if (sm && hex(await sealDigestOf(sm)) === src.sealHash && sm.creatorId === src.creatorId
        && (await sm.verify()).valid && (await keyOk(sm))) {
      status = worst(src.ranges.map((r) => compare(manifest, sm, r)));
    }
    sources.push({ creator_id: src.creatorId, seal_hash: src.sealHash, status,
      label: sourceLabel(src.creatorId, status, rec.kind) });
  }
  return result(worst(sources.map((s) => s.status)), rec.kind, sources);
}
