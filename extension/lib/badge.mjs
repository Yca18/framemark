// What the in-page badge says (docs/extension.md "Badges"). Only checked verdicts get a badge:
// green, amber or red. Grey ("no signature", "can't check") draws nothing, so unsigned videos
// look the way they always did. A click expands the badge into a panel with a row for each claim
// (docs/extension.md "Details"), in the same words as the popup. The page controls everything
// around both and could draw fake ones, so the panel says so and ends at framemark's own popup,
// which the page can't touch.
//
// Neither is ever drawn on the picture. A "Signed by" label inside the frame is something
// anyone can burn into an unsigned video, so the rule viewers can learn is simple: framemark's
// verdict sits outside the video (a tab on its top or bottom edge, and the toolbar icon), and
// anything inside the picture is part of the video.

export const MAX_TEXT = 60;
export const POPUP_HINT = "Click for the details. framemark never draws inside the video.";
export const PANEL_NOTE = "A web page could fake this panel, but not framemark's own popup.";
export const PANEL_BUTTON = "Open the full details";
export const MARKS = { ok: "✓", note: "!", bad: "✗", none: "–" };
/** On the badge for a few seconds when Chrome won't open the popup. */
export const TOOLBAR_HINT = "Click the framemark button in Chrome's toolbar";
const HINT_MS = 5000;
const LEVELS = ["green", "amber", "red"];

/** The badge while a signed video's first verdict is on its way (design-20 D1): its tag was read,
 * so it carries a framemark signature, but nothing has been checked yet. */
export function checkingView() {
  return { level: "checking", text: "checking…",
    detail: "This video carries a framemark signature. Checking it now.\n" + POPUP_HINT,
    panel: { title: "Checking this video…", lines: ["It carries a framemark signature. Nothing has been checked yet."], rows: [] } };
}

/** The service worker's answer to a check (verdict.verdict() output, plus `panel`: details.mjs
 * badgePanel) -> { level, text, detail, panel } or null (draw nothing). */
export function badgeView(v) {
  if (!v || !LEVELS.includes(v.level) || typeof v.title !== "string") return null;
  const text = v.title.length > MAX_TEXT ? v.title.slice(0, MAX_TEXT - 1).trimEnd() + "…" : v.title;
  const lines = Array.isArray(v.lines) ? v.lines.filter((s) => typeof s === "string") : [];
  return { level: v.level, text, detail: [...lines, POPUP_HINT].join("\n"), panel: v.panel ?? null };
}

const COLORS = { green: "#1a7f37", amber: "#a36200", red: "#c62828", checking: "#5d6475" };
const MUTED = "#5d6475", MARK_COLORS = { ok: COLORS.green, note: COLORS.amber, bad: COLORS.red, none: MUTED };
export const MIN_VIDEO_PX = 160;
export const GAP = 2;

/** Where the picture is inside a <video> element's box: sites often size the box to the player
 * and let the video letterbox inside it (object-fit: contain, the default), so a 4:3 or vertical
 * video sits inset with bars around it. `r` is the element's client rect, `vw`/`vh` the video's
 * own size. With "cover" or "fill" the picture fills the box. */
export function pictureRect(r, vw, vh, fit = "contain") {
  if (!(vw > 0) || !(vh > 0) || !(r.width > 0) || !(r.height > 0)) return r;
  if (fit !== "contain" && fit !== "scale-down") return r;
  let scale = Math.min(r.width / vw, r.height / vh);
  if (fit === "scale-down") scale = Math.min(scale, 1);
  const width = vw * scale, height = vh * scale;
  const left = r.left + (r.width - width) / 2, top = r.top + (r.height - height) / 2;
  return { left, top, width, height, right: left + width, bottom: top + height };
}

/** Where the badge goes for a picture at `r` (picture rect, client pixels), for a badge of
 * `size` in a viewport of `view`: a tab just above the picture's top edge, at its top-left
 * corner, else just below its bottom edge, else nowhere (null). Never anywhere that
 * overlaps the picture. */
