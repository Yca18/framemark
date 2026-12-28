// From captured frame features to a verdict: find the manifest (embedded in the file, or by
// the in-picture video_tag from the registry), choose the candidate that verifies, matches the
// frames and has a trusted key, check the frames against it, and map the result through the
// trust table. The same steps as `framemark verify --registry` on a segment-style video
// (manifest_lookup.lookup_manifest, then check_segment_video and registry_verdict).
//
// Privacy (docs/trust-registry.md §4.16): the requests that depend on the video are the
// manifest list for its 16-bit tag, shared by many videos, and only once a CRC-valid tag was
// read on 3 or more frames; and, for a check the user started on a video with no tag (a
// vertical crop), at most 32 16-bit buckets to the frame index (frameindex.mjs) and the
// manifest lists for the tags it names. A manifest with a "derived from" record also asks for
// the manifest list of the source's tag, once the video's own key is trusted. Key checks use the
// local log mirror.

import { addSoundBlock, newSound, soundSummary } from "./soundsession.mjs";
import * as C from "./constants.mjs";
import { MIN_TAG_FRAMES, revive, dominantTag, tagReads as wellFormedReads } from "./capture.mjs";
import { SegmentManifest } from "./manifest.mjs";
import { delegationFor } from "./registry.mjs";
import { BarSettler, chooseManifest, SampledCheck } from "./stream.mjs";
import { fetchPaged, lookupChars } from "./buckets.mjs";
import { fetchRows, queryFor, rank } from "./frameindex.mjs";
import { sealDigestOf } from "./sync.mjs";
import { hex } from "./crypto.mjs";
import { checkDerived } from "./derived.mjs";
import { details } from "./details.mjs";
import { similarCreators, verdict } from "./verdict.mjs";

export const LIST_FORMAT = "framemark-manifest-list/1";
const MAX_PAGES = 8;
const BUCKET_PAGES = 4096;
export { MIN_TAG_FRAMES };

const tagHex = (t) => t.toString(16).padStart(4, "0");

async function parseList(page, tag, out) {
  for (const d of Array.isArray(page.manifests) ? page.manifests : []) {
    try {
      const m = SegmentManifest.fromDict(d);
      if ((await m.videoTag()) === tag) out.push(m);
    } catch {
      // malformed entries are skipped, as parse_candidates does
    }
  }
}

/** manifest_lookup.fetch_candidates: parsed manifests listed for `tag` (untrusted). With
 * `chars` < 4 (buckets.lookupChars) only that many digits of the tag are sent and the whole
 * bucket is fetched; a registry without buckets gets nothing, never the tag. */
export async function fetchCandidates(fetchJson, tag, chars = 4) {
  const out = [];
  if (chars < 4) {
    const bucket = tagHex(tag).slice(0, chars) || "all";
    const [status, page] = await fetchPaged(fetchJson, `/v1/manifest-buckets/${bucket}`, [], "manifests", BUCKET_PAGES);
    if (status === 200 && page && page.format === LIST_FORMAT) await parseList(page, tag, out);
    return out;
  }
  let path = `/v1/manifests/${tagHex(tag)}`;
  for (let i = 0; i < MAX_PAGES; i++) {
    let status, page;
    try {
      [status, page] = await fetchJson(path);
    } catch {
      break;
    }
    if (status !== 200 || !page || page.format !== LIST_FORMAT) break;
    await parseList(page, tag, out);
    if (typeof page.next !== "string" || !/^[0-9a-f]{64}$/.test(page.next)) break;
    path = `/v1/manifests/${tagHex(tag)}?after=${page.next}`;
  }
  return out;
}

/** Whether a capture began at the start of the media and reached its end, within one frame,
 * and how long the media is (docs/extension.md "Excerpts"). `media` is { duration, ended } of
 * the <video> when capture stopped; without it (tab capture) none of this is known. On YouTube
 * the first frame presented is at media time 1/fps, hence the frame and a half of slack. */
export function mediaEnds(frames, media, fps) {
  if (!media || !frames.length || !(fps > 0)) return { fromStart: false, toEnd: false, duration: null };
  const slack = 1.5 / fps;
  const duration = Number.isFinite(media.duration) && media.duration > 0 ? media.duration : null;
  const fromStart = frames[0].t >= 0 && frames[0].t < slack;
  const toEnd = media.ended === true || (duration !== null && frames.at(-1).t >= duration - slack);
  return { fromStart, toEnd, duration };
}

/** { duration, ended } from a message, or null: anything else a page sends is dropped. */
export function mediaOf(media) {
  if (!media || typeof media !== "object") return null;
  const duration = Number.isFinite(media.duration) && media.duration > 0 ? media.duration : null;
  return { duration, ended: media.ended === true };
}

