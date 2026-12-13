// framemark.segments.SegmentManifest: parse a segment manifest and check its signatures,
// chain and seal (SegmentManifest.verify). Keep in step with framemark/segments.py; the
// signed byte layouts here are a format and never change (framemark/CLAUDE.md).

import { concat, ed25519Verify, enc, equalBytes, sha256, unb64, unhex } from "./crypto.mjs";
import { videoTag } from "./frametag.mjs";

export const FORMAT_V1 = "framemark-segments/1";
export const FORMAT_V2 = "framemark-segments/2";
export const FORMAT_V3 = "framemark-segments/3";
export const FORMAT_V4 = "framemark-segments/4";   // v3 + per-frame hashes of a center crop window
export const THRESHOLDS = { 64: 10, 256: 12 };
export const TILE_THRESHOLDS = { 64: 11, 16: 5 };
export const INTERIOR_THRESHOLDS = { 64: 15, 16: 5 };
// segments.CROP_*: the one crop window format v4 signs (full height, CROP_INNER_PERMILLE of the
// width of a centered CROP_ASPECT crop), and which frames are wide and tall enough to carry it.
export const CROP_ASPECT = Object.freeze([9, 16]);
export const CROP_INNER_PERMILLE = 700;
export const CROP_MAX_SHARE = 0.8;
export const CROP_MIN_HEIGHT = 720;
export const GENESIS = new Uint8Array(16);
export const ANCHOR_DOMAIN = enc.encode("framemark-segment-manifest-anchor/1\u0000");

export class ManifestError extends Error {}

const u8 = (...v) => new Uint8Array(v);
const be16 = (n) => u8((n >>> 8) & 255, n & 255);
const be32 = (n) => u8((n >>> 24) & 255, (n >>> 16) & 255, (n >>> 8) & 255, n & 255);

export function bigToBytes(v, n) {
  const out = new Uint8Array(n);
  for (let i = n - 1; i >= 0; i--) { out[i] = Number(v & 255n); v >>= 8n; }
  if (v) throw new ManifestError("hash wider than its format");
  return out;
}

const parseHex = (s, bits) => {
  if (typeof s !== "string" || s.length !== bits / 4 || !/^[0-9a-fA-F]+$/.test(s)) {
    throw new ManifestError("bad hash");
  }
  return BigInt("0x" + s);
};

const isUint = (n, max) => Number.isSafeInteger(n) && n >= 0 && n <= max;

/** segments.signs_crops: a 9:16 crop is a real re-cut of a width x height frame, and the
 * window's tiles are tall enough to hash stably. */
export function signsCrops(width, height) {
  const [aw, ah] = CROP_ASPECT;
  return height >= CROP_MIN_HEIGHT && height * aw / ah <= CROP_MAX_SHARE * width;
}

