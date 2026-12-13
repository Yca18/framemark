// Node side of tests/test_extension_check.py: sync a LogMirror from recorded registry
// responses, then run captured-frame features through check.checkFrames, as the service worker
// does, and print each verdict.
//
//   node check.mjs <cases.json>

import { readFileSync } from "node:fs";
import { checkFrames, checkFramesSession, continueSession } from "../lib/check.mjs";
import { LogMirror } from "../lib/sync.mjs";

const c = JSON.parse(readFileSync(process.argv[2], "utf8"));
const requested = [];
const fetchJson = async (path) => {
  requested.push(path);
  return path in c.responses ? [200, c.responses[path]] : [404, null];
};
const store = new Map();
const mirror = new LogMirror({
  logKeyB64: c.log_key, trustedAttesters: c.attesters, fetchJson,
  store: { get: async (k) => store.get(k), set: async (k, v) => { store.set(k, v); } },
});
await mirror.sync({ now: c.now_ms });
const out = [];
for (const run of c.runs) {
  requested.length = 0;
  const opts = { mirror, fetchJson, embedded: run.embedded ?? null, now: c.now_ms,
    screen: run.screen ?? false, media: run.media ?? null };
  if (run.stretch) {
    // Continuous checking (design-20 D3): the first stretch starts a session, later stretches
    // continue it. Report the verdict after each, and what was fetched after the first.
    const n = run.stretch;
    const { verdict: first, session } = await checkFramesSession(run.frames.slice(0, n), opts);
    const levels = [first.level];
    let v = first;
    const firstRequests = requested.length;
    for (let i = n; session && i < run.frames.length; i += n) {
      v = await continueSession(session, run.frames.slice(i, i + n));
      levels.push(v.level);
    }
    out.push({ ...v, levels, session: session !== null, laterRequests: requested.length - firstRequests,
      requested: [...requested] });
    continue;
  }
  const v = await checkFrames(run.frames, opts);
  out.push({ ...v, requested: [...requested] });
}
process.stdout.write(JSON.stringify(out));
