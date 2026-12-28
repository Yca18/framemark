// Node side of tests/test_extension_watch.py: drives lib/watch.mjs (the in-page watcher) with
// scripted frames and reports what it read and when it would look anything up. Every case is
// a list of frames { t, tag } (tag: a video_tag read CRC-valid on that frame, or null) at
// the page's frame rate; the watcher decides which ones it reads.
//
//   node watch.mjs <cases.json>

import { readFileSync } from "node:fs";
import { VideoWatcher } from "../lib/watch.mjs";
import { Badge, badgePosition, badgeView, pictureRect } from "../lib/badge.mjs";
import { toolbarView } from "../lib/toolbar.mjs";
import { EVERY_SITE, pageHost } from "../lib/sites.mjs";

const cases = JSON.parse(readFileSync(process.argv[2], "utf8"));
const out = {};

for (const [name, c] of Object.entries(cases.watch)) {
  const log = { scanned: [], featured: [], ready: [], checking: [], more: [], unsigned: [], states: [] };
  const w = new VideoWatcher({
    softTag: (image) => { log.scanned.push(image.t); return image.tag === null ? null : { videoTag: image.tag, frameNumber: 0 }; },
    features: (image, t) => { log.featured.push(t); return { t, tag: image.tag === null ? null : [image.tag, 0] }; },
    onReady: (frames, tag, reads) => log.ready.push({ at: frames.at(-1).t, n: frames.length, tag, reads }),
    onChecking: (tag) => log.checking.push({ at: log.scanned.at(-1), tag }),
    onMore: (frames) => log.more.push({ from: frames[0].t, at: frames.at(-1).t, n: frames.length }),
    onUnsigned: () => log.unsigned.push(log.scanned.at(-1)),
    ...(c.options ?? {}),
  });
  for (const f of c.frames) {
    if (f.reset) { w.reset(); continue; }
    if (f.restart) { w.restart(); continue; }
    if (f.stop) { w.stop(); if (log.states.at(-1) !== w.state) log.states.push(w.state); continue; }
    if (f.ended) { w.finish(); if (log.states.at(-1) !== w.state) log.states.push(w.state); continue; }
    if (w.wants(f.t)) w.frame({ t: f.t, tag: f.tag }, f.t);
    if (log.states.at(-1) !== w.state) log.states.push(w.state);
  }
  out[name] = log;
}