/**
 * rawFrames: capture.frameFeatures output. mirror: a synced LogMirror. embedded: a manifest
 * dict read from the file itself, if any. fetchJson(path) reaches the registry. screen: the
 * frames came from tab capture (phase 3), so a full match is reported as partial. media:
 * { duration, ended } of the <video>, for the trim checks (mediaEnds). verifier: async () -> the
 * WASM core, loaded only when frames carry crop strips. frameLookup: with no tag, ask the
 * registry's frame index (only for a check the user started, never for frames a page sent).
 */
/** manifest_lookup.lookup_by_frames, up to the choice: the manifests the frame index ranks
 * best for these frames, fetched by tag and matched by seal hash (untrusted until chosen). */
export async function lookupByFrames(frames, fetchJson, chars = 4) {
  const query = queryFor(frames);
  const out = [];
  for (const cand of rank(query, await fetchRows(fetchJson, query, chars))) {
    for (const m of await fetchCandidates(fetchJson, cand.videoTag, chars)) {
      if (hex(await sealDigestOf(m)) === cand.sealHash) out.push(m);
    }
  }
  return out;
}

/** Whether any candidate listed under `tag` verifies (signatures, chain, seal). */
async function anyValid(candidates, tag) {
  for (const m of candidates) {
    if ((await m.videoTag()) === tag && (await m.verify()).valid) return true;
  }
  return false;
}

export async function checkFrames(rawFrames, opts) {
  return (await checkFramesSession(rawFrames, opts)).verdict;
}

/** checkFrames, plus the session a video's later frames are checked against (continueSession,
 * docs/design-20-continuous-badges.md D3): the chosen manifest, its key status and identity,
 * and the frame checker's place in the signed video. ``session`` is null unless a manifest was
 * chosen (its breakdown for the popup is sessionDetails; a tag no signed video matches has one too,
 * as ``details``). ``tagReads``: the badge watcher's scan reads before these frames, counted toward the
 * MIN_TAG_FRAMES gate with the frames' own (capture.tagReads drops a malformed list). */
export async function checkFramesSession(rawFrames, { mirror, fetchJson, embedded = null, now = Date.now(), screen = false,
  media = null, verifier = null, frameLookup = false, tagReads = [] }) {
  const none = (v) => ({ verdict: v, session: null });
  if (!rawFrames.length) return none(verdict({ kind: "unreadable" }));
  const core = verifier && rawFrames.some((f) => f && f.strip) ? await verifier() : null;
  const frames = rawFrames.map((f) => revive(f, core));
  let candidates = [], tag;
  let fromFile = false;
  // How much of each bucket a lookup reveals: from the verified log copy's size (#26).
  const chars = lookupChars(mirror && Number.isInteger(mirror.anchorSeals) && mirror.size > 0 ? mirror.anchorSeals : null);
  if (embedded) {
    try {
      const m = SegmentManifest.fromDict(embedded);
      candidates = [m];
      tag = await m.videoTag();
      fromFile = true;
    } catch {
      candidates = [];
    }
  }
  if (!candidates.length) {
    tag = dominantTag(rawFrames, MIN_TAG_FRAMES, wellFormedReads(tagReads));
    if (tag === null && frameLookup) {
      candidates = await lookupByFrames(frames, fetchJson, chars);
      if (!candidates.length) return none(verdict({ kind: "no_signature" }));
    } else if (tag === null) {
      return none(verdict({ kind: "no_signature" }));
    } else {
      candidates = await fetchCandidates(fetchJson, tag, chars);
    }
    if (!candidates.length) {
      return none(verdict({ kind: "no_signature",
        message: "A framemark tag is in the picture, but the registry has no manifest for it, so it can't be checked." }));
    }
  }

  const statusOf = async (m) => mirror.keyStatus(m.creatorId, m.publicKeyB64, await sealDigestOf(m), { now });
  const trusted = async (m) => {
    const [status] = await statusOf(m);
    return C.TRUSTED_STATUSES.includes(status) || C.WARNING_STATUSES.includes(status);
  };
  const opts = { embedded: fromFile };
  let m = await chooseManifest(frames, candidates, tag, { ...opts, keyOk: trusted });
  if (m === null) {
    // Something verifies and matches, but its key isn't trusted: say so (red) rather than
    // "no signature". Its creator name is whatever the signer claimed.
    m = await chooseManifest(frames, candidates, tag, opts);
    if (m === null && !fromFile && tag !== null && await anyValid(candidates, tag)) {
      // A tag read on MIN_TAG_FRAMES frames, a signed video registered under it, and frames that
      // match none: what `framemark verify` calls FAIL. Red, naming no one (tags are 16 bits
      // and anyone can burn one in); with nothing else to check against, the check ends here.
      return { ...none(verdict({ kind: "no_match", screen, tag })), details: readable(() => details({ kind: "no_match", tag, log: readable(() => mirror.logEvidence()) })) };
    }
    if (m === null) {
      return none(verdict({ kind: "no_signature",
        message: tag === null
          ? "No framemark tag is in the picture, and no signed manifest the registry's frame index named matches these frames."
          : "A framemark tag is in the picture, but no signed manifest matches these frames." }));
    }
  }
  const [status, anchor] = await statusOf(m);
  const vtag = await m.videoTag();
  const bars = new BarSettler(m);
  const checked = bars.settle(frames);
  const sampled = new SampledCheck(m, vtag).add(checked);
  const ends = screen ? {} : mediaEnds(checked, media, m.fps);
  const check = sampled.result(ends);
  const state = mirror.state(m.creatorId);
  const seconds = sampled.seconds;
  const derived = m.derived && C.TRUSTED_STATUSES.includes(status) ? await checkDerived(m, {
    fetch: async (srcTag, sealHash) => {
      for (const c of await fetchCandidates(fetchJson, srcTag, chars)) if (hex(await sealDigestOf(c)) === sealHash) return c;
      return null;
    },
    keyOk: async (s) => C.TRUSTED_STATUSES.includes((await statusOf(s))[0]),
  }) : null;
  const facts = {
    manifest: m, status, anchor, screen, derived,
    identity: mirror.identity(m.creatorId, { now }),
    similar: similarCreators(m.creatorId, mirror.states.keys()),
    delegation: state ? delegationFor(state, m.publicKeyB64) : null,
  };
  // Format 5: the badge script checks the sound too (sound.mjs), against this session.
  const sound = m.signsAudio && !screen ? newSound(m.audioPresent) : null;
  const seal = await sealDigestOf(m), evidence = readable(() => mirror.evidence(m.creatorId, m.publicKeyB64, seal, { now }));
  const session = { tag: vtag, facts, bars, sampled, core, screen, fromStart: ends.fromStart ?? false, sound, check,
    evidence, soundWanted: false, warning: null };
  const out = verdict({ kind: "checked", ...facts, check, seconds, sound: soundView(session) });
  if (sound && wantsSound(out, check)) out.soundCheck = session.soundWanted = true;
  return { verdict: out, session };
}

