// framemark.registry's state machine in JS: apply_entry, CreatorState (settled, under_policy,
// identity), evaluate_key, check_anchor and the helpers they use.
//
// This is protocol. The server and every client replay the same log with this logic and must
// reach the same answer, so this is a line-by-line port of framemark/registry.py, values and
// all (Python ints vs floats, truthiness, datetime.fromisoformat). Change it only together with
// registry.py; tests/test_extension_trust.py replays generated and fuzzed logs through both and
// compares every accept/reject, every state and every key status.
//
// Errors: RegistryError where Python raises RegistryError. Any other exception stands for the
// TypeError/AttributeError/KeyError Python would raise on malformed data: either way the
// entry is rejected, as the server would have rejected it.

import * as C from "./constants.mjs";
import { b64, ed25519Verify, enc, hex, sha256Sync, unb64 } from "./crypto.mjs";
import {
  PyFloat, dict, dumps, dumpsUtf8, get, inTuple, isDict, isInt, isList, isPrintable, isStr, loadsUtf8, mapGet,
  or, pyEq, pyLen, strip, truthy,
} from "./pyjson.mjs";
import { DAYS, PyDateTime, PyTimeError, PyTypeError, fromIsoformat } from "./pytime.mjs";
import { leafHashSync, verifyInclusionSync, ProofError } from "./translog.mjs";

export class RegistryError extends Error {}

/** For error messages built from record values, which may be any JSON value. */
const fmt = (v) => {
  try { return typeof v === "string" ? v : dumps(v); } catch { return "?"; }
};
export class AnchorIdentityNotFresh extends RegistryError {}

const US = 1_000_000n;
const SEC = (s) => BigInt(s) * US;
export const RECOVERY_DELAY = SEC(C.RECOVERY_DELAY_SECONDS);
export const DELEGATE_MAX_LIFETIME = SEC(C.DELEGATE_MAX_LIFETIME_SECONDS);

export const KeyStatus = Object.freeze({
  ACTIVE: "active", PENDING: "pending", RETIRED: "retired", REVOKED: "revoked",
  EXPIRED: "expired", DELEGATED: "delegated", DISPUTED: "disputed",
});

export class TrustPolicy {
  constructor({
    domainMaxAge = SEC(C.POLICY.domain_max_age_seconds),
    platformMaxAge = SEC(C.POLICY.platform_max_age_seconds),
    maxLogAge = SEC(C.POLICY.max_log_age_seconds),
    retiredCutover = fromIsoformat(C.POLICY.retired_cutover),
  } = {}) {
    Object.assign(this, { domainMaxAge, platformMaxAge, maxLogAge, retiredCutover });
  }

  identityMaxAge(creatorId) {
    return creatorIdType(creatorId) === "domain" ? this.domainMaxAge : this.platformMaxAge;
  }
}

// registry.parse_timestamp: record times (logged_at, expires_at, compromised_since, ...) in one
// format, YYYY-MM-DDTHH:MM:SS[.ffffff] with Z or +HH:MM, built from their parts. Not
// fromIsoformat: Python's fromisoformat changed in a 3.13 patch release, so the registry no
// longer uses it for records (docs/trust-registry.md §4.4). JS \d is ASCII-only.
const TIMESTAMP = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,6}))?(?:(Z)|([+-])(\d{2}):(\d{2}))$/;
export const TIMESTAMP_FORMAT = "YYYY-MM-DDTHH:MM:SS[.ffffff] with Z or +HH:MM";

export function parseTimestamp(value) {
  const m = typeof value === "string" ? TIMESTAMP.exec(value) : null;
  const shown = () => (typeof value === "string" ? JSON.stringify(value).slice(0, 60) : String(value));
  if (!m) throw new RegistryError(`timestamp must be ${TIMESTAMP_FORMAT}, not ${shown()}`);
  const [, y, mo, d, h, mi, sec, frac, z, sign, oh, om] = m;
  let offset;
  if (z || (oh === "00" && om === "00")) offset = 0n;            // a zero offset is UTC
  else if (Number(oh) > 23 || Number(om) > 59) throw new RegistryError(`timestamp offset out of range: ${shown()}`);
  else offset = (sign === "-" ? -1n : 1n) * (BigInt(oh) * 3600n + BigInt(om) * 60n) * 1_000_000n;
  try {
    return PyDateTime.fromParts(Number(y), Number(mo), Number(d), Number(h), Number(mi), Number(sec),
      Number((frac ?? "0").padEnd(6, "0")), offset);
  } catch (e) {
    if (e instanceof PyTimeError) throw new RegistryError(`timestamp is not a real time: ${shown()}`);
    throw e;
  }
}

/** registry._parse_time: a record time, or null if missing or unreadable (callers fail closed). */
function parseTimeOrNull(value) {
  if (!truthy(value)) return null;
  try {
    return parseTimestamp(value);
  } catch (e) {
    if (e instanceof RegistryError) return null;
    throw e;
  }
}
export const DEFAULT_POLICY = new TrustPolicy();

// ---- identifiers -----------------------------------------------------------------------------

// Python's `$` also matches before one trailing newline; JS's doesn't, hence the \n?.
const LABEL = /^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\n?$/;
const PLATFORM_SUBJECT = /^[A-Za-z0-9_.\-]{1,128}\n?$/;

export function creatorIdType(cid) {
  return cid.includes(":") ? cid.split(":", 1)[0] : "domain";
}

const isAsciiStr = (s) => /^[\x00-\x7f]*$/.test(s);
const asciiLower = (s) => s.replace(/[A-Z]/g, (c) => c.toLowerCase());

/** registry.normalize_creator_id for the inputs it accepts; RegistryError otherwise. Non-ASCII
 * domains are refused before lower(), which only changes what error a non-ASCII id gets. */
