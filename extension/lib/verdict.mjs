// What the extension shows: the trust table of framemark/CLAUDE.md ("Trust statuses and
// colors"), the same mapping as cli_registry.registry_verdict, in four colors:
//
//   green  "Signed by X · level"      trusted key, every checked frame matches
//   amber  noted / partial / cropped / lookalike / foreign marks / retired_unanchored / tab capture /
//          an edited or false "derived from" claim (a matching one is a neutral line)
//   grey   no signature found, protected video, nothing could be checked
//   red    "Changed since signing" (frames that don't match, or a tag no signed video under it
//          matches), or a key that is not trusted
//
// Never "authentic" or "verified": a signature says who signed these pixels, not whether
// what they show is true (tests/test_extension_check.py checks the wording).

import * as C from "./constants.mjs";
import { skeleton } from "./registry.mjs";

export const ASSURANCE_LABELS = { organization: "verified organization", person: "verified person",
  domain: "domain verified", account: "account verified" };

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

export function verdict(v) {
  const out = verdictOf(v);
  if (!v.screen || v.kind !== "checked") return out;
  // Tab capture sees the page's composited output, so a full match is still only partial.
  if (out.level === "green") {
    out.level = "amber";
    out.title = out.title.replace(/^Signed by /, "Partly matches · signed by ");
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
  const ident = v.identity ?? {};
  let who = ident.verified_name || ident.display || cid;
  if (ASSURANCE_LABELS[ident.level]) who = `${who} · ${ASSURANCE_LABELS[ident.level]}`;

  // Frames first: a changed or trimmed video is red whoever signed it.
  const trimmed = check && (check.trimStart > 0 || check.trimEnd > 0);
  if (check && (check.bad > 0 || trimmed)) {
    const out = [];
    if (check.bad > 0) {
      const what = Object.entries(check.counts).filter(([k]) => k !== "ok" && k !== "partial" && k !== "cropped")
        .map(([k, n]) => `${n} ${k.replaceAll("_", " ")}`).join(", ");
      out.push(`${plural(check.bad, "frame")} of ${check.checked} checked don't match what ${cid} signed (${what}).`);
    }
    const secs = (frames) => `${Number((frames / m.fps).toFixed(1))} s`;
    if (check.trimStart > 0) out.push(`This copy starts ${secs(check.trimStart)} into what was signed: its opening is missing.`);
    if (check.trimEnd > 0) out.push(`This copy ends ${secs(check.trimEnd)} before what was signed: its ending is missing.`);
    return { level: "red", title: "Changed since signing", lines: out };
  }

  if (status === null || status === undefined) {
    return { level: "red", title: "Not signed by a registered creator",
      lines: [`'${cid}' is not a registry identity (unregistered_creator).`] };
  }
  if (C.WARNING_STATUSES.includes(status)) {
    const [reason, template] = C.WARNING_STATUS_TEXT[status];
    return { level: "amber", title: `Partly unverified · signed by ${who}`, lines: [`${fill(template, cid)} (${reason})`] };
  }
  if (!C.TRUSTED_STATUSES.includes(status)) {
    const known = C.UNTRUSTED_STATUS_TEXT[status];
    const text = known ? fill(known[2], cid) : `Key status '${status}' is not trusted.`;
    return { level: "red", title: "Signature not trusted", lines: [text] };
  }

  let level = "green";
  let title = `Signed by ${who}`;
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
    title = `Partly matches · signed by ${who}`;
    const share = check.tileShare === null ? "" : `, about ${Math.round(check.tileShare * 100)}% of each picture`;
    lines.push(`${plural(check.partialFrames, "frame")} match only where nothing is drawn over the picture${share}.`);
  }
  if (check && check.croppedFrames > 0) {
    // segments CROPPED (format 4): a vertical or square cut of the signed picture. Amber, never
    // green, because what was cut away wasn't checked; it outranks "partly matches".
    level = "amber";
    title = `Cropped · signed by ${who}`;
    const n = check.croppedFrames;
    lines.push(`${plural(n, "frame")} ${n === 1 ? "is" : "are"} a vertical or square cut of what ${cid} signed: `
      + "only the part shown was checked.");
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
  if (check) {
    const s = Math.round(v.seconds ?? 0);
    const secs = !s ? "" : s < 60 ? ` (about ${s} s of video)` : ` (about ${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")} of video)`;
    lines.push(`Checked ${plural(check.checked, "frame")}${secs}${check.complete ? ", through the end" : ""}.`);
  }
  return { level, title, lines };
}