export function badgePosition(r, size, view) {
  if (r.width < MIN_VIDEO_PX || r.height < MIN_VIDEO_PX / 2) return null;
  if (r.bottom <= 0 || r.top >= view.height || r.right <= 0 || r.left >= view.width) return null;
  const left = Math.max(0, Math.min(r.left, view.width - size.width));
  const above = r.top - GAP - size.height;
  if (above >= 0) return { top: above, left, side: "above" };
  const below = r.bottom + GAP;
  if (below + size.height <= view.height) return { top: below, left, side: "below" };
  return null;       // no room outside the picture: draw nothing (the toolbar icon still shows it)
}

const PANEL_WIDTH = 320, MIN_PANEL_HEIGHT = 160, MARGIN = 8, LINE = 4;

const overlaps = (a, b) => a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;

/** Where the expanded badge's panel goes: beside the picture `r`, above the badge or below both,
 * and never over the picture, the badge (`badge`: { top, left, width, height, side }) or another
 * video (`avoid`: their rects). Of the sides with room for all of `size`: next to the badge first,
 * then across the picture where a line can tie the two (panelLink), then under it. Else the side
 * that shows most of it (it scrolls), else null: no room outside the picture. prefer: the side it is on now,
 * kept while it still fits, so the panel doesn't jump. */
export function panelPosition(r, badge, size, view, { avoid = [], prefer = null } = {}) {
  const width = Math.min(size.width, view.width), badgeBottom = badge.top + badge.height;
  const along = Math.max(0, Math.min(r.left, view.width - width));
  const under = (badge.side === "below" ? badgeBottom : r.bottom) + GAP;
  // Level with the badge's edge at the picture, where the line to it runs (panelLink).
  const edge = badge.side === "below" ? badge.top : badgeBottom - LINE;
  const beside = Math.max(MARGIN, Math.min(edge, view.height - MARGIN - size.height));
  const sides = [
    { side: "above", left: along, room: Math.min(badge.top, r.top) - GAP - MARGIN },
    { side: "below", left: along, top: under, room: view.height - MARGIN - under },
    { side: "left", left: Math.min(r.left, badge.left) - GAP - width, top: beside, room: view.height - MARGIN - beside },
    { side: "right", left: Math.max(r.right, badge.left + badge.width) + GAP, top: beside, room: view.height - MARGIN - beside },
  ].flatMap(({ side, left, top, room }) => {
    if (room < Math.min(size.height, MIN_PANEL_HEIGHT) || left < 0 || left + width > view.width) return [];
    const height = Math.min(size.height, room);
    const at = { side, left, top: top ?? Math.min(badge.top, r.top) - GAP - height, maxHeight: room };
    if (at.top < 0) return [];
    const box = { left, top: at.top, right: left + width, bottom: at.top + height };
    return avoid.some((o) => overlaps(box, o)) ? [] : [at];
  });
  const rank = (s) => (s.side === "below" && badge.side !== "below" ? 2
    : (s.side === "left" || s.side === "right") && panelLink(badge, s, width) ? 1 : 0);
  const whole = sides.filter((s) => s.maxHeight >= size.height).sort((a, b) => rank(a) - rank(b));
  return whole.find((s) => s.side === prefer) ?? whole[0]
    ?? sides.reduce((best, s) => (!best || s.maxHeight > best.maxHeight ? s : best), null);
}

/** The line that ties a panel (`at`, panelPosition's answer, `width` wide) on the far side of the picture
 * to its badge: along the picture's edge, outside it. Null when they are already side by side. */
export function panelLink(badge, at, width) {
  if (at.side !== "left" && at.side !== "right") return null;
  const from = at.side === "right" ? badge.left + badge.width : at.left + width;
  const to = at.side === "right" ? at.left : badge.left;
  if (to - from <= 2 * GAP) return null;
  return { left: from, top: badge.side === "below" ? badge.top : badge.top + badge.height - LINE, width: to - from, height: LINE };
}