export function normalizeCreatorId(cid) {
  if (cid.includes(":")) {
    const s = strip(cid), i = s.indexOf(":");
    const platform = i < 0 ? s : s.slice(0, i), subject = i < 0 ? "" : s.slice(i + 1);
    const p = isAsciiStr(platform) ? asciiLower(platform) : platform.toLowerCase();
    if (!C.PLATFORMS.includes(p)) throw new RegistryError(`unknown platform ${p}`);
    if (!PLATFORM_SUBJECT.test(subject)) throw new RegistryError("platform account id must be 1-128 of A-Z a-z 0-9 _ . -");
    return `${p}:${subject}`;
  }
  let s = strip(cid).replace(/\.+$/, "");
  if (!isAsciiStr(s)) {
    // Python lowers first: a few non-ASCII letters (the Kelvin sign) lower to ASCII ones.
    s = s.toLowerCase();
    if (!isAsciiStr(s)) throw new RegistryError("creator_id must be an ASCII domain name");
  } else {
    s = asciiLower(s);
  }
  if (s.length > 253) throw new RegistryError("creator_id too long");
  const labels = s.split(".");
  if (labels.length < 2) throw new RegistryError("creator_id must be a domain name such as example.com");
  for (const label of labels) {
    if (!LABEL.test(label)) throw new RegistryError(`invalid domain label ${label}`);
    if (label.startsWith("xn--")) throw new RegistryError("punycode (xn--) labels are not accepted");
  }
  if (/^[0-9]+$/.test(labels[labels.length - 1])) throw new RegistryError("creator_id must be a domain name, not an IP address");
  return s;
}

/** registry.skeleton for ids the registry can hold (ASCII domains, platform ids); null for
 * others (non-ASCII or punycode), which can't be registered. */
export function skeleton(cid) {
  if (cid.includes(":")) return cid;
  if (!isAsciiStr(cid) || cid.includes("xn--")) return null;
  let s = [...cid].map((c) => C.SKELETON_ASCII[c] ?? c).join("");
  for (const [a, b] of C.SKELETON_SUBS) s = s.split(a).join(b);
  return s;
}

// ---- keys and signatures ---------------------------------------------------------------------

/** translog.key_id_for: strict base64, hex SHA-256. Throws on bad base64 (Python ValueError). */
export function keyIdFor(publicKeyB64) {
  if (typeof publicKeyB64 !== "string") throw new TypeError("key must be a str");
  return hex(sha256Sync(unb64(publicKeyB64)));
}

/** Ed25519 checks are async in WebCrypto; replay batches them through this cache, filled by
 * prepareSignatures() before the synchronous state machine runs. */
const sigCache = new Map();
const sigKey = (pub, sig, msg) => `${pub}|${sig}|${b64(msg)}`;

function verifySync(pubB64, sigBytes, msg) {
  const k = sigKey(pubB64, b64(sigBytes), msg);
  if (!sigCache.has(k)) throw new Error(`signature not prepared (${pubB64.slice(0, 8)}…)`);
  return sigCache.get(k);
}

/** registry._sig_valid */
function sigValid(record, sigs, publicKeyB64) {
  const kid = keyIdFor(publicKeyB64);
  const payload = new Uint8Array([...enc.encode(C.SIG_CONTEXT), ...dumpsUtf8(record)]);
  for (const s of sigs) {
    if (!isDict(s)) throw new TypeError("signature entry is not a dict");
    if (!pyEq(get(s, "key_id"), kid)) continue;
    if (!("sig" in s)) return false;                       // KeyError: caught, False
    const sig = s.sig;
    if (typeof sig !== "string") throw new TypeError("sig must be a str");
    let raw;
    try { raw = unb64(sig); } catch { return false; }      // ValueError: caught, False
    return verifySync(publicKeyB64, raw, payload);
  }
  return false;
}

/** registry._require_key. Python decodes leniently here (b64decode drops characters outside
 * the alphabet); such a key then fails key_id_for's strict decode, which is a plain
 * ValueError rather than a RegistryError. Either way the entry is refused. */
function requireKey(record, field = "public_key_b64") {
  const v = get(record, field);
  if (!isStr(v)) throw new RegistryError(`record missing ${field}`);
  let raw = null;
  try { raw = unb64(v); } catch {
    try { raw = unb64(v.replace(/[^A-Za-z0-9+/=]/g, "")); } catch { raw = null; }
  }
  if (raw === null || raw.length !== 32) throw new RegistryError(`invalid public key in ${field}`);
  return v;
}

// ---- state -------------------------------------------------------------------------------------

const KEYINFO_FIELDS = ["key_id", "public_key_b64", "status", "added_index", "added_at", "ended_index",
  "ended_at", "reason", "compromised_since", "expires_at", "delegate"];

function newKey(kid, b64, status, index, at) {
  return { key_id: kid, public_key_b64: b64, status, added_index: index, added_at: at, ended_index: null,
    ended_at: null, reason: null, compromised_since: null, expires_at: null, delegate: null };
}

const clone = (v) => (v === null || typeof v !== "object" || v instanceof PyFloat ? v
  : isList(v) ? v.map(clone) : dict(Object.entries(v).map(([k, x]) => [k, clone(x)])));

export class CreatorState {
  constructor(creatorId) {
    this.creator_id = creatorId;
    this.keys = new Map();          // key_id -> KeyInfo (insertion order = Python dict order)
    this.head = null;
    this.entry_indexes = [];
    this.proof_methods = [];
    this.profile = null;
    this.attestations = [];
    this.pending = [];
    this.vetoed = [];
    this.disputes = [];
    this.verified_at = null;
    this.verify_failed_at = null;
    this.unconfirmed_since = null;   // CreatorState.unconfirmed_since: a domain proved only at registration
  }

  copy() {
    const s = new CreatorState(this.creator_id);
    for (const [k, v] of this.keys) {
      const c = {};
      for (const f of KEYINFO_FIELDS) c[f] = clone(v[f]);
      s.keys.set(k, c);
    }
    s.head = this.head;
    s.entry_indexes = [...this.entry_indexes];
    s.proof_methods = [...this.proof_methods];
    s.profile = this.profile ? clone(this.profile) : null;
    for (const f of ["attestations", "pending", "vetoed", "disputes"]) s[f] = this[f].map(clone);
    s.verified_at = this.verified_at;
    s.verify_failed_at = this.verify_failed_at;
    s.unconfirmed_since = this.unconfirmed_since;
    return s;
  }