export class SegmentManifest {
  /** SegmentManifest.from_dict, refusing anything malformed rather than guessing. */
  static fromDict(d) {
    if (!d || typeof d !== "object") throw new ManifestError("not a manifest");
    const fmt = d.format;
    if (![FORMAT_V1, FORMAT_V2, FORMAT_V3, FORMAT_V4].includes(fmt)) throw new ManifestError("not a segment manifest");
    const m = new SegmentManifest();
    m.format = fmt;
    m.hashBits = fmt === FORMAT_V1 ? 64 : 256;
    m.tileGrid = 0;
    m.tileBits = 0;
    if (fmt === FORMAT_V3 || fmt === FORMAT_V4) {
      m.tileGrid = d.tile_grid;
      m.tileBits = d.tile_bits;
      if (!(m.tileBits in TILE_THRESHOLDS) || !Number.isInteger(m.tileGrid) || m.tileGrid < 2 || m.tileGrid > 8) {
        throw new ManifestError("unsupported tile grid");
      }
    }
    // v4: the signed frame size (0 = no crop hashes) and the crop window's geometry. Only the
    // window the verifier searches for is accepted; the values are signed, so a manifest that
    // claims another window can't verify as this one anyway.
    m.sourceWidth = 0;
    m.sourceHeight = 0;
    m.cropAspect = CROP_ASPECT;
    m.cropInnerPermille = CROP_INNER_PERMILLE;
    if (fmt === FORMAT_V4) {
      const c = d.crop;
      const ok = c && typeof c === "object" && Array.isArray(c.aspect) && c.aspect.length === 2
        && Array.isArray(c.source) && c.source.length === 2
        && c.aspect[0] === CROP_ASPECT[0] && c.aspect[1] === CROP_ASPECT[1]
        && c.inner_permille === CROP_INNER_PERMILLE
        && isUint(c.source[0], 0xffffffff) && isUint(c.source[1], 0xffffffff)
        && signsCrops(c.source[0], c.source[1]);
      if (!ok) throw new ManifestError("unsupported crop window");
      [m.sourceWidth, m.sourceHeight] = c.source;
    }
    for (const k of ["creator_id", "video_id", "public_key_b64"]) {
      if (typeof d[k] !== "string") throw new ManifestError(`missing ${k}`);
    }
    m.creatorId = d.creator_id;
    m.videoId = d.video_id;
    m.publicKeyB64 = d.public_key_b64;
    m.fps = Number(d.fps) || 30;
    m.segmentFrames = d.segment_frames;
    if (!Array.isArray(d.segments)) throw new ManifestError("missing segments");
    const nTiles = m.tileGrid * m.tileGrid, tw = m.tileBits / 4;
    const tileRows = (rows) => rows.map((row) => {
      if (typeof row !== "string" || row.length !== tw * nTiles) throw new ManifestError("tile hashes have the wrong length");
      return Array.from({ length: nTiles }, (_, k) => parseHex(row.slice(k * tw, (k + 1) * tw), m.tileBits));
    });
    m.segments = d.segments.map((s) => {
      if (!isUint(s.index, 0xffffffff) || !isUint(s.first_frame, 0xffffffff) || !Array.isArray(s.phashes)
          || s.phashes.length > 0xffff) {
        throw new ManifestError("bad segment");
      }
      const seg = {
        index: s.index,
        firstFrame: s.first_frame,
        phashes: s.phashes.map((p) => parseHex(p, m.hashBits)),
        prevHash: unhex(s.prev_hash),
        signature: unhex(s.signature),
        tiles: null,
        cropPhashes: null,
        cropTiles: null,
      };
      if (m.tileGrid) {
        if (!Array.isArray(s.tiles)) throw new ManifestError("tile hashes missing");
        seg.tiles = tileRows(s.tiles);
      }
      if (m.sourceWidth) {
        if (!Array.isArray(s.crop_phashes) || !Array.isArray(s.crop_tiles)) throw new ManifestError("crop hashes missing");
        seg.cropPhashes = s.crop_phashes.map((p) => parseHex(p, 256));
        seg.cropTiles = tileRows(s.crop_tiles);
      }
      return seg;
    });
    const seal = d.seal;
    if (!seal || !isUint(seal.total_frames, 0xffffffff) || !isUint(seal.n_segments, 0xffffffff)) {
      throw new ManifestError("bad seal");
    }
    m.seal = {
      totalFrames: seal.total_frames,
      nSegments: seal.n_segments,
      finalChainHash: unhex(seal.final_chain_hash),
      signature: unhex(seal.signature),
    };
    // A signed "derived from" record (framemark-derived/1, derived.mjs), outside everything the
    // manifest signs; checked on its own against this manifest. Anything but an object is ignored,
    // as SegmentManifest.from_dict ignores it.
    m.derived = d.derived !== null && typeof d.derived === "object" && !Array.isArray(d.derived) ? d.derived : null;
    return m;
  }

  get threshold() { return THRESHOLDS[this.hashBits]; }
  get tileThreshold() { return TILE_THRESHOLDS[this.tileBits]; }
  get hasCrops() { return this.sourceWidth > 0; }
  get totalFrames() { return this.seal.totalFrames; }

  _ids() {
    return concat(enc.encode(this.creatorId), u8(0), enc.encode(this.videoId), u8(0));
  }

