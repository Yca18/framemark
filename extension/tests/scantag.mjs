// Node side of tests/test_extension_small_frames.py: the badge watcher's tag read on raw frames.
//
//   node scantag.mjs <frames.json> <verifier.wasm>
//
// frames.json: { path, width, height, count } of raw RGB frames, one after another. Prints each
// frame's dctmark soft bits (verifier.softBits, null if none) and its capture.scanTag read, as
// the page reads them: RGBA, one BarCropper and TagAccumulator over the whole sequence.

import { readFileSync } from "node:fs";

import { BarCropper } from "../lib/bars.mjs";
import { scanTag } from "../lib/capture.mjs";
import { TagAccumulator } from "../lib/frametag.mjs";
import { loadVerifier } from "../lib/verifier.mjs";

const [spec, wasmPath] = process.argv.slice(2);
const { path, width, height, count } = JSON.parse(readFileSync(spec, "utf8"));
const raw = readFileSync(path);
const v = await loadVerifier(readFileSync(wasmPath));
const cropper = new BarCropper(v), acc = new TagAccumulator();
const frames = [];
for (let k = 0; k < count; k++) {
  const data = new Uint8ClampedArray(width * height * 4);
  const o = k * width * height * 3;
  for (let i = 0, j = 0; i < width * height * 3; i += 3, j += 4) {
    data[j] = raw[o + i]; data[j + 1] = raw[o + i + 1]; data[j + 2] = raw[o + i + 2]; data[j + 3] = 255;
  }
  const soft = v.softBits({ data, width, height, channels: 4 });
  const tag = scanTag(v, cropper, acc, { data, width, height });
  frames.push({ soft: soft ? Array.from(soft) : null, tag: tag ? [tag.videoTag, tag.frameNumber] : null });
}
process.stdout.write(JSON.stringify({ frames }));