/** Where a <video>'s picture is on screen (client pixels). */
const pictureOf = (video) => pictureRect(video.getBoundingClientRect(), video.videoWidth, video.videoHeight,
  getComputedStyle(video).objectFit || "contain");

/**
 * The badge drawn as a tab on a video's top edge (or bottom edge), outside the picture
 * (badgePosition). It lives in a closed shadow root on its own
 * host element (outside the player, which sites rebuild freely), styled through CSSOM only so
 * no page CSP stops it, and filled with textContent only: titles carry signer-chosen names.
 * It's a real button (Tab, Enter and Space work) that expands into a panel outside the picture
 * (panelPosition) and collapses again: the badge, Escape, or a click elsewhere. Only the viewer's
 * own clicks count, as a page can make up its own. onOpen: async () -> { ok }, asks the service
 * worker to open the popup: from the panel's button, or for the badge itself when there's no room
 * for a panel. others: () -> the page's other <video>s, which the panel keeps off too.
 */
export class Badge {
  constructor(video, doc = document, { onOpen = null, others = () => [], later = (f, ms) => setTimeout(f, ms) } = {}) {
    this.video = video;
    this.onOpen = onOpen;
    this.others = others;
    this.later = later;
    this.view = null;
    this.hinting = 0;                    // the running TOOLBAR_HINT, 0 for none
    this.doc = doc;
    this.host = null;
    this.pill = null;
    this.panel = null;                   // { box, title, lines, rows, link } while expanded, else null
    this.side = null;                    // the side of the picture the panel is on
    this.frame = 0;
    this.place = this.place.bind(this);
    this.onKey = (e) => {
      if (e.key !== "Escape" || !e.isTrusted) return;
      const inside = e.target === this.host;       // all the page's side of a closed shadow root sees
      if (inside) e.stopPropagation();             // it closed the panel: not also the page's Escape
      this.collapse({ focus: inside });
    };
    this.onPointer = (e) => { if (e.isTrusted && e.target !== this.host) this.collapse(); };
    this.schedule = () => { this.frame ||= requestAnimationFrame(() => { this.frame = 0; this.place(); }); };
  }

  /** Show `view`, or nothing (null). A badge already there is changed in place: a followed video
   * gets a verdict every 2 s, and a new button each time would drop a click or keyboard focus. */
  show(view) {
    if (!view) { this.clear(); return; }
    this.view = view;
    if (!this.host) this.build();
    this.draw();
    this.place();
  }

  draw() {
    const { pill, view } = this;
    if (!pill) return;
    const text = this.hinting ? TOOLBAR_HINT : `framemark · ${view.text}`;
    if (this.label.textContent !== text) this.label.textContent = text;
    this.caret.textContent = this.panel ? "▴" : "▾";
    pill.title = view.detail;
    pill.style.background = COLORS[view.level];
    pill.setAttribute("aria-expanded", String(this.panel !== null));
    this.fill();
  }

  el(tag, style, text) {
    const e = this.doc.createElement(tag);
    Object.assign(e.style, style);
    if (text !== undefined) e.textContent = text;
    return e;
  }

  /** The view's words in the open panel. Redrawn only when they change, so a selection lasts. */
  fill() {
    if (!this.panel) return;
    const { title = this.view.text, lines = [], rows = [] } = this.view.panel ?? {};
    const now = JSON.stringify([this.view.level, title, lines, rows]);
    if (now === this.panel.now) return;
    this.panel.now = now;
    this.panel.box.style.borderTop = `${LINE}px solid ${COLORS[this.view.level]}`;
    this.panel.link.style.background = COLORS[this.view.level];
    this.panel.title.textContent = title;
    this.panel.title.style.color = COLORS[this.view.level];
    this.panel.lines.replaceChildren(...lines.map((line) => this.el("p", { margin: "4px 0 0", color: MUTED }, line)));
    this.panel.rows.replaceChildren(...rows.map((r) => {
      const li = this.el("li", { display: "grid", gridTemplateColumns: "14px 1fr auto", columnGap: "6px", padding: "5px 0",
        borderTop: "1px solid #e3e6ec" });
      const mark = this.el("span", { fontWeight: "700", color: MARK_COLORS[r.mark] ?? MUTED }, MARKS[r.mark] ?? MARKS.none);
      mark.setAttribute("aria-hidden", "true");     // the state says it in words
      li.append(mark, this.el("span", { fontWeight: "600" }, r.label),
        this.el("span", { textAlign: "right", color: r.mark === "bad" ? COLORS.red : MUTED }, r.state));
      if (r.text) li.append(this.el("p", { gridColumn: "2 / 4", margin: "1px 0 0", color: MUTED, overflowWrap: "anywhere" }, r.text));
      return li;
    }));
  }

