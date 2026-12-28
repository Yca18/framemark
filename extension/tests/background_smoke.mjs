// Loads background.js under a stub `chrome`, to check that the service worker's module graph
// resolves and that it answers messages, refuses ones from elsewhere, keeps its mirror in
// chrome.storage, and registers the badge script only for sites the user granted. Used by
// tests/test_extension_ui.py.

const listeners = [], removedListeners = [], addedListeners = [];
const storage = new Map();
const granted = new Set();
const calls = [];
let registered = [];
const scriptResults = [];          // queued results for executeScript calls with a func
const sent = [];
const marks = [];                  // toolbar icon calls (lib/toolbar.mjs)
const tabListeners = [];
const session = new Map();         // chrome.storage.session: what the popup shows for each tab
const popup = { calls: [], fail: [] };
globalThis.chrome = {
  action: {
    setBadgeText: async (o) => { marks.push(["text", o.tabId, o.text]); },
    setBadgeBackgroundColor: async (o) => { marks.push(["color", o.tabId, o.color]); },
    setTitle: async (o) => { marks.push(["title", o.tabId, o.title]); },
    openPopup: async (o) => { popup.calls.push(["open", o]); if (popup.fail.length) throw new Error(popup.fail.shift()); },
  },
  windows: { update: async (id, o) => { popup.calls.push(["focus", id, o]); } },
  tabs: { onUpdated: { addListener: (f) => tabListeners.push(f) } },
  runtime: {
    id: "self",
    onMessage: { addListener: (f) => listeners.push(f) },
    onStartup: { addListener: () => {} },
    onInstalled: { addListener: () => {} },
    getURL: (p) => `chrome-extension://self/${p}`,
    sendMessage: async (msg) => { sent.push(msg); return msg.type === "check-screen" ? { kind: "protected" } : null; },
  },
  storage: { local: { get: async (k) => ({ [k]: storage.get(k) }), set: async (o) => { for (const [k, v] of Object.entries(o)) storage.set(k, v); } },
    session: { get: async (k) => ({ [k]: structuredClone(session.get(k)) }), set: async (o) => { for (const [k, v] of Object.entries(o)) session.set(k, structuredClone(v)); } } },
  scripting: {
    executeScript: async (call) => {
      calls.push(["inject", call.target?.tabId, call.files ?? null]);
      if (call.target?.tabId === 666) throw new Error("Cannot access contents of the page");
      return [{ result: call.func && scriptResults.length ? scriptResults.shift() : { kind: "protected" } }];
    },
    getRegisteredContentScripts: async () => registered.map((s) => ({ ...s })),
    registerContentScripts: async (list) => {
      // As Chrome does: a second script with the same id is an error.
      for (const sc of list) if (registered.some((r) => r.id === sc.id)) throw new Error(`Duplicate script ID '${sc.id}'`);
      calls.push(["register", list]); registered.push(...list);
    },
    unregisterContentScripts: async ({ ids }) => { calls.push(["unregister", ids]); registered = registered.filter((s) => !ids.includes(s.id)); },
  },
  permissions: {
    contains: async ({ origins }) => origins.every((o) => granted.has(o)),
    remove: async ({ origins }) => { calls.push(["remove", origins]); origins.forEach((o) => granted.delete(o)); return true; },
    onRemoved: { addListener: (f) => removedListeners.push(f) },
    onAdded: { addListener: (f) => addedListeners.push(f) },
  },
  offscreen: {
    hasDocument: async () => calls.some((c) => c[0] === "offscreen"),
    createDocument: async (o) => { calls.push(["offscreen", o.reasons]); },
  },
};
const realFetch = globalThis.fetch;
globalThis.fetch = async (url, init) => {
  if (String(url).startsWith("chrome-extension://self/")) return new Response(new Uint8Array([0, 97, 115, 109]));
  if (String(url).startsWith("https://registry.framemark.io/")) throw new TypeError("offline in tests");
  return realFetch(url, init);
};
await import("../background.js");

