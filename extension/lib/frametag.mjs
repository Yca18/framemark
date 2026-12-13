// framemark.frametag and dctmark.TagAccumulator: the 64-bit in-picture tag. The tag is a
// hint, not a credential: it says which manifest entry to compare the frame against.

export const TAG_VERSION = 1;
export const TAG_BITS = 64;

export function crc16ccitt(bytes, crc = 0xffff) {
  for (const byte of bytes) {
    crc ^= byte << 8;
    for (let i = 0; i < 8; i++) {
      crc = crc & 0x8000 ? (crc << 1) ^ 0x1021 : crc << 1;
      crc &= 0xffff;
    }
  }
  return crc;
}

/** FrameTag.from_bytes: { videoTag, frameNumber } or null if the version or CRC is wrong. */
export function tagFromBytes(b) {
  if (b.length !== 8 || b[0] !== TAG_VERSION) return null;
  if (((b[6] << 8) | b[7]) !== crc16ccitt(b.subarray(0, 6))) return null;
  return { videoTag: (b[1] << 8) | b[2], frameNumber: (b[3] << 16) | (b[4] << 8) | b[5] };
}

/** FrameTag.from_bits on soft bits: bit i is 1 when soft[i] > 0 (MSB first). */
export function tagFromSoft(soft) {
  const b = new Uint8Array(8);
  for (let i = 0; i < 64; i++) if (soft[i] > 0) b[i >> 3] |= 0x80 >> (i & 7);
  return tagFromBytes(b);
}

/** frametag.video_tag: first two bytes of SHA-256(creator_id \0 video_id). */
export async function videoTag(creatorId, videoId) {
  const enc = new TextEncoder();
  const a = enc.encode(creatorId), b = enc.encode(videoId);
  const buf = new Uint8Array(a.length + 1 + b.length);
  buf.set(a, 0);
  buf.set(b, a.length + 1);
  const d = new Uint8Array(await crypto.subtle.digest("SHA-256", buf));
  return (d[0] << 8) | d[1];
}

const sameTag = (a, b) => a && b && a.videoTag === b.videoTag && a.frameNumber === b.frameNumber;

function sumSoft(list) {
  const s = new Float64Array(64);
  for (const v of list) for (let i = 0; i < 64; i++) s[i] += v[i];
  return s;
}

/** dctmark.TagAccumulator: soft-combine the last `window` frames before decoding. */
export class TagAccumulator {
  constructor(window = 8) {
    this.window = window;
    this.buf = [];
  }

  reset() { this.buf = []; }

  pushSoft(soft) {
    const single = tagFromSoft(soft);
    if (single && this.buf.length) {
      const prev = tagFromSoft(sumSoft(this.buf));
      if (prev && !sameTag(prev, single)) this.buf = [];
    }
    this.buf.push(soft);
    if (this.buf.length > this.window) this.buf.shift();
    if (single) return single;
    for (let k = 2; k <= this.buf.length; k++) {
      const tag = tagFromSoft(sumSoft(this.buf.slice(-k)));
      if (tag) return tag;
    }
    return null;
  }
}
