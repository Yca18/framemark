// Node side of tests/test_extension_watch.py: drives lib/watch.mjs (the in-page watcher) with
// scripted frames and reports what it read and when it would look anything up. Every case is
// a list of frames { t, tag } (tag: a video_tag read CRC-valid on that frame, or null) at
// the page's frame rate; the watcher decides which ones it reads.
//
//   node watch.mjs <cases.json>

import { readFileSync } from "node:fs";
import { VideoWatcher } from "../lib/watch.mjs";
import * as B from "../lib/badge.mjs";
const { Badge, badgePosition, badgeView, pictureRect } = B;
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
// Where the panel goes, for a badge and picture in a viewport: { top, left, maxHeight, side } | null.
const panelAt = (r, view, { size = { width: 320, height: 300 }, avoid = [], prefer = null } = {}) => {
  const badge = { width: 200, height: 22 }, at = badgePosition(r, badge, view);
  return at && (B.panelPosition?.(r, { ...at, ...badge }, size, view, { avoid, prefer }) ?? null);
};
const PHONE = { width: 390, height: 800 };
out.panels = {
  beside: panelAt(R(100, 50, 640, 360), VIEW),
  left_of_it: panelAt(R(100, 630, 640, 360), VIEW),
  under_it: panelAt(R(60, 0, 390, 220), PHONE),
  above_it: panelAt(R(420, 0, 1280, 370), VIEW),
  short_window: panelAt(R(60, 50, 640, 180), { width: 1280, height: 260 }),
  no_room: panelAt(R(40, 0, 1280, 700), VIEW),
  both_sides: panelAt(R(100, 400, 640, 360), { width: 1600, height: 800 }),
  badge_under: panelAt(R(0, 400, 640, 360), { width: 1600, height: 800 }),
  next_video: panelAt(R(100, 50, 640, 360), VIEW, { avoid: [R(100, 700, 500, 360)] }),
  stays: panelAt(R(330, 50, 640, 160), VIEW, { prefer: "below" }),
};
const linkAt = (r, view, p) => (p ? B.panelLink?.({ ...badgePosition(r, { width: 200, height: 22 }, view), width: 200, height: 22 }, p, Math.min(320, view.width)) : undefined);
out.links = { beside: linkAt(R(100, 50, 640, 360), VIEW, out.panels.beside), left_of_it: linkAt(R(100, 630, 640, 360), VIEW, out.panels.left_of_it),
  under_it: linkAt(R(60, 0, 390, 220), PHONE, out.panels.under_it) };
// Any layout: inside the window, and never over the picture, the badge or another video.
const hits = (a, b) => a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;
let seed = 7; const rnd = (n) => { seed = (seed * 48271) % 2147483647; return seed % n; };
out.sweep = { placed: 0, bad: [], badLinks: [] };
for (let i = 0; i < 4000; i++) {
  const view = { width: 320 + rnd(1600), height: 240 + rnd(900) };
  const r = R(rnd(view.height) - 100, rnd(view.width) - 100, 160 + rnd(1400), 90 + rnd(800));
  const other = R(rnd(view.height), rnd(view.width), 100 + rnd(500), 60 + rnd(300)), size = { width: 320, height: 120 + rnd(500) };
  const at = badgePosition(r, { width: 200, height: 22 }, view), p = panelAt(r, view, { size, avoid: [other] });
  if (!p) continue;
  out.sweep.placed += 1;
  const w = Math.min(size.width, view.width), box = R(p.top, p.left, w, Math.min(size.height, p.maxHeight));
  if (hits(box, r) || hits(box, other) || hits(box, R(at.top, at.left, 200, 22)) || box.top < 0 || box.left < 0 || box.right > view.width || box.bottom > view.height) out.sweep.bad.push([r, view, p]);
  const k = linkAt(r, view, p);
  if (k && (hits(R(k.top, k.left, k.width, k.height), r) || !(k.width > 0))) out.sweep.badLinks.push([r, view, p, k]);
}

