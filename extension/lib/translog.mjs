// framemark.translog: RFC 6962 / 9162 Merkle proofs and signed checkpoints, for checking the
// registry's answers against the pinned log key. Keep in step with framemark/translog.py.

import { b64, concat, enc, equalBytes, ed25519Verify, keyIdFor, sha256, sha256Sync, unb64 } from "./crypto.mjs";

export class ProofError extends Error {}

export const leafHash = (data) => sha256(concat(new Uint8Array([0]), data));
export const nodeHash = (l, r) => sha256(concat(new Uint8Array([1]), l, r));
export const leafHashSync = (data) => sha256Sync(concat(new Uint8Array([0]), data));
export const nodeHashSync = (l, r) => sha256Sync(concat(new Uint8Array([1]), l, r));

// Sizes and indexes are plain numbers: safe up to 2^53, far past any real log. Bit operations
// in JS are 32-bit, so shifts are written as divisions.
const odd = (n) => n % 2 === 1;
const half = (n) => Math.floor(n / 2);
const isPow2 = (n) => {
  while (n > 1 && n % 2 === 0) n /= 2;
  return n === 1;
};

/** translog.verify_inclusion: throws ProofError unless `leaf` (a leaf hash) is at `index`. */
export async function verifyInclusion(leaf, index, treeSize, proof, root) {
  if (!(Number.isSafeInteger(index) && Number.isSafeInteger(treeSize) && 0 <= index && index < treeSize)) {
    throw new ProofError("leaf index out of range");
  }
  let fn = index, sn = treeSize - 1, r = leaf;
  for (const p of proof) {
    if (sn === 0) throw new ProofError("inclusion proof too long");
    if (odd(fn) || fn === sn) {
      r = await nodeHash(p, r);
      if (!odd(fn)) {
        while (!odd(fn) && fn !== 0) { fn = half(fn); sn = half(sn); }
      }
    } else {
      r = await nodeHash(r, p);
    }
    fn = half(fn);
    sn = half(sn);
  }
  if (sn !== 0 || !equalBytes(r, root)) throw new ProofError("inclusion proof does not match root");
}

/** verifyInclusion, synchronously (for registry.checkAnchor). */
export function verifyInclusionSync(leaf, index, treeSize, proof, root) {
  if (!(Number.isSafeInteger(index) && Number.isSafeInteger(treeSize) && 0 <= index && index < treeSize)) {
    throw new ProofError("leaf index out of range");
  }
  let fn = index, sn = treeSize - 1, r = leaf;
  for (const p of proof) {
    if (sn === 0) throw new ProofError("inclusion proof too long");
    if (odd(fn) || fn === sn) {
      r = nodeHashSync(p, r);
      if (!odd(fn)) {
        while (!odd(fn) && fn !== 0) { fn = half(fn); sn = half(sn); }
      }
    } else {
      r = nodeHashSync(r, p);
    }
    fn = half(fn);
    sn = half(sn);
  }
  if (sn !== 0 || !equalBytes(r, root)) throw new ProofError("inclusion proof does not match root");
}

/** translog.verify_consistency */
export async function verifyConsistency(first, second, proof, firstRoot, secondRoot) {
  if (!(Number.isSafeInteger(first) && Number.isSafeInteger(second) && first >= 0)) {
    throw new ProofError("bad tree sizes");
  }
  if (first > second) throw new ProofError("tree shrank (first > second)");
  if (first === second) {
    if (proof.length || !equalBytes(firstRoot, secondRoot)) throw new ProofError("same-size trees with different roots");
    return;
  }
  if (first === 0) {
    if (proof.length) throw new ProofError("non-empty proof from empty tree");
    return;
  }
  if (!proof.length) throw new ProofError("empty consistency proof");
  let path = [...proof];
  if (isPow2(first)) path = [firstRoot, ...path];
  let fn = first - 1, sn = second - 1;
  while (odd(fn)) { fn = half(fn); sn = half(sn); }
  let fr = path[0], sr = path[0];
  for (const c of path.slice(1)) {
    if (sn === 0) throw new ProofError("consistency proof too long");
    if (odd(fn) || fn === sn) {
      fr = await nodeHash(c, fr);
      sr = await nodeHash(c, sr);
      if (!odd(fn)) {
        while (!odd(fn) && fn !== 0) { fn = half(fn); sn = half(sn); }
      }
    } else {
      sr = await nodeHash(sr, c);
    }
    fn = half(fn);
    sn = half(sn);
  }
  if (sn !== 0 || !equalBytes(fr, firstRoot) || !equalBytes(sr, secondRoot)) {
    throw new ProofError("consistency proof does not match roots");
  }
}

/** translog.Checkpoint: body() and verify() against the pinned log key. */
export class Checkpoint {
  constructor({ origin, tree_size, root_hash, timestamp, signatures = [] }) {
    if (typeof origin !== "string" || !Number.isSafeInteger(tree_size) || !Number.isSafeInteger(timestamp)) {
      throw new ProofError("malformed checkpoint");
    }
    this.origin = origin;
    this.treeSize = tree_size;
    this.rootHash = unb64(root_hash);
    this.timestamp = timestamp;
    this.signatures = Array.isArray(signatures) ? signatures : [];
  }

  body() {
    return enc.encode(`${this.origin}\n${this.treeSize}\n${b64(this.rootHash)}\n${this.timestamp}\n`);
  }

  async hasValidSig(publicKeyB64) {
    const kid = await keyIdFor(publicKeyB64);
    const pub = unb64(publicKeyB64), body = this.body();
    for (const s of this.signatures) {
      if (!s || typeof s !== "object" || s.key_id !== kid || typeof s.sig !== "string") continue;
      let sig;
      try { sig = unb64(s.sig); } catch { continue; }
      if (await ed25519Verify(pub, sig, body)) return true;
    }
    return false;
  }

  async verify(logKeyB64, { origin = null, witnessKeys = [], minWitnesses = 0 } = {}) {
    if (origin !== null && this.origin !== origin) {
      throw new ProofError(`checkpoint origin ${this.origin} != expected ${origin}`);
    }
    if (!(await this.hasValidSig(logKeyB64))) throw new ProofError("checkpoint not signed by the pinned log key");
    if (minWitnesses) {
      const logKid = await keyIdFor(logKeyB64);
      const distinct = new Map();
      for (const w of witnessKeys) distinct.set(await keyIdFor(w), w);
      distinct.delete(logKid);
      let n = 0;
      for (const w of distinct.values()) if (await this.hasValidSig(w)) n++;
      if (n < minWitnesses) throw new ProofError(`checkpoint has ${n} witness cosignatures, need ${minWitnesses}`);
    }
  }
}
