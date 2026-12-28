// The toolbar popup (docs/extension.md "The popup"): what the badge found on this page and what
// each part of it rests on ("Details"; a click on a badge opens this popup on that video), where it
// runs (every website, or this site), and a check of a video file link. Every string from a
// check is set with textContent: verdicts include creator names and manifest fields chosen by
// whoever signed the video.

import { EVERY_SITE, pageHost } from "./lib/sites.mjs";

const $ = (id) => document.getElementById(id);
const send = (message) => chrome.runtime.sendMessage({ target: "background", ...message });
const VERDICT = ["green", "amber", "red"];

let tab = null, host = null, state = { every: false, enabled: false };
let pinned = false;                     // a link check's result stays until the popup closes
let clicked = null;                     // the video whose badge opened this popup
let shown = null;                       // what's on screen: the poll redraws only what changed

function el(tag, className, text) {
  const e = document.createElement(tag);
  if (className) e.className = className;
  if (text !== undefined) e.textContent = text;
  return e;
}

function showStatus(level, title, lines = [], { details = null, which = null } = {}) {
  const now = JSON.stringify([level, title, lines, details, which]);
  if (now === shown) return;
  shown = now;
  $("status").className = `card status ${VERDICT.includes(level) || level === "unsigned" ? level : "idle"}`;
  if ($("status-title").textContent !== title) $("status-title").textContent = title;
  $("status-lines").replaceChildren(...lines.map((line) => el("li", "", line)));
  $("which").hidden = !which;
  $("which").textContent = which ?? "";
  showDetails(details);
}

const MARKS = { ok: "✓", note: "!", bad: "✗", none: "–" };

/** The breakdown (lib/details.mjs). The technical level is filled in place, so it stays open. */
function showDetails(d) {
  $("details").hidden = !d;
  $("rows").replaceChildren(...(d?.rows ?? []).map((r) => {
    const mark = el("span", "claim-mark", MARKS[r.mark] ?? MARKS.none);
    mark.setAttribute("aria-hidden", "true");     // the state says it in words
    const li = el("li", `claim is-${r.mark in MARKS ? r.mark : "none"}`);
    li.append(mark, el("span", "claim-name", r.label), el("span", "claim-state", r.state), el("p", "", r.lines.join(" ")));
    return li;
  }));
  $("technical-list").replaceChildren(...(d?.technical ?? []).flatMap(([name, value]) => [el("dt", "", name), el("dd", "", value)]));
}

/** The status card when there's no verdict to show: why, and what to do. `seen` is what the
 * badge script reported for this tab: "checking" or "unsigned". */
function idleStatus(seen = null) {
  if (!host) {
    showStatus("idle", "Nothing to check on this page", ["framemark checks videos on https websites."]);
  } else if (state.enabled && seen === "checking") {
    showStatus("idle", "Checking this video…", ["It carries a framemark signature. Nothing has been checked yet: a verdict follows in a moment."]);
  } else if (state.enabled && seen === "unsigned") {
    showStatus("unsigned", "This video isn't signed",
      ["framemark found no signature in the picture.", "Most videos aren't signed. That alone doesn't mean it's fake."]);
  } else if (state.enabled) {
    showStatus("idle", "Watching for signed videos", ["Play a video. Signed ones get a badge on the player's edge."]);
  } else {
    showStatus("idle", `Off on ${host}`, ["Turn it on below to check videos on this site."]);
  }
}

/** A verdict and its breakdown. The summary keeps only the lines no row below repeats. */
function showVerdict(v, details = v?.details ?? null, which = null) {
  if (!v) return;
  const below = new Set((details?.rows ?? []).flatMap((r) => r.lines));
  const lines = (Array.isArray(v.lines) ? v.lines : []).filter((line) => !below.has(line));
  showStatus(VERDICT.includes(v.level) ? v.level : "idle", v.title ?? "Couldn't check this video", lines, { details, which });
}

function note(text, { reload = false } = {}) {
  $("note").hidden = !text;
  $("note").textContent = text ?? "";
  $("reload").hidden = !reload;
}

/** Turned on: start checking this tab now (no reload). If Chrome won't run the script there,
 * offer the reload instead. */
async function startHere(what) {
  const r = tab ? await send({ type: "start-tab", tabId: tab.id }).catch(() => null) : null;
  if (r?.ok) note(`On for ${what}. Checking videos on this page now.`);
  else note(`On for ${what}. Reload the page to start checking it.`, { reload: true });
}