  /** CreatorState.from_dict (of toDict's output, as parsed by pyjson.loads) */
  static fromDict(d) {
    const s = new CreatorState(d.creator_id);
    for (const k of d.keys) {
      const c = {};
      for (const f of KEYINFO_FIELDS) c[f] = get(k, f);
      s.keys.set(c.key_id, c);
    }
    s.head = get(d, "head");
    s.entry_indexes = [...get(d, "entry_indexes", [])];
    s.proof_methods = [...get(d, "proof_methods", [])];
    s.profile = get(d, "profile");
    for (const f of ["attestations", "pending", "vetoed", "disputes"]) s[f] = [...get(d, f, [])];
    s.verified_at = get(d, "verified_at");
    s.verify_failed_at = get(d, "verify_failed_at");
    s.unconfirmed_since = get(d, "unconfirmed_since");
    return s;
  }

  /** CreatorState.to_dict, for comparing with Python and for storage */
  toDict() {
    const keys = [...this.keys.values()].sort((a, b) => a.added_index - b.added_index)
      .map((k) => dict(KEYINFO_FIELDS.map((f) => [f, k[f]])));
    return dict([["creator_id", this.creator_id], ["keys", keys], ["head", this.head],
      ["entry_indexes", [...this.entry_indexes]], ["proof_methods", [...this.proof_methods]],
      ["profile", this.profile && truthy(this.profile) ? this.profile : null], ["attestations", this.attestations],
      ["pending", this.pending], ["vetoed", this.vetoed], ["disputes", this.disputes],
      ["verified_at", this.verified_at], ["verify_failed_at", this.verify_failed_at],
      ["unconfirmed_since", this.unconfirmed_since]]);
  }

  /** CreatorState.settled */
  settled(at = PyDateTime.nowUtc()) {
    const s = this.copy();
    for (const p of [...s.pending]) {
      if (parseTimestamp(get(p, "effective_at")).gt(at)) continue;
      for (const sup of truthy(get(p, "supersedes")) ? p.supersedes : []) {
        const info = mapGet(s.keys, get(sup, "key_id"));
        if (info === null || info.status === KeyStatus.REVOKED || info.status === KeyStatus.PENDING) continue;
        const reason = or(get(sup, "reason"), "superseded");
        if (inTuple(reason, C.UNTRUSTED_END_REASONS)) {
          info.status = KeyStatus.REVOKED;
          info.compromised_since = get(sup, "compromised_since");
          revokeDelegatesOf(s, info.key_id, p.index, p.effective_at);
        } else if (info.status === KeyStatus.RETIRED) {
          continue;
        } else {
          info.status = KeyStatus.RETIRED;
        }
        info.ended_index = p.index;
        info.ended_at = p.effective_at;
        info.reason = reason;
      }
      const key = mapGet(s.keys, p.key_id);
      if (key !== null && key.status === KeyStatus.PENDING) key.status = KeyStatus.ACTIVE;
      if (truthy(get(p, "profile"))) s.profile = p.profile;
      if (truthy(get(p, "proof_method"))) s.proof_methods.push(p.proof_method);
      if (truthy(get(p, "verified_at"))) {
        s.verified_at = p.verified_at;
        s.verify_failed_at = null;
        if (creatorIdType(s.creator_id) === "domain") s.unconfirmed_since = p.verified_at;
      }
      s.pending.splice(s.pending.indexOf(p), 1);
    }
    for (const k of s.keys.values()) {
      if (truthy(k.expires_at) && [KeyStatus.ACTIVE, KeyStatus.RETIRED, KeyStatus.DELEGATED].includes(k.status)
          && parseTimestamp(k.expires_at).le(at)) {
        k.status = KeyStatus.EXPIRED;
        if (k.ended_at === null) {
          k.ended_at = k.expires_at;
          k.reason = "expired";
        }
      }
    }
    return s;
  }

  activeKeys() {
    return [...this.keys.values()].filter((k) => k.status === KeyStatus.ACTIVE)
      .sort((a, b) => b.added_index - a.added_index);
  }

  keyFor(publicKeyB64) {
    let kid;
    try { kid = keyIdFor(publicKeyB64); } catch { return null; }
    return this.keys.get(kid) ?? null;
  }

  /** CreatorState.under_policy */
  underPolicy(trustedAttesters = new Set()) {
    const untrusted = this.disputes.filter((d) => !trustedAttesters.has(d.attester_key_id));
    const s = this.copy();
    if (!untrusted.length) return s;
    const first = Math.min(...untrusted.map((d) => d.index));
    const touched = new Set();
    for (const d of untrusted) {
      touched.add(d.activated_key_id);
      for (const k of d.ended_key_ids ?? []) touched.add(k);
      for (const k of d.cancelled_key_ids ?? []) touched.add(k);
    }
    for (const k of s.keys.values()) {
      if ((touched.has(k.key_id) || k.added_index > first) && k.status !== KeyStatus.REVOKED) {
        k.status = KeyStatus.DISPUTED;
      }
    }
    return s;
  }

  /** CreatorState.identity_status: "fresh", "stale" or "failed" */
  identityStatus(policy, now = PyDateTime.nowUtc()) {
    if (this.verify_failed_at && (!this.verified_at || this.verify_failed_at >= this.verified_at)) return "failed";
    if (!this.verified_at || now.minus(parseTimestamp(this.verified_at)) > policy.identityMaxAge(this.creator_id)) {
      return "stale";
    }
    return "fresh";
  }