  /** Show the panel; false when there's no room for it outside the picture. */
  expand() {
    if (this.panel) return true;
    const box = this.el("div", { position: "fixed", boxSizing: "border-box", width: `${Math.min(PANEL_WIDTH, innerWidth)}px`,
      overflowY: "auto", overscrollBehavior: "contain", padding: "10px 12px", borderRadius: "8px", background: "#fff", color: "#14171f",
      font: "12px/1.4 system-ui, sans-serif", textAlign: "left", boxShadow: "0 4px 18px rgba(0,0,0,.35)" });
    box.setAttribute("role", "region");
    box.setAttribute("aria-label", "framemark details");
    const title = this.el("div", { fontWeight: "650", fontSize: "13px", overflowWrap: "anywhere" });
    const lines = this.el("div", {}), rows = this.el("ul", { listStyle: "none", margin: "8px 0 0", padding: "0" });
    const button = this.el("button", { font: "600 12px/1.3 system-ui, sans-serif", margin: "6px 0 0", padding: "6px 10px", border: "0",
      borderRadius: "6px", background: "#3b4fd8", color: "#fff", cursor: "pointer" }, PANEL_BUTTON);
    button.type = "button";
    this.keep(button, () => this.open());
    this.keep(box, null);
    box.append(title, lines, rows, this.el("p", { margin: "0", padding: "8px 0 0", borderTop: "1px solid #e3e6ec", color: MUTED }, PANEL_NOTE), button);
    const link = this.el("div", { position: "fixed", height: `${LINE}px`, display: "none", pointerEvents: "none" });
    link.setAttribute("aria-hidden", "true");
    this.panel = { box, title, lines, rows, link, now: null };
    this.root.append(box, link);
    this.draw();
    this.place();                          // collapses it again if there's no room
    if (!this.panel) return false;
    addEventListener("keydown", this.onKey, { capture: true });
    addEventListener("pointerdown", this.onPointer, { capture: true });
    return true;
  }

  collapse({ focus = false } = {}) {
    if (!this.panel) return;
    this.panel.box.style.display = "none";
    this.panel.box.remove();
    this.panel.link.remove();
    this.panel = this.side = null;
    removeEventListener("keydown", this.onKey, { capture: true });
    removeEventListener("pointerdown", this.onPointer, { capture: true });
    this.draw();
    if (focus) this.pill?.focus();
  }

  toggle() {
    if (this.panel) this.collapse();
    else if (!this.expand()) this.open();
  }

  /** The viewer's own clicks on `e` run `act`. The page's shortcuts mustn't act on them, nor on
   * keys pressed here (Space pauses on YouTube). */
  keep(e, act) {
    e.addEventListener("click", (ev) => { ev.stopPropagation(); if (ev.isTrusted) act?.(); });
    for (const type of ["keydown", "keypress", "keyup"]) e.addEventListener(type, (ev) => ev.stopPropagation());
  }

  async open() {
    let reply = null;
    try {
      reply = await this.onOpen?.();
    } catch {
      // the service worker or the extension is gone (an update): point to the toolbar
    }
    if (reply?.ok || !this.host) return;
    const hint = this.hinting = {};
    this.draw();
    this.place();
    this.later(() => {
      if (this.hinting !== hint) return;
      this.hinting = 0;
      this.draw();
      this.place();
    }, HINT_MS);
  }

