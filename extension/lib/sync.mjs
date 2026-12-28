// The extension's copy of the registry log (docs/trust-registry.md §4.16, option 2): every
// entry, replayed locally, so checking a video's key asks the registry nothing about the video.
// Each sync fetches the signed tree head, checks it against the pinned log key, fetches only
// the entries past the last sync, folds their leaf hashes into the stored Merkle frontier and
// refuses the update unless the result equals the signed root. So the server can't serve a
// rolled-back, forked or edited log, and the extension never trusts an unverified entry.
//
// This is RegistryClient.audit() made incremental; key statuses come from registry.mjs
// (evaluate_key), anchors are checked with check_anchor, picked the way find_anchor does.

import { b64, equalBytes, hex, sha256, unb64, unhex } from "./crypto.mjs";
import { dumps, get, isDict, loads, loadsUtf8 } from "./pyjson.mjs";
import { PyDateTime } from "./pytime.mjs";
import {
  AnchorIdentityNotFresh, CreatorState, DEFAULT_POLICY, RegistryError, applyEntry, checkAnchor,
  evaluateKey, keyIdFor, normalizeCreatorId, prepareSignatures, withKeyEvent,
} from "./registry.mjs";
import * as C from "./constants.mjs";
import { Checkpoint, ProofError, leafHashSync, nodeHashSync, verifyInclusionSync } from "./translog.mjs";

export class SyncError extends Error {}           // the registry answered, and it doesn't verify
export class SyncUnavailable extends Error {}     // couldn't reach it

const PAGE = 500;
const MAX_ENTRIES = 1_000_000;

// ---- Merkle frontier: the roots of the perfect subtrees of the log so far, largest first ----

export function frontierPush(frontier, leaf) {
  const out = [...frontier, { size: 1, hash: leaf }];
  while (out.length > 1 && out[out.length - 1].size === out[out.length - 2].size) {
    const r = out.pop(), l = out.pop();
    out.push({ size: l.size * 2, hash: nodeHashSync(l.hash, r.hash) });
  }
  return out;
}

/** RFC 6962 MTH of the leaves the frontier summarizes. */
export function frontierRoot(frontier) {
  if (!frontier.length) return sha256Empty();
  let r = frontier[frontier.length - 1].hash;
  for (let i = frontier.length - 2; i >= 0; i--) r = nodeHashSync(frontier[i].hash, r);
  return r;
}

let EMPTY = null;
function sha256Empty() {
  if (!EMPTY) EMPTY = unhex("e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855");
  return EMPTY;
}

/** Inclusion proof of leaf `index` among `leaves` (leaf hashes), RFC 6962 PATH. */
export function inclusionPath(leaves, index) {
  if (leaves.length <= 1) return [];
  let k = 1;
  while (k * 2 < leaves.length) k *= 2;
  const mth = (xs) => {
    if (xs.length === 1) return xs[0];
    let s = 1;
    while (s * 2 < xs.length) s *= 2;
    return nodeHashSync(mth(xs.slice(0, s)), mth(xs.slice(s)));
  };
  return index < k
    ? [...inclusionPath(leaves.slice(0, k), index), mth(leaves.slice(k))]
    : [...inclusionPath(leaves.slice(k), index - k), mth(leaves.slice(0, k))];
}

// ---- the mirror -----------------------------------------------------------------------------

/**
 * `store`: { get(key) -> value | undefined, set(key, value) } (chrome.storage.local in the
 * extension, a Map in tests). `fetchJson(path) -> [status, body]` reaches the registry.
 */
export class LogMirror {
  constructor({ logKeyB64, fetchJson, store, policy = DEFAULT_POLICY, trustedAttesters = [] }) {
    this.logKeyB64 = logKeyB64;
    this.fetchJson = fetchJson;
    this.store = store;
    this.policy = policy;
    this.trustedAttesters = new Set(trustedAttesters);
    this.reset();
  }

  reset() {
    this.checkpoint = null;      // the last verified Checkpoint
    this.size = 0;
    this.frontier = [];
    this.states = new Map();     // creator_id -> CreatorState
    this.owners = new Map();     // key_id -> creator_id
    this.chains = new Map();     // creator_id -> [[index, leaf b64]] (non-anchor entries)
    this.anchors = new Map();    // seal hash hex -> [{ index, leaf b64, seal_hashes }]
    this.anchorSeals = 0;        // sum of anchor records' sizes: the store size (buckets.mjs)
  }

