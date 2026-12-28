// What the extension shows: the trust table of framemark/CLAUDE.md ("Trust statuses and
// colors"), the same mapping as cli_registry.registry_verdict, in four colors:
//
//   green  "Picture signed by X"   trusted key, every checked frame matches
//   amber  noted / partial / cropped / an excerpt / lookalike / foreign marks / retired_unanchored /
//          tab capture / an edited or false "derived from" claim (a matching one is a neutral line)
//   grey   no signature found, protected video, nothing could be checked
//   red    "Changed since signing" (frames that don't match or are out of order, or a tag no
//          signed video under it matches), or a key that is not trusted
//
// Never "authentic" or "verified": a signature says who signed these pixels, not whether
// what they show is true (tests/test_extension_check.py checks the wording). And "picture
// signed" unless the sound was checked too: manifests before format 5 sign the picture only, so
// a dubbed copy matches as well as the original, and those verdicts say so (SOUND_NOTE). Format 5
// signs the sound (docs/design-30-audio.md): its verdicts say what sound.mjs found (soundLines).

import * as C from "./constants.mjs";
import { skeleton } from "./registry.mjs";

/** Reviewed by a person (docs/trust-registry.md §4.3), so the title says so. A domain or an account
 * that only passed the automatic check gets no label: "domain verified" didn't say by whom. The
 * popup's Identity row does (details.mjs). The CLI still prints it (identity.ASSURANCE_LABELS). */
export const REVIEWED_LABELS = { organization: "verified organization", person: "verified person" };
export const PLATFORM_NAMES = { youtube: "YouTube", twitch: "Twitch", tiktok: "TikTok" };

/** Who signed, for a title: "example.org", "@maker on YouTube", "Example News Ltd · verified organization". */
function signerName(ident, cid) {
  const handle = ident.display?.startsWith("@") && ident.platform
    ? `${ident.display} on ${PLATFORM_NAMES[ident.platform] ?? ident.platform}` : ident.display;
  const who = ident.verified_name || handle || cid, label = REVIEWED_LABELS[ident.level];
  return label ? `${who} · ${label}` : who;
}

const fill = (template, cid) => template.replaceAll("{cid}", cid);

/** Registered creators whose name looks like `cid` (registry.similar_creators). */
export function similarCreators(cid, creatorIds) {
  const sk = skeleton(cid);
  if (sk === null) return [];
  return [...creatorIds].filter((other) => other !== cid && skeleton(other) === sk).sort();
}

function plural(n, one, many = one + "s") {
  return `${n} ${n === 1 ? one : many}`;
}

/** Seconds as m:ss, with tenths where they show (0:02.4) if `tenths`. */
export function clock(s, tenths = false) {
  const t = Math.round(Math.max(0, s) * (tenths ? 10 : 1)) / (tenths ? 10 : 1);
  const m = Math.floor(t / 60), sec = t - 60 * m;
  const whole = Math.floor(sec), tenth = Math.round((sec - whole) * 10);
  return `${m}:${String(whole).padStart(2, "0")}${tenth ? `.${tenth}` : ""}`;
}

/** The excerpt line (docs/extension.md "Excerpts"): which part of the signed video this copy
 * is, and what isn't in it. */
function excerptLines(check, m, cid) {
  const fps = m.fps, total = m.totalFrames;
  // Tenths only for a short video: the range is known to about 0.1 s.
  const t = (s) => clock(s, total / fps < 10);
  const lines = [];
  if (check.trimStart > 0 || check.trimEnd > 0) {
    const from = check.trimStart / fps, to = (total - check.trimEnd) / fps;
    const missing = [check.trimStart > 0 ? `the first ${t(from)}` : null,
      check.trimEnd > 0 ? `the last ${t(check.trimEnd / fps)}` : null].filter(Boolean).join(" and ");
    lines.push(`Excerpt: this copy is ${t(from)}–${t(to)} of a ${t(total / fps)} video ${cid} signed. `
      + `${missing[0].toUpperCase()}${missing.slice(1)} ${check.trimStart > 0 && check.trimEnd > 0 ? "are" : "is"} not in it.`);
  }
  if (check.extra > 0) {
    lines.push(`${t(check.extra / fps)} of this copy is not part of what ${cid} signed, `
      + "and wasn't checked.");
  }
  return lines;
}

/**
 * Inputs (all optional except kind):
 *   kind: "checked" | "no_match" | "no_signature" | "protected" | "unreadable" | "error"
 *   manifest, status (evaluate_key / keyStatus), anchor, identity (CreatorState.identity()),
 *   check (SegmentVideoCheck over the sampled frames), seconds (how much was checked),
 *   similar (lookalike creator ids), delegation, message, screen (frames from tab capture),
 *   derived (derived.checkDerived: the video's "derived from" record, checked)
 * Returns { level: "green" | "amber" | "grey" | "red", title, lines: [] }.
 */
export const SCREEN_NOTE = "Checked from what's on screen (tab capture): the picture was scaled, and anything the "
  + "page draws over it can't be told apart from the video, so this is at most a partial match.";

