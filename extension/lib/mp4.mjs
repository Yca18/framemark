// The segment manifest framemark embeds in an MP4 (segments.embed_in_mp4: ffmpeg's
// use_metadata_tags writes moov/meta with an mdta "keys" box and an "ilst" of values), read
// without decoding the video. Only box headers and the moov box are fetched, through a
// range reader, so a long file costs a few small requests. Nothing here is trusted: the
// manifest still has to verify and match the frames (docs/extension.md).

import { unb64 } from "./crypto.mjs";

export const MP4_METADATA_KEY = "framemark_segments";
const MAX_MOOV = 64 * 1024 * 1024;
const MAX_BOXES = 4096;
const dec = new TextDecoder("latin1");

const u32 = (b, o) => ((b[o] << 24) | (b[o + 1] << 16) | (b[o + 2] << 8) | b[o + 3]) >>> 0;
const type = (b, o) => dec.decode(b.subarray(o, o + 4));

/** Box headers in b[start, end): [{ type, start, header, size }] */
function boxes(b, start, end) {
  const out = [];
  let o = start;
  while (o + 8 <= end && out.length < MAX_BOXES) {
    let size = u32(b, o), header = 8;
    if (size === 1) {
      if (o + 16 > end) break;
      size = u32(b, o + 8) * 2 ** 32 + u32(b, o + 12);
      header = 16;
    } else if (size === 0) {
      size = end - o;
    }
    if (size < header || o + size > end) break;
    out.push({ type: type(b, o + 4), start: o, header, size });
    o += size;
  }
  return out;
}

function child(b, box, name, skip = 0) {
  return boxes(b, box.start + box.header + skip, box.start + box.size).find((x) => x.type === name) ?? null;
}

/** The metadata value stored under `key` in a moov box, as a string, or null. */
export function mdtaValue(moov, key = MP4_METADATA_KEY) {
  const root = { start: 0, header: 8, size: moov.length };
  const metas = [];
  const m1 = child(moov, root, "meta");
  if (m1) metas.push(m1);
  const udta = child(moov, root, "udta");
  if (udta) {
    const m2 = child(moov, udta, "meta");
    if (m2) metas.push(m2);
  }
  for (const meta of metas) {
    // "meta" is a full box (4 bytes of version and flags) in ISO files, but not in QuickTime.
    for (const skip of [0, 4]) {
      const keys = child(moov, meta, "keys", skip), ilst = child(moov, meta, "ilst", skip);
      if (!keys || !ilst) continue;
      const names = [];
      let o = keys.start + keys.header + 4;
      const n = u32(moov, o);
      o += 4;
      for (let i = 0; i < n && o + 8 <= keys.start + keys.size; i++) {
        const size = u32(moov, o);
        if (size < 8 || o + size > keys.start + keys.size) break;
        names.push(dec.decode(moov.subarray(o + 8, o + size)));
        o += size;
      }
      const want = names.indexOf(key) + 1;               // ilst items are numbered from 1
      if (!want) continue;
      for (const item of boxes(moov, ilst.start + ilst.header, ilst.start + ilst.size)) {
        if (u32(moov, item.start + 4) !== want) continue;
        const data = child(moov, item, "data");
        if (!data || data.size < data.header + 8) continue;
        return new TextDecoder().decode(moov.subarray(data.start + data.header + 8, data.start + data.size));
      }
    }
  }
  return null;
}

/** Find the moov box through `read(offset, length) -> Uint8Array` (fewer bytes at the end of
 * the file) and return its bytes, or null. `size` is the file size if known. */
export async function readMoov(read, size = Infinity) {
  let o = 0;
  for (let i = 0; i < MAX_BOXES && o < size; i++) {
    const h = await read(o, 16);
    if (h.length < 8) return null;
    let boxSize = u32(h, 0), header = 8;
    if (boxSize === 1) {
      if (h.length < 16) return null;
      boxSize = u32(h, 8) * 2 ** 32 + u32(h, 12);
      header = 16;
    } else if (boxSize === 0) {
      boxSize = size - o;
    }
    if (!(boxSize >= header)) return null;
    if (type(h, 4) === "moov") {
      if (boxSize > MAX_MOOV) return null;
      const moov = await read(o, boxSize);
      return moov.length === boxSize ? moov : null;
    }
    o += boxSize;
  }
  return null;
}

/** segments.SegmentManifest.from_compact's input: base64 of gzipped JSON -> parsed JSON. */
export async function decodeCompact(text) {
  const gz = unb64(text.trim());
  const stream = new Blob([gz]).stream().pipeThrough(new DecompressionStream("gzip"));
  const raw = new Uint8Array(await new Response(stream).arrayBuffer());
  if (raw.length > MAX_MOOV) throw new Error("manifest too large");
  return JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(raw));
}

/** The embedded manifest dict of an MP4, or null. */
export async function extractManifestDict(read, size) {
  const moov = await readMoov(read, size);
  if (!moov) return null;
  const blob = mdtaValue(moov);
  if (!blob) return null;
  try {
    return await decodeCompact(blob);
  } catch {
    return null;
  }
}
