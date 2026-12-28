// Node side of tests/test_extension_details.py: the popup's breakdown (lib/details.mjs) from a
// real log synced into a LogMirror, and the per-tab record behind it (lib/tabs.mjs).
//
//   node details.mjs <cases.json>

import { readFileSync } from "node:fs";
import { LogMirror } from "../lib/sync.mjs";
import * as D from "../lib/details.mjs";
const { details } = D;
import { verdict } from "../lib/verdict.mjs";
import { TabRecords } from "../lib/tabs.mjs";
import { unhex } from "../lib/crypto.mjs";

const c = JSON.parse(readFileSync(process.argv[2], "utf8"));
const out = { cases: {}, evidence: {}, tabs: {} };
const memory = () => { const m = new Map(); return { m, get: async (k) => m.get(k), set: async (k, v) => { m.set(k, v); } }; };

const mirrors = {};
for (const [name, log] of Object.entries(c.logs)) {
  const mirror = mirrors[name] = new LogMirror({ logKeyB64: c.log_key, store: memory(),
    fetchJson: async (path) => (path in log ? [200, log[path]] : [404, null]) });
  await mirror.sync({ now: c.now_ms });
}

const CHECK = { bad: 0, checked: 80, counts: { ok: 80 }, partialFrames: 0, croppedFrames: 0, tileShare: null,
  trimStart: 0, trimEnd: 0, extra: 0, foreignMarks: false, complete: false };
for (const [name, k] of Object.entries(c.cases)) {
  const mirror = mirrors[k.log ?? "main"], now = k.now_ms ?? c.now_ms;
  if (k.kind && k.kind !== "checked") {
    out.cases[name] = { verdict: verdict({ kind: k.kind }), details: details({ kind: k.kind, tag: k.tag, log: mirror.logEvidence() }) };
    continue;
  }
  const digest = unhex(k.seal ?? "00".repeat(32));
  const [status, anchor] = mirror.keyStatus(k.creator, k.key, digest, { now });
  const evidence = mirror.evidence(k.creator, k.key, digest, { now });
  const manifest = { creatorId: k.creator, publicKeyB64: k.key, videoId: k.video_id ?? "clip-1", fps: 25, totalFrames: 250,
    format: k.audio === undefined ? "framemark-segments/4" : "framemark-segments/5", signsAudio: k.audio !== undefined };
  const facts = { manifest, status, anchor, screen: k.screen ?? false, identity: k.identity ? { ...mirror.identity(k.creator, { now }), ...k.identity } : mirror.identity(k.creator, { now }) };
  const check = { ...CHECK, ...(k.check ?? {}) };
  const sound = k.audio === undefined ? null : k.audio;
  out.evidence[name] = evidence;
  out.cases[name] = {
    status,
    verdict: verdict({ kind: "checked", ...facts, check, seconds: 10, sound }),
    details: details({ kind: "checked", ...facts, check, seconds: 10, sound, soundWanted: k.sound_wanted ?? true, evidence,
      tag: 0x1a2b, warning: k.warning ?? null, timeZone: "UTC" }),
  };
}

// -- lib/tabs.mjs: one record per video on a tab, and which one the popup shows.
const V = (title, level = "green") => ({ verdict: { level, title, lines: [] }, details: { rows: [], technical: [] } });
const A = "aaaaaaaa-0000", B = "bbbbbbbb-0000", t = out.tabs;
const title = (s) => ({ title: s.verdict?.title ?? null, seen: s.seen, clicked: s.clicked, several: s.several });
const store = memory(), tabs = new TabRecords(store);
await tabs.load();
t.empty = title(tabs.open(1, 0));
tabs.checking(1, A);
t.checking = title(tabs.open(1, 0));
await tabs.put(1, A, V("A"));
await tabs.put(1, B, V("B"));
t.toolbar = title(tabs.open(1, 0));                    // opened from the toolbar: the latest check
t.pickA = await tabs.pick(1, A, 1000);
const opened = tabs.open(1, 2000);
t.clickedA = title(opened);
t.video = opened.video;
await tabs.put(1, B, V("B2"));                           // B goes on playing under the open popup
t.stillA = title(tabs.status(1, opened.video));
t.nextOpen = title(tabs.open(1, 3000));                  // the click counts once
await tabs.pick(1, A, 1000);
t.expired = title(tabs.open(1, 10 * 60 * 1000));         // a click whose popup never opened
t.pickUnknown = await tabs.pick(1, "cccccccc-0000", 0);
t.pickOtherTab = await tabs.pick(2, A, 0);
// The service worker stops while a video is paused: the record is still there for a click.
const again = new TabRecords(store);
await again.load();
t.reloadedPick = await again.pick(1, A, 0);
t.reloaded = title(again.open(1, 0));
await again.clear(1, B);
t.clearedB = title(again.open(1, 0));                    // the toolbar mark is gone too: nothing current
t.pickB = await again.pick(1, B, 0);
await again.pick(1, A, 0);
t.afterClearA = title(again.open(1, 0));
await again.drop(1);
t.dropped = title(again.open(1, 0));
const reread = new TabRecords(store);
await reread.load();
t.droppedForGood = title(reread.open(1, 0));
for (let i = 0; i < 30; i++) await again.put(7, `${String(i).padStart(8, "0")}-0000`, V(`v${i}`));
t.oldest = await again.pick(7, "00000000-0000", 0);
t.newest = await again.pick(7, "00000029-0000", 0);
for (const k of Object.values(out.cases)) k.panel = D.badgePanel?.(k.verdict, k.details) ?? null;
process.stdout.write(JSON.stringify(out));