const POPUP = { id: "self", url: "chrome-extension://self/popup.html" };
const PAGE = { id: "self", url: "https://www.youtube.com/watch?v=x", tab: { id: 3 } };
const ask = (msg, sender = POPUP) => new Promise((resolve) => {
  const handled = listeners[0]({ target: "background", ...msg }, sender, resolve);
  if (!handled) resolve("ignored");
});
const SITE = "https://www.youtube.com/*";
const out = {
  listeners: listeners.length,
  status: await ask({ type: "status" }),
  foreign: await ask({ type: "status" }, { id: "someone-else" }),
  // The manual check and screen capture are gone: no such messages, from anyone.
  removedCheckTab: await ask({ type: "check-tab", tabId: 1 }),
  removedScreen: await ask({ type: "check-screen", tabId: 1 }),
  // A page (through the content script) may only ask for the WASM and a check of its frames.
  pageHostSet: await ask({ type: "host-set", host: "www.youtube.com", on: true }, PAGE),
  pageEveryOn: await ask({ type: "every-on" }, PAGE),
  pageWasm: typeof (await ask({ type: "wasm" }, PAGE)),
  pageFrames: await ask({ type: "check-frames", frames: [] }, PAGE),
  pageTooMany: await ask({ type: "check-frames", frames: new Array(5000).fill({}) }, PAGE),
  noFrameTab: await ask({ type: "check-frames", frames: [] }, { id: "self", url: "https://www.youtube.com/" }),
  hostUngranted: await ask({ type: "host-set", host: "www.youtube.com", on: true }),
  hostBad: await ask({ type: "host-set", host: "https://evil/", on: true }),
};
out.callsBefore = calls.filter((c) => c[0] !== "offscreen").length;
// Continuous checking (design-20): a later stretch needs a session the page started; only a
// page can send one; the prewarm sends nothing about a video and never fails the page.
out.moreNoSession = await ask({ type: "check-more", session: "0123abcd-0000", tag: 1, frames: [] }, PAGE);
out.moreFromPopup = await ask({ type: "check-more", session: "0123abcd-0000", tag: 1, frames: [] });
out.moreTooMany = (await ask({ type: "check-more", session: "x", tag: 1, frames: new Array(5000).fill({}) }, PAGE)).title;
out.warm = await ask({ type: "warm" }, PAGE);
out.tabVerdict = await ask({ type: "tab-verdict", tabId: 3 });
// What the badge script saw, for the popup: unsigned, then checking (outranks it), refused
// states, and only for the page's own tab; cleared with the mark.
out.stateUnsigned = await ask({ type: "page-state", state: "unsigned" }, PAGE);
out.statusUnsigned = await ask({ type: "tab-status", tabId: 3 });
await ask({ type: "page-state", state: "checking" }, PAGE);
await ask({ type: "page-state", state: "unsigned" }, PAGE);
out.statusChecking = await ask({ type: "tab-status", tabId: 3 });
out.stateBad = await ask({ type: "page-state", state: "green" }, PAGE);
out.stateFromPopup = await ask({ type: "page-state", state: "unsigned" });
out.statusFromPage = await ask({ type: "tab-status", tabId: 3 }, PAGE);
out.tabVerdictFromPage = await ask({ type: "tab-verdict", tabId: 3 }, PAGE);
// A click on a badge opens the popup on that video: only for a video this tab reported, only from
// the tab the viewer is looking at, and only through the content script.
const VIDEO = "0123abcd-1111", OTHER = "0123abcd-2222";
const TAB = { id: "self", url: PAGE.url, frameId: 0, tab: { id: 8, active: true, windowId: 21 } };
await ask({ type: "page-state", state: "checking", session: VIDEO }, TAB);
await ask({ type: "page-state", state: "checking", session: OTHER }, TAB);
const show = async (sess, sender = TAB) => { popup.calls.length = 0; return { reply: await ask({ type: "show-details", session: sess }, sender), calls: popup.calls.splice(0) }; };
out.showUnknown = await show("0123abcd-9999");
out.showBad = await show({ evil: 1 });
out.showOtherTab = await show(VIDEO, { ...TAB, tab: { ...TAB.tab, id: 9 } });
out.showBackground = await show(VIDEO, { ...TAB, tab: { ...TAB.tab, active: false } });
out.showFrame = await show(VIDEO, { ...TAB, frameId: 4 });
out.showFromPopup = await ask({ type: "show-details", session: VIDEO });
out.showForeign = await ask({ type: "show-details", session: VIDEO }, { ...TAB, id: "someone-else" });
out.show = await show(VIDEO);
out.showStatus = await ask({ type: "tab-status", tabId: 8, opening: true });
popup.fail = ["Cannot show popup for an inactive window."];
out.showInactive = await show(VIDEO);
popup.fail = ["no", "no"];
out.showFails = await show(VIDEO);
// The toolbar mark: a page may clear its own tab's mark, and navigating clears it too.
marks.length = 0;
out.clearMark = await ask({ type: "clear-mark" }, PAGE);
out.clearMarkCalls = marks.splice(0);
out.statusAfterClear = await ask({ type: "tab-status", tabId: 3 });
out.popupClearMark = await ask({ type: "clear-mark" });
out.tabListeners = tabListeners.length;
for (const f of tabListeners) f(5, { url: "https://www.youtube.com/watch?v=other" });
for (const f of tabListeners) f(6, { title: "renamed" });
await new Promise((r) => setTimeout(r, 0));
out.navigateCalls = marks.splice(0);
// One site, without "every site": registered once its origin is granted; off removes both.
granted.add(SITE);
out.hostOn = await ask({ type: "host-set", host: "www.youtube.com", on: true });
out.hostState = await ask({ type: "host-state", host: "www.youtube.com" });
out.registered = registered.map((s) => ({ id: s.id, matches: s.matches, js: s.js, allFrames: s.allFrames ?? false }));
out.hostOnAgain = await ask({ type: "host-set", host: "www.youtube.com", on: true });
out.hostScripts = registered.filter((s) => s.id === "watch-h-www.youtube.com").length;     // idempotent
// Revoked in Chrome's settings: the script goes too.
granted.delete(SITE);
for (const f of removedListeners) await f({ origins: [SITE] });
out.afterRevoke = registered.map((s) => s.id);
granted.add(SITE);
await ask({ type: "host-set", host: "www.youtube.com", on: true });
out.hostOff = await ask({ type: "host-set", host: "www.youtube.com", on: false });
out.afterHostOff = { registered: registered.map((s) => s.id), granted: [...granted] };
// "Every site" (design-20 D6): only with the all-sites permission; a site switched off goes to
// excludeMatches; switching every site off removes script and permission.
out.everyUngranted = await ask({ type: "every-on" });
granted.add("https://*/*");
out.everyOn = await ask({ type: "every-on" });
out.everyReg = registered.filter((s) => s.id === "watch-all").map((s) => ({ matches: s.matches, exclude: s.excludeMatches ?? null }));
out.off = await ask({ type: "host-set", host: "www.example.com", on: false });
out.stateOff = await ask({ type: "host-state", host: "www.example.com" });
out.stateOther = await ask({ type: "host-state", host: "www.other.com" });
out.everyRegAfterOff = registered.filter((s) => s.id === "watch-all").map((s) => s.excludeMatches ?? null);
out.on = await ask({ type: "host-set", host: "www.example.com", on: true });
out.everyRegAfterOn = registered.filter((s) => s.id === "watch-all").map((s) => s.excludeMatches ?? null);
out.everyOff = await ask({ type: "every-off" });
out.afterEveryOff = { registered: registered.map((s) => s.id), granted: [...granted] };
// The popup closed by Chrome's prompt: the request it recorded is finished when the permission
// arrives. A grant nobody asked for (a pasted link's site) turns nothing on.
const grant = async (origin) => {
  granted.add(origin);
  for (const f of addedListeners) f({ origins: [origin] });
  await new Promise((r) => setTimeout(r, 10));
};
out.wantEvery = await ask({ type: "want-on", every: true, tabId: 42 });
out.wantFromPage = await ask({ type: "want-on", every: true }, PAGE);
await grant("https://*/*");
out.afterGrantEvery = registered.filter((s) => s.id === "watch-all").length;
out.injectedAfterGrant = calls.filter((c) => c[0] === "inject").map((c) => [c[1], c[2]]);
out.startTab = await ask({ type: "start-tab", tabId: 7 });
out.startRefused = await ask({ type: "start-tab", tabId: 666 });
out.startFromPage = await ask({ type: "start-tab", tabId: 7 }, PAGE);
await ask({ type: "every-off" });
await grant("https://videos.example.org/*");                       // no request recorded: nothing
out.afterUnaskedGrant = registered.map((s) => s.id);
granted.delete("https://videos.example.org/*");
out.wantHost = await ask({ type: "want-on", host: "www.example.com" });
out.wantBad = await ask({ type: "want-on", host: "https://evil/" });
await grant("https://www.other.com/*");                            // a different site: not this one
out.afterOtherGrant = registered.map((s) => s.id);
await grant("https://www.example.com/*");
out.afterGrantHost = registered.map((s) => s.id);
// The popup stays open and finishes too, at the same moment: one script, no error.
await ask({ type: "host-set", host: "www.example.com", on: false });
granted.delete("https://www.example.com/*");
await ask({ type: "want-on", host: "www.example.com" });
granted.add("https://www.example.com/*");
const both = await Promise.all([
  ask({ type: "host-set", host: "www.example.com", on: true }),
  (async () => { for (const f of addedListeners) f({ origins: ["https://www.example.com/*"] }); })(),
]);
await new Promise((r) => setTimeout(r, 10));
out.raceReply = both[0];
out.raceScripts = registered.filter((s) => s.id === "watch-h-www.example.com").length;
process.stdout.write(JSON.stringify(out));