  /** CreatorState.identity: what to show viewers */
  identity(trustedAttesters = new Set(), now = PyDateTime.nowUtc(), policy = DEFAULT_POLICY) {
    const kind = creatorIdType(this.creator_id);
    const profile = this.profile ?? {};
    const handle = get(profile, "handle");
    const display = kind === "domain" ? this.creator_id : truthy(handle) ? "@" + handle : this.creator_id;
    const active = this.attestations.filter((a) => {
      if (get(a, "revoked_index") !== null || !trustedAttesters.has(a.attester_key_id)) return false;
      const exp = get(a, "expires_at");
      return !(truthy(exp) && parseTimestamp(exp).le(now));
    });
    const rank = (a) => (inTuple(get(a.claim, "level"), ["organization", "person"]) ? 2 : 0);
    let best = null;
    for (const a of active) {
      if (best === null || rank(a) > rank(best) || (rank(a) === rank(best) && a.index > best.index)) best = a;
    }
    return {
      creator_id: this.creator_id,
      type: kind,
      platform: kind === "domain" ? null : kind,
      display,
      display_name: get(profile, "display_name"),
      profile_url: get(profile, "profile_url"),
      level: best ? best.claim.level : kind === "domain" ? "domain" : "account",
      verified_name: best ? get(best.claim, "name") : null,
      verified_by: best ? best.attester_key_id : null,
      pending: this.pending.map((p) => ({ index: p.index, key_id: p.key_id, effective_at: p.effective_at })),
      disputes: this.disputes.map((d) => ({ index: d.index, dispute_id: d.dispute_id, reason: d.reason,
        summary: d.summary, attester_key_id: d.attester_key_id, trusted: trustedAttesters.has(d.attester_key_id),
        logged_at: d.logged_at })),
      contested: this.disputes.some((d) => !trustedAttesters.has(d.attester_key_id)),
      verified_at: this.verified_at,
      verify_failed_at: this.verify_failed_at,
      identity_status: this.identityStatus(policy, now),
      unconfirmed_since: this.unconfirmed_since,
    };
  }
}

function revokeDelegatesOf(state, kid, index, at) {
  for (const k of state.keys.values()) {
    if (k.delegate && get(k.delegate, "delegated_by") === kid && k.status !== KeyStatus.REVOKED) {
      k.status = KeyStatus.REVOKED;
      k.reason = C.DELEGATE_AUTHORISER_REVOKED;
      k.ended_index = index;
      k.ended_at = at;
    }
  }
}

// ---- entries ---------------------------------------------------------------------------------

/** registry.parse_entry */
export function parseEntry(leaf) {
  let entry;
  try {
    entry = loadsUtf8(leaf);
  } catch (e) {
    throw new RegistryError(`entry is not valid JSON: ${e.message}`);
  }
  if (!isDict(entry) || !pyEq(get(entry, "v"), C.ENTRY_VERSION)) throw new RegistryError("unsupported entry version");
  if (!isDict(get(entry, "record")) || !isList(get(entry, "signatures"))) {
    throw new RegistryError("entry missing record or signatures");
  }
  return entry;
}

function checkIdentityProof(cid, proof, b64key, what) {
  const kind = creatorIdType(cid);
  if (kind === "domain") {
    if (!isDict(proof) || !inTuple(get(proof, "method"), ["dns", "well-known"])) {
      throw new RegistryError(`${what} requires domain proof evidence`);
    }
    if (!pyEq(get(proof, "key_id"), keyIdFor(b64key))) throw new RegistryError("domain proof is for a different key");
    return null;
  }
  if (!isDict(proof) || !pyEq(get(proof, "method"), "oauth") || !pyEq(get(proof, "provider"), kind)
      || !pyEq(get(proof, "subject"), cid.slice(cid.indexOf(":") + 1))) {
    throw new RegistryError(`${what} requires a platform sign-in proof for this exact account`);
  }
  if (!pyEq(get(proof, "key_id"), keyIdFor(b64key))) throw new RegistryError("platform proof is for a different key");
  return dict([["handle", get(proof, "handle")], ["display_name", get(proof, "display_name")],
    ["profile_url", get(proof, "profile_url")], ["platform", kind]]);
}

/** Every (public key, signature, payload) an entry could need checked, for prepareSignatures. */
function signatureJobs(leaf, state) {
  let entry;
  try { entry = parseEntry(leaf); } catch { return []; }
  const { record, signatures } = entry;
  let payload;
  try {
    payload = new Uint8Array([...enc.encode(C.SIG_CONTEXT), ...dumpsUtf8(record)]);
  } catch { return []; }
  const keys = new Set();
  for (const f of ["public_key_b64", "attester_public_key_b64", "delegate_public_key_b64"]) {
    if (isStr(record[f])) keys.add(record[f]);
  }
  if (state) {
    for (const k of state.keys.values()) keys.add(k.public_key_b64);
    for (const a of state.attestations) if (isStr(a.attester_public_key_b64)) keys.add(a.attester_public_key_b64);
  }
  const jobs = [];
  for (const pub of keys) {
    let kid, rawPub;
    try { kid = keyIdFor(pub); rawPub = unb64(pub); } catch { continue; }
    for (const s of signatures) {
      if (!isDict(s) || s.key_id !== kid || !isStr(s.sig)) continue;
      let raw;
      try { raw = unb64(s.sig); } catch { continue; }
      jobs.push({ pub, rawPub, raw, payload });
      break;
    }
  }
  return jobs;
}

/** Check, asynchronously, every signature applyEntry may ask about for this leaf. */
export async function prepareSignatures(leaf, state) {
  for (const j of signatureJobs(leaf, state)) {
    const k = sigKey(j.pub, b64(j.raw), j.payload);
    if (!sigCache.has(k)) sigCache.set(k, await ed25519Verify(j.rawPub, j.raw, j.payload));
  }
}

export function clearSignatureCache() { sigCache.clear(); }

const parseLogged = (logged) => {
  try {
    return parseTimestamp(logged);
  } catch (e) {
    if (e instanceof PyTimeError || e instanceof PyTypeError) throw new RegistryError("entry has no valid logged_at");
    throw e;
  }
};

