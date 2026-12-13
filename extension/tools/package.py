"""Builds the Chrome Web Store upload: dist/framemark-extension-<version>.zip.

The zip holds what the extension loads at run time (manifest, pages, service worker, the
generated watch.js, lib/*.mjs, icons and lib/verifier.wasm) and nothing else:
no tests, build tools, C source or bundle entry files. It refuses to package

- a missing verifier.wasm, or one whose ``.source-sha256`` doesn't match verifier.c and
  tables.h (a binary built from older source), and
- a watch.js that differs from what bundle.py would write now.

File order and timestamps are fixed, so the same inputs give the same zip byte for byte.
CI builds it in the `extension WASM` job (artifact `extension-zip`); see docs/extension.md,
"Publishing to the Chrome Web Store".

    extension/wasm/build.sh && python extension/tools/package.py [--wasm PATH] [--out DIR]
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import zipfile
from pathlib import Path

EXT = Path(__file__).resolve().parent.parent
ROOT = EXT.parent
_EPOCH = (1980, 1, 1, 0, 0, 0)  # the earliest time a zip entry can carry


def _bundle_module():
    spec = importlib.util.spec_from_file_location("ext_bundle", EXT / "tools" / "bundle.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def bundle_render(out: str) -> str:
    return _bundle_module().render(out)


def runtime_files() -> list[str]:
    """Paths (relative to extension/) of the files the extension loads, except the WASM."""
    files = [p for p in EXT.glob("*") if p.is_file() and p.suffix in (".json", ".html", ".js", ".css")
             and not p.name.endswith("-entry.js")]
    files += [p for p in (EXT / "lib").glob("*.mjs")]
    files += [p for p in (EXT / "icons").glob("*.png")]
    return sorted(p.relative_to(EXT).as_posix() for p in files)


def _check_wasm(wasm: Path) -> None:
    if not wasm.is_file():
        raise SystemExit(f"{wasm} not found: build lib/verifier.wasm first (extension/wasm/build.sh), "
                         "or pass --wasm with CI's extension-wasm artifact")
    stamp = wasm.with_name(wasm.name + ".source-sha256")
    src = (EXT / "wasm" / "verifier.c").read_bytes() + (EXT / "wasm" / "tables.h").read_bytes()
    if not stamp.is_file() or stamp.read_text().strip() != hashlib.sha256(src).hexdigest():
        raise SystemExit(f"{wasm.name} is stale or unstamped: it wasn't built from the current "
                         "verifier.c and tables.h. Re-run extension/wasm/build.sh")


def _check_bundles() -> None:
    for out in ("watch.js",):
        if (EXT / out).read_text() != bundle_render(out):
            raise SystemExit(f"extension/{out} is out of date: run python extension/tools/bundle.py")


def build(out_dir: Path, wasm: Path | None = None) -> Path:
    wasm = wasm or EXT / "lib" / "verifier.wasm"
    _check_wasm(wasm)
    _check_bundles()
    version = json.loads((EXT / "manifest.json").read_text())["version"]
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"framemark-extension-{version}.zip"
    entries = [(rel, (EXT / rel).read_bytes()) for rel in runtime_files()]
    entries.append(("lib/verifier.wasm", wasm.read_bytes()))
    with zipfile.ZipFile(out, "w") as z:
        for rel, data in sorted(entries):
            info = zipfile.ZipInfo(rel, date_time=_EPOCH)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            z.writestr(info, data, compresslevel=9)
    return out


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--wasm", type=Path, default=None, help="verifier.wasm to ship (default extension/lib/)")
    ap.add_argument("--out", type=Path, default=ROOT / "dist", help="output directory (default dist/)")
    args = ap.parse_args(argv)
    out = build(args.out, wasm=args.wasm)
    print(f"wrote {out.relative_to(ROOT) if out.is_relative_to(ROOT) else out} "
          f"({out.stat().st_size} bytes, sha256 {hashlib.sha256(out.read_bytes()).hexdigest()})")


if __name__ == "__main__":
    main()