/** Whether the badge script should check a format 5 video's sound after this first verdict:
 * green or amber, and red when frames changed or were cut (its verdict then says what the sound
 * check found as well). Not another red (a key not trusted: nothing it would add), nor gray. */
export function wantsSound(out, check) {
  return ["green", "amber"].includes(out.level) || (out.level === "red" && (check?.bad ?? 0) > 0);
}

/** The sound part of a session's verdict: null before format 5 (the picture only is signed). */
function soundView(session) {
  if (!session.facts.manifest.signsAudio) return null;
  return session.screen ? { status: "unchecked" } : soundSummary(session.sound);
}

/** The popup's breakdown only explains a verdict, so nothing it trips over may change one: an
 * exception here would otherwise turn a red badge into a gray "Couldn't check". */
function readable(read) {
  try {
    return read();
  } catch (e) {
    console.warn("framemark: the details couldn't be read:", e);
    return null;
  }
}

/** The popup's breakdown of a session's verdict so far (details.mjs). Never sent to the page. */
export function sessionDetails(session) {
  return readable(() => details({ kind: "checked", ...session.facts, check: session.check, seconds: session.sampled.seconds,
    sound: soundView(session), soundWanted: session.soundWanted, evidence: session.evidence, tag: session.tag,
    warning: session.warning }));
}

/** What the badge script compares a video's sound with (sound.mjs SoundBlocks), or null. */
export function soundPlan(session) {
  const m = session.facts.manifest;
  if (!session.sound) return null;
  return { fps: m.fps, present: m.audioPresent, values: m.allAudio(), frameOffset: session.sampled.offset ?? 0 };
}

/** A block of the video's sound the badge script compared: the verdict with it, or null if the
 * block isn't well formed. */
export function addSound(session, block) {
  if (!session.sound || !addSoundBlock(session.sound, block)) return null;
  return verdict({ kind: "checked", ...session.facts, check: session.check, seconds: session.sampled.seconds,
    sound: soundView(session) });
}

/** Check a later stretch of a video's frames against its session (no lookups, no new choice of
 * manifest) and return the verdict for everything checked so far. media: as for
 * checkFramesSession, of the <video> now (it may have reached the end). */
export async function continueSession(session, rawFrames, { verifier = null, media = null } = {}) {
  if (!rawFrames.length) return null;
  const core = session.core ?? (verifier && rawFrames.some((f) => f && f.strip) ? await verifier() : null);
  session.core = core;
  const frames = session.bars.settle(rawFrames.map((f) => revive(f, core)));
  session.sampled.add(frames);
  // Whether it began at 0 is the first stretch's to say; the end and the duration are this one's.
  const ends = session.screen ? {} : mediaEnds(frames, media, session.facts.manifest.fps);
  const check = session.sampled.result({ fromStart: session.fromStart, toEnd: ends.toEnd ?? false,
    duration: ends.duration ?? null });
  session.check = check;
  return verdict({ kind: "checked", ...session.facts, check, seconds: session.sampled.seconds, sound: soundView(session) });
}