/** registry.apply_entry. Signatures must have been prepared (prepareSignatures). */
export function applyEntry(state, leaf, index, { keyOwner = null } = {}) {
  const entry = parseEntry(leaf);
  const record = entry.record, sigs = entry.signatures;
  const rtype = get(record, "type");
  if (!inTuple(rtype, C.RECORD_TYPES)) throw new RegistryError(`unknown record type ${fmt(rtype)}`);
  const cid = get(record, "creator_id");
  let canonical = false;
  if (isStr(cid)) {
    try { canonical = normalizeCreatorId(cid) === cid; } catch (e) {
      if (e instanceof RegistryError) throw e;
      throw e;
    }
  }
  if (!canonical) throw new RegistryError("creator_id is not in canonical form");
  if (state !== null && state.creator_id !== cid) throw new RegistryError("entry belongs to a different creator");
  if (C.UNCHAINED_TYPES.includes(rtype)) return applyAnchor(state, entry);
  const expectedPrev = state ? state.head : null;
  if (!pyEq(get(record, "prev"), expectedPrev)) {
    throw new RegistryError("prev does not match the creator's latest entry (stale or replayed record)");
  }
  const loggedAt = or(get(entry, "logged_at"), "");
  const loggedDt = parseLogged(loggedAt);
  const neu = state ? state.settled(loggedDt) : new CreatorState(cid);

  const addKey = (b64key, status = KeyStatus.ACTIVE) => {
    const kid = keyIdFor(b64key);
    if (neu.keys.has(kid)) throw new RegistryError("key is already registered for this creator (revoked keys cannot return)");
    if (keyOwner) {
      const owner = keyOwner(kid);
      if (owner !== null && owner !== undefined && owner !== cid) throw new RegistryError("key is already registered to another creator");
    }
    neu.keys.set(kid, newKey(kid, b64key, status, index, loggedAt));
  };

  const endKey = (kid, reason, compromisedSince = null) => {
    const info = mapGet(neu.keys, kid);
    if (info === null) throw new RegistryError(`unknown key ${fmt(kid)}`);
    if (info.status === KeyStatus.REVOKED) throw new RegistryError("key is already revoked");
    if (!inTuple(reason, C.REVOKE_REASONS)) throw new RegistryError("reason must be one of REVOKE_REASONS");
    if (inTuple(reason, C.UNTRUSTED_END_REASONS)) {
      info.status = KeyStatus.REVOKED;
      info.compromised_since = compromisedSince;
      revokeDelegatesOf(neu, kid, index, loggedAt);
    } else if (info.status === KeyStatus.RETIRED || info.status === KeyStatus.EXPIRED) {
      throw new RegistryError("key is already retired");
    } else {
      info.status = KeyStatus.RETIRED;
    }
    info.ended_index = index;
    info.ended_at = loggedAt;
    info.reason = reason;
  };

  const activeSigner = (kid) => {
    const info = mapGet(neu.keys, or(kid, ""));
    if (info === null || info.status !== KeyStatus.ACTIVE) throw new RegistryError("signer is not an active key of this creator");
    if (!sigValid(record, sigs, info.public_key_b64)) throw new RegistryError("missing or invalid signature by the authorizing key");
    return info;
  };

  const listOf = (v) => {
    if (!truthy(v)) return [];
    if (isList(v)) return v;
    throw new TypeError("expected a list");
  };

  if (rtype === "register") {
    const b64key = requireKey(record);
    if (!sigValid(record, sigs, b64key)) throw new RegistryError("register must be signed by the key being registered");
    const proof = get(entry, "proof");
    const profile = checkIdentityProof(cid, proof, b64key, "register");
    const supersedes = or(get(record, "supersedes"), []);
    if (truthy(supersedes) && state === null) throw new RegistryError("nothing to supersede for a new creator");
    const current = neu.activeKeys();
    const coSigned = current.some((k) => sigValid(record, sigs, k.public_key_b64));
    if (current.length && !coSigned) {
      if (neu.pending.length) throw new RegistryError("a re-registration is already pending for this creator");
      for (const sup of listOf(supersedes)) {
        const info = mapGet(neu.keys, or(get(sup, "key_id"), ""));
        if (info === null || info.status === KeyStatus.REVOKED) throw new RegistryError("supersedes an unknown or already revoked key");
        if (!inTuple(or(get(sup, "reason"), "superseded"), C.REVOKE_REASONS)) throw new RegistryError("bad reason");
      }
      addKey(b64key, KeyStatus.PENDING);
      neu.pending.push(dict([["index", index], ["key_id", keyIdFor(b64key)],
        ["effective_at", loggedDt.plus(RECOVERY_DELAY).isoformat()], ["supersedes", supersedes],
        ["profile", profile], ["proof_method", proof.method], ["verified_at", loggedAt]]));
    } else {
      for (const sup of listOf(supersedes)) {
        endKey(get(sup, "key_id"), get(sup, "reason", "superseded"), get(sup, "compromised_since"));
      }
      addKey(b64key);
      if (truthy(profile)) neu.profile = profile;
      neu.proof_methods.push(proof.method);
      neu.verified_at = loggedAt;
      neu.verify_failed_at = null;
      if (creatorIdType(cid) === "domain") neu.unconfirmed_since = loggedAt;
    }
  } else if (rtype === "add_key") {
    if (state === null) throw new RegistryError("creator must register before adding keys");
    activeSigner(get(record, "signer_key_id"));
    const b64key = requireKey(record);
    if (!sigValid(record, sigs, b64key)) throw new RegistryError("add_key must also be signed by the new key");
    addKey(b64key);
    const exp = get(record, "expires_at");
    if (exp !== null) {
      let expDt;
      try { expDt = parseTimestamp(exp); } catch { throw new RegistryError(`expires_at must be a timezone-aware ISO-8601 time (${TIMESTAMP_FORMAT})`); }
      if (!expDt.aware || expDt.le(loggedDt)) {
        throw new RegistryError("expires_at must be a timezone-aware time after the entry is logged");
      }
      neu.keys.get(keyIdFor(b64key)).expires_at = expDt.isoformat();
    }
  } else if (rtype === "delegate") {
    applyDelegate(neu, record, sigs, loggedDt, activeSigner, addKey);
  } else if (rtype === "rotate") {
    if (state === null) throw new RegistryError("creator must register before rotating");
    const old = activeSigner(get(record, "old_key_id"));
    const b64key = requireKey(record);
    if (!sigValid(record, sigs, b64key)) throw new RegistryError("rotate must also be signed by the new key");
    addKey(b64key);
    endKey(old.key_id, "superseded");
  } else if (rtype === "revoke") {
    if (state === null) throw new RegistryError("creator is not registered");
    const target = mapGet(neu.keys, or(get(record, "key_id"), ""));
    if (target === null) throw new RegistryError("unknown key");
    const authorized = sigValid(record, sigs, target.public_key_b64)
      || neu.activeKeys().some((k) => sigValid(record, sigs, k.public_key_b64));
    if (!authorized) throw new RegistryError("revoke must be signed by the key itself or an active key");
    endKey(target.key_id, or(get(record, "reason"), ""), get(record, "compromised_since"));
  } else if (rtype === "veto") {
    if (state === null) throw new RegistryError("creator is not registered");
    activeSigner(get(record, "signer_key_id"));
    const pending = neu.pending.find((p) => pyEq(p.index, get(record, "pending_index"))) ?? null;
    if (pending === null) throw new RegistryError("no such pending re-registration (it may already have taken effect)");
    neu.pending.splice(neu.pending.indexOf(pending), 1);
    neu.vetoed.push(dict([...Object.entries(pending), ["veto_index", index]]));
    const info = neu.keys.get(pending.key_id);
    info.status = KeyStatus.REVOKED;
    info.reason = "vetoed";
    info.ended_index = index;
    info.ended_at = loggedAt;
  } else if (rtype === "attest") {
    if (state === null) throw new RegistryError("creator is not registered");
    const att = requireKey(record, "attester_public_key_b64");
    if (!sigValid(record, sigs, att)) throw new RegistryError("attest must be signed by the attester");
    const claim = get(record, "claim");
    if (!isDict(claim) || !inTuple(get(claim, "level"), C.ATTEST_LEVELS) || !isStr(get(claim, "name"))
        || !strip(claim.name)) {
      throw new RegistryError("claim needs a name and a level");
    }
    const exp = get(record, "expires_at");
    if (exp !== null) {
      try { parseTimestamp(exp); } catch { throw new RegistryError(`expires_at must be a timezone-aware ISO-8601 time (${TIMESTAMP_FORMAT})`); }
    }
    neu.attestations.push(dict([["index", index], ["attester_key_id", keyIdFor(att)],
      ["attester_public_key_b64", att], ["claim", claim], ["expires_at", exp], ["logged_at", loggedAt],
      ["revoked_index", null]]));
  } else if (rtype === "revoke_attest") {
    if (state === null) throw new RegistryError("creator is not registered");
    const target = neu.attestations.find((a) => pyEq(a.index, get(record, "attest_index"))) ?? null;
    if (target === null || get(target, "revoked_index") !== null) throw new RegistryError("no such active attestation");
    if (!sigValid(record, sigs, target.attester_public_key_b64)) {
      throw new RegistryError("only the original attester can withdraw an attestation");
    }
    target.revoked_index = index;
  } else if (rtype === "resolve_dispute") {
    applyResolution(neu, record, sigs, get(entry, "proof"), index, loggedAt, addKey, endKey);
    neu.verified_at = loggedAt;
    neu.verify_failed_at = null;
    neu.unconfirmed_since = null;     // a human reviewer checked the case
  } else if (rtype === "reverify") {
    if (state === null) throw new RegistryError("creator is not registered");
    const result = get(record, "result");
    if (!inTuple(result, C.REVERIFY_RESULTS)) throw new RegistryError("bad result");
    const info = mapGet(neu.keys, or(get(record, "key_id"), ""));
    if (info === null || info.status !== KeyStatus.ACTIVE) throw new RegistryError("reverify must name an active key of this creator");
    if (sigs.length) {
      if (!sigValid(record, sigs, info.public_key_b64) || result !== "ok") {
        throw new RegistryError("owner reverify must be signed by the named key and report ok");
      }
    }
    const proof = get(entry, "proof");
    if (result === "ok") {
      const profile = checkIdentityProof(cid, proof, info.public_key_b64, "reverify");
      if (truthy(profile)) neu.profile = profile;
      neu.verified_at = loggedAt;
      neu.verify_failed_at = null;
      if (!sigs.length) neu.unconfirmed_since = null;   // the registry's own re-check
    } else {
      if (!isDict(proof) || !truthy(get(proof, "error"))) throw new RegistryError("a failed reverify must carry the failure evidence");
      neu.verify_failed_at = loggedAt;
    }
  }
  neu.head = hex(leafHashSync(leaf));
  neu.entry_indexes.push(index);
  return neu;
}

