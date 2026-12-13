// Node side of tests/test_extension_derived.py: check each case's "derived from" record with
// derived.mjs, as the service worker does after choosing a manifest, and print the result and
// the verdict it gives a video otherwise signed by a trusted key.
//
//   node derived.mjs <cases.json>

import { readFileSync } from "node:fs";
import { hex } from "../lib/crypto.mjs";
import { checkDerived } from "../lib/derived.mjs";
import { SegmentManifest } from "../lib/manifest.mjs";
import { sealDigestOf } from "../lib/sync.mjs";
import { verdict } from "../lib/verdict.mjs";

const cases = JSON.parse(readFileSync(process.argv[2], "utf8"));
const out = [];
for (const c of cases) {
  const m = SegmentManifest.fromDict(c.manifest);
  const sources = c.sources.map((d) => SegmentManifest.fromDict(d));
  const fetch = async (tag, sh) => {
    for (const s of sources) if ((await s.videoTag()) === tag && hex(await sealDigestOf(s)) === sh) return s;
    return null;
  };
  const derived = await checkDerived(m, { fetch, keyOk: async (s) => c.trusted.includes(s.publicKeyB64) });
  const v = verdict({ kind: "checked", manifest: m, status: "active", derived });
  out.push({ derived, verdict: v });
}
process.stdout.write(JSON.stringify(out));