  // -- persistence (the log key is stored with it: another key means another log)

  async load() {
    const saved = await this.store.get("log");
    if (!saved || saved.log_key !== this.logKeyB64) return false;
    const cp = new Checkpoint(saved.checkpoint);
    if (!(await cp.hasValidSig(this.logKeyB64))) return false;
    this.reset();
    this._accept(cp, saved.checkpoint);
    this.size = saved.size;
    this.frontier = saved.frontier.map(([size, h]) => ({ size, hash: unb64(h) }));
    if (!equalBytes(frontierRoot(this.frontier), cp.rootHash) || cp.treeSize !== this.size) return false;
    for (const [cid, text] of Object.entries(saved.states)) this.states.set(cid, CreatorState.fromDict(loads(text)));
    this.owners = new Map(Object.entries(saved.owners));
    this.chains = new Map(Object.entries(saved.chains));
    this.anchors = new Map(Object.entries(saved.anchors));
    // A copy saved before anchor_seals was kept: count the seals the anchors map holds.
    this.anchorSeals = Number.isInteger(saved.anchor_seals) ? saved.anchor_seals : this.anchors.size;
    return true;
  }

  async save() {
    await this.store.set("log", {
      log_key: this.logKeyB64,
      checkpoint: this.checkpointDict,
      size: this.size,
      frontier: this.frontier.map((f) => [f.size, b64(f.hash)]),
      states: Object.fromEntries([...this.states].map(([cid, s]) => [cid, dumps(s.toDict())])),
      owners: Object.fromEntries(this.owners),
      chains: Object.fromEntries(this.chains),
      anchors: Object.fromEntries(this.anchors),
      anchor_seals: this.anchorSeals,
    });
  }

  // -- syncing

  async _get(path) {
    let status, body, source;
    try {
      [status, body, source] = await this.fetchJson(path);
      this.lastFromMirror = source === "mirror";
    } catch (e) {
      throw new SyncUnavailable(`${path}: ${e.message}`);
    }
    if (status !== 200) throw new SyncUnavailable(`${path}: HTTP ${status}`);
    if (!isDict(body)) throw new SyncError(`${path}: not a JSON object`);
    return body;
  }