const HEX64 = /^[0-9a-f]{64}\n?$/;

function applyAnchor(state, entry) {
  const record = entry.record, sigs = entry.signatures;
  if (state === null || !state.entry_indexes.length) throw new RegistryError("creator is not registered");
  if ("prev" in record) throw new RegistryError("anchor records are outside the creator's chain and carry no prev");
  const loggedDt = parseTimeOrNull(get(entry, "logged_at"));
  if (loggedDt === null) throw new RegistryError("entry has no valid logged_at");
  const info = mapGet(state.settled(loggedDt).keys, or(get(record, "key_id"), ""));
  if (info === null || (info.status !== KeyStatus.ACTIVE && info.status !== KeyStatus.DELEGATED)) {
    throw new RegistryError("anchor must be signed by an active or delegated, unexpired key of this creator");
  }
  if (!sigValid(record, sigs, info.public_key_b64)) throw new RegistryError("anchor must be signed by the named key");
  const root = get(record, "root"), size = get(record, "size");
  if (!isStr(root) || !HEX64.test(root)) throw new RegistryError("anchor root must be 64 lowercase hex characters");
  if (!isInt(size) || !(size >= 1 && size <= C.MAX_ANCHOR_BATCH)) throw new RegistryError("bad anchor size");
  return state;
}

