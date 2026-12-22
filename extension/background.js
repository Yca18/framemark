// The service worker: keeps the registry log mirror, runs checks the popup (or the badge script
// on a site the user opted into) asks for, and returns verdicts. No telemetry: the only network
// requests are to the registry (the log, and the manifest list for a video's 16-bit tag) and to
// a video URL the user pasted.

import * as C from "./lib/constants.mjs";
import { b64 } from "./lib/crypto.mjs";
import { addSound, checkFramesSession, continueSession, mediaOf, soundPlan } from "./lib/check.mjs";
import { fetchPaged, lookupChars } from "./lib/buckets.mjs";
import { markTab } from "./lib/toolbar.mjs";
import { loadVerifier } from "./lib/verifier.mjs";
import { EVERY_SITE } from "./lib/sites.mjs";
import { LogMirror, SyncError } from "./lib/sync.mjs";
import { MAX_FRAMES } from "./lib/watch.mjs";
import { verdict } from "./lib/verdict.mjs";
import { fallbackFetch } from "./lib/fallback.mjs";

const REGISTRY = C.SHIPPED_REGISTRY;
const MIRROR = C.SHIPPED_MIRROR;        // read only when the registry doesn't answer (#26)
const SYNC_EVERY_S = 3600;
const MAX_RESPONSE = 64 * 1024 * 1024;

// Manifest buckets (#26) are the same for every video in a session: keep them a few minutes, so
// the first verdict and its prewarm (design-20 D5) don't download the store twice.
const BUCKET_TTL_MS = 5 * 60 * 1000;
const bucketCache = new Map();          // path -> { at, value }

async function fetchJson(path) {
  if (path.startsWith("/v1/manifest-buckets/")) {
    const hit = bucketCache.get(path);
    if (hit && Date.now() - hit.at < BUCKET_TTL_MS) return hit.value;
    const value = await fetchJsonUncached(path);
    if (value[0] === 200) {
      if (bucketCache.size > 256) bucketCache.clear();
      bucketCache.set(path, { at: Date.now(), value });
    }
    return value;
  }
  return fetchJsonUncached(path);
}

const fetchJsonUncached = fallbackFetch({ registry: REGISTRY, mirror: MIRROR, get: getJson });

async function getJson(url) {
  const r = await fetch(url, { headers: { Accept: "application/json" }, credentials: "omit",
    referrerPolicy: "no-referrer", cache: "no-store" });
  if (!r.ok) return [r.status, null];
  const text = await r.text();
  if (text.length > MAX_RESPONSE) return [413, null];
  try {
    return [r.status, JSON.parse(text)];
  } catch {
    return [r.status, null];
  }
}

const store = {
  get: async (k) => (await chrome.storage.local.get(k))[k],
  set: async (k, v) => chrome.storage.local.set({ [k]: v }),
};

let mirrorPromise = null;
function mirror() {
  mirrorPromise ??= (async () => {
    const m = new LogMirror({ logKeyB64: C.SHIPPED_LOG_KEY, fetchJson, store });
    await m.load();
    return m;
  })();
  return mirrorPromise;
}

/** Sync if the copy is over an hour old. A registry that can't be reached leaves the old copy
 * (statuses turn log_stale after 24 h); one that serves something that doesn't verify is
 * refused and reported. */
async function freshMirror() {
  const m = await mirror();
  let warning = null;
  if (m.logAge() > SYNC_EVERY_S) {
    try {
      await m.sync();
    } catch (e) {
      warning = e instanceof SyncError
        ? `The registry served data that doesn't verify (${e.message}); using the last good copy.`
        : "Couldn't reach the registry; using the last copy.";
    }
  }
  return { m, warning };
}

let wasmB64 = null;
async function wasm() {
  wasmB64 ??= b64(new Uint8Array(await (await fetch(chrome.runtime.getURL("lib/verifier.wasm"))).arrayBuffer()));
  return wasmB64;
}

// The WASM core, here only to hash crop-strip windows (format 4's crop search).
let corePromise = null;
const core = () => (corePromise ??= loadVerifier(fetch(chrome.runtime.getURL("lib/verifier.wasm"))));

/** userStarted: the user asked for this check (popup), so a video with no tag may be looked up
 * in the registry's frame index; frames a page sent (the badge) never are (docs §4.16). */