out.badges = cases.badges.map((v) => badgeView(v));
out.toolbar = cases.badges.map((v) => toolbarView(v));
// Placement: [video rect, viewport] -> position, for a 200x22 badge.
const R = (top, left, w, h) => ({ top, left, width: w, height: h, bottom: top + h, right: left + w });
const VIEW = { width: 1280, height: 800 };
out.positions = {
  room_above: badgePosition(R(100, 50, 640, 360), { width: 200, height: 22 }, VIEW),
  at_top: badgePosition(R(0, 50, 640, 360), { width: 200, height: 22 }, VIEW),
  scrolled_up: badgePosition(R(-100, 50, 640, 360), { width: 200, height: 22 }, VIEW),
  fills_view: badgePosition(R(0, 0, 1280, 800), { width: 200, height: 22 }, VIEW),
  right_edge: badgePosition(R(100, 1200, 640, 360), { width: 200, height: 22 }, VIEW),
  small: badgePosition(R(100, 50, 100, 60), { width: 200, height: 22 }, VIEW),
  offscreen: badgePosition(R(-900, 0, 640, 360), { width: 200, height: 22 }, VIEW),
};
// The picture inside a letterboxing <video> box: [box, video size, object-fit].
out.pictures = {
  fills: pictureRect(R(100, 0, 640, 360), 1920, 1080),
  pillarbox_4x3: pictureRect(R(100, 0, 640, 360), 640, 480),
  vertical: pictureRect(R(100, 0, 640, 360), 1080, 1920),
  letterbox_wide: pictureRect(R(100, 0, 640, 480), 1920, 1080),
  cover: pictureRect(R(100, 0, 640, 360), 1080, 1920, "cover"),
  unknown_size: pictureRect(R(100, 0, 640, 360), 0, 0),
};
out.hosts = cases.urls.map((u) => pageHost(u));
out.everyOrigins = [...EVERY_SITE.origins];
// The badge element, on a fake DOM just big enough to see what it does with the page.
class El {
  constructor(tag) { this.tag = tag; this.style = {}; this.children = []; this.parent = null; this.shadow = null; }
  getBoundingClientRect() { return { width: 200, height: 22 }; }
  attachShadow(opts) { this.shadow = { mode: opts.mode, children: [], append: (...c) => this.shadow.children.push(...c) }; return this.shadow; }
  append(...c) { for (const x of c) { x.parent = this; this.children.push(x); } }
  addEventListener(type, f) { (this.on ??= {})[type] = f; }
  fire(type, o = {}) { const e = { type, isTrusted: true, stopped: false, stopPropagation() { this.stopped = true; }, preventDefault() {}, ...o }; this.on?.[type]?.(e); return e; }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter((x) => x !== this); this.parent = null; }
  set innerHTML(_) { throw new Error("innerHTML used"); }
}
const body = new El("body");
const doc = { body, createElement: (t) => new El(t) };
const listeners = new Set();
Object.assign(globalThis, {
  innerWidth: 1280, innerHeight: 800,
  getComputedStyle: () => ({ objectFit: "contain" }),
  requestAnimationFrame: (f) => { f(); return 1; },
  ResizeObserver: class { observe() {} disconnect() {} },
  addEventListener: (type) => listeners.add(type),
  removeEventListener: (type) => listeners.delete(type),
});
let rect = { top: 100, left: 50, width: 640, height: 360, bottom: 460, right: 690 };
const video = { isConnected: true, getBoundingClientRect: () => rect };
const opened = [];
let answer = { ok: true };
const timers = [];
const badge = new Badge(video, doc, { onOpen: async () => { opened.push("open"); return answer; }, later: (f, ms) => { timers.push([f, ms]); return timers.length; } });
const b = {};
badge.show(badgeView({ level: "green", title: "Signed by <b>x</b>", lines: ["one"] }));
const host = body.children[0], pill = host?.shadow?.children[0];
b.shown = { tag: host?.tag, mode: host?.shadow?.mode, text: pill?.textContent, title: pill?.title,
  display: host?.style.display, top: host?.style.top, left: host?.style.left, all: host?.style.all,
  background: pill?.style.background, listeners: [...listeners].sort(),
  visibility: host?.style.visibility, radius: pill?.style.borderRadius };
rect = { top: 0, left: 50, width: 640, height: 360, bottom: 360, right: 690 };
badge.place();
b.below = { display: host.style.display, top: host.style.top, radius: pill.style.borderRadius };
rect = { top: 0, left: 0, width: 100, height: 60, bottom: 60, right: 100 };
badge.place();
b.small = host.style.display;
rect = { top: -900, left: 0, width: 640, height: 360, bottom: -540, right: 640 };
badge.place();
b.offscreen = host.style.display;
// A click: only the viewer's own (isTrusted) opens the popup, and the page's shortcuts don't see it.
rect = { top: 100, left: 50, width: 640, height: 360, bottom: 460, right: 690 };
badge.place();
b.element = { tag: pill.tag, type: pill.type };
pill.fire("click", { isTrusted: false });
b.untrusted = opened.length;
b.clickStopped = pill.fire("click").stopped;
await null; await null;
b.trusted = opened.length;
b.keyStopped = pill.fire("keydown", { key: " " }).stopped;
b.textAfterOpen = pill.textContent;
// Chrome wouldn't open the popup: the badge points to the toolbar button for a few seconds.
answer = { ok: false };
pill.fire("click");
await new Promise((r) => setImmediate(r));
b.fallback = pill.textContent;
// The next verdict updates the same button in place: a click or keyboard focus isn't lost.
badge.show(badgeView({ level: "red", title: "Changed since signing", lines: [] }));
b.duringFallback = pill.textContent;
b.sameButton = host.shadow.children[0] === pill && body.children[0] === host;
timers.at(-1)?.[0]();
b.afterFallback = { text: pill.textContent, background: pill.style.background };
b.replaced = body.children.length;
badge.show(null);
b.cleared = { children: body.children.length, listeners: [...listeners] };
out.badgeElement = b;

process.stdout.write(JSON.stringify(out));