function applyDelegate(neu, record, sigs, loggedDt, activeSigner, addKey) {
  if (!neu.entry_indexes.length) throw new RegistryError("creator must register before delegating");
  const signer = activeSigner(get(record, "signer_key_id"));
  const b64key = requireKey(record, "delegate_public_key_b64");
  if (!sigValid(record, sigs, b64key)) throw new RegistryError("delegate must also be signed by the delegate key");
  const operator = get(record, "operator");
  if (!isStr(operator) || !strip(operator) || pyLen(operator) > C.DELEGATE_OPERATOR_MAX
      || operator !== strip(operator) || !isPrintable(operator)) {
    throw new RegistryError("operator must be a printable label");
  }
  const scope = get(record, "scope");
  if (!isDict(scope) || !inTuple(get(scope, "purpose"), C.DELEGATE_PURPOSES)) throw new RegistryError("bad scope.purpose");
  if (Object.keys(scope).some((k) => k !== "purpose" && k !== "max_videos")) {
    throw new RegistryError("scope may only contain purpose and max_videos");
  }
  const mv = get(scope, "max_videos");
  if (mv !== null && (!isInt(mv) || mv < 1)) throw new RegistryError("scope.max_videos must be a positive integer");
  const exp = get(record, "expires_at");
  let expDt;
  try { expDt = parseTimestamp(exp); } catch { throw new RegistryError(`delegate requires expires_at, a timezone-aware ISO-8601 time (${TIMESTAMP_FORMAT})`); }
  if (!expDt.aware || expDt.le(loggedDt)) {
    throw new RegistryError("expires_at must be a timezone-aware time after the entry is logged");
  }
  if (expDt.minus(loggedDt) > DELEGATE_MAX_LIFETIME) throw new RegistryError("delegation too long");
  if (signer.expires_at && expDt.gt(parseTimestamp(signer.expires_at))) {
    throw new RegistryError("a delegation cannot outlive the short-lived key that authorizes it");
  }
  addKey(b64key, KeyStatus.DELEGATED);
  const info = neu.keys.get(keyIdFor(b64key));
  info.expires_at = expDt.isoformat();
  info.delegate = dict([["operator", operator], ["scope", clone(scope)], ["delegated_by", signer.key_id]]);
}

function applyResolution(neu, record, sigs, proof, index, loggedAt, addKey, endKey) {
  const cid = neu.creator_id;
  if (!neu.entry_indexes.length) throw new RegistryError("creator is not registered");
  const att = requireKey(record, "attester_public_key_b64");
  if (!sigValid(record, sigs, att)) throw new RegistryError("resolve_dispute must be signed by the attester");
  const disputeId = get(record, "dispute_id");
  if (!isStr(disputeId) || !(pyLen(disputeId) >= 1 && pyLen(disputeId) <= 64)) throw new RegistryError("bad dispute_id");
  if (!inTuple(get(record, "reason"), C.DISPUTE_REASONS)) throw new RegistryError("bad reason");
  const summary = get(record, "summary");
  if (!isStr(summary) || !strip(summary) || pyLen(summary) > C.DISPUTE_SUMMARY_MAX) throw new RegistryError("bad summary");
  const action = get(record, "action");
  if (!inTuple(action, C.DISPUTE_ACTIONS)) throw new RegistryError("bad action");
  const b64key = requireKey(record);
  const kid = keyIdFor(b64key);
  const revoke = get(record, "revoke");
  if (!isList(revoke) || !revoke.every(isDict)) throw new RegistryError("revoke must be a list of {key_id, reason}");
  if (revoke.some((r) => pyEq(get(r, "key_id"), kid))) throw new RegistryError("cannot revoke the key being activated");
  const profile = checkIdentityProof(cid, proof, b64key, "resolve_dispute");

  const find = (list) => list.find((p) => p.key_id === kid) ?? null;
  const target = find(neu.pending) ?? find(neu.vetoed);
  if (action === "force_pending") {
    if (target === null || !pyEq(target.index, get(record, "register_index"))) {
      throw new RegistryError("register_index must name a pending or vetoed re-registration of this key");
    }
  } else if (get(record, "register_index") !== null) {
    throw new RegistryError("register_index is only used with force_pending");
  }
  let info = neu.keys.get(kid) ?? null;
  if (info === null) {
    addKey(b64key, KeyStatus.PENDING);
    info = neu.keys.get(kid);
  } else if (target === null) {
    throw new RegistryError("key to activate must be pending, vetoed, or new to this creator");
  }
  if (target !== null) {
    const list = neu.pending.includes(target) ? neu.pending : neu.vetoed;
    list.splice(list.indexOf(target), 1);
  }
  const ended = [];
  const sups = action === "force_pending" ? get(target ?? {}, "supersedes", []) : [];
  for (const sup of sups) {
    const k = mapGet(neu.keys, or(get(sup, "key_id"), ""));
    const reason = or(get(sup, "reason"), "superseded");
    if (k === null || k.status === KeyStatus.REVOKED || (k.status === KeyStatus.RETIRED && reason !== "compromised")) continue;
    endKey(k.key_id, reason, get(sup, "compromised_since"));
    ended.push(k.key_id);
  }
  for (const r of revoke) {
    const k = mapGet(neu.keys, or(get(r, "key_id"), ""));
    if (k === null) throw new RegistryError(`unknown key ${fmt(get(r, "key_id"))}`);
    if (ended.includes(k.key_id) && k.status === KeyStatus.REVOKED) continue;
    endKey(k.key_id, or(get(r, "reason"), ""), get(r, "compromised_since"));
    if (!ended.includes(k.key_id)) ended.push(k.key_id);
  }
  const canceled = [];
  for (const p of [...neu.pending]) {
    neu.pending.splice(neu.pending.indexOf(p), 1);
    const k = neu.keys.get(p.key_id);
    k.status = KeyStatus.REVOKED;
    k.reason = "dispute";
    k.ended_index = index;
    k.ended_at = loggedAt;
    canceled.push(k.key_id);
  }
  info.status = KeyStatus.ACTIVE;
  info.ended_index = info.ended_at = info.reason = info.compromised_since = null;
  if (truthy(profile)) neu.profile = profile;
  else if (action === "force_pending" && target && truthy(get(target, "profile"))) neu.profile = target.profile;
  neu.proof_methods.push(proof.method);
  neu.disputes.push(dict([["index", index], ["dispute_id", disputeId], ["attester_key_id", keyIdFor(att)],
    ["action", action], ["activated_key_id", kid], ["ended_key_ids", ended], ["cancelled_key_ids", canceled],
    ["reason", record.reason], ["summary", summary], ["logged_at", loggedAt]]));
}