/** On every green or amber verdict of a manifest before format 5: only the picture is signed. */
export const SOUND_NOTE = "Only the picture is checked, not the sound: the audio could have been replaced.";
/** Format 5 from tab capture: the capture has the tab's sound mixed in, so it isn't compared. */
export const SOUND_UNCHECKED = "The sound isn't checked from a tab capture.";

/** "0:09–0:14, 0:20–0:22": where in the video, the first three. */
export const clockRanges = (list) => list.slice(0, 3).map(([a, b]) => `${clock(a)}–${clock(b)}`).join(", ") + (list.length > 3 ? " and more" : "");

/** Format 5, a sound that fails: the red verdict, or null. The picture matched to get here. */
function soundRed(sound, cid) {
  if (!sound) return null;
  if (sound.status === "changed") {
    return { level: "red", title: "Sound changed since signing",
      lines: [`The picture matches what ${cid} signed, but the sound doesn't at ${clockRanges(sound.changed)}: `
        + "words may have been replaced, cut or dubbed."] };
  }
  if (sound.status === "out_of_sync") {
    return { level: "red", title: "Sound changed since signing",
      lines: [`The picture matches what ${cid} signed, but the sound is out of sync with it at `
        + `${clockRanges(sound.shifted)}: something was cut from it or added to it.`] };
  }
  if (sound.status === "added") {
    return { level: "red", title: "Sound added since signing",
      lines: [`${cid} signed this video without sound, and this copy has sound.`] };
  }
  return null;
}

/** Format 5, a picture that fails: what the sound check found too, so a red badge doesn't drop it. */
function soundAlso(sound) {
  if (sound?.status === "changed") return [`The sound doesn't match either, at ${clockRanges(sound.changed)}.`];
  if (sound?.status === "out_of_sync") return [`The sound is out of sync too, at ${clockRanges(sound.shifted)}.`];
  if (sound?.status === "added") return ["The video was signed without sound, and this copy has sound."];
  return [];
}

/** Format 5, a sound that doesn't fail: the line for it, and whether the title may say "and sound". */
export function soundLines(sound) {
  if (!sound) return { lines: [SOUND_NOTE], both: false };
  const s = Math.round(sound.seconds ?? 0);
  const secs = s ? ` (about ${s < 60 ? `${s} s` : `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`} checked)` : "";
  switch (sound.status) {
    case "unchecked": return { lines: [SOUND_UNCHECKED], both: false };
    case "match":
      return sound.present
        ? { lines: [`The sound matches what was signed${secs}.`], both: true }
        : { lines: ["Signed without sound, and this copy has none."], both: true };
    case "missing":
      return sound.present
        ? { lines: ["This copy has no sound, so there was none to check."], both: false }
        : { lines: ["Signed without sound, and this copy has none."], both: true };
    case "muted":
      return { lines: [`The sound is muted at ${clockRanges(sound.muted)}, so what was said there wasn't checked. `
        + "The rest matches what was signed."], both: false, amber: true };
    default: return { lines: ["Checking the sound…"], both: false };
  }
}

/** How much was compared: "Checked 80 frames (about 10 s of video)." */
export function coverageLine(check, seconds) {
  const s = Math.round(seconds ?? 0);
  const secs = !s ? "" : s < 60 ? ` (about ${s} s of video)` : ` (about ${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")} of video)`;
  return `Checked ${plural(check.checked, "frame")}${secs}${check.complete ? ", through the end" : ""}.`;
}

export function verdict(v) {
  const out = verdictOf(v);
  if (!v.screen || v.kind !== "checked") return out;
  // Tab capture sees the page's composited output, so a full match is still only partial.
  if (out.level === "green") {
    out.level = "amber";
    out.title = out.title.replace(/^Picture (and sound )?signed by /, "Partly matches · picture $1signed by ");
  }
  out.lines.push(SCREEN_NOTE);
  return out;
}

