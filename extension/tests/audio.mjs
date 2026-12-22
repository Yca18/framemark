// Node side of tests/test_extension_audio.py: run extension/lib/audio.mjs on cases Python wrote.
// Usage: node audio.mjs <cases.json>   (each case's audio is little-endian float32, base64)
import { readFileSync } from "node:fs";
import { compare, frameValues, isSilent, Resampler, checkAdded } from "../lib/audio.mjs";

const f32 = (b64) => { const b = Buffer.from(b64, "base64"); return new Float32Array(b.buffer, b.byteOffset, b.length / 4); };
const cases = JSON.parse(readFileSync(process.argv[2], "utf8"));
const out = {};
for (const c of cases) {
  const t = performance.now();
  if (c.kind === "values") out[c.name] = frameValues(Float64Array.from(f32(c.x)), c.fps, c.n, c.hop);
  else if (c.kind === "compare") out[c.name] = { ...compare(c.values, Float64Array.from(f32(c.x)), c.fps, { firstFrame: c.first ?? 0, hop: c.hop, lead: c.lead ?? 0 }), ms: performance.now() - t };
  else if (c.kind === "silent") out[c.name] = isSilent(Float64Array.from(f32(c.x)));
  else if (c.kind === "added") out[c.name] = checkAdded(Float64Array.from(f32(c.x))).status;
  else if (c.kind === "resample") {
    const r = new Resampler(c.rate), x = f32(c.x), parts = [];
    for (let i = 0; i < x.length; i += c.chunk) parts.push(r.push(x.subarray(i, i + c.chunk)));
    const y = new Float32Array(parts.reduce((a, p) => a + p.length, 0)); let o = 0;
    for (const p of parts) { y.set(p, o); o += p.length; }
    out[c.name] = { y: Buffer.from(y.buffer).toString("base64"), ms: performance.now() - t };
  }
}
console.log(JSON.stringify(out));
