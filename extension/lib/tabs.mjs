// What the popup can show for each tab (docs/extension.md "Details"): one record per checked
// video, so a click on a badge opens that video's details and not whichever was checked last.
//
// Kept in chrome.storage.session as well as in memory. Chrome stops the service worker after 30 s
// idle, which a paused video is, and the badge is still on the page to be clicked. That storage
// is memory only, cleared with the browser, and closed to content scripts (Chrome's default).

const MAX_VIDEOS = 8;                   // a feed (TikTok) shows hundreds: keep the latest few
const PICK_TTL_MS = 60 * 1000;          // a click whose popup didn't open: the toolbar button within a minute

const fresh = () => ({ videos: [], current: null, seen: null, pick: null });

export class TabRecords {
  /** `store`: { get(key) -> value | undefined, set(key, value) }. */
  constructor(store) {
    this.store = store;
    this.tabs = new Map();              // tabId -> { videos: [[id, record]], current, seen, pick: { id, at } }
  }

  async load() {
    const saved = await this.store.get("tabs");
    for (const [id, tab] of Array.isArray(saved) ? saved : []) if (!this.tabs.has(id)) this.tabs.set(id, tab);
  }

  _tab(tabId) {
    let t = this.tabs.get(tabId);
    if (!t) this.tabs.set(tabId, t = fresh());
    return t;
  }

  _save() { return Promise.resolve(this.store.set("tabs", [...this.tabs])).catch(() => {}); }

  _set(t, id, record) {
    const at = t.videos.findIndex(([k]) => k === id);
    if (at >= 0) t.videos[at][1] = record;
    else t.videos.push([id, record]);
    while (t.videos.length > MAX_VIDEOS) t.videos.shift();
  }

  /** A tag was read on a video (`id`, if the page named it): a verdict is on its way. */
  checking(tabId, id = null) {
    const t = this._tab(tabId);
    t.seen = "checking";
    if (id !== null) this._set(t, id, { verdict: null, details: null });
    return this._save();
  }

  /** A playing video showed no tag. "checking" outranks it: another video carries one. */
  unsigned(tabId) {
    const t = this._tab(tabId);
    if (t.seen !== "checking") t.seen = "unsigned";
    return this._save();
  }

  /** A video's verdict and its breakdown: now the tab's latest. */
  put(tabId, id, { verdict, details }) {
    const t = this._tab(tabId);
    this._set(t, id, { verdict, details });
    t.current = id;
    return this._save();
  }

  /** The tab has no current verdict (its mark is gone); `id`: that video's record is dropped. */
  clear(tabId, id = null) {
    const t = this.tabs.get(tabId);
    if (!t) return Promise.resolve();
    if (id !== null) t.videos = t.videos.filter(([k]) => k !== id);
    t.current = t.seen = null;
    return this._save();
  }

  /** The tab navigated or closed. */
  drop(tabId) {
    return this.tabs.delete(tabId) ? this._save() : Promise.resolve();
  }

  /** The viewer clicked the badge of video `id`: the next popup shows it. False if this tab has no
   * such video. */
  async pick(tabId, id, now = Date.now()) {
    const t = this.tabs.get(tabId);
    if (!t || !t.videos.some(([k]) => k === id)) return false;
    t.pick = { id, at: now };
    await this._save();
    return true;
  }

  /** What a popup that just opened shows: the video that was clicked (the click counts once), else
   * the latest one checked, as the toolbar mark does. */
  open(tabId, now = Date.now()) {
    const t = this.tabs.get(tabId);
    const pick = t?.pick;
    if (pick) {
      t.pick = null;
      this._save();
    }
    return this.status(tabId, pick && now - pick.at < PICK_TTL_MS ? pick.id : null);
  }

  /** For an open popup: the clicked video `id` while the tab still has it, else the latest. */
  status(tabId, id = null) {
    const t = this.tabs.get(tabId) ?? fresh();
    const find = (k) => t.videos.find(([v]) => v === k)?.[1] ?? null;
    const clicked = id !== null && find(id) !== null;
    const r = clicked ? find(id) : t.current === null ? null : find(t.current);
    return { verdict: r?.verdict ?? null, details: r?.details ?? null, video: clicked ? id : null, clicked,
      seen: clicked && !r.verdict ? "checking" : t.seen, several: t.videos.filter(([, v]) => v.verdict).length > 1 };
  }
}
