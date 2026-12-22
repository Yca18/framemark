// Node side of tests/test_extension_sound.py: feed captured-sound chunks to SoundBlocks (sound.mjs)
// as a tab would, fold the blocks as the service worker does (soundsession.mjs), and print both.
// Usage: node sound.mjs <cases.json>. A case: { name, plan, rate, pcm (base64 float32 mono),
// pieces: [[fromSample, toSample, mediaStartS]] played in order (a new mediaStart = a seek),
// bias (currentTime minus true media time, s) }.
import { readFileSync } from "node:fs";
import { SoundBlocks } from "../lib/sound.mjs";
import { addSoundBlock, newSound, soundSummary } from "../lib/soundsession.mjs";

const cases = JSON.parse(readFileSync(process.argv[2], "utf8"));
const out = {};
for (const c of cases) {
  const b = Buffer.from(c.pcm, "base64"), pcm = new Float32Array(b.buffer, b.byteOffset, b.length / 4);
  const blocks = [], session = newSound(c.plan.present);
  const sb = new SoundBlocks(c.plan, (blk) => { blocks.push(blk); addSoundBlock(session, blk); });
  let clock = 1000;                                   // capture clock, seconds
  for (const [from, to, media] of c.pieces) {
    clock += 5;                                        // a seek: the clock moves on, media jumps
    for (let i = from; i < to; i += 1024) {
      const chunk = pcm.subarray(i, Math.min(i + 1024, to));
      const t = media + (i - from) / c.rate;
      sb.push(chunk, c.rate, clock + (i - from) / c.rate, t + (c.bias ?? 0));
    }
    clock += (to - from) / c.rate;
  }
  sb.end();
  await sb.queue;
  out[c.name] = { blocks: blocks.map((x) => ({ run: x.run, span: x.span, status: x.result.status,
    worst: x.result.worst, offset: x.result.offset_ms, changed: x.result.changed, muted: x.result.muted })),
    summary: soundSummary(session) };
}
console.log(JSON.stringify(out));