// Reload: for a page that didn't start, or to take the badge off a page after turning it off.
$("reload").addEventListener("click", async () => {
  if (tab) await chrome.tabs.reload(tab.id).catch(() => {});
  window.close();
});

function render() {
  $("every").checked = state.every;
  $("perm-note").hidden = state.every;      // shown while Chrome's warning is still ahead
  $("site-row").hidden = !host;
  $("site-name").textContent = host ?? "";
  $("site").checked = Boolean(state.enabled);
}

async function refresh() {
  state = (await send({ type: "host-state", host }).catch(() => null)) ?? { every: false, enabled: false };
  render();
}

// The badge's live verdict for this tab (design-20 D7), or what it saw, polled while the popup
// is open.
let opening = true;                     // the first poll: a badge click is waiting to be shown
async function tick() {
  if (pinned || !tab) return;
  const s = await send({ type: "tab-status", tabId: tab.id, video: clicked, opening }).catch(() => null);
  if (s) opening = false;
  if (pinned) return;
  clicked = s?.clicked ? s.video : null;
  if (!s?.verdict) { idleStatus(s?.seen ?? null); return; }
  showVerdict(s.verdict, s.details, !s.several ? null : s.clicked
    ? "More than one video was checked on this page. This is the one you clicked."
    : "More than one video was checked on this page. This is the latest: click a video's badge to see that one.");
}

// "Check videos on all websites": Chrome's prompt for the optional https://*/* permission, then
// the badge script everywhere (with this popup's per-site switch as the off list).
$("every").addEventListener("change", async (e) => {
  const on = e.target.checked;
  if (on) {
    // Chrome may close this popup for its prompt: the service worker finishes the job then.
    await send({ type: "want-on", every: true, tabId: tab?.id });
    const granted = await chrome.permissions.request({ origins: [...EVERY_SITE.origins] }).catch(() => false);
    const r = granted && await send({ type: "every-on" });
    if (r?.ok) await startHere("all websites");
    else note("Not turned on: framemark needs your permission for all websites.");
  } else {
    await send({ type: "every-off" });
    note("Off for all websites. Reload to remove a badge already showing.", { reload: true });
  }
  await refresh();
  tick();
});

// "Enabled on <site>": with all websites on, this is the site's off switch; otherwise Chrome's
// prompt for this one site.
$("site").addEventListener("change", async (e) => {
  const on = e.target.checked;
  if (on && !state.every) {
    await send({ type: "want-on", host, tabId: tab?.id });   // finished by the service worker if the prompt closes us
    const granted = await chrome.permissions.request({ origins: [`https://${host}/*`] }).catch(() => false);
    if (!granted) {
      note(`Not turned on: framemark needs your permission for ${host}.`);
      await refresh();
      return;
    }
  }
  const r = await send({ type: "host-set", host, on });
  if (!r?.ok) note("That didn't work. Try again.");
  else if (on) await startHere(host);
  else note(`Off for ${host}. Reload to remove a badge already showing.`, { reload: true });
  await refresh();
  tick();
});

// A video file link: downloaded and checked inside the extension. Reading it needs access to
// its site, asked for here.
$("url-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  let origin;
  try {
    origin = new URL($("url").value).origin;
  } catch {
    showStatus("idle", "That isn't a URL");
    return;
  }
  const granted = await chrome.permissions.request({ origins: [`${origin}/*`] }).catch(() => false);
  if (!granted) {
    showStatus("idle", "Not checked", [`framemark needs your permission to download from ${origin}.`]);
    return;
  }
  pinned = true;
  const button = e.submitter ?? document.querySelector("#url-form button");
  button.disabled = true;
  showStatus("idle", "Checking the video…");
  try {
    showVerdict(await send({ type: "check-url", url: $("url").value }));
  } catch (err) {
    showStatus("idle", "Couldn't check this video", [String(err?.message ?? err)]);
  } finally {
    button.disabled = false;
  }
});

async function start() {
  [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  host = tab?.url ? pageHost(tab.url) : null;
  await refresh();
  await tick();
  setInterval(tick, 1500);
  send({ type: "status" }).then((s) => {
    if (s && s.size) $("log").textContent = ` · registry copy: ${s.size} entries`;
  }).catch(() => {});
}
start().catch(() => idleStatus());