async function verdictFor(result, opts = {}) {
  return (await sessionFor(result, opts)).verdict;
}

/** verdictFor, plus the session later frames of the same video are checked against. */
async function sessionFor(result, { screen = false, userStarted = false } = {}) {
  if (result.kind !== "frames") return { verdict: verdict(result), session: null };
  const { m, warning } = await freshMirror();
  const out = await checkFramesSession(result.frames, { mirror: m, fetchJson, embedded: result.embedded ?? null,
    screen, media: mediaOf(result.media), verifier: core, frameLookup: userStarted, tagReads: result.tagReads ?? [] });
  if (warning) out.verdict.lines.push(warning);
  return out;
}

/** design-20 D5: bring the log copy up to date and fetch the manifest bucket before any video
 * needs them, so the first verdict isn't held up by downloads. Sends nothing about a video. */
let warming = null, warmedAt = 0;
function warm() {
  if (warming && Date.now() - warmedAt < BUCKET_TTL_MS) return warming;   // pages on one tab share it
  warmedAt = Date.now();
  warming = (async () => {
    try {
      const { m } = await freshMirror();
      if (lookupChars(Number.isInteger(m.anchorSeals) && m.size > 0 ? m.anchorSeals : null) === 0) {
        await fetchPaged(fetchJson, "/v1/manifest-buckets/all", [], "manifests", 4096);
      }
    } catch {
      // the first check will try again
    }
    return { ok: true };
  })();
  return warming;
}

/** Put a tab's verdict on the toolbar icon (lib/toolbar.mjs), and pass it on. The popup reads
 * the latest one back (design-20 D7). */
const latest = new Map();               // tabId -> the tab's latest verdict
// What the badge script saw on a tab without a verdict yet: "checking" (a tag was read) or
// "unsigned" (a playing video showed no tag). Shown in the popup only; never sent anywhere.
const seen = new Map();                 // tabId -> "checking" | "unsigned"
const PAGE_STATES = ["checking", "unsigned"];
async function marked(tabId, v) {
  if (v && ["green", "amber", "red"].includes(v.level)) latest.set(tabId, v);
  else latest.delete(tabId);
  await markTab(chrome.action, tabId, v);
  return v;
}

// A tab's mark is about what it showed: clear it when the tab navigates (including a page
// changing its URL in place, as YouTube does between videos).
chrome.tabs?.onUpdated?.addListener((tabId, change) => {
  if (change.url || change.status === "loading") {
    markTab(chrome.action, tabId, null);
    latest.delete(tabId);
    seen.delete(tabId);
    sessions.delete(tabId);
  }
});
chrome.tabs?.onRemoved?.addListener((tabId) => {
  latest.delete(tabId);
  seen.delete(tabId);
  sessions.delete(tabId);
});

/** The badge script's report for its tab. "checking" outranks "unsigned" (another video on
 * the page carries a tag); a verdict outranks both, until the page clears it. */
function pageState(tabId, state) {
  if (!PAGE_STATES.includes(state)) return { ok: false };
  if (state === "unsigned" && seen.get(tabId) === "checking") return { ok: true };
  seen.set(tabId, state);
  return { ok: true };
}

/** For the popup: the tab's verdict, else what the badge script saw. */
function tabStatus(tabId) {
  return { verdict: latest.get(tabId) ?? null, seen: seen.get(tabId) ?? null };
}

async function ensureOffscreen() {
  if (await chrome.offscreen.hasDocument?.()) return;
  await chrome.offscreen.createDocument({ url: "offscreen.html", reasons: ["BLOBS"],
    justification: "Decode a video file the user chose, to check its frames." });
}

async function checkUrl(url) {
  await ensureOffscreen();
  const result = await chrome.runtime.sendMessage({ target: "offscreen", type: "check-url", url, seconds: 10 });
  return verdictFor(result ?? { kind: "error", message: "The checker didn't answer." }, { userStarted: true });
}

// -- the in-page badge (docs/extension.md "Badges") ------------------------------------------
//
// Where the badge script runs is the user's choice, from the popup: on every https site (the
// optional https://*/* permission, with an off list), or on single sites (that site's origin).
// Chrome's own prompt grants the permission; the script is registered only once it's granted,
// and switching off removes both.

