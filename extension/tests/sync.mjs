// Node side of tests/test_extension_sync.py. Replays recorded registry responses through
// LogMirror (one sync per snapshot, incrementally) and answers key-status queries after each.
//
//   node sync.mjs <cases.json>

import { readFileSync } from "node:fs";
import { join } from "node:path";
import { unhex } from "../lib/crypto.mjs";
import { fallbackFetch } from "../lib/fallback.mjs";
import { LogMirror, SyncError, SyncUnavailable } from "../lib/sync.mjs";

// A snapshot with `via: "mirror"`: the registry is down and its static mirror (the directory
// `mirror_dir`, written by framemark mirror sync) answers through lib/fallback.mjs.
const REG = "https://registry.test", MIR = "https://mirror.test";
function viaMirror(dir) {
  return fallbackFetch({
    registry: REG, mirror: MIR,
    get: async (url) => {
      if (url.startsWith(REG)) throw new Error("connection refused");
      try {
        return [200, JSON.parse(readFileSync(join(dir, url.slice(MIR.length)), "utf8"))];
      } catch {
        return [404, null];
      }
    },
  });
}

const cases = JSON.parse(readFileSync(process.argv[2], "utf8"));

function memoryStore() {
  const m = new Map();
  return { get: async (k) => m.get(k), set: async (k, v) => { m.set(k, structuredClone(v)); } };
}

async function run(c, store = memoryStore()) {
  const out = [];
  let responses = {}, fallback = null;
  const mirror = new LogMirror({
    logKeyB64: c.log_key, store, trustedAttesters: c.attesters,
    fetchJson: async (path) => (fallback ? fallback(path) : path in responses ? [200, responses[path]] : [404, null]),
  });
  for (const snap of c.snapshots) {
    responses = snap.responses;
    fallback = snap.via === "mirror" ? viaMirror(snap.mirror_dir) : null;
    let synced;
    try {
      synced = await mirror.sync({ now: snap.now_ms });
    } catch (e) {
      const kind = e instanceof SyncError ? "SyncError" : e instanceof SyncUnavailable ? "SyncUnavailable"
        : `other: ${e.message}`;
      out.push({ error: kind, size: mirror.size });
      continue;
    }
    const answers = snap.queries.map((q) => {
      const [status, anchor] = mirror.keyStatus(q.cid, q.key, q.seal ? unhex(q.seal) : null, { now: snap.now_ms });
      return [status, anchor ? [anchor.index, anchor.logged_at, anchor.key_event] : null];
    });
    out.push({ synced, size: mirror.size, answers });
  }
  // A fresh mirror restored from storage answers the same.
  const again = new LogMirror({ logKeyB64: c.log_key, store, trustedAttesters: c.attesters, fetchJson: async () => [503, null] });
  const loaded = await again.load();
  const last = c.snapshots.at(-1);
  const restored = loaded ? last.queries.map((q) => again.keyStatus(q.cid, q.key, q.seal ? unhex(q.seal) : null,
    { now: last.now_ms })[0]) : null;
  return { results: out, restored };
}

const out = [];
for (const c of cases) out.push(await run(c));
process.stdout.write(JSON.stringify(out));
