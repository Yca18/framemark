// The service worker's side of the sound check (format 5, docs/design-30-audio.md): what the
// badge script's blocks (sound.mjs) found, folded into one state per watched video.
//
// Worst first: sound added to a video signed silent, then changed, then out of sync, then
// muted. A cut between two blocks leaves each matching on its own, at delays that differ: blocks
// of one run whose delays differ by more than SOUND_SHIFT_MS are out of sync. Silent blocks
// count as muted where the signed sound was loud, unless the copy has had no sound anywhere:
// then it has none at all, which `framemark verify` passes with a note too.

export const SOUND_STATUSES = Object.freeze(["match", "changed", "out_of_sync", "muted", "added", "missing"]);
export const SOUND_SHIFT_MS = 24;
export const SOUND_MAX_RANGES = 20;
export const SOUND_MAX_BLOCKS = 100000;
const RANK = { added: 5, changed: 4, out_of_sync: 3, muted: 2, match: 1, missing: 0 };

export function newSound(present) {
  return { present, blocks: 0, seconds: 0, heard: false, silentLoud: [], runs: new Map(),
    worst: 0, status: null, changed: [], shifted: [], muted: [] };
}

const isSpan = (s) => Array.isArray(s) && s.length === 2 && s.every(Number.isFinite) && s[0] <= s[1];
const spans = (list) => (Array.isArray(list) ? list.filter(isSpan).slice(0, SOUND_MAX_RANGES) : null);

function addRanges(into, list) {
  for (const s of list) {
    const last = into[into.length - 1];
    if (last && s[0] <= last[1]) last[1] = Math.max(last[1], s[1]);
    else if (into.length < SOUND_MAX_RANGES) into.push([s[0], s[1]]);
  }
  into.sort((a, b) => a[0] - b[0]);
}

/** One block from the page; false (and nothing changed) if it isn't well formed. */
export function addSoundBlock(sound, block) {
  if (!block || typeof block !== "object" || sound.blocks >= SOUND_MAX_BLOCKS) return false;
  const { run, span, result, signedLoud } = block;
  if (!Number.isSafeInteger(run) || !isSpan(span) || !result || !SOUND_STATUSES.includes(result.status)) return false;
  const lists = ["changed", "shifted", "muted"].map((k) => spans(result[k] ?? []));
  if (lists.some((l) => l === null) || !Number.isFinite(result.worst ?? 0) || !Number.isFinite(result.offset_ms ?? 0)) return false;
  const [changed, shifted, muted] = lists;
  sound.blocks++;
  sound.seconds += span[1] - span[0];
  let status = result.status;
  if (status === "missing") {
    if (signedLoud === true) sound.silentLoud.push([span[0], span[1]]);
  } else {
    sound.heard = true;
    sound.worst = Math.max(sound.worst, result.worst ?? 0);
  }
  if (status === "match") {
    const offsets = sound.runs.get(run) ?? [];
    offsets.push({ ms: result.offset_ms, span });
    sound.runs.set(run, offsets);
    const sorted = offsets.map((o) => o.ms).sort((a, b) => a - b), mid = sorted[Math.floor(sorted.length / 2)];
    for (const o of offsets) if (Math.abs(o.ms - mid) > SOUND_SHIFT_MS) { status = "out_of_sync"; addRanges(sound.shifted, [o.span]); }
  }
  addRanges(sound.changed, changed);
  addRanges(sound.shifted, shifted);
  addRanges(sound.muted, muted);
  if (sound.status === null || RANK[status] > RANK[sound.status]) sound.status = status;
  return true;
}

/** What the verdict shows: { status, seconds, changed, shifted, muted }. */
export function soundSummary(sound) {
  if (!sound) return null;
  let status = sound.status;
  const muted = sound.muted.map((s) => [...s]);
  if (sound.heard && sound.silentLoud.length) {
    addRanges(muted, sound.silentLoud);           // silent where the signed sound was loud
    if (RANK.muted > RANK[status ?? "missing"]) status = "muted";
  }
  if (status === "missing" && sound.heard) status = "match";
  return { status: status ?? "pending", seconds: sound.seconds, present: sound.present,
    changed: sound.changed, shifted: sound.shifted, muted };
}
