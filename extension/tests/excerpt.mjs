// Node side of tests/test_extension_excerpt.py: a badge session as the service worker runs it,
// check.checkFramesSession for the first stretch and continueSession for each later one, with
// the <video>'s { duration, ended } sent alongside each. Every key is trusted. Prints each
// case's verdicts, first to last.
//
//   node excerpt.mjs <cases.json>

import { readFileSync } from "node:fs";
import { checkFramesSession, continueSession, LIST_FORMAT, mediaOf } from "../lib/check.mjs";

const cases = JSON.parse(readFileSync(process.argv[2], "utf8"));
const mirror = {
  keyStatus: async () => ["active", null], state: () => null, identity: () => ({}), states: new Map(), size: 0,
  evidence: () => null,
};
const out = [];
for (const c of cases) {
  const fetchJson = async (path) => (path in c.lists
    ? [200, { format: LIST_FORMAT, video_tag: path.split("/").pop(), manifests: c.lists[path] }] : [404, null]);
  const [first, ...rest] = c.stretches;
  const { verdict, session } = await checkFramesSession(first.frames, { mirror, fetchJson, screen: c.screen ?? false,
    media: mediaOf(first.media ?? null) });
  const verdicts = [verdict];
  for (const s of rest) if (session) verdicts.push(await continueSession(session, s.frames, { media: mediaOf(s.media ?? null) }));
  out.push(verdicts);
}
process.stdout.write(JSON.stringify(out));