// The badge element, on a fake DOM just big enough to see what it does with the page.
class El {
  constructor(tag) { this.tag = tag; this.style = {}; this.children = []; this.parent = null; this.shadow = null; this.attrs = {}; }
  getBoundingClientRect() { return this.style.width ? { width: 320, height: 300 } : { width: 200, height: 22 }; }
  attachShadow(opts) { this.shadow = { mode: opts.mode, children: [], append: (...c) => { for (const x of c) { x.parent = this.shadow; this.shadow.children.push(x); } } }; return this.shadow; }
  append(...c) { for (const x of c) { x.parent = this; this.children.push(x); } }
  replaceChildren(...c) { this.children = []; this.append(...c); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  addEventListener(type, f) { (this.on ??= {})[type] = f; }
  fire(type, o = {}) { const e = { type, isTrusted: true, stopped: false, stopPropagation() { this.stopped = true; }, preventDefault() {}, ...o }; this.on?.[type]?.(e); return e; }
  focus() { focused = this; }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter((x) => x !== this); this.parent = null; }
  set innerHTML(_) { throw new Error("innerHTML used"); }
}
let focused = null;
const say = (e) => (e ? [e.textContent ?? "", ...e.children.filter((c) => c.attrs["aria-hidden"] !== "true").map(say)].filter(Boolean).join(" ") : null);
const find = (e, f) => (e ? (f(e) ? e : e.children.map((c) => find(c, f)).find(Boolean) ?? null) : null);
const body = new El("body");
const doc = { body, createElement: (t) => new El(t) };
const listeners = new Map();
Object.assign(globalThis, {
  innerWidth: 1280, innerHeight: 800,
  getComputedStyle: () => ({ objectFit: "contain" }),
  requestAnimationFrame: (f) => { f(); return 1; },
  ResizeObserver: class { observe() {} disconnect() {} },
  addEventListener: (type, f) => listeners.set(type, f),
  removeEventListener: (type) => listeners.delete(type),
});
const onPage = (type, o = {}) => { const e = { type, isTrusted: true, stopped: false, stopPropagation() { this.stopped = true; }, ...o }; listeners.get(type)?.(e); return e; };
const ROOM = { top: 100, left: 50, width: 640, height: 360, bottom: 460, right: 690 };
let rect = ROOM;
const video = { isConnected: true, getBoundingClientRect: () => rect };
const opened = [], timers = [];
let answer = { ok: true };
const badge = new Badge(video, doc, { onOpen: async () => { opened.push("open"); return answer; }, later: (f, ms) => { timers.push([f, ms]); return timers.length; } });
const settle = () => new Promise((r) => setImmediate(r));
const b = {};
const PANEL = { title: "Signed by <b>x</b>", lines: ["one"], rows: [
  { label: "Picture", state: "Matches", mark: "ok", text: "" },
  { label: "Identity", state: "Checked by framemark", mark: "ok", text: "framemark checked <i>x</i>." }] };
badge.show(badgeView({ level: "green", title: "Signed by <b>x</b>", lines: ["one"], panel: PANEL }));
const host = body.children[0], pill = host?.shadow?.children[0];
const panel = () => host.shadow.children[1] ?? null, expanded = () => pill.attrs["aria-expanded"];
const visible = () => panel() !== null && panel().style.display !== "none";
b.shown = { tag: host?.tag, mode: host?.shadow?.mode, text: say(pill), title: pill?.title,
  display: host?.style.display, top: host?.style.top, left: host?.style.left, all: host?.style.all,
  background: pill?.style.background, listeners: [...listeners.keys()].sort(),
  visibility: host?.style.visibility, radius: pill?.style.borderRadius };