  build() {
    const host = this.doc.createElement("framemark-badge");
    const root = host.attachShadow({ mode: "closed" });
    const pill = this.doc.createElement("button");
    pill.type = "button";
    this.keep(pill, () => this.toggle());
    this.label = this.el("span", { minWidth: "0", overflow: "hidden", textOverflow: "ellipsis" });
    this.caret = this.el("span", { flex: "none" });
    this.caret.setAttribute("aria-hidden", "true");
    pill.append(this.label, this.caret);
    Object.assign(pill.style, {
      display: "inline-flex", gap: "6px", maxWidth: "min(420px, 80vw)", whiteSpace: "nowrap", font: "600 12px/1.3 system-ui, sans-serif", color: "#fff",
      margin: "0", border: "0", textAlign: "left", padding: "4px 8px", borderRadius: "6px 6px 0 0", boxShadow: "0 1px 3px rgba(0,0,0,.4)",
      cursor: "pointer",
    });
    this.pill = pill;
    this.root = root;
    root.append(pill);
    host.style.all = "initial";             // no page CSS reaches the host either
    Object.assign(host.style, { position: "fixed", zIndex: "2147483647", top: "0", left: "0", display: "none" });
    (this.doc.body ?? this.doc.documentElement).append(host);
    this.host = host;
    this.ro = new ResizeObserver(this.schedule);
    this.ro.observe(this.video);
    addEventListener("scroll", this.schedule, { capture: true, passive: true });
    addEventListener("resize", this.schedule, { passive: true });
  }

  /** Follow the video, outside its picture; hide when it's gone, too small, off screen, or
   * when there's no room above or below it. */
  place() {
    if (!this.host) return;
    if (!this.video.isConnected) {
      this.host.style.display = "none";
      this.collapse();
      return;
    }
    // Measure the badge while it's laid out but invisible, then place it.
    Object.assign(this.host.style, { display: "block", visibility: "hidden" });
    const p = this.pill.getBoundingClientRect();
    const picture = pictureOf(this.video), view = { width: innerWidth, height: innerHeight };
    const at = badgePosition(picture, { width: p.width, height: p.height }, view);
    if (!at) {
      Object.assign(this.host.style, { display: "none", visibility: "visible" });
      this.collapse();
      return;
    }
    this.placePanel(picture, { ...at, width: p.width, height: p.height }, view);
    this.pill.style.borderRadius = at.side === "above" ? "6px 6px 0 0" : "0 0 6px 6px";
    Object.assign(this.host.style, { top: `${Math.round(at.top)}px`, left: `${Math.round(at.left)}px`,
      visibility: "visible" });
  }

  placePanel(picture, badge, view) {
    if (!this.panel) return;
    const { box, link } = this.panel, scrolled = box.scrollTop;
    box.style.maxHeight = "none";
    const size = box.getBoundingClientRect();
    const avoid = this.others().filter((v) => v !== this.video).map(pictureOf);
    const at = panelPosition(picture, badge, { width: size.width, height: Math.ceil(size.height) }, view, { avoid, prefer: this.side });
    if (!at) { this.collapse(); return; }
    this.side = at.side;
    Object.assign(box.style, { top: `${Math.round(at.top)}px`, left: `${Math.round(at.left)}px`, maxHeight: `${Math.floor(at.maxHeight)}px` });
    box.scrollTop = scrolled;
    const line = panelLink(badge, at, size.width), px = (n) => `${Math.round(n)}px`;
    Object.assign(link.style, line ? { display: "block", left: px(line.left), top: px(line.top), width: px(line.width) } : { display: "none" });
  }

  clear() {
    if (!this.host) return;
    this.collapse();
    this.ro?.disconnect();
    removeEventListener("scroll", this.schedule, { capture: true });
    removeEventListener("resize", this.schedule);
    this.host.remove();
    this.host = null;
    this.pill = null;
    this.hinting = 0;
  }
}
