// Node side of tests/test_extension_edgestrip.py::test_bundled_badge_script_captures: runs the
// generated extension/watch.js itself (not the modules it is built from) in a fresh context with
// a stand-in <video>, and captures frames with the functions the bundle defines. A bundling
// mistake (a name an import used to provide) shows up here, not only in a browser.
//
//   node bundle_capture.mjs <frames.json> <verifier.wasm>
//
// frames.json: { path, width, height, count, fps } of raw RGB frames, one after another.

import { readFileSync } from "node:fs";
import vm from "node:vm";

const [spec, wasmPath] = process.argv.slice(2);
const { path, width, height, count, fps } = JSON.parse(spec);
const raw = readFileSync(path);
const rgba = (k) => {
  const data = new Uint8ClampedArray(width * height * 4);
  const o = k * width * height * 3;
  for (let i = 0, j = 0; i < width * height * 3; i += 3, j += 4) {
    data[j] = raw[o + i]; data[j + 1] = raw[o + i + 1]; data[j + 2] = raw[o + i + 2]; data[j + 3] = 255;
  }
  return data;
};

const listeners = {};
const video = {
  videoWidth: width, videoHeight: height, readyState: 4, paused: false, current: -1,
  getBoundingClientRect: () => ({ left: 0, top: 0, width, height }),
  addEventListener: (name, fn) => { listeners[name] = fn; },
  removeEventListener: () => {},
  cancelVideoFrameCallback: () => {},
  requestVideoFrameCallback(cb) {
    setImmediate(() => {
      this.current += 1;
      if (this.current >= count) listeners.ended?.();
      else cb(this.current * 1000 / fps, { mediaTime: this.current / fps });
    });
    return this.current + 1;
  },
};
class OffscreenCanvas {
  constructor(w, h) { this.w = w; this.h = h; }
  getContext() {
    return {
      drawImage: () => {},
      getImageData: () => ({ data: rgba(video.current), width: this.w, height: this.h }),
    };
  }
}
const context = vm.createContext({
  document: { querySelectorAll: (sel) => (sel === "video" ? [video] : []) },
  OffscreenCanvas, WebAssembly, Response, atob, btoa, crypto, TextEncoder, TextDecoder, setTimeout, clearTimeout, console,
  innerWidth: width, innerHeight: height, devicePixelRatio: 1,
});
let fns = null;
context.__framemarkWatching = true;      // load the bundle without starting the page watcher
context.__framemarkTest = (f) => { fns = f; };
vm.runInContext(readFileSync(new URL("../watch.js", import.meta.url), "utf8"), context);
let out;
try {
  const verifier = await fns.loadVerifier(new Uint8Array(readFileSync(wasmPath)));
  const frames = await fns.captureFrames(video, verifier, { seconds: 1e9, maxFrames: count + 1 });
  out = { kind: "frames", frames };
} catch (e) {
  out = { kind: "error", message: String(e && e.message || e) };
}
process.stdout.write(JSON.stringify({ kind: out.kind, message: out.message ?? null,
  frames: (out.frames ?? []).map((f) => ({ tag: f.tag, segment_tag: f.segment_tag })) }));