// ---- evaluating keys -----------------------------------------------------------------------------

/** registry.anchor_cutoff */
function anchorCutoff(info) {
  if (info.status === KeyStatus.REVOKED) {
    if (truthy(info.compromised_since)) return parseTimeOrNull(info.compromised_since);
    return parseTimeOrNull(info.ended_at);
  }
  if (info.status === KeyStatus.EXPIRED) return parseTimeOrNull(info.expires_at);
  if (info.status === KeyStatus.RETIRED) return parseTimeOrNull(info.ended_at);
  return null;
}

/** registry.anchor_covers */
export function anchorCovers(info, anchor) {
  if (!anchor || anchor.key_id !== info.key_id) return false;
  const at = parseTimeOrNull(anchor.logged_at);
  if (at === null) return false;
  if (info.status === KeyStatus.ACTIVE || info.status === KeyStatus.DELEGATED) return true;
  const cutoff = anchorCutoff(info);
  return cutoff !== null && at.lt(cutoff);
}

function retiredBeforeCutover(info, policy) {
  const ended = parseTimeOrNull(info.ended_at);
  return ended !== null && ended.lt(policy.retiredCutover);
}

/** registry.evaluate_key */
export function evaluateKey(state, publicKeyB64, { policy = DEFAULT_POLICY, now = PyDateTime.nowUtc(), anchor = null } = {}) {
  if (state === null) return null;
  const s = state.settled(now);
  const info = s.keyFor(publicKeyB64);
  if (info === null) return "unregistered";
  const covered = anchorCovers(info, anchor);
  let status = info.status;
  if (info.status === KeyStatus.RETIRED) {
    if (!covered && !retiredBeforeCutover(info, policy)) status = "retired_unanchored";
  } else if (!C.TRUSTED_STATUSES.includes(status)) {
    if (!covered) return status;
    status = "anchored";
  }
  const freshness = s.identityStatus(policy, now);
  if (freshness !== "fresh") return covered ? "anchored_identity_stale" : `identity_${freshness}`;
  return status;
}

/** registry.delegation_for */
export function delegationFor(state, publicKeyB64) {
  if (state === null) return null;
  const info = state.keyFor(publicKeyB64);
  if (info === null || !truthy(info.delegate)) return null;
  return { operator: info.delegate.operator, creator_id: state.creator_id, delegated_by: info.delegate.delegated_by,
    expires_at: info.expires_at, scope: { ...(info.delegate.scope ?? {}) } };
}

/** registry.with_key_event */
export function withKeyEvent(anchor, state, publicKeyB64) {
  const info = state ? state.keyFor(publicKeyB64) : null;
  const event = info && [KeyStatus.REVOKED, KeyStatus.EXPIRED, KeyStatus.RETIRED].includes(info.status) ? info.status : null;
  return { ...anchor, key_event: event };
}

/** registry.check_anchor over local data: the creator's chain [(index, leaf)], the anchor entry,
 * the seal digest and its batch position. Returns an AnchorInfo-shaped object or throws. */
export function checkAnchor(creatorEntries, anchorIndex, anchorLeaf, sealDigest, batchIndex, batchProof,
  publicKeyB64, { checkpointTime = null, policy = DEFAULT_POLICY } = {}) {
  let state = null, prevTime = null, nextTime = null;
  for (const [idx, leaf] of [...creatorEntries].sort((a, b) => a[0] - b[0])) {
    if (idx < anchorIndex) {
      state = applyEntry(state, leaf, idx);
      prevTime = get(parseEntry(leaf), "logged_at");
    } else if (idx > anchorIndex) {
      nextTime = get(parseEntry(leaf), "logged_at");
      break;
    } else {
      throw new RegistryError("anchor index collides with a chain entry");
    }
  }
  if (state === null) throw new RegistryError("anchor precedes the creator's registration");
  const entry = parseEntry(anchorLeaf);
  const record = entry.record;
  if (get(record, "type") !== "anchor" || get(record, "creator_id") !== state.creator_id) {
    throw new RegistryError("not an anchor for this creator");
  }
  applyEntry(state, anchorLeaf, anchorIndex);
  if (!pyEq(get(record, "key_id"), keyIdFor(publicKeyB64))) throw new RegistryError("anchor was signed by a different key than the seal");
  const at = parseTimeOrNull(entry.logged_at);
  for (const [bound, later] of [[prevTime, false], [nextTime, true]]) {
    const b = parseTimeOrNull(bound);
    if (b !== null && at !== null && (later ? at.gt(b) : at.lt(b))) {
      throw new RegistryError("anchor logged_at is out of order with the creator's entries");
    }
  }
  if (checkpointTime !== null && at !== null && at.timestamp() > checkpointTime) {
    throw new RegistryError("anchor logged_at is after the tree head that includes it");
  }
  if (at === null || state.settled(at).identityStatus(policy, at) !== "fresh") {
    throw new AnchorIdentityNotFresh("the creator's identity was not fresh when the anchor was logged");
  }
  try {
    verifyInclusionSync(leafHashSync(sealDigest), batchIndex, Number(record.size), batchProof, unhexStrict(record.root));
  } catch (e) {
    if (e instanceof ProofError || e instanceof TypeError || e instanceof RangeError) {
      throw new RegistryError(`seal is not in the anchored batch: ${e.message}`);
    }
    throw e;
  }
  return { creator_id: state.creator_id, key_id: record.key_id, index: anchorIndex, logged_at: entry.logged_at,
    root: record.root, size: Number(record.size), seal_hash: hex(sealDigest), batch_index: batchIndex,
    key_event: null, checked_through: null };
}

function unhexStrict(s) {
  if (!/^[0-9a-fA-F]*$/.test(s) || s.length % 2) throw new TypeError("bad hex");
  return Uint8Array.from(s.match(/../g) ?? [], (h) => parseInt(h, 16));
}

export const PyTime = { fromIsoformat, PyDateTime, DAYS };