const EVERY_ID = "watch-all";
const HOST = /^[a-z0-9.-]{1,253}$/;
const hostScriptId = (host) => `watch-h-${host}`;
const originOf = (host) => `https://${host}/*`;
const LEGACY_IDS = ["watch-youtube", "watch-tiktok", "watch-instagram"];   // 0.1's per-site switches

// Registration changes run one at a time: the popup and the service worker can both finish the
// same request (design: Chrome may or may not close the popup for its prompt).
let regQueue = Promise.resolve();
function serial(fn) {
  const run = regQueue.then(fn, fn);
  regQueue = run.catch(() => {});
  return run;
}

async function registeredIds() {
  return new Set((await chrome.scripting.getRegisteredContentScripts()).map((s) => s.id));
}

async function register(id, matches, excludeMatches = []) {
  if ((await registeredIds()).has(id)) await chrome.scripting.unregisterContentScripts({ ids: [id] });
  await chrome.scripting.registerContentScripts([{ id, matches, js: ["watch.js"], runAt: "document_idle",
    persistAcrossSessions: true, ...(excludeMatches.length ? { excludeMatches } : {}) }]);
}

/** The per-site off list for "every site": hosts, kept on this computer only. */
async function offHosts() {
  const list = await store.get("offSites");
  return Array.isArray(list) ? list.filter((h) => typeof h === "string" && HOST.test(h)) : [];
}

async function everyOn() {
  if (!(await chrome.permissions.contains({ origins: [EVERY_SITE.origins[0]] }))) {
    return { ok: false, error: "permission not granted" };
  }
  await register(EVERY_ID, [...EVERY_SITE.origins], (await offHosts()).map(originOf));
  return { ok: true };
}

async function everyOff() {
  if ((await registeredIds()).has(EVERY_ID)) await chrome.scripting.unregisterContentScripts({ ids: [EVERY_ID] });
  await chrome.permissions.remove({ origins: [...EVERY_SITE.origins] });
  return { ok: true };
}

/** Switch the badge on or off for one site. With every site on, that's the off list; without,
 * it's a script for that site alone (on only once the user granted its origin). */
async function setHost(host, on) {
  if (typeof host !== "string" || !HOST.test(host)) return { ok: false, error: "not a host" };
  const ids = await registeredIds();
  if (ids.has(EVERY_ID)) {
    const list = new Set(await offHosts());
    if (on) list.delete(host);
    else list.add(host);
    await store.set("offSites", [...list].sort().slice(0, 1000));
    await everyOn();
    return { ok: true, on };
  }
  if (on) {
    if (!(await chrome.permissions.contains({ origins: [originOf(host)] }))) return { ok: false, error: "permission not granted" };
    await register(hostScriptId(host), [originOf(host)]);
  } else {
    if (ids.has(hostScriptId(host))) await chrome.scripting.unregisterContentScripts({ ids: [hostScriptId(host)] });
    await chrome.permissions.remove({ origins: [originOf(host)] });
  }
  return { ok: true, on };
}

/** Whether the badge runs on `host`, and whether that's from "every site". */
async function hostState(host) {
  const ids = await registeredIds();
  const every = ids.has(EVERY_ID);
  const valid = typeof host === "string" && HOST.test(host);
  const enabled = valid && (every ? !(await offHosts()).includes(host) : ids.has(hostScriptId(host)));
  return { every, enabled };
}

/** Drop any badge script whose permission is gone (revoked in Chrome's settings), and 0.1's
 * per-site scripts. */
async function reconcileSites() {
  const ids = await registeredIds();
  const drop = [];
  for (const id of ids) {
    if (LEGACY_IDS.includes(id)) drop.push(id);
    else if (id === EVERY_ID && !(await chrome.permissions.contains({ origins: [...EVERY_SITE.origins] }))) drop.push(id);
    else if (id.startsWith("watch-h-") && !(await chrome.permissions.contains({ origins: [originOf(id.slice(8))] }))) drop.push(id);
  }
  if (drop.length) await chrome.scripting.unregisterContentScripts({ ids: drop });
}

chrome.permissions.onRemoved.addListener(() => reconcileSites());
const reconciled = reconcileSites().catch(() => {});

