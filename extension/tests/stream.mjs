// Node side of tests/test_extension_stream.py: runs frame sequences (their hashes, computed by
// Python) through extension/lib/stream.mjs and prints every frame's result.
//
//   node stream.mjs <cases.json>

import { readFileSync } from "node:fs";
import { SegmentManifest } from "../lib/manifest.mjs";
import { SegmentStreamVerifier, SegmentVideoCheck, checkSampled, chooseManifest, selectManifest } from "../lib/stream.mjs";

const cases = JSON.parse(readFileSync(process.argv[2], "utf8"));
const big = (h) => BigInt("0x" + h);
const tagOf = (t) => (t ? { videoTag: t[0], frameNumber: t[1] } : null);

function stripOf(st) {
  if (!st) return null;
  return {
    width: st.width,
    window(x, w) {
      const win = st.windows[x];
      if (!win || w !== st.width - st.windows.length + 1) throw new Error(`no window at ${x} (${w} wide)`);
      return { phash: () => big(win.phash), tiles: () => ({ hashes: win.tiles.map(big), contrast: win.contrast }) };
    },
  };
}

function features(f) {
  return {
    width: f.width,
    height: f.height,
    strip: stripOf(f.strip),
    phash: (bits) => {
      if (bits !== 256) throw new Error("fixture has 256-bit pHashes only");
      return big(f.phash);
    },
    // Frames recorded before confident masks (fixtures) have none: every bit counts.
    ...(f.phash_mask ? { phashMask: (bits) => {
      if (bits !== 256) throw new Error("fixture has 256-bit pHashes only");
      return { hash: big(f.phash), mask: big(f.phash_mask) };
    } } : {}),
    tiles: () => ({ hashes: f.tiles.map(big), contrast: f.contrast, ...(f.tile_masks ? { masks: f.tile_masks.map(big) } : {}) }),
  };
}

const manifests = Object.fromEntries(Object.entries(cases.manifests).map(([k, d]) => [k, SegmentManifest.fromDict(d)]));
const out = { runs: [], selections: [], sampled: [], chosen: [] };
for (const run of cases.runs) {
  const m = manifests[run.manifest];
  const sv = new SegmentStreamVerifier(m, await m.videoTag());
  const check = new SegmentVideoCheck();
  const frames = [];
  for (const f of run.frames) {
    const r = sv.check(features(f), tagOf(f.tag), { segmentTag: f.segment_tag });
    check.add(r);
    frames.push([r.status, r.frameNumber, r.distance, r.method, r.tileShare]);
  }
  check.finishWith(sv);
  out.runs.push({ frames, summary: [check.checked, check.bad, check.partialFrames, check.tileShare, check.complete,
    check.intact, check.foreign, check.foreignMarks, sv.failures, sv.partials, sv.cropped] });
}
for (const sel of cases.selections) {
  const samples = sel.samples.map((s) => ({ phash: big(s.phash), tag: tagOf(s.tag), segmentTag: s.segment_tag }));
  const cands = sel.candidates.map((d, i) => {
    try { return Object.assign(SegmentManifest.fromDict(d), { _idx: i }); } catch { return null; }
  }).filter(Boolean);
  const reject = new Set(sel.reject_keys);
  const m = await selectManifest(samples, cands, sel.tag, { keyOk: async (c) => !reject.has(c.publicKeyB64) });
  out.selections.push(m ? m._idx : null);
}
for (const run of cases.sampled ?? []) {
  const m = manifests[run.manifest];
  const frames = run.frames.map((f) => ({ t: f.t, features: features(f), tag: tagOf(f.tag), segmentTag: f.segment_tag }));
  const check = checkSampled(m, await m.videoTag(), frames);
  out.sampled.push({ counts: check.counts, complete: check.complete, intact: check.intact });
}
// check.mjs's choice for sampled frames, then the check of the chosen manifest.
for (const c of cases.choose ?? []) {
  const frames = c.frames.map((f) => ({ t: f.t, features: features(f), tag: tagOf(f.tag), segmentTag: f.segment_tag }));
  const cands = c.candidates.map((d, i) => Object.assign(SegmentManifest.fromDict(d), { _idx: i }));
  const m = await chooseManifest(frames, cands, c.tag, { embedded: c.embedded });
  const check = m ? checkSampled(m, await m.videoTag(), frames) : null;
  out.chosen.push({ pick: m ? m._idx : null, counts: check ? check.counts : null });
}
process.stdout.write(JSON.stringify(out));
