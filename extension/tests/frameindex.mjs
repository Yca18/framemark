// Node side of tests/test_extension_frameindex.py: frameindex.mjs on cases Python made.
//   node frameindex.mjs <cases.json>

import { readFileSync } from "node:fs";
import { Query, fullQuery, parseRows, queryPositions, rank } from "../lib/frameindex.mjs";

const cases = JSON.parse(readFileSync(process.argv[2], "utf8"));
const out = {
  positions: cases.positions.map(([n, k]) => queryPositions(n, k)),
  parsed: cases.parse.map((d) => parseRows(d).map((r) => [r.sealHash, r.videoTag, r.prefix, r.frame, r.creatorId])),
  full: cases.full.map((hs) => {
    const q = fullQuery(hs.map((h) => BigInt("0x" + h)));
    return { buckets: q.buckets, hits: Object.fromEntries(q.hits) };
  }),
  ranked: cases.rank.map(({ hits, rows }) => {
    const q = new Query("crop");
    for (const [b, frames] of hits) for (const f of frames) q.add(b, f);
    return rank(q, parseRows(rows)).map((c) => [c.sealHash, c.videoTag, c.creatorId, c.hits]);
  }),
};
process.stdout.write(JSON.stringify(out));