// Chrome closes the popup when it shows a permission prompt, so the popup can't finish turning
// framemark on after the user accepts. It records the request first ("want-on"); when the
// permission arrives, this finishes it. Only a recent request that matches the granted origin
// counts: a site granted for a pasted video link never turns the badge on.
const WANT_TTL_MS = 2 * 60 * 1000;

async function wantOn(msg) {
  const want = msg.every === true ? { every: true } : { host: msg.host };
  if (!want.every && (typeof want.host !== "string" || !HOST.test(want.host))) return { ok: false, error: "not a host" };
  const tabId = Number.isInteger(msg.tabId) ? msg.tabId : null;
  await store.set("wantOn", { ...want, tabId, at: Date.now() });
  return { ok: true };
}

/** Start the badge on a tab that's already open, so turning framemark on needs no reload: the
 * same watch.js the registered script loads (it runs once per page). Needs the tab's host
 * permission, which the user just granted; false if Chrome refuses (a page it won't script). */
async function startTab(tabId) {
  if (!Number.isInteger(tabId)) return { ok: false };
  try {
    await chrome.scripting.executeScript({ target: { tabId }, files: ["watch.js"] });
    return { ok: true };
  } catch {
    return { ok: false };
  }
}

async function finishWant(origins = []) {
  const want = await store.get("wantOn");
  if (!want || typeof want.at !== "number" || Date.now() - want.at > WANT_TTL_MS) return;
  if (want.every && origins.includes(EVERY_SITE.origins[0])) {
    await store.set("wantOn", null);
    if ((await everyOn()).ok) await startTab(want.tabId);
  } else if (typeof want.host === "string" && origins.includes(originOf(want.host))) {
    await store.set("wantOn", null);
    if ((await setHost(want.host, true)).ok) await startTab(want.tabId);
  }
}

chrome.permissions.onAdded.addListener((p) => { reconciled.then(() => serial(() => finishWant(p?.origins ?? []))).catch(() => {}); });

// Continuous checking (design-20 D3): one session per watched video, per tab, in memory only.
// A session holds the chosen manifest, its key status and the frame checker's place; later
// stretches are checked against it with no further lookups. Lost when the service worker
// stops, and then the page starts over.
const sessions = new Map();             // tabId -> Map(sessionId -> session)
const MAX_SESSIONS_PER_TAB = 8;
const SESSION_ID = /^[0-9a-f-]{8,64}$/;

function tabSessions(tabId) {
  let s = sessions.get(tabId);
  if (!s) sessions.set(tabId, s = new Map());
  return s;
}

const inFlight = new Set();
/** The first frames the badge script read of a video, and the tag reads that passed its gate
 * while scanning (watch.VideoWatcher). The service worker applies the 3-read tag gate again
 * (check.checkFrames) over both, so a page can't make it look up more than a tag it says it read
 * 3 times, which its frames could say as well. */
async function checkPageFrames(tabId, frames, sessionId = null, tagReads = [], media = null) {
  if (!Array.isArray(frames) || frames.length > MAX_FRAMES) {
    return verdict({ kind: "error", message: "The page sent frames the checker won't take." });
  }
  const id = typeof sessionId === "string" && SESSION_ID.test(sessionId) ? sessionId : null;
  const key = `${tabId}:${id}`;
  if (inFlight.has(key)) return verdict({ kind: "error", message: "A check is already running for this video." });
  inFlight.add(key);
  try {
    const { verdict: v, session } = await sessionFor({ kind: "frames", frames, tagReads, media });
    if (id && session) {
      const own = tabSessions(tabId);
      own.set(id, session);
      while (own.size > MAX_SESSIONS_PER_TAB) own.delete(own.keys().next().value);
    }
    return await marked(tabId, v);
  } finally {
    inFlight.delete(key);
  }
}

/** A later stretch of a watched video: checked against its session. ``{ restart: true }`` if
 * the session is gone (the page then sends a fresh first stretch). */
