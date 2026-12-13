// Node side of tests/test_extension_trust.py: replays the logs Python generated through
// extension/lib/registry.mjs and prints what it decided, in the same shape as the Python
// reference, so the test can compare entry by entry.
//
//   node trust.mjs <cases.json>

import { readFileSync } from "node:fs";
import { unb64, unhex } from "../lib/crypto.mjs";
import { dumps, dict } from "../lib/pyjson.mjs";
import { fromIsoformat, parseTimeLoose } from "../lib/pytime.mjs";
import { floatRepr, get, loads } from "../lib/pyjson.mjs";
import {
  parseTimestamp,
  DEFAULT_POLICY, RegistryError, anchorCovers, parseEntry, applyEntry, checkAnchor, delegationFor, evaluateKey, normalizeCreatorId,
  prepareSignatures, skeleton,
} from "../lib/registry.mjs";

const cases = JSON.parse(readFileSync(process.argv[2], "utf8"));

function toPlain(v) {
  // identity() and delegation results are plain objects; dumps() takes them as dicts.
  if (v === null || typeof v !== "object") return v;
  if (Array.isArray(v)) return v.map(toPlain);
  return dict(Object.entries(v).map(([k, x]) => [k, toPlain(x)]));
}

const errName = (e) => (e instanceof RegistryError ? "RegistryError" : "other");

const DAY = 86_400_000_000n;

function stepEvals(state, leaf, log) {
  const at = parseTimeLoose(get(parseEntry(leaf), "logged_at"));
  const out = [];
  if (at === null) return out;
  for (const plus of [0n, 30n * DAY, 30n * DAY + 1n, 90n * DAY, 3n * DAY]) {
    const now = at.plus(plus);
    for (const trusted of [new Set(), new Set(log.attester_sets.at(-1))]) {
      const st = state.underPolicy(trusted);
      try { out.push(st.settled(now).identityStatus(DEFAULT_POLICY, now)); } catch { out.push("!error"); }
      for (const key of log.keys.slice(0, 6)) {
        try { out.push(evaluateKey(st, key, { now })); } catch { out.push("!error"); }
      }
    }
  }
  return out;
}

async function runLog(log) {
  let state = null, index = 0;
  const steps = [];
  const accepted = [];       // [index, leaf, isAnchor]
  for (const leafB64 of log.leaves) {
    const leaf = unb64(leafB64);
    try {
      await prepareSignatures(leaf, state);
      const next = applyEntry(state, leaf, index);
      const isAnchor = next === state;
      state = next;
      accepted.push([index, leaf, isAnchor]);
      index += 1;
      steps.push({ ok: true, state: dumps(state.toDict()), evals: stepEvals(state, leaf, log) });
    } catch (e) {
      steps.push({ ok: false, error: errName(e), message: String(e.message) });
    }
  }
  const evals = [];
  const ev = (kind, fn) => {
    try { evals.push({ kind, value: fn() }); } catch { evals.push({ kind, value: "!error" }); }
  };
  if (state !== null) {
    for (const nowIso of log.nows) {
      const now = fromIsoformat(nowIso);
      for (const trusted of log.attester_sets) {
        const st = state.underPolicy(new Set(trusted));
        ev("identity", () => dumps(toPlain(st.identity(new Set(trusted), now))));
        for (const key of log.keys) {
          ev("key", () => evaluateKey(st, key, { now }));
          for (const anchor of log.anchors) {
            ev("anchored", () => evaluateKey(st, key, { now, anchor }));
            ev("covers", () => {
              const info = st.settled(now).keyFor(key);
              return info ? anchorCovers(info, anchor) : null;
            });
          }
          ev("delegation", () => dumps(toPlain(delegationFor(st, key))));
        }
      }
    }
  }
  const anchors = [];
  const chain = accepted.filter((a) => !a[2]).map(([i, l]) => [i, l]);
  for (const a of log.anchor_checks) {
    try {
      const anchorLeaf = accepted.find((x) => x[0] === a.index)?.[1] ?? unb64(a.leaf);
      const r = checkAnchor(chain, a.index, anchorLeaf, unhex(a.seal), a.batch_index,
        a.proof.map(unhex), a.key, { checkpointTime: a.checkpoint_time });
      anchors.push({ ok: true, value: dumps(toPlain(r)) });
    } catch (e) {
      anchors.push({ ok: false, error: errName(e), message: String(e.message) });
    }
  }
  return { steps, evals, anchors };
}

const out = { logs: [] };
for (const log of cases.logs) out.logs.push(await runLog(log));
out.ids = cases.ids.map((cid) => {
  let norm;
  try { norm = normalizeCreatorId(cid); } catch (e) { norm = e instanceof RegistryError ? "!RegistryError" : "!other"; }
  return { norm, skeleton: skeleton(cid) };
});
const iso = (s) => {
  try {
    const d = fromIsoformat(s);
    return `${d.isoformat()}|${d.aware ? floatRepr(d.timestamp()) : "naive"}`;
  } catch { return "!"; }
};
out.isos = (cases.isos ?? []).map(iso);
// registry.parse_timestamp: the one format record times may use (docs/trust-registry.md §4.4).
const stamp = (s) => {
  try {
    const d = parseTimestamp(s);
    return `${d.isoformat()}|${floatRepr(d.timestamp())}`;
  } catch (e) { return e instanceof RegistryError ? "!" : `!${e && e.constructor.name}`; }
};
out.stamps = (cases.stamps ?? []).map(stamp);
out.fuzz_isos = (cases.fuzz_isos ?? []).map(iso);
out.jsons = (cases.jsons ?? []).map((s) => {
  try { return dumps(loads(s)); } catch { return "!"; }
});
process.stdout.write(JSON.stringify(out));
