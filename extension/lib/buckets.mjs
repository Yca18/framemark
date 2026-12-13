// Port of framemark.buckets (roadmap #26): how much of a 16-bit bucket a content lookup sends.
// The store size comes from the verified log copy (sync.mjs anchorSeals), never from the server.

export const BUCKET_TARGET = 20;
export const FULL_CHARS = 4;
export const MAX_PAGES = 64;

/** buckets.lookup_chars: 0 (fetch everything) below 16 x target, one more digit per 16x. */
export function lookupChars(n, target = BUCKET_TARGET) {
  if (n === null || n === undefined || !Number.isFinite(n)) return FULL_CHARS;
  if (n < target * 16) return 0;
  return Math.max(0, Math.min(FULL_CHARS, Math.floor(Math.log(n / target) / Math.log(16) + 1e-12)));
}

/** buckets.shorten: the distinct prefixes of `chars` digits covering `buckets`. */
export function shorten(buckets, chars) {
  return [...new Set([...buckets].map((b) => b.slice(0, chars)))].sort();
}

const CURSOR = /^[0-9a-f:]{1,80}$/;

/** buckets.fetch_paged: follow `next` (sent back as `after`) and join the `key` lists. */
export async function fetchPaged(fetchJson, path, params, key, maxPages = MAX_PAGES) {
  const items = [];
  let first = null, after = null;
  for (let i = 0; i < maxPages; i++) {
    const q = [...params, ...(after ? [["after", after]] : [])]
      .map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(v)}`).join("&");
    let status, data;
    try {
      [status, data] = await fetchJson(q ? `${path}?${q}` : path);
    } catch {
      status = 0;
    }
    if (status !== 200 || !data || typeof data !== "object") {
      if (first === null) return [status, null];
      break;
    }
    first ??= data;
    if (Array.isArray(data[key])) items.push(...data[key]);
    const nxt = data.next;
    if (typeof nxt !== "string" || !CURSOR.test(nxt) || nxt === after) break;
    after = nxt;
  }
  return [200, { ...first, [key]: items }];
}