async function checkPageMore(tabId, frames, sessionId, tag, media = null) {
  if (!Array.isArray(frames) || frames.length > MAX_FRAMES) {
    return verdict({ kind: "error", message: "The page sent frames the checker won't take." });
  }
  const session = typeof sessionId === "string" ? sessions.get(tabId)?.get(sessionId) : null;
  if (!session) return { restart: true };
  if (tag !== session.tag) return verdict({ kind: "error", message: "These frames belong to another video." });
  const key = `${tabId}:${sessionId}`;
  if (inFlight.has(key)) return { busy: true };
  inFlight.add(key);
  try {
    const v = await continueSession(session, frames, { verifier: core, media: mediaOf(media) });
    return v ? await marked(tabId, v) : { busy: true };
  } finally {
    inFlight.delete(key);
  }
}

/** Format 5: the signed audio values a watched video's sound is compared with (sound.mjs). They
 * are public, in the manifest; the sound itself stays in the page. */
function pageSoundPlan(tabId, sessionId, tag) {
  const session = typeof sessionId === "string" ? sessions.get(tabId)?.get(sessionId) : null;
  if (!session || tag !== session.tag) return null;
  return soundPlan(session);
}

/** A block of the sound the page compared: the verdict with it, on the toolbar too. */
async function checkPageSound(tabId, sessionId, tag, block) {
  const session = typeof sessionId === "string" ? sessions.get(tabId)?.get(sessionId) : null;
  if (!session) return { restart: true };
  if (tag !== session.tag) return verdict({ kind: "error", message: "This sound belongs to another video." });
  const v = addSound(session, block);
  return v ? await marked(tabId, v) : { busy: true };
}

// -- messages ---------------------------------------------------------------------------------

/** Extension pages (the popup, the offscreen document) can ask for anything; a page, through
 * the badge script, only for the WASM and a check of its own frames. Anyone else is ignored. */
function handler(msg, sender) {
  if (sender.id !== chrome.runtime.id || !msg || msg.target !== "background") return null;
  const fromPage = sender.tab?.id !== undefined;
  const fromExtension = !fromPage && typeof sender.url === "string" && sender.url.startsWith(chrome.runtime.getURL(""));
  if (fromPage) {
    if (msg.type === "wasm") return () => wasm();
    // media: the <video>'s { duration, ended }, for where in the signed video the copy is
    // (docs/extension.md "Excerpts"). A page could understate its duration and show an excerpt
    // on a whole copy, never green on an edited one.
    if (msg.type === "check-frames") {
      return () => checkPageFrames(sender.tab.id, msg.frames, msg.session, msg.tagReads, msg.media);
    }
    if (msg.type === "check-more") return () => checkPageMore(sender.tab.id, msg.frames, msg.session, msg.tag, msg.media);
    if (msg.type === "sound-plan") return async () => pageSoundPlan(sender.tab.id, msg.session, msg.tag);
    if (msg.type === "check-sound") return () => checkPageSound(sender.tab.id, msg.session, msg.tag, msg.block);
    if (msg.type === "warm") return () => warm();
    // The badge script saw a new source or lost its video: the old mark no longer applies.
    // A page can only clear its own tab's mark, which hides a verdict but can't fake one.
    if (msg.type === "clear-mark") {
      return () => { latest.delete(sender.tab.id); seen.delete(sender.tab.id); return markTab(chrome.action, sender.tab.id, null); };
    }
    if (msg.type === "page-state") return async () => pageState(sender.tab.id, msg.state);
    return null;
  }
  if (!fromExtension) return null;
  switch (msg.type) {
    case "check-url": return () => checkUrl(msg.url);
    case "status": return () => mirror().then((m) => ({ size: m.size, age: m.logAge() }));
    case "tab-verdict": return async () => latest.get(msg.tabId) ?? null;
    case "tab-status": return async () => tabStatus(msg.tabId);
    case "every-on": return () => reconciled.then(() => serial(everyOn));
    case "want-on": return () => wantOn(msg);
    case "start-tab": return () => startTab(msg.tabId);
    case "every-off": return () => reconciled.then(() => serial(everyOff));
    case "host-set": return () => reconciled.then(() => serial(() => setHost(msg.host, msg.on === true)));
    case "host-state": return () => reconciled.then(() => hostState(msg.host));
    default: return null;
  }
}

chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  const run = handler(msg, sender);
  if (!run) return false;
  run().then(reply, (e) => reply(verdict({ kind: "error", message: String(e && e.message || e) })));
  return true;
});