  /** Bring the mirror up to the registry's current signed head. Throws SyncError (and keeps
   * the old state) if anything fails to verify. Returns the number of new entries. */
  async sync({ now = Date.now() } = {}) {
    const cpDict = await this._get("/v1/registry/checkpoint");
    let cp;
    try {
      cp = new Checkpoint(cpDict);
    } catch (e) {
      throw new SyncError(`malformed checkpoint: ${e.message}`);
    }
    if (!(await cp.hasValidSig(this.logKeyB64))) throw new SyncError("checkpoint is not signed by the pinned log key");
    if (cp.timestamp * 1000 > now + 10 * 60 * 1000) throw new SyncError("checkpoint is from the future");
    if (this.checkpoint) {
      if (cp.treeSize < this.size) {
        // The registry's static mirror (read only while the registry is down) may simply be
        // behind this copy: that is "unavailable", not an attack. Its head is still verified.
        if (this.lastFromMirror) throw new SyncUnavailable("the registry's mirror is behind this copy");
        throw new SyncError("the registry served an older tree head (rollback)");
      }
      if (cp.treeSize === this.size) {
        if (!equalBytes(cp.rootHash, this.checkpoint.rootHash)) throw new SyncError("same size, different root (fork)");
        if (cp.timestamp > this.checkpoint.timestamp) {
          this._accept(cp, cpDict);           // a newer head for the same tree: data is fresh again
          await this.save();
        }
        return 0;
      }
    }
    if (cp.treeSize > MAX_ENTRIES) throw new SyncError("log too large for this extension");

    // Work on copies; commit only if the root checks out.
    const states = new Map([...this.states].map(([k, v]) => [k, v]));
    const owners = new Map(this.owners);
    const chains = new Map([...this.chains].map(([k, v]) => [k, [...v]]));
    const anchors = new Map([...this.anchors].map(([k, v]) => [k, [...v]]));
    let frontier = this.frontier, start = this.size, anchorSeals = this.anchorSeals;
    const before = this.size;
    while (start < cp.treeSize) {
      const page = await this._get(`/v1/registry/entries?start=${start}&limit=${PAGE}`);
      const entries = page.entries;
      if (!Array.isArray(entries) || !entries.length) throw new SyncError(`no entries from ${start}`);
      for (const e of entries) {
        if (!isDict(e) || e.index !== start) throw new SyncError(`expected entry ${start}`);
        if (start >= cp.treeSize) break;
        let leaf;
        try {
          leaf = unb64(e.leaf_b64);
        } catch {
          throw new SyncError(`entry ${start} is not base64`);
        }
        let cid, isAnchor;
        try {
          const entry = loadsUtf8(leaf);
          cid = get(get(entry, "record"), "creator_id");
          isAnchor = get(entry.record, "type") === "anchor";
          const before = states.get(cid) ?? null;
          await prepareSignatures(leaf, before);
          const after = applyEntry(before, leaf, start, { keyOwner: (kid) => owners.get(kid) ?? null });
          states.set(cid, after);
          for (const kid of after.keys.keys()) owners.set(kid, cid);
        } catch (err) {
          throw new SyncError(`entry ${start} is invalid: ${err.message}`);
        }
        if (isAnchor) {
          const size = loadsUtf8(leaf).record.size;
          if (Number.isInteger(size) && size > 0) anchorSeals += size;
          const seals = Array.isArray(e.seal_hashes) ? e.seal_hashes.filter((h) => typeof h === "string") : [];
          for (const h of new Set(seals)) {
            const list = anchors.get(h) ?? [];
            list.push({ index: start, leaf: e.leaf_b64, seal_hashes: seals });
            anchors.set(h, list);
          }
        } else {
          const list = chains.get(cid) ?? [];
          list.push([start, e.leaf_b64]);
          chains.set(cid, list);
        }
        frontier = frontierPush(frontier, leafHashSync(leaf));
        start += 1;
      }
    }
    if (!equalBytes(frontierRoot(frontier), cp.rootHash)) throw new SyncError("entries do not hash to the signed root");
    Object.assign(this, { states, owners, chains, anchors, anchorSeals, frontier, size: cp.treeSize });
    this._accept(cp, cpDict);
    await this.save();
    return cp.treeSize - before;
  }

  _accept(cp, dict) {
    this.checkpoint = cp;
    this.checkpointDict = dict;
  }

  // -- answering

  /** Seconds since the signed tree head behind our data. */
  logAge(now = Date.now()) {
    return this.checkpoint ? now / 1000 - this.checkpoint.timestamp : Infinity;
  }

  state(creatorId) {
    let cid;
    try { cid = normalizeCreatorId(creatorId); } catch { return null; }
    return this.states.get(cid) ?? null;
  }

  /** The earliest anchor of `sealDigest` by this key that check_anchor accepts, or null. */
  findAnchor(creatorId, sealDigest, publicKeyB64) {
    const cid = normalizeCreatorId(creatorId);
    const list = [...(this.anchors.get(hex(sealDigest)) ?? [])].sort((a, b) => a.index - b.index);
    const chain = (this.chains.get(cid) ?? []).map(([i, l]) => [i, unb64(l)]);
    const kid = keyIdFor(publicKeyB64);
    for (const a of list) {
      const leaf = unb64(a.leaf);
      const record = loadsUtf8(leaf).record;
      if (record.creator_id !== cid || record.key_id !== kid) continue;
      const leaves = a.seal_hashes.map((h) => leafHashSync(unhex(h)));
      const batchIndex = a.seal_hashes.indexOf(hex(sealDigest));
      try {
        return checkAnchor(chain, a.index, leaf, sealDigest, batchIndex, inclusionPath(leaves, batchIndex), publicKeyB64,
          { checkpointTime: this.checkpoint.timestamp, policy: this.policy });
      } catch (e) {
        if (e instanceof AnchorIdentityNotFresh || e instanceof RegistryError || e instanceof ProofError) continue;
        throw e;
      }
    }
    return null;
  }

