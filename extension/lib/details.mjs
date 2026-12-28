// The popup's breakdown of a verdict (docs/extension.md "Details"): one row per claim, like a
// browser's certificate view, because "signed by X" rolls several into one:
// what this computer compared, who checked the signer's identity, what the public record shows,
// and whether anyone outside framemark confirms it.
//
// Each row says who did the check, and a check that didn't happen says so. Every line rests on
// something the extension holds: the frame and sound check, the log entry behind the identity
// (LogMirror.evidence), and the signed head of its log copy. Rows explain a verdict; they never
// change its level (verdict.mjs). Plain words here; ids, entry numbers and times go in
// `technical`. All of it is text: names and ids are chosen by signers.

import * as C from "./constants.mjs";
import { clockRanges, coverageLine, PLATFORM_NAMES, soundLines } from "./verdict.mjs";

const METHODS = { dns: "a DNS record", "well-known": "a file on its website" };
const RELY = "You rely on framemark for this: the extension doesn't repeat the check.";

const ORIGINAL = "This is about who signed the original, not who changed this copy.";
/** The copy isn't what was signed, so the signer's identity and entries say nothing about it. */
const isChanged = ({ check, sound }) => check.bad > 0 || ["changed", "out_of_sync", "added"].includes(sound?.status);

/** brief: the lines the badge's panel shows (badgePanel), always some of `lines`. By default a
 * claim that holds says so by its state alone, and any other gives its reasons. */
const row = (id, label, state, mark, lines, brief = mark === "ok" ? [] : lines) =>
  ({ id, label, state, mark, lines: lines.filter(Boolean), brief: brief.filter(Boolean) });

function dateOf(iso) {
  const d = typeof iso === "number" ? new Date(iso * 1000) : new Date(iso ?? NaN);
  return Number.isNaN(d.getTime()) ? null : d;
}

/** "Dec 22, 2026", in the viewer's time zone. */
function day(iso, timeZone) {
  const d = dateOf(iso);
  return d ? new Intl.DateTimeFormat("en-US", { dateStyle: "medium", timeZone }).format(d) : "an unknown date";
}

/** "2026-12-22 12:00 UTC", for the technical level. */
function utc(iso) {
  const d = dateOf(iso);
  return d ? `${d.toISOString().slice(0, 16).replace("T", " ")} UTC` : "unknown time";
}

function pictureRow({ check, seconds, screen }) {
  if (check.bad > 0) {
    return row("picture", "Picture", "Doesn't match", "bad",
      ["The signature is valid, but this isn't the picture it was made for. Compared on this computer."]);
  }
  const coverage = coverageLine(check, seconds);
  if (screen || check.partialFrames > 0 || check.croppedFrames > 0 || check.trimStart > 0 || check.trimEnd > 0 || check.extra > 0) {
    return row("picture", "Picture", "Matches in part", "note",
      ["The signature is valid, and the part that could be compared matches it. Compared on this computer.", coverage],
      ["The signature is valid, and the part that could be compared matches it. Compared on this computer."]);
  }
  return row("picture", "Picture", "Matches", "ok",
    ["The signature is valid and the picture matches it. Compared on this computer.", coverage]);
}

function soundRow({ sound, soundWanted }) {
  const at = (what, list) => (list?.length ? `${what} at ${clockRanges(list)}.` : `${what}.`);
  const make = (state, mark, lines) => row("sound", "Sound", state, mark, lines);
  const { lines } = soundLines(sound);
  switch (sound ? sound.status : "unsigned") {
    case "unsigned": case "unchecked": return make("Not checked", "none", lines);
    case "match": return make("Matches", "ok", lines);
    case "missing": return make(sound.present ? "Not checked" : "Matches", sound.present ? "none" : "ok", lines);
    case "muted": return make("Muted in places", "note", lines);
    case "changed": return make("Doesn't match", "bad", [at("The sound isn't what was signed", sound.changed)]);
    case "out_of_sync": return make("Out of sync", "bad", [at("The sound doesn't line up with the picture", sound.shifted)]);
    case "added": return make("Doesn't match", "bad", ["The video was signed without sound, and this copy has sound."]);
    default:
      return soundWanted ? make("Not checked yet", "none", lines)
        : make("Not checked", "none", ["The sound isn't checked when the signature isn't trusted."]);
  }
}

