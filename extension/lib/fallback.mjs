// Reads from the registry, and from its static mirror when the registry doesn't answer
// (roadmap #26, D6; framemark.mirror.FallbackGet in the Python core). The mirror is GitHub
// Pages, which allows cross-origin reads, so it needs no host permission.
//
// Only the mirror's 200 answers are used: anything else gives back the registry's own failure,
// so a mirror that lags never becomes "no manifest" or "not registered". Everything read there
// is verified exactly like the registry's answers (signed head, the tree rebuilt from every
// entry, manifest signatures). Answers from the mirror carry a third element, "mirror", so the
// log sync can tell a mirror that is behind (unavailable) from a registry rolling back (refused).

const RETRY_AFTER_MS = 60 * 1000;       // after a failure, skip the registry for a minute
const META_TTL_MS = 5 * 60 * 1000;

/** fetchJson(path) -> [status, body] or [200, body, "mirror"]. `get(url)` -> [status, body]
 * and may throw on a network error. */
export function fallbackFetch({ registry, mirror, get, now = () => Date.now() }) {
  let downUntil = 0;
  let meta = null, metaAt = 0;

  async function mirrorMeta() {
    if (!meta || now() - metaAt > META_TTL_MS) {
      const [status, body] = await get(`${mirror}/mirror.json`);
      if (status !== 200 || !body || body.format !== "framemark-mirror/1") return null;
      meta = body;
      metaAt = now();
    }
    return meta;
  }

  // The registry's read API, answered from the mirror's static files (framemark.mirror layout).
  async function fromMirror(path) {
    const [route, query = ""] = path.split("?");
    const q = new URLSearchParams(query);
    if (route === "/v1/registry/checkpoint" && !query) return get(`${mirror}/checkpoint.json`);
    if (route === "/v1/registry/entries") {
      const m = await mirrorMeta();
      const start = Number(q.get("start") ?? 0), limit = Number(q.get("limit") ?? 100);
      const size = Number(m?.page_size);
      if (!m || !Number.isInteger(start) || start < 0 || !Number.isInteger(size) || size < 1) return [404, null];
      if (start >= m.tree_size) return [200, { tree_size: m.tree_size, entries: [] }];
      const n = Math.floor(start / size);
      const [status, page] = await get(`${mirror}/entries/${String(n).padStart(8, "0")}.json`);
      if (status !== 200 || !Array.isArray(page?.entries) || page.start !== n * size) return [404, null];
      const from = start - n * size;
      const entries = page.entries.slice(from, from + Math.max(1, Math.min(limit, 1000)))
        .map((e, i) => ({ index: start + i, ...e }));
      return [200, { tree_size: m.tree_size, entries }];
    }
    // Manifests by tag and by bucket sit at the same paths on the mirror; it has no further pages.
    if ((route.startsWith("/v1/manifests/") || route.startsWith("/v1/manifest-buckets/")) && !q.has("after")) {
      return get(mirror + route);
    }
    return [404, null];
  }

  return async function fetchJson(path) {
    let failure;
    if (now() >= downUntil) {
      try {
        const answer = await get(registry + path);
        if (answer[0] < 500) return answer;
        failure = answer;
      } catch (e) {
        failure = e;
      }
      downUntil = now() + RETRY_AFTER_MS;
    } else {
      failure = new Error("the registry failed a moment ago");
    }
    try {
      const [status, body] = await fromMirror(path);
      if (status === 200) return [status, body, "mirror"];
    } catch {
      // the mirror is down too: report the registry's failure
    }
    if (Array.isArray(failure)) return failure;
    throw failure;
  };
}
