// Node side of tests/test_extension_parity.py: run the extension's verifier on the frame
// fixture and on cases Python generated, print everything as JSON for Python to compare.
// Usage: node parity.mjs <verifier.wasm> <fixture dir> <cases.json>

import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { gunzipSync } from "node:zlib";
import { join } from "node:path";

import { CROP_WORK_HEIGHT } from "../lib/constants.mjs";
import { cropWindowWidth, loadVerifier } from "../lib/verifier.mjs";
import { BarCropper } from "../lib/bars.mjs";
import { TagAccumulator, tagFromSoft, videoTag } from "../lib/frametag.mjs";
import { SegmentManifest } from "../lib/manifest.mjs";
import { Checkpoint, leafHash, verifyConsistency, verifyInclusion } from "../lib/translog.mjs";
import { canonicalJson, hex, keyIdFor, unb64 } from "../lib/crypto.mjs";

const [wasmPath, fixtureDir, casesPath] = process.argv.slice(2);
// wasmPath "-": only the JS modules (crypto, proofs, manifests), no frames.
const v = wasmPath === "-" ? null : await loadVerifier(readFileSync(wasmPath));
const index = JSON.parse(readFileSync(join(fixtureDir, "frames.json"), "utf8"));

const load = (f) => ({
  data: new Uint8Array(gunzipSync(readFileSync(join(fixtureDir, `${f.name}.rgb.gz`)))),
  width: f.width, height: f.height, channels: 3,
});

// Canvas frames are RGBA: run the RGBA path on a copy too, it must agree with RGB.
function toRgba(fr) {
  const out = new Uint8Array(fr.width * fr.height * 4);
  for (let i = 0, j = 0; i < fr.data.length; i += 3, j += 4) {
    out[j] = fr.data[i]; out[j + 1] = fr.data[i + 1]; out[j + 2] = fr.data[i + 2]; out[j + 3] = 255;
  }
  return { data: out, width: fr.width, height: fr.height, channels: 4 };
}

const hx = (b, bits) => b.toString(16).padStart(bits / 4, "0");

function describe(fr) {
  const bars = v.detectBars(fr);
  const cropped = bars ? { ...fr, x: bars.left, y: bars.top, width: fr.width - bars.left - bars.right,
    height: fr.height - bars.top - bars.bottom, stride: fr.width * fr.channels } : fr;
  const soft = v.softBits(cropped);
  const tiles = v.tiles(cropped);
  const pm = v.phashMask(cropped, 256);
  if (pm.hash !== v.phash(cropped, 256)) throw new Error("phashMask and phash disagree");
  return {
    flat: v.isFlat(fr),
    bars,
    phash256: hx(v.phash(cropped, 256), 256),
    phash256_mask: hx(pm.mask, 256),
    tiles_mask: tiles.masks.map((t) => hx(t, 64)),
    phash64: hx(v.phash(cropped, 64), 64),
    tiles: tiles.hashes.map((t) => hx(t, 64)),
    tiles16: v.tiles(cropped, 4, 16).hashes.map((t) => hx(t, 16)),
    contrast: tiles.contrast,
    soft: soft ? Array.from(soft) : null,
    tag: soft ? tagFromSoft(soft) : null,
  };
}

const frames = {};
const loaded = {};
for (const f of v ? index.frames : []) {
  const fr = load(f);
  loaded[f.name] = fr;
  frames[f.name] = { rgb: describe(fr), rgba: describe(toRgba(fr)) };
}

// The crop strip (segments.crop_strip) of every frame, and hashes of windows cut from it at
// the left, center and right (the crop search); and a tall cut of every frame, which Pillow
// resizes vertical pass first.
const strips = {};
const WINDOW = cropWindowWidth(CROP_WORK_HEIGHT);
for (const [name, fr] of Object.entries(loaded)) {
  const st = v.cropStrip(fr), sta = v.cropStrip(toRgba(fr));
  const xs = [0, Math.floor((st.width - WINDOW) / 2), st.width - WINDOW].filter((x) => x >= 0);
  const windows = xs.map((x) => {
    const w = { ...st, x, width: WINDOW, stride: st.width };
    return { x, phash: hx(v.phash(w, 256), 256), tiles: v.tiles(w).hashes.map((t) => hx(t, 64)) };
  });
  const tw = Math.min(fr.width, Math.floor(fr.height / 4));
  const tall = { ...fr, x: Math.floor((fr.width - tw) / 2), width: tw, stride: fr.width * fr.channels };
  strips[name] = {
    width: st.width, sha256: createHash("sha256").update(st.data).digest("hex"),
    rgbaSame: createHash("sha256").update(sta.data).digest("hex") === createHash("sha256").update(st.data).digest("hex"),
    windows, tall: { width: tw, phash: hx(v.phash(tall, 256), 256), tiles: v.tiles(tall).hashes.map((t) => hx(t, 64)) },
  };
}

// BarCropper and TagAccumulator over sequences Python also runs.
const cases = JSON.parse(readFileSync(casesPath, "utf8"));
const sequences = {};
for (const [name, seq] of Object.entries(v ? cases.sequences : {})) {
  const cropper = new BarCropper(v);
  const acc = new TagAccumulator();
  sequences[name] = seq.map((n) => {
    const view = cropper.apply(loaded[n]);
    const soft = v.softBits(view);
    const tag = soft ? acc.pushSoft(soft) : null;
    return { x: view.x ?? 0, y: view.y ?? 0, width: view.width, height: view.height, tag };
  });
}

const manifests = [];
for (const m of cases.manifests) {
  let result;
  try {
    const sm = SegmentManifest.fromDict(m);
    const check = await sm.verify();
    result = { parsed: true, valid: check.valid, errors: check.errors, anchor: hex(sm.anchorBytes()),
      videoTag: await sm.videoTag() };
  } catch (e) {
    result = { parsed: false, error: String(e.message) };
  }
  manifests.push(result);
}

const ok = async (fn) => { try { await fn(); return true; } catch { return false; } };
const proofs = [];
for (const p of cases.inclusion) {
  proofs.push(await ok(async () => verifyInclusion(await leafHash(unb64(p.entry)), p.index, p.size,
    p.proof.map(unb64), unb64(p.root))));
}
const consistency = [];
for (const p of cases.consistency) {
  consistency.push(await ok(() => verifyConsistency(p.first, p.second, p.proof.map(unb64),
    unb64(p.first_root), unb64(p.second_root))));
}
const checkpoints = [];
for (const c of cases.checkpoints) {
  checkpoints.push(await ok(async () => new Checkpoint(c.checkpoint).verify(c.log_key,
    { origin: c.origin ?? null, witnessKeys: c.witness_keys ?? [], minWitnesses: c.min_witnesses ?? 0 })));
}
const canon = cases.canonical.map((r) => { try { return canonicalJson(r); } catch (e) { return null; } });
const keyIds = await Promise.all(cases.key_ids.map(keyIdFor));
const videoTags = await Promise.all(cases.video_tags.map(([c, vid]) => videoTag(c, vid)));

console.log(JSON.stringify({ frames, strips, sequences, manifests, proofs, consistency, checkpoints, canon, keyIds, videoTags }));
