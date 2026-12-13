// Node side of test_extension_stream.py's MP4 test: prints the manifest embedded in each file
// (or null), reading it the way the extension does, through ranged reads.
//
//   node mp4.mjs <file>...

import { openSync, readSync, fstatSync } from "node:fs";
import { extractManifestDict } from "../lib/mp4.mjs";

const out = [];
for (const path of process.argv.slice(2)) {
  const fd = openSync(path, "r");
  const size = fstatSync(fd).size;
  let reads = 0;
  const read = async (offset, length) => {
    reads += 1;
    const n = Math.max(0, Math.min(length, size - offset));
    const buf = new Uint8Array(n);
    if (n) readSync(fd, buf, 0, n, offset);
    return buf;
  };
  out.push({ manifest: await extractManifestDict(read, size), reads });
}
process.stdout.write(JSON.stringify(out));