  /** segments._segment_payload */
  payload(seg) {
    const hb = this.hashBits / 8;
    const head = concat(this._ids(), be32(seg.index), be32(seg.firstFrame), be16(seg.phashes.length),
      ...seg.phashes.map((p) => bigToBytes(p, hb)));
    if (this.tileGrid) {
      const tb = this.tileBits / 8;
      const tiles = [u8(this.tileGrid, this.tileBits), ...seg.tiles.flatMap((f) => f.map((t) => bigToBytes(t, tb)))];
      if (this.sourceWidth) {
        // v4 appends the crop geometry (>BBHII) and every frame's crop pHash, then crop tiles.
        const [aw, ah] = this.cropAspect;
        return concat(enc.encode("FMSEG4\u0000"), head, ...tiles,
          u8(aw, ah), be16(this.cropInnerPermille), be32(this.sourceWidth), be32(this.sourceHeight),
          ...seg.cropPhashes.map((p) => bigToBytes(p, hb)),
          ...seg.cropTiles.flatMap((f) => f.map((t) => bigToBytes(t, tb))), seg.prevHash);
      }
      return concat(enc.encode("FMSEG3\u0000"), head, ...tiles, seg.prevHash);
    }
    return concat(enc.encode(this.hashBits === 64 ? "FMSEG1\u0000" : "FMSEG2\u0000"), head, seg.prevHash);
  }

  /** segments._seal_payload */
  sealBytes() {
    const tag = this.sourceWidth ? "FMSEAL4\u0000" : this.tileGrid ? "FMSEAL3\u0000" : this.hashBits === 64 ? "FMSEAL1\u0000" : "FMSEAL2\u0000";
    const s = this.seal;
    return concat(enc.encode(tag), this._ids(), be32(s.totalFrames), be32(s.nSegments), s.finalChainHash);
  }

  /** SegmentManifest.verify: { valid, errors }. */
  async verify(publicKeyB64 = this.publicKeyB64) {
    let key;
    try { key = unb64(publicKeyB64); } catch { return { valid: false, errors: ["bad public key"] }; }
    const errors = [];
    let prev = GENESIS, expected = 0;
    for (const [i, seg] of this.segments.entries()) {
      if (seg.index !== i || seg.firstFrame !== expected) errors.push(`segment ${i}: out of order / gap`);
      if (!equalBytes(seg.prevHash, prev)) errors.push(`segment ${i}: chain broken`);
      const n = seg.phashes.length;
      if ((this.tileGrid && (!seg.tiles || seg.tiles.length !== n)) || (this.sourceWidth
          && (!seg.cropPhashes || !seg.cropTiles || seg.cropPhashes.length !== n || seg.cropTiles.length !== n))) {
        errors.push(`segment ${i}: tile hashes missing`);
      } else if (!(await ed25519Verify(key, seg.signature, this.payload(seg)))) {
        errors.push(`segment ${i}: bad signature`);
      }
      prev = (await sha256(seg.signature)).slice(0, 16);
      expected += seg.phashes.length;
    }
    const s = this.seal;
    if (s.totalFrames !== expected || s.nSegments !== this.segments.length || !equalBytes(s.finalChainHash, prev)) {
      errors.push("seal: frame count / chain mismatch (trimmed?)");
    }
    if (!(await ed25519Verify(key, s.signature, this.sealBytes()))) errors.push("seal: bad signature");
    return { valid: errors.length === 0, errors };
  }

  /** SegmentManifest.anchor_bytes: the pre-image of registry.seal_hash. */
  anchorBytes() {
    const part = (b) => concat(be32(b.length), b);
    let keyRaw;
    try { keyRaw = unb64(this.publicKeyB64); } catch { keyRaw = enc.encode(this.publicKeyB64); }
    const out = [ANCHOR_DOMAIN, be16(this.hashBits), be32(this.segments.length), part(keyRaw)];
    for (const seg of this.segments) out.push(part(this.payload(seg)), part(seg.signature));
    out.push(part(this.sealBytes()), part(this.seal.signature));
    return concat(...out);
  }

  videoTag() { return videoTag(this.creatorId, this.videoId); }

  allPhashes() { return this.segments.flatMap((s) => s.phashes); }

  allTiles() { return this.tileGrid ? this.segments.flatMap((s) => s.tiles ?? []) : []; }

  /** Every frame's crop-window pHash (v4), or []. */
  allCropPhashes() { return this.sourceWidth ? this.segments.flatMap((s) => s.cropPhashes ?? []) : []; }

  /** Every frame's crop-window tile hashes (v4), or []. */
  allCropTiles() { return this.sourceWidth ? this.segments.flatMap((s) => s.cropTiles ?? []) : []; }
}