  /** RegistryResolver.anchor_status for one video: [status, anchor | null]. status is null if the
   * creator isn't registered. */
  keyStatus(creatorId, publicKeyB64, sealDigest = null, { now = Date.now() } = {}) {
    const state = this.state(creatorId);
    if (state === null) return [null, null];
    const at = PyDateTime.nowUtc(now);
    if (this.logAge(now) > Number(this.policy.maxLogAge / 1_000_000n)) return ["log_stale", null];
    const current = state.settled(at).underPolicy(this.trustedAttesters);
    const status = evaluateKey(current, publicKeyB64, { policy: this.policy, now: at });
    if (!C.ANCHOR_LOOKUP_STATUSES.includes(status) || sealDigest === null) {
      return [status, null];
    }
    const anchor = this.findAnchor(creatorId, sealDigest, publicKeyB64);
    if (anchor === null) return [status, null];
    const anchored = evaluateKey(current, publicKeyB64, { policy: this.policy, now: at, anchor });
    if (!C.TRUSTED_STATUSES.includes(anchored)) return [anchored, null];
    return [anchored, withKeyEvent(anchor, current, publicKeyB64)];
  }

  // -- what the answers rest on, for the popup's breakdown (details.mjs). Never decides a status.

  /** The log copy: its size, when its head was signed, and how many signatures on that head aren't
   * the log's own (witness cosignatures; this extension pins no witness keys, so it checks none). */
  logEvidence() {
    if (!this.checkpoint) return null;
    const own = keyIdFor(this.logKeyB64);
    const others = new Set(this.checkpoint.signatures.map((s) => s?.key_id).filter((k) => typeof k === "string" && k !== own));
    return { size: this.size, timestamp: this.checkpoint.timestamp, cosigned: others.size };
  }

  /** { log, key: { id, index, added_at } | null, proof | null, video: { index, logged_at } | null }
   * for one video: its key's entry, the identity check the creator's standing rests on, and the
   * entry that anchors the video itself. */
  evidence(creatorId, publicKeyB64, sealDigest, { now = Date.now() } = {}) {
    const out = { log: this.logEvidence(), key: null, proof: null, video: null };
    const state = this.state(creatorId)?.settled(PyDateTime.nowUtc(now));
    if (!state) return out;
    const info = state.keyFor(publicKeyB64);
    if (info) out.key = { id: info.key_id, index: info.added_index, added_at: info.added_at };
    out.proof = this._proofOf(state, info?.key_id ?? null);
    out.video = this._entryOf(state.creator_id, info?.key_id ?? null, sealDigest);
    return out;
  }

  /** The log entry whose identity proof set the creator's `verified_at`: the registration, or the
   * latest re-check that passed. same_key: it names the key in question, not another of theirs. */
  _proofOf(state, kid) {
    const chain = this.chains.get(state.creator_id) ?? [];
    for (let i = chain.length - 1; i >= 0; i--) {
      const [index, leaf] = chain[i];
      const entry = loadsUtf8(unb64(leaf)), proof = get(entry, "proof");
      if (get(entry, "logged_at") !== state.verified_at || !isDict(proof) || typeof get(proof, "method") !== "string") continue;
      const text = (k) => (typeof get(proof, k) === "string" ? proof[k] : null);
      return { method: proof.method, checked_at: text("checked_at") ?? state.verified_at, index,
        at: text("name") ?? text("url"), same_key: get(proof, "key_id") === kid };
    }
    return null;
  }

  /** The first entry in the log that names this seal, by this key: the seal hash must be in the
   * batch the signed record commits to, as the list served beside an entry isn't in the log. */
  _entryOf(cid, kid, sealDigest) {
    const list = [...(this.anchors.get(hex(sealDigest)) ?? [])].sort((a, b) => a.index - b.index);
    for (const a of list) {
      const entry = loadsUtf8(unb64(a.leaf)), record = entry.record;
      if (record.creator_id !== cid || record.key_id !== kid) continue;
      try {
        const leaves = a.seal_hashes.map((h) => leafHashSync(unhex(h))), at = a.seal_hashes.indexOf(hex(sealDigest));
        verifyInclusionSync(leaves[at], at, Number(record.size), inclusionPath(leaves, at), unhex(record.root));
      } catch {
        continue;
      }
      return { index: a.index, logged_at: entry.logged_at };
    }
    return null;
  }

  identity(creatorId, { now = Date.now() } = {}) {
    const state = this.state(creatorId);
    if (state === null) return null;
    const at = PyDateTime.nowUtc(now);
    return state.settled(at).underPolicy(this.trustedAttesters).identity(this.trustedAttesters, at, this.policy);
  }
}

export async function sealDigestOf(manifest) {
  return sha256(manifest.anchorBytes());
}
