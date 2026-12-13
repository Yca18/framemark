// Node side of tests/test_extension_sync.py::test_fallback_*: lib/fallback.mjs with stub hosts.
import { fallbackFetch } from "../lib/fallback.mjs";

const REG = "https://registry.test", MIR = "https://mirror.test";
let registry = "down";                    // "down" (throws), "503", or "up"
const asked = [];
const files = { [`${MIR}/v1/manifest-buckets/all`]: { manifests: ["m"] } };
let t = 0;
const f = fallbackFetch({
  registry: REG, mirror: MIR, now: () => t,
  get: async (url) => {
    asked.push(url);
    if (url.startsWith(REG)) {
      if (registry === "down") throw new Error("connection refused");
      if (registry === "503") return [503, null];
      return [200, { from: "registry" }];
    }
    return url in files ? [200, files[url]] : [404, null];
  },
});
const out = {};
const run = async (path) => { try { return await f(path); } catch (e) { return `threw: ${e.message}`; } };
out.bucketDown = await run("/v1/manifest-buckets/all");
out.missingDown = await run("/v1/manifests/abcd");                   // the mirror's 404: the registry's failure
out.pagedDown = await run("/v1/manifest-buckets/all?after=" + "a".repeat(64));
out.otherDown = await run("/v1/fingerprints/frames?b=1");            // not mirrored
const before = asked.filter((u) => u.startsWith(REG)).length;
t += 30_000;
await run("/v1/manifest-buckets/all");
out.skippedWhileDown = asked.filter((u) => u.startsWith(REG)).length === before;
t += 31_000;
registry = "503";
out.bucket503 = await run("/v1/manifest-buckets/all");
out.missing503 = await run("/v1/manifests/abcd");
t += 61_000;
registry = "up";
out.up = await run("/v1/manifest-buckets/all");
process.stdout.write(JSON.stringify(out));
