// What the in-page badge says (docs/extension.md "Badges"). Only checked verdicts get a badge:
// green, amber or red. Grey ("no signature", "can't check") draws nothing, so unsigned videos
// look the way they always did. The badge is a pointer to the popup, not the verdict itself:
// the page controls everything around it and could draw a fake one, so its tooltip sends the
// viewer to the toolbar button, which the page can't touch.
//
// The badge is never drawn on the picture. A "Signed by" label inside the frame is something
// anyone can burn into an unsigned video, so the rule viewers can learn is simple: framemark's
// verdict sits outside the video (a tab on its top or bottom edge, and the toolbar icon), and
// anything inside the picture is part of the video.

export const MAX_TEXT = 60;
export const POPUP_HINT = "Click the framemark button for the full check. framemark never draws inside the video.";
const LEVELS = ["green", "amber", "red"];

/** The badge while a signed video's first verdict is on its way (design-20 D1): its tag was read,
 * so it carries a framemark signature, but nothing has been checked yet. */
export function checkingView() {
  return { level: "checking", text: "checking…",
    detail: "This video carries a framemark signature. Checking it now.\n" + POPUP_HINT };
}

/** verdict.verdict() output -> { level, text, detail } or null (draw nothing). */
export function badgeView(v) {
  if (!v || !LEVELS.includes(v.level) || typeof v.title !== "string") return null;
  const text = v.title.length > MAX_TEXT ? v.title.slice(0, MAX_TEXT - 1).trimEnd() + "…" : v.title;
  const lines = Array.isArray(v.lines) ? v.lines.filter((s) => typeof s === "string") : [];
  return { level: v.level, text, detail: [...lines, POPUP_HINT].join("\n") };
}

const COLORS = { green: "#1a7f37", amber: "#a36200", red: "#c62828", checking: "#5d6475" };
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

/**
 * The badge drawn as a tab on a video's top edge (or bottom edge), outside the picture
 * (badgePosition). It lives in a closed shadow root on its own
 * host element (outside the player, which sites rebuild freely), styled through CSSOM only so
 * no page CSP stops it, and filled with textContent only: titles carry signer-chosen names.
 */
export class Badge {
  constructor(video, doc = document) {
    this.video = video;
    this.doc = doc;
    this.host = null;
    this.pill = null;
    this.frame = 0;
    this.place = this.place.bind(this);
    this.schedule = () => { this.frame ||= requestAnimationFrame(() => { this.frame = 0; this.place(); }); };
  }

  show(view) {
    this.clear();
    if (!view) return;
    const host = this.doc.createElement("framemark-badge");
    const root = host.attachShadow({ mode: "closed" });
    const pill = this.doc.createElement("span");
    pill.textContent = `framemark · ${view.text}`;
    pill.title = view.detail;
    Object.assign(pill.style, {
      display: "inline-block", maxWidth: "min(420px, 80vw)", overflow: "hidden", textOverflow: "ellipsis",
      whiteSpace: "nowrap", font: "600 12px/1.3 system-ui, sans-serif", color: "#fff",
      background: COLORS[view.level], padding: "4px 8px", borderRadius: "6px 6px 0 0", boxShadow: "0 1px 3px rgba(0,0,0,.4)",
      cursor: "help",
    });
    this.pill = pill;
    root.append(pill);
    host.style.all = "initial";             // no page CSS reaches the host either
    Object.assign(host.style, { position: "fixed", zIndex: "2147483647", top: "0", left: "0", display: "none" });
    (this.doc.body ?? this.doc.documentElement).append(host);
    this.host = host;
    this.ro = new ResizeObserver(this.schedule);
    this.ro.observe(this.video);
    addEventListener("scroll", this.schedule, { capture: true, passive: true });
    addEventListener("resize", this.schedule, { passive: true });
    this.place();
  }

  /** Follow the video, outside its picture; hide when it's gone, too small, off screen, or
   * when there's no room above or below it. */
  place() {
    if (!this.host) return;
    if (!this.video.isConnected) {
      this.host.style.display = "none";
      return;
    }
    // Measure the badge while it's laid out but invisible, then place it.
    Object.assign(this.host.style, { display: "block", visibility: "hidden" });
    const p = this.pill.getBoundingClientRect();
    const fit = getComputedStyle(this.video).objectFit || "contain";
    const picture = pictureRect(this.video.getBoundingClientRect(), this.video.videoWidth, this.video.videoHeight, fit);
    const at = badgePosition(picture, { width: p.width, height: p.height }, { width: innerWidth, height: innerHeight });
    if (!at) {
      Object.assign(this.host.style, { display: "none", visibility: "visible" });
      return;
    }
    this.pill.style.borderRadius = at.side === "above" ? "6px 6px 0 0" : "0 0 6px 6px";
    Object.assign(this.host.style, { top: `${Math.round(at.top)}px`, left: `${Math.round(at.left)}px`,
      visibility: "visible" });
  }

  clear() {
    if (!this.host) return;
    this.ro?.disconnect();
    removeEventListener("scroll", this.schedule, { capture: true });
    removeEventListener("resize", this.schedule);
    this.host.remove();
    this.host = null;
    this.pill = null;
  }
}
