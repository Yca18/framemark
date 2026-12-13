// Node side of tests/test_extension_edgestrip.py.
//
//   node edgestrip.mjs constants                    the port's layout constants
//   node edgestrip.mjs <frames.json>                each frame's strip soft bits and tag
//   node edgestrip.mjs <frames.json> <verifier.wasm> capture.frameFeatures, revive and scanTag
//
// frames.json: { path, width, height, count } of raw RGB frames, one after another.

import { readFileSync } from "node:fs";

const [spec, wasmPath] = process.argv.slice(2);
if (spec === "constants") {
  const e = await import("../lib/edgestrip.mjs");
  process.stdout.write(JSON.stringify({ STRIP_FRAC: e.STRIP_FRAC, MIN_STRIP_PX: e.MIN_STRIP_PX, N_CELLS: e.N_CELLS,
    INNER_X: e.INNER_X, MIN_MARGIN: e.MIN_MARGIN }));
  process.exit(0);
}
const { path, width, height, count } = JSON.parse(spec);
const raw = readFileSync(path);
const images = [];
for (let k = 0; k < count; k++) {
  const data = new Uint8ClampedArray(width * height * 4);
  const o = k * width * height * 3;
  for (let i = 0, j = 0; i < width * height * 3; i += 3, j += 4) {
    data[j] = raw[o + i]; data[j + 1] = raw[o + i + 1]; data[j + 2] = raw[o + i + 2]; data[j + 3] = 255;
  }
  images.push({ data, width, height });
}

if (!wasmPath) {
  const { softBits, decodeEdgestripTag: decodeTag } = await import("../lib/edgestrip.mjs");
  const frames = images.map((im) => {
    const frame = { ...im, channels: 4 };
    const tag = decodeTag(frame);
    return { soft: Array.from(softBits(frame)), tag: tag ? [tag.videoTag, tag.frameNumber] : null };
  });
  process.stdout.write(JSON.stringify({ frames }));
} else {
  const { frameFeatures, revive, scanTag } = await import("../lib/capture.mjs");
  const { BarCropper } = await import("../lib/bars.mjs");
  const { TagAccumulator } = await import("../lib/frametag.mjs");
  const { loadVerifier } = await import("../lib/verifier.mjs");
  const v = await loadVerifier(readFileSync(wasmPath));
  const cropper = new BarCropper(v), acc = new TagAccumulator();
  const features = images.map((im, k) => frameFeatures(v, cropper, acc, im, k / 25));
  const scanCropper = new BarCropper(v), scanAcc = new TagAccumulator();
  const scanned = images.map((im) => {
    const t = scanTag(v, scanCropper, scanAcc, im);
    return t ? [t.videoTag, t.frameNumber] : null;
  });
  process.stdout.write(JSON.stringify({ features, revived: features.map((f) => revive(f).segmentTag), scanned }));
}