/** "framemark checked that the signer controls example.org, through a DNS record, on Dec 22, 2026." */
function proofLine(identity, proof, timeZone) {
  const platform = PLATFORM_NAMES[identity.platform];
  const what = identity.type === "domain" ? identity.creator_id
    : `the ${platform ?? identity.platform} account ${identity.display}`;
  const how = METHODS[proof?.method] ?? (proof?.method === "oauth" ? `a ${platform ?? "platform"} sign-in` : null);
  const when = day(proof?.checked_at ?? identity.verified_at, timeZone);
  if (how === null) return `framemark's record says it checked ${what} on ${when}, but not how.`;
  return `framemark checked that the signer controls ${what}, through ${how}, on ${when}.`;
}

function identityRow(v) {
  const { manifest, status, identity, evidence, timeZone } = v;
  const cid = manifest.creatorId;
  const make = (state, mark, lines) => row("identity", "Identity", state, mark, lines, lines.filter((line) => line !== RELY));
  if (!identity || status === null || status === undefined) {
    return make("Not registered", "bad", [`${cid} isn't registered with framemark, so framemark hasn't checked who this is.`]);
  }
  if (status === "log_stale") {
    return make("Couldn't check", "note", ["This computer's copy of the public record is too old to say who signed this."]);
  }
  if (status === "unregistered") {
    return make("Key not registered", "bad", [`The key that signed this video isn't one registered to ${cid}.`]);
  }
  const lines = [proofLine(identity, evidence?.proof, timeZone)];
  if (identity.verified_name && ["organization", "person"].includes(identity.level)) {
    lines.push(`A reviewer framemark trusts also checked that this is the ${identity.level} ${identity.verified_name}.`);
  }
  if (evidence?.proof && !evidence.proof.same_key) {
    lines.push(`This video was signed with another key registered to ${cid}.`);
  }
  const trusted = C.TRUSTED_STATUSES.includes(status);
  if (identity.identity_status === "failed") {
    return make("Latest check failed", trusted ? "note" : "bad",
      [...lines, `Its latest check, on ${day(identity.verify_failed_at, timeZone)}, failed.`, RELY]);
  }
  if (identity.identity_status !== "fresh") {
    return make("Check out of date", trusted ? "note" : "bad", [...lines, "It hasn't been checked again recently enough.", RELY]);
  }
  if (C.WARNING_STATUSES.includes(status)) return make("Key retired", "note", [...lines, RELY]);
  if (!trusted) return make("Key not trusted", "bad", [...lines, "The key on this video isn't trusted now."]);
  if (isChanged(v)) return make("Checked by framemark", "none", [...lines, ORIGINAL]);
  return make("Checked by framemark", "ok", [...lines, RELY]);
}

function recordRow(v) {
  const { manifest, status, evidence, warning, timeZone } = v, changed = isChanged(v);
  const cid = manifest.creatorId, log = evidence?.log;
  const make = (state, mark, lines, brief) => row("record", "Public record", state, mark, lines, brief);
  if (!evidence) return make("Couldn't check", "note", ["framemark's public record couldn't be read for this video.", warning]);
  if (!log) return make("Couldn't check", "note", ["This computer has no copy of framemark's public record yet.", warning]);
  if (status === "log_stale") {
    return make("Out of date", "note", [`This computer's copy of framemark's public record is from ${day(log.timestamp, timeZone)}.`, warning]);
  }
  if (!evidence.key) {
    return make("No entry", "none", [status === "unregistered" ? `The key that signed this video isn't in the record for ${cid}.`
      : `${cid} has no entry in framemark's public record.`, warning]);
  }
  const what = changed ? "The original" : "This video";
  return make("Checked", warning ? "note" : changed ? "none" : "ok", [
    "The signer's key is in framemark's public record. This computer checked its own copy, and refuses an update that changes earlier entries.",
    evidence.video ? `${what} was added to it on ${day(evidence.video.logged_at, timeZone)}.`
      : `${what} has no entry of its own in that copy.`, warning], [warning]);
}

