// Node side of tests/test_extension_sound.py: feed captured-sound chunks to SoundBlocks (sound.mjs)
// as a tab would, fold the blocks as the service worker does (soundsession.mjs), and print both.
// Usage: node sound.mjs <cases.json>. A case: { name, plan, rate, pcm (base64 float32 mono),
// pieces: [[fromSample, toSample, mediaStartS]] played in order (a new mediaStart = a seek),
// bias (currentTime minus true media time, s), biasFrom (optional: [[mediaS, bias]], the bias from
// that media time on: the output device changed), jitter (optional: capture timestamps off by
// ±jitter s, alternating), drops (optional: [[mediaS, seconds]], chunks never delivered), planAt (optional: seconds played before the plan
// comes, as the picture check would give it, or "end": after playback stopped), noTrackAt
// (optional: no audio track was found, at that media time, before the plan) }.
import { readFileSync } from "node:fs";
import { SoundBlocks } from "../lib/sound.mjs";
import { addSoundBlock, newSound, soundSummary } from "../lib/soundsession.mjs";

const cases = JSON.parse(readFileSync(process.argv[2], "utf8"));
const out = {};
for (const c of cases) {
  const b = Buffer.from(c.pcm, "base64"), pcm = new Float32Array(b.buffer, b.byteOffset, b.length / 4);
  const blocks = [], session = newSound(c.plan.present);
  const late = c.planAt !== undefined;
  const sb = new SoundBlocks(late ? null : c.plan, (blk) => { blocks.push(blk); addSoundBlock(session, blk); });
  if (c.noTrackAt !== undefined) sb.missing(c.noTrackAt);
  let clock = 1000, played = 0;                      // capture clock, seconds; seconds played
  const maybePlan = () => { if (late && sb.plan === null && c.planAt !== "end" && played >= c.planAt) sb.setPlan(c.plan); };
  for (const [from, to, media] of c.pieces) {
    clock += 5;                                        // a seek: the clock moves on, media jumps
    for (let i = from; i < to; i += 1024) {
      const chunk = pcm.subarray(i, Math.min(i + 1024, to));
      const t = media + (i - from) / c.rate;
      let bias = c.bias ?? 0;
      for (const [at, b] of c.biasFrom ?? []) if (t >= at) bias = b;
      const dropped = (c.drops ?? []).some(([at, len]) => t >= at && t < at + len);
      const jitter = (c.jitter ?? 0) * (((i - from) / 1024) % 2 ? 1 : -1);
      if (!dropped) sb.push(chunk, c.rate, clock + (i - from) / c.rate + jitter, t + bias);
      played += chunk.length / c.rate;
      maybePlan();
    }
    clock += (to - from) / c.rate;
  }
  sb.end();
  if (late && sb.plan === null) sb.setPlan(c.plan);
  await sb.queue;
  out[c.name] = { blocks: blocks.map((x) => ({ run: x.run, span: x.span, status: x.result.status,
    worst: x.result.worst, offset: x.result.offset_ms, changed: x.result.changed, muted: x.result.muted })),
    summary: soundSummary(session) };
}
console.log(JSON.stringify(out));
