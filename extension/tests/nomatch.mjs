// Node side of tests/test_extension_no_match.py: run captured-frame features through
// check.checkFramesSession, as the service worker does, with the registry's manifest lists
// given per case and every key trusted, and print each verdict and what was asked for.
//
//   node nomatch.mjs <cases.json>

import { readFileSync } from "node:fs";
import { checkFramesSession, LIST_FORMAT, sessionDetails } from "../lib/check.mjs";

const cases = JSON.parse(readFileSync(process.argv[2], "utf8"));
// A log copy that trusts every key (the key checks have their own tests), and whose entries can't
// be read for the popup's breakdown: that must never change a verdict.
const unreadable = () => { throw new Error("an entry the breakdown can't read"); };
const mirror = {
  keyStatus: async () => ["active", null], state: () => null, identity: () => ({}), states: new Map(), size: 0,
  evidence: unreadable, logEvidence: unreadable,
};
const out = [];
for (const c of cases) {
  const requested = [];
  const fetchJson = async (path) => {
    requested.push(path);
    if (c.unreachable) throw new Error("network error");
    if (path in c.lists) return [200, { format: LIST_FORMAT, video_tag: path.split("/").pop(), manifests: c.lists[path] }];
    return [404, null];
  };
  const { verdict, session, details } = await checkFramesSession(c.frames, { mirror, fetchJson, screen: c.screen ?? false,
    tagReads: c.tag_reads ?? [] });
  const rows = (session ? sessionDetails(session) : details)?.rows ?? [];
  out.push({ ...verdict, session: session !== null, requested, rows: Object.fromEntries(rows.map((r) => [r.id, [r.state, ...r.lines]])) });
}
process.stdout.write(JSON.stringify(out));
