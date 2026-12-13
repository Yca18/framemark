// CPU cost of the badge watcher's per-frame work (docs/bench/extension-cpu.md): the scan read
// (bars + soft bits + tag accumulator) it does SCAN_FPS times a second on every watched video,
// and the full features (plus pHash-256 and 4x4 tiles) it computes once a tag has passed the
// gate: COLLECT_FPS for FIRST_SECONDS (the first verdict), then FOLLOW_FPS for as long as the
// video plays (continuous checking, docs/design-20-continuous-badges.md). Frames are the parity fixtures as RGBA, as a
// canvas gives them, plus a 1920x1080 frame scaled up from the 720p one.
//
// What this can't see is the browser's own share: drawImage and getImageData of each read
// frame. docs/extension.md says how to measure that in Chrome.
//
//   node bench.mjs <verifier.wasm> <fixture dir> [iterations]

import { readFileSync } from "node:fs";
import { gunzipSync } from "node:zlib";
import { join } from "node:path";
import { cpus } from "node:os";

import { loadVerifier } from "../lib/verifier.mjs";
import { BarCropper } from "../lib/bars.mjs";
import { TagAccumulator } from "../lib/frametag.mjs";
import { frameFeatures, scanTag } from "../lib/capture.mjs";
import { COLLECT_FPS, FIRST_SECONDS, FOLLOW_BUDGET_MS, FOLLOW_FPS, MIN_FOLLOW_FPS, SCAN_FPS, SCAN_GIVE_UP_S,
  followRate } from "../lib/watch.mjs";
import { FOLLOW_MAX_HEIGHT, readSize } from "../lib/capture.mjs";

const [wasmPath, fixtureDir, iterArg] = process.argv.slice(2);
const N = Number(iterArg ?? 60), WARM = Math.min(10, N);
const v = await loadVerifier(readFileSync(wasmPath));
const index = JSON.parse(readFileSync(join(fixtureDir, "frames.json"), "utf8"));

function rgba(name, width, height) {
  const rgb = gunzipSync(readFileSync(join(fixtureDir, `${name}.rgb.gz`)));
  const data = new Uint8ClampedArray(width * height * 4);
  for (let i = 0, j = 0; i < rgb.length; i += 3, j += 4) {
    data[j] = rgb[i]; data[j + 1] = rgb[i + 1]; data[j + 2] = rgb[i + 2]; data[j + 3] = 255;
  }
  return { name, data, width, height };
}

function upscale(src, width, height) {
  const data = new Uint8ClampedArray(width * height * 4);
  for (let y = 0; y < height; y++) {
    const sy = Math.floor(y * src.height / height);
    for (let x = 0; x < width; x++) {
      const s = (sy * src.width + Math.floor(x * src.width / width)) * 4, d = (y * width + x) * 4;
      data[d] = src.data[s]; data[d + 1] = src.data[s + 1]; data[d + 2] = src.data[s + 2]; data[d + 3] = 255;
    }
  }
  return { name: `${src.name}_as_1920x1080`, data, width, height };
}

/** The frame as the follow reader gets it: at most FOLLOW_MAX_HEIGHT tall (box averaging here;
 * the GPU's steps of <= 2x bilinear are the same thing). Same size if already small enough. */
function followFrame(src) {
  const { width, height } = readSize(src.width, src.height, FOLLOW_MAX_HEIGHT);
  if (width === src.width && height === src.height) return src;
  const data = new Uint8ClampedArray(width * height * 4);
  const fx = src.width / width, fy = src.height / height;
  for (let y = 0; y < height; y++) {
    const y0 = Math.floor(y * fy), y1 = Math.max(y0 + 1, Math.floor((y + 1) * fy));
    for (let x = 0; x < width; x++) {
      const x0 = Math.floor(x * fx), x1 = Math.max(x0 + 1, Math.floor((x + 1) * fx));
      let r = 0, g = 0, b = 0, n = 0;
      for (let yy = y0; yy < y1; yy++) for (let xx = x0; xx < x1; xx++) {
        const s = (yy * src.width + xx) * 4;
        r += src.data[s]; g += src.data[s + 1]; b += src.data[s + 2]; n++;
      }
      const d = (y * width + x) * 4;
      data[d] = r / n; data[d + 1] = g / n; data[d + 2] = b / n; data[d + 3] = 255;
    }
  }
  return { name: `${src.name}_follow`, data, width, height };
}

function median(xs) {
  const s = [...xs].sort((a, b) => a - b);
  return s[Math.floor(s.length / 2)];
}

/** Median ms per call of fn(cropper, acc), with the cropper locked as it is in steady state. */
function time(fn) {
  const cropper = new BarCropper(v), acc = new TagAccumulator();
  for (let i = 0; i < WARM; i++) fn(cropper, acc, i);
  const ms = [];
  for (let i = 0; i < N; i++) {
    const t0 = performance.now();
    fn(cropper, acc, i);
    ms.push(performance.now() - t0);
  }
  return median(ms);
}

const frames = index.frames.filter((f) => f.name.startsWith("apollo")).map((f) => rgba(f.name, f.width, f.height));
frames.push(upscale(frames.find((f) => f.width === 1280), 1920, 1080));

const round = (x) => Math.round(x * 100) / 100;
const rows = frames.map((img) => {
  const scan = time((c, a) => scanTag(v, c, a, img));
  const features = time((c, a, i) => frameFeatures(v, c, a, img, i / 30));
  const small = followFrame(img);
  const follow = time((c, a, i) => frameFeatures(v, c, a, small, i / 30));
  const rate = followRate(follow);
  return {
    frame: img.name, width: img.width, height: img.height,
    scan_ms: round(scan), features_ms: round(features),
    // Share of one core while scanning, the one-off cost of the first verdict's frames, and the
    // share of one core while a signed video is checked continuously.
    scan_core_pct: round(scan * SCAN_FPS / 10),
    scan_total_ms: round(scan * SCAN_FPS * SCAN_GIVE_UP_S),
    first_total_ms: round(features * COLLECT_FPS * FIRST_SECONDS),
    // Following: frames read at most 480p tall, at the rate followRate picks for their cost.
    follow_size: `${small.width}x${small.height}`, follow_ms: round(follow), follow_fps: rate,
    follow_gap_ms: Math.round(1000 / rate), follow_core_pct: round(follow * rate / 10),
  };
});
process.stdout.write(JSON.stringify({
  node: process.version, cpu: cpus()[0]?.model ?? "unknown", iterations: N,
  rates: { SCAN_FPS, COLLECT_FPS, FIRST_SECONDS, FOLLOW_FPS, MIN_FOLLOW_FPS, FOLLOW_BUDGET_MS, SCAN_GIVE_UP_S }, rows,
}, null, 1) + "\n");