function witnessRow(log) {
  if (log?.cosigned > 0) {
    return row("witnesses", "Independent witnesses", "Not checked", "none",
      ["This version of the extension doesn't check outside signatures on the public record."]);
  }
  return row("witnesses", "Independent witnesses", "Not available yet", "none",
    ["No outside organization confirms the public record yet. One would show that the record wasn't rewritten, not that the identity check was right."], []);
}

const tagText = (tag) => (Number.isInteger(tag) ? tag.toString(16).padStart(4, "0") : null);
const recordText = (log) => (log ? `${log.size} entries, signed ${utc(log.timestamp)}` : null);
const REGISTRY_HOST = new URL(C.SHIPPED_REGISTRY).host;

function technicalOf({ manifest: m, evidence: e, tag }) {
  const p = e?.proof;
  const where = p?.at ? `, ${p.method === "dns" ? "DNS record" : "file"} ${p.at}` : "";
  return [
    ["Signer", m.creatorId],
    ["Signing key ID", e?.key?.id ?? null],
    ["Key added", e?.key ? `entry ${e.key.index}, ${utc(e.key.added_at)}` : null],
    ["Identity check", p ? `entry ${p.index}, ${utc(p.checked_at)}${where}` : null],
    ["Video name", m.videoId],
    ["Video tag", tagText(tag)],
    ["Video entry", e?.video ? `entry ${e.video.index}, ${utc(e.video.logged_at)}` : "none"],
    ["Signature format", m.format],
    ["Public record", recordText(e?.log)],
    ["Registry", REGISTRY_HOST],
  ].filter(([, v]) => typeof v === "string");
}

/**
 * Inputs: as verdict.verdict(), plus evidence (LogMirror.evidence), tag (the video's 16-bit tag),
 * warning (why the log copy couldn't be refreshed), soundWanted (the sound will be checked), and
 * for "no_match" log (LogMirror.logEvidence). timeZone: for tests; the viewer's by default.
 * Returns { rows: [{ id, label, state, mark: "ok" | "note" | "bad" | "none", lines }],
 * technical: [[name, value]] }, or null when nothing signed was found to break down.
 */
export function details(v) {
  if (v.kind === "no_match") {
    // No candidate matched, so there is no signer to describe (tags are 16 bits, and copyable).
    const not = (id, label, why) => row(id, label, "Not checked", "none", [why]);
    return {
      rows: [
        row("picture", "Picture", "Doesn't match", "bad", ["It isn't the picture of any signed video with this tag. Compared on this computer."]),
        not("sound", "Sound", "There's no matching signed video to compare it with."),
        not("identity", "Identity", "Without a match, the extension can't say who signed this."),
        not("record", "Public record", "There's no signer to look up."),
        witnessRow(v.log),
      ],
      technical: [["Video tag", tagText(v.tag)], ["Public record", recordText(v.log)], ["Registry", REGISTRY_HOST]]
        .filter(([, x]) => typeof x === "string"),
    };
  }
  if (v.kind !== "checked") return null;
  return { rows: [pictureRow(v), soundRow(v), identityRow(v), recordRow(v), witnessRow(v.evidence?.log)], technical: technicalOf(v) };
}

/** A verdict's own lines that no row repeats: the summary above the rows, in both places. */
export function summaryLines(v, d) {
  const below = new Set((d?.rows ?? []).flatMap((r) => r.lines));
  return (Array.isArray(v?.lines) ? v.lines : []).filter((line) => !below.has(line));
}

/** What the expanded badge shows of a verdict and its details(): the same rows and words as the
 * popup, fewer of them, and no technical level. The only part of the details a page's badge script
 * is sent. */
export function badgePanel(v, d) {
  return { title: v.title, lines: summaryLines(v, d),
    rows: (d?.rows ?? []).map((r) => ({ label: r.label, state: r.state, mark: r.mark, text: r.brief.join(" ") })) };
}