b.collapsed = { expanded: expanded(), visible: visible() };
rect = { top: 0, left: 50, width: 640, height: 360, bottom: 360, right: 690 };
badge.place();
b.below = { display: host.style.display, top: host.style.top, radius: pill.style.borderRadius };
rect = { top: 0, left: 0, width: 100, height: 60, bottom: 60, right: 100 };
badge.place();
b.small = host.style.display;
rect = { top: -900, left: 0, width: 640, height: 360, bottom: -540, right: 640 };
badge.place();
b.offscreen = host.style.display;
// A click: only the viewer's own (isTrusted) counts, and the page's shortcuts don't see it.
rect = ROOM;
badge.place();
b.element = { tag: pill.tag, type: pill.type };
pill.fire("click", { isTrusted: false });
b.untrusted = { opened: opened.length, visible: visible() };
b.clickStopped = pill.fire("click").stopped;
await settle();
b.open = { opened: opened.length, visible: visible(), expanded: expanded(), text: say(pill), panel: say(panel()),
  left: panel()?.style.left, top: panel()?.style.top, listeners: [...listeners.keys()].sort() };
b.keyStopped = pill.fire("keydown", { key: " " }).stopped;
b.panelKeyStopped = panel()?.fire("keydown", { key: "k" }).stopped ?? null;
// A new verdict while it's open: the same elements, new words.
const line = () => host.shadow.children.find((e) => e !== pill && e !== panel()) ?? null;
b.link = { left: line()?.style.left, top: line()?.style.top, width: line()?.style.width, background: line()?.style.background };
const button = find(panel(), (e) => e.tag === "button");
badge.show(badgeView({ level: "red", title: "Changed since signing", lines: [], panel: { title: "Changed since signing", lines: [], rows: [] } }));
b.updated = { panel: say(panel()), sameButton: button !== null && find(panel(), (e) => e.tag === "button") === button, visible: visible() };
b.link.after = line()?.style.background;
// Closing: the badge again, Escape, a click elsewhere, or a layout with no room left.
const reopen = async () => { if (!visible()) pill.fire("click"); await settle(); return visible(); };
pill.fire("click"); b.closedByClick = { visible: visible(), expanded: expanded() };
b.link.closed = host.shadow.children.length === 1; b.reopened = await reopen();
onPage("keydown", { key: "Escape", isTrusted: false, target: body }); onPage("pointerdown", { isTrusted: false, target: body });
b.madeUpClose = visible();
focused = null;
b.escapeInside = { stopped: onPage("keydown", { key: "Escape", target: host }).stopped, visible: visible(), focused: focused === pill };
await reopen(); focused = null;
b.escapeOutside = { stopped: onPage("keydown", { key: "Escape", target: body }).stopped, visible: visible(), focused: focused !== null };
await reopen(); onPage("pointerdown", { target: host }); b.clickInside = visible();
onPage("pointerdown", { target: body }); b.clickOutside = visible();
b.listenersClosed = [...listeners.keys()].sort();
await reopen(); rect = { top: 40, left: 0, width: 1280, height: 700, bottom: 740, right: 1280 }; badge.place();
b.roomGone = { visible: visible(), expanded: expanded(), badge: host.style.display };
b.openedSoFar = opened.length;
// No room for the panel outside the picture: the click goes to the popup, never onto the picture.
pill.fire("click"); await settle();
b.noRoom = { visible: visible(), opened: opened.length };
rect = ROOM; badge.place();
// The panel's own button: the popup. Chrome wouldn't open it: point to the toolbar for a while.
await reopen();
const go = find(panel(), (e) => e.tag === "button");
go?.fire("click", { isTrusted: false }); await settle();
b.buttonUntrusted = opened.length;
go?.fire("click"); await settle();
b.button = { opened: opened.length, visible: visible() };
await reopen(); answer = { ok: false }; find(panel(), (e) => e.tag === "button")?.fire("click"); await settle();
b.fallback = say(pill);
badge.show(badgeView({ level: "red", title: "Changed since signing", lines: [] }));
b.duringFallback = say(pill);
b.sameButton = host.shadow.children[0] === pill && body.children[0] === host;
timers.at(-1)?.[0]();
b.afterFallback = { text: say(pill), background: pill.style.background };
b.replaced = body.children.length;
badge.show(null);
b.cleared = { children: body.children.length, listeners: [...listeners.keys()] };
out.badgeElement = b;

process.stdout.write(JSON.stringify(out));
