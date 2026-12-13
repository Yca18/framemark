"""The Chrome Web Store zip (extension/tools/package.py, docs/extension.md "Publishing").

The zip must hold everything the extension loads at run time, the WASM core above all, and
nothing else (no tests, build tools or C source), and it must refuse to package a stale WASM
binary or stale generated bundles.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import struct
import zipfile
import zlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
EXT = ROOT / "extension"
MANIFEST = json.loads((EXT / "manifest.json").read_text())


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"ext_{name}", EXT / "tools" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def package():
    return _load("package")


@pytest.fixture
def wasm(tmp_path):
    """A stand-in verifier.wasm with a source hash that matches the current C source."""
    p = tmp_path / "verifier.wasm"
    p.write_bytes(b"\0asm\1\0\0\0")
    src = (EXT / "wasm" / "verifier.c").read_bytes() + (EXT / "wasm" / "tables.h").read_bytes()
    (tmp_path / "verifier.wasm.source-sha256").write_text(hashlib.sha256(src).hexdigest() + "\n")
    return p


def _png_size(data: bytes) -> tuple[int, int]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", data[16:24])


def test_manifest_declares_store_icons():
    """The store requires a 128x128 icon in the package; Chrome uses the smaller ones."""
    icons = MANIFEST["icons"]
    assert set(icons) == {"16", "32", "48", "128"}
    for size, rel in icons.items():
        assert _png_size((EXT / rel).read_bytes()) == (int(size), int(size))
    assert MANIFEST["action"]["default_icon"] == {k: v for k, v in icons.items() if k in ("16", "32")}


def _png_pixels(data: bytes) -> bytes:
    """The decompressed image data: zlib versions may compress the same pixels differently."""
    out, i = b"", 8
    while i < len(data):
        n, tag = struct.unpack(">I4s", data[i:i + 8])
        if tag == b"IDAT":
            out += data[i + 8:i + 8 + n]
        i += 12 + n
    return data[16:29] + zlib.decompress(out)


def test_icons_are_current():
    make_icons = _load("make_icons")
    for size, rel in MANIFEST["icons"].items():
        assert _png_pixels((EXT / rel).read_bytes()) == _png_pixels(make_icons.png(int(size))), \
            "run extension/tools/make_icons.py"


def test_zip_holds_what_runs_and_nothing_else(package, wasm, tmp_path):
    out = package.build(tmp_path / "dist", wasm=wasm)
    assert out.name == f"framemark-extension-{MANIFEST['version']}.zip"
    with zipfile.ZipFile(out) as z:
        names = set(z.namelist())
        assert z.read("lib/verifier.wasm") == wasm.read_bytes()
        assert json.loads(z.read("manifest.json")) == MANIFEST
        texts = {n: z.read(n).decode() for n in names if n.endswith((".js", ".mjs", ".html"))}
    assert not any(n.startswith(("tests/", "tools/", "wasm/")) for n in names)
    assert not any(n.endswith(("-entry.js", ".py", ".c", ".h", ".sh", ".source-sha256")) for n in names)
    # Every file the manifest, the pages and the modules point at is in the zip.
    wanted = {MANIFEST["background"]["service_worker"], MANIFEST["action"]["default_popup"],
              *MANIFEST["icons"].values(), "watch.js", "offscreen.html", "lib/verifier.wasm"}
    for name, text in texts.items():
        base = Path(name).parent
        for ref in re.findall(r'(?:from|import)\s+"(\./[^"]+)"', text) + re.findall(r'(?:src|href)="([^":]+)"', text):
            wanted.add(str((base / ref).as_posix()).removeprefix("./"))
    wanted = {str(Path(w)) for w in wanted}
    assert wanted <= names, sorted(wanted - names)


def test_zip_is_reproducible(package, wasm, tmp_path):
    a = package.build(tmp_path / "a", wasm=wasm).read_bytes()
    b = package.build(tmp_path / "b", wasm=wasm).read_bytes()
    assert a == b


def test_refuses_missing_or_stale_wasm(package, wasm, tmp_path):
    with pytest.raises(SystemExit, match="verifier.wasm"):
        package.build(tmp_path / "dist", wasm=tmp_path / "missing.wasm")
    (tmp_path / "verifier.wasm.source-sha256").write_text("0" * 64 + "\n")
    with pytest.raises(SystemExit, match="stale"):
        package.build(tmp_path / "dist", wasm=wasm)


def test_refuses_stale_bundles(package, wasm, tmp_path, monkeypatch):
    bundle = _load("bundle")
    monkeypatch.setattr(package, "bundle_render", lambda out: bundle.render(out) + "// changed\n")
    with pytest.raises(SystemExit, match="bundle.py"):
        package.build(tmp_path / "dist", wasm=wasm)