function verdictOf(v) {
  if (v.kind === "protected") {
    return { level: "grey", title: "Can't check this video",
      lines: ["The site doesn't let extensions read this video's pixels (DRM or a cross-origin source)."] };
  }
  if (v.kind === "unreadable") {
    return { level: "grey", title: "Nothing to check", lines: [v.message ?? "No playing video found on this page."] };
  }
  if (v.kind === "error") {
    return { level: "grey", title: "Couldn't check this video", lines: [v.message ?? "Something went wrong."] };
  }
  if (v.kind === "no_signature") {
    return { level: "grey", title: "No framemark signature found",
      lines: [v.message ?? "No signature was found in the frames checked. Most videos aren't signed; this says nothing either way."] };
  }

  if (v.kind === "no_match") {
    // A tag is in the picture and a signed video is registered under it, but these frames match
    // none (docs/extension.md "What the verdict says"). Tab capture sees what the page draws over
    // the video too, so there it is amber. final: no session follows, nothing more to check.
    const lines = ["A framemark tag is in the picture, but these frames don't match any signed video "
      + "registered under it: the picture was changed, or the tag was copied onto another video."];
    if (v.screen) {
      return { level: "amber", title: "Doesn't match what was signed", final: true, lines: [...lines, SCREEN_NOTE] };
    }
    return { level: "red", title: "Changed since signing", final: true, lines };
  }

  const { manifest: m, status, check } = v;
  const cid = m.creatorId;
  const lines = [];
  const who = signerName(v.identity ?? {}, cid);

  // Frames first: a changed video is red whoever signed it. An excerpt (part of the signed
  // video, in order) is amber, below: what it shows was signed, but not all that was.
  if (check && check.bad > 0) {
    const what = Object.entries(check.counts).filter(([k]) => k !== "ok" && k !== "partial" && k !== "cropped")
      .map(([k, n]) => `${n} ${k.replaceAll("_", " ")}`).join(", ");
    return { level: "red", title: "Changed since signing",
      lines: [`${plural(check.bad, "frame")} of ${check.checked} checked don't match what ${cid} signed (${what}).`,
        ...soundAlso(v.sound)] };
  }

  if (status === null || status === undefined) {
    return { level: "red", title: "Not signed by a registered creator",
      lines: [`'${cid}' is not a registry identity (unregistered_creator).`] };
  }
  if (C.WARNING_STATUSES.includes(status)) {
    const [reason, template] = C.WARNING_STATUS_TEXT[status];
    const red = soundRed(v.sound, cid);
    if (red) return red;
    const sound = soundLines(v.sound);
    return { level: "amber", title: `Partly unverified · ${sound.both ? "picture and sound" : "picture"} signed by ${who}`,
      lines: [...sound.lines, `${fill(template, cid)} (${reason})`] };
  }
  if (!C.TRUSTED_STATUSES.includes(status)) {
    const known = C.UNTRUSTED_STATUS_TEXT[status];
    const text = known ? fill(known[2], cid) : `Key status '${status}' is not trusted.`;
    return { level: "red", title: "Signature not trusted", lines: [text] };
  }

  const red = soundRed(v.sound, cid);
  if (red) return red;
  const sound = soundLines(v.sound);
  const signed = sound.both ? "picture and sound signed by" : "picture signed by";
  let level = "green";
  let title = `${signed[0].toUpperCase()}${signed.slice(1)} ${who}`;
  lines.push(...sound.lines);
  if (sound.amber) {
    level = "amber";
    title = `Sound muted in places · ${signed} ${who}`;
  }
  if (v.delegation) lines.push(`Signed for ${cid} by ${v.delegation.operator} (a delegated key, expires ${v.delegation.expires_at}).`);
  if (status === "retired") lines.push("Signed with a key the creator has since retired.");
  if (v.anchor) {
    const event = v.anchor.key_event ? `before the key was ${v.anchor.key_event}` : "while the identity was verified";
    lines.push(`Signed ${event}, anchored at ${v.anchor.logged_at}.`);
  }
  if (C.NOTED_STATUSES.includes(status)) {
    level = "amber";
    const [, template] = C.NOTED_STATUS_TEXT[status];
    lines.push(fill(template, cid).replaceAll("{through}", v.anchor?.checked_through ?? "?"));
  }
  if (v.similar && v.similar.length) {
    level = "amber";
    lines.push(`Lookalike: '${cid}' looks like ${v.similar.join(", ")} (a different registered creator).`);
  }
  if (check && check.partialFrames > 0) {
    level = "amber";
    title = `Partly matches · ${signed} ${who}`;
    const share = check.tileShare === null ? "" : `, about ${Math.round(check.tileShare * 100)}% of each picture`;
    lines.push(`${plural(check.partialFrames, "frame")} match only where nothing is drawn over the picture${share}.`);
  }
  if (check && check.croppedFrames > 0) {
    // segments CROPPED (format 4): a vertical or square cut of the signed picture. Amber, never
    // green, because what was cut away wasn't checked; it outranks "partly matches".
    level = "amber";
    title = `Cropped · ${signed} ${who}`;
    const n = check.croppedFrames;
    lines.push(`${plural(n, "frame")} ${n === 1 ? "is" : "are"} a vertical or square cut of what ${cid} signed: `
      + "only the part shown was checked.");
  }
  const excerpt = check ? excerptLines(check, m, cid) : [];
  if (excerpt.length) {
    // Outranks "partly matches" and "cropped" in the title: missing context is what a viewer
    // most needs told (docs/extension.md "Excerpts").
    level = "amber";
    title = `${check.trimStart > 0 || check.trimEnd > 0 ? "Excerpt" : "Partly signed"} · ${signed} ${who}`;
    lines.push(...excerpt);
  }
  if (check && check.foreignMarks) {
    level = "amber";
    lines.push(`This video ${C.FOREIGN_MARKS_NOTICE}.`);
  }
  if (v.derived) {
    // A "derived from" record (derived.mjs): "Clip of X's video" is a neutral note, never extra
    // green (D9); an edited clip or a false claim is amber, never red (D10).
    if (v.derived.level === "noted") level = "amber";
    lines.push(`${v.derived.label}.`);
  }
  if (check) lines.push(coverageLine(check, v.seconds));
  return { level, title, lines };
}
