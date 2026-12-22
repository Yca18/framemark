"""The browser extension's verifier core gives Python's answers (roadmap #20, phase 0).

The extension (``extension/``) re-implements the per-frame work in C compiled to WASM
(``extension/wasm/verifier.c``) and the once-per-video checks in JS (``extension/lib/``).
Server and clients must reach the same verdict from the same inputs, so this pins:

* the generated tables (dctmark chip layout, DCT rows) to the Python modules they come from;
* every hash, the dctmark soft bits and tag, and bar detection, on a committed fixture of
  decoded frames (``tests/fixtures/extension``), bit for bit, through the C compiled natively
  (needs ``cc``) and through the WASM build in node (needs ``node`` and a WASM toolchain, or a
  built ``extension/lib/verifier.wasm``);
* the crop strip (``segments.crop_strip``) byte for byte, hashes of windows cut from it, and
  tall frames, which Pillow resizes vertical pass first;
* segment-manifest signatures, Merkle inclusion and consistency proofs, checkpoints, canonical
  JSON, key ids and video tags in JS, including tampered copies that must fail.

Only one kind of bit is exempt: a hash bit whose DCT coefficient is within float rounding of
the median. Those bits are noise in Python too (they differ between machines: see
``segments.INTERIOR_FLAT_STD``), which is why flat tiles are skipped when verifying. Likewise a
bit of a confident_mask (the bits the verifier counts) whose coefficient's gap to the median is
within rounding of the margin, or, when more bits than the cap are near the median, of the gap
where the cap cuts them off: on a flat frame every gap is rounding, so which bits are skipped is.
"""

from __future__ import annotations

import base64
import ctypes
import gzip
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
import scipy.fftpack
from PIL import Image

from framemark import bars, dctmark, segments
from framemark.bars import BarCropper
from framemark.dctmark import TagAccumulator
from framemark.frametag import video_tag
from framemark.keys import CreatorKey
from framemark.registry import canonical_json
from framemark.segments import SegmentManifest
from framemark.translog import Checkpoint, MerkleTree, key_id_for, leaf_hash

ROOT = Path(__file__).resolve().parent.parent
EXT = ROOT / "extension"
FIXTURE = ROOT / "tests" / "fixtures" / "extension"
INDEX = json.loads((FIXTURE / "frames.json").read_text())
NOISE = 1e-6          # |coefficient - median| below this decides a bit by rounding alone

sys.path.insert(0, str(EXT / "wasm"))
import gen_tables  # noqa: E402


def _frames() -> dict[str, np.ndarray]:
    out = {}
    for f in INDEX["frames"]:
        raw = gzip.decompress((FIXTURE / f"{f['name']}.rgb.gz").read_bytes())
        out[f["name"]] = np.frombuffer(raw, np.uint8).reshape(f["height"], f["width"], 3)
    return out


FRAMES = _frames()


# -- the Python reference ---------------------------------------------------------------------

def _decided(coefs: np.ndarray) -> np.ndarray:
    """Which bits of a pHash over these coefficients are decided by the picture, not rounding."""
    med = np.median(coefs)
    return np.abs(coefs - med) > NOISE * max(1.0, float(np.abs(coefs).max()))


def _mask_decided(coefs: np.ndarray, soft: tuple[float, int, int]) -> np.ndarray:
    """Which bits of segments.confident_mask over these coefficients are decided by the
    picture: not within rounding of the margin, nor of the gap where the cap cuts off. If a
    gap within rounding of the margin decides whether min_low is reached, none are."""
    margin, cap, min_low = soft
    tol = NOISE * max(1.0, float(np.abs(coefs).max()))
    gap = np.abs(coefs - np.median(coefs))
    ok = np.abs(gap - margin) > tol
    if (gap < margin - tol).sum() < min_low <= (gap < margin + tol).sum():
        return np.zeros(coefs.size, dtype=bool)
    low = np.sort(gap[gap < margin])
    if len(low) > cap:
        ok &= np.abs(gap - (low[cap - 1] + low[cap]) / 2) > tol
    return ok


def _phash_coefs(rgb: np.ndarray, side: int) -> np.ndarray:
    img = Image.fromarray(np.ascontiguousarray(rgb)).convert("L").resize(
        (side * 4, side * 4), Image.Resampling.LANCZOS)
    return scipy.fftpack.dct(scipy.fftpack.dct(np.asarray(img), axis=0), axis=1)[:side, :side].reshape(-1)


def _phash_decided(rgb: np.ndarray, side: int) -> np.ndarray:
    return _decided(_phash_coefs(rgb, side))


def _tiles_coefs(rgb: np.ndarray, bits: int) -> np.ndarray:
    blocks = segments._tile_blocks(rgb, 4, bits)
    side = {64: 8, 16: 4}[bits]
    c = segments._dct_matrix(blocks.shape[1])
    return (c @ blocks @ c.T)[:, :side, :side].reshape(len(blocks), -1)


def _tiles_decided(rgb: np.ndarray, bits: int) -> list[np.ndarray]:
    return [_decided(row) for row in _tiles_coefs(rgb, bits)]


def _bits(value: int, n: int) -> np.ndarray:
    return np.array([(value >> (n - 1 - i)) & 1 for i in range(n)], dtype=bool)


def reference(rgb: np.ndarray) -> dict:
    crop = bars.detect_bars(rgb)
    pic = rgb if crop is None else crop.apply(rgb)
    tiles, contrast, tile_masks = segments.tile_hashes_contrast_masks(pic)
    soft = dctmark.soft_bits(pic) if pic.shape[0] >= 288 and pic.shape[1] >= 512 else None
    tag = None if soft is None else dctmark.FrameTag.from_bits((soft > 0).astype(np.uint8))
    return {
        "flat": bars._flat(rgb),
        "bars": None if crop is None else [crop.top, crop.bottom, crop.left, crop.right],
        "phash256": segments.compute_phash(pic, 256),
        "phash256_decided": _phash_decided(pic, 16),
        "phash256_mask": segments.phash_and_mask(pic, 256)[1],
        "phash256_mask_decided": _mask_decided(_phash_coefs(pic, 16), segments.PHASH_SOFT[256]),
        "phash64": segments.compute_phash(pic, 64),
        "phash64_decided": _phash_decided(pic, 8),
        "tiles": tiles,
        "tiles_decided": _tiles_decided(pic, 64),
        "tiles_mask": tile_masks,
        "tiles_mask_decided": [_mask_decided(row, segments.TILE_SOFT[64]) for row in _tiles_coefs(pic, 64)],
        "tiles16": segments.compute_tile_hashes(pic, 4, 16),
        "tiles16_decided": _tiles_decided(pic, 16),
        "contrast": contrast,
        "soft": soft,
        "tag": None if tag is None else [tag.video_tag, tag.frame_number],
    }


def _same_bits(name: str, what: str, want: int, got: int, n: int, decided: np.ndarray) -> None:
    diff = _bits(want ^ got, n) & decided
    assert not diff.any(), f"{name} {what}: bits {np.flatnonzero(diff).tolist()} differ"


def assert_matches(name: str, ref: dict, got: dict) -> None:
    """*got*: the same fields from the C core, hashes as ints, soft bits as a list or None."""
    assert got["flat"] == ref["flat"], name
    assert got["bars"] == ref["bars"], name
    _same_bits(name, "phash256", ref["phash256"], got["phash256"], 256, ref["phash256_decided"])
    _same_bits(name, "phash64", ref["phash64"], got["phash64"], 64, ref["phash64_decided"])
    _same_bits(name, "phash256 mask", ref["phash256_mask"], got["phash256_mask"], 256,
               ref["phash256_mask_decided"])
    for i in range(16):
        _same_bits(name, f"tile {i}", ref["tiles"][i], got["tiles"][i], 64, ref["tiles_decided"][i])
        _same_bits(name, f"tile {i} mask", ref["tiles_mask"][i], got["tiles_mask"][i], 64,
                   ref["tiles_mask_decided"][i])
        _same_bits(name, f"tile16 {i}", ref["tiles16"][i], got["tiles16"][i], 16, ref["tiles16_decided"][i])
    assert got["contrast"] == pytest.approx(ref["contrast"], abs=1e-9), name
    if ref["soft"] is None:
        assert got["soft"] is None, name
    else:
        soft = np.asarray(got["soft"])
        assert soft == pytest.approx(ref["soft"], abs=1e-3), name
        sure = np.abs(ref["soft"]) > 1e-3
        assert ((soft > 0) == (ref["soft"] > 0))[sure].all(), name
        assert got["tag"] == ref["tag"], name


REFS = {name: reference(rgb) for name, rgb in FRAMES.items()}


def strip_reference(rgb: np.ndarray) -> dict:
    """What the extension's crop search sees: the strip, windows of it (left, center, right),
    and a tall cut of the frame (a quarter of its height wide), as parity.mjs makes them."""
    st = segments.crop_strip(rgb)
    iw = segments.crop_window_width(segments.CROP_WORK_HEIGHT)
    xs = [x for x in (0, (st.shape[1] - iw) // 2, st.shape[1] - iw) if x >= 0]
    h, w = rgb.shape[:2]
    tw = min(w, h // 4)
    tall = np.ascontiguousarray(rgb[:, (w - tw) // 2:(w - tw) // 2 + tw])
    return {"strip": st, "windows": [(x, np.ascontiguousarray(st[:, x:x + iw])) for x in xs], "tall": tall}


STRIPS = {name: strip_reference(rgb) for name, rgb in FRAMES.items()}


def _tile_ints(arr: np.ndarray) -> list[int]:
    return list(segments.tile_hashes_and_contrast(arr)[0])


def test_fixture_covers_what_it_claims():
    """Tags on the marked frames, bars on the padded ones, flat and dark frames present, and
    no frame where the decided-bits exemption hides more than flat content."""
    tag = [INDEX["tag"]["video_tag"], INDEX["tag"]["frame_number"]]
    for name, ref in REFS.items():
        marked = name.startswith("apollo") and "unmarked" not in name
        assert ref["tag"] == (tag if marked else None), name
        if not name.startswith(("flat", "black")):
            assert ref["phash256_decided"].all(), name       # every bit is a real comparison
    assert REFS["apollo_1080x1920_bars"]["bars"] == [656, 656, 0, 0]
    assert REFS["apollo_1280x720_pillarbox"]["bars"] == [0, 0, 160, 160]
    assert REFS["flat_grey_640x360"]["flat"] and REFS["black_854x480"]["flat"]
    # Too dark for bar detection (bars._flat) but still a picture: its hash bits all count.
    assert REFS["dark_apollo_854x480"]["flat"] and REFS["dark_apollo_854x480"]["phash256_decided"].all()


_HEX_FLOAT = re.compile(r"-?0x[0-9a-f]+\.[0-9a-f]+p[+-]\d+")
_LIBM_ULPS = 4


def _tables_differ(committed: str, generated: str) -> list[str]:
    """Lines of tables.h that differ from a fresh render, beyond a few ulps on a float."""
    out = [] if committed.count("\n") == generated.count("\n") else ["different line counts"]
    for a, b in zip(committed.splitlines(), generated.splitlines()):
        if a == b:
            continue
        fa, fb = _HEX_FLOAT.findall(a), _HEX_FLOAT.findall(b)
        same_shape = _HEX_FLOAT.sub("F", a) == _HEX_FLOAT.sub("F", b) and len(fa) == len(fb)
        close = all(abs(float.fromhex(x) - float.fromhex(y)) <= _LIBM_ULPS * math.ulp(float.fromhex(y))
                    for x, y in zip(fa, fb))
        if not (fa and same_shape and close):
            out.append(f"{a!r} != {b!r}")
    return out


def test_tables_are_current():
    """tables.h is what gen_tables.py writes from the Python modules today."""
    assert _tables_differ((EXT / "wasm" / "tables.h").read_text(), gen_tables.render()) == []


def test_tables_check_allows_only_libm_rounding():
    """The DCT tables come from the platform's cos, whose last bit differs between macOS and
    glibc (CI caught one value 1 ulp apart), so the Python core itself differs by that much
    from one machine to the next. The check allows a few ulps on floats, and nothing else:
    the chip layout is part of the signed format and must match exactly."""
    text = gen_tables.render()
    head, _, tail = text.partition("static const double DCT8")
    first = tail.split("{", 1)[1].split(",", 1)[0].strip()
    nudged = float.hex(math.nextafter(float.fromhex(first), math.inf))
    assert _tables_differ(text.replace(first, nudged, 1), text) == []
    moved = float.hex(float.fromhex(first) * (1 + 1e-9))
    assert _tables_differ(text.replace(first, moved, 1), text) != []
    chips = text.index("CHIP_BIT")
    body = text.index("{", chips) + 4                  # inside the integer list
    flipped = text[:body] + ("9" if text[body] != "9" else "8") + text[body + 1:]
    assert _tables_differ(flipped, text) != []


# -- the C core, compiled natively ------------------------------------------------------------

@pytest.fixture(scope="module")
def native(tmp_path_factory):
    cc = shutil.which("cc") or shutil.which("clang") or shutil.which("gcc")
    if cc is None:
        pytest.skip("no C compiler")
    lib = tmp_path_factory.mktemp("native") / "libfmverifier.so"
    subprocess.run([cc, "-O2", "-std=c11", "-Wall", "-Wextra", "-Werror", "-shared", "-fPIC",
                    "-ffp-contract=off", "-o", str(lib), str(EXT / "wasm" / "verifier.c")], check=True)
    return ctypes.CDLL(str(lib))


def _native_describe(lib, rgb: np.ndarray) -> dict:
    P = ctypes.c_void_p
    buf = np.ascontiguousarray(rgb)
    h, w = buf.shape[:2]
    out4 = (ctypes.c_int * 4)()
    found = lib.fm_detect_bars(buf.ctypes.data_as(P), w * 3, 3, w, h, out4)
    pic = buf if found != 1 else buf[out4[0]:h - out4[1], out4[2]:w - out4[3]]
    ph, pw = pic.shape[:2]
    ptr = pic.ctypes.data_as(P)            # a crop is the same rows: pointer + stride

    def phash(side):
        o = (ctypes.c_uint8 * (side * side // 8))()
        assert lib.fm_phash(ptr, w * 3, 3, pw, ph, side, o) == 0
        return int.from_bytes(bytes(o), "big")

    def phash_mask():
        o, m = (ctypes.c_uint8 * 32)(), (ctypes.c_uint8 * 32)()
        margin, cap, low = segments.PHASH_SOFT[256]
        assert lib.fm_phash_mask(ptr, w * 3, 3, pw, ph, 16, ctypes.c_double(margin), cap, low, o, m) == 0
        return int.from_bytes(bytes(o), "big"), int.from_bytes(bytes(m), "big")

    def tile_masks():
        o, s, m = (ctypes.c_uint8 * 128)(), (ctypes.c_double * 16)(), (ctypes.c_uint8 * 128)()
        margin, cap, low = segments.TILE_SOFT[64]
        assert lib.fm_tiles_mask(ptr, w * 3, 3, pw, ph, 4, 64, ctypes.c_double(margin), cap, low, o, s, m) == 0
        return ([int.from_bytes(bytes(o)[i * 8:(i + 1) * 8], "big") for i in range(16)],
                [int.from_bytes(bytes(m)[i * 8:(i + 1) * 8], "big") for i in range(16)])

    def tiles(bits):
        o, s = (ctypes.c_uint8 * (16 * bits // 8))(), (ctypes.c_double * 16)()
        assert lib.fm_tiles(ptr, w * 3, 3, pw, ph, 4, bits, o, s) == 0
        n = bits // 8
        return [int.from_bytes(bytes(o)[i * n:(i + 1) * n], "big") for i in range(16)], list(s)

    sb = (ctypes.c_double * 64)()
    rc = lib.fm_soft_bits(ptr, w * 3, 3, pw, ph, sb)
    soft = list(sb) if rc == 0 else None
    tag = None
    if soft is not None:
        t = dctmark.FrameTag.from_bits((np.asarray(soft) > 0).astype(np.uint8))
        tag = None if t is None else [t.video_tag, t.frame_number]
    t64, contrast = tiles(64)
    ph256, ph256_mask = phash_mask()
    t64m, t64_masks = tile_masks()
    assert ph256 == phash(16) and t64m == t64          # the _mask exports hash the same
    return {
        "flat": lib.fm_is_flat(buf.ctypes.data_as(P), w * 3, 3, w, h) == 1,
        "bars": list(out4) if found == 1 else None,
        "phash256": phash(16), "phash64": phash(8), "phash256_mask": ph256_mask,
        "tiles": t64, "tiles16": tiles(16)[0], "contrast": contrast, "tiles_mask": t64_masks,
        "soft": soft, "tag": tag,
    }


@pytest.mark.parametrize("name", list(FRAMES))
def test_native_core_matches_python(native, name):
    assert_matches(name, REFS[name], _native_describe(native, FRAMES[name]))


@pytest.mark.parametrize("name", list(FRAMES))
def test_native_crop_strip_matches_python(native, name):
    P = ctypes.c_void_p
    rgb, ref = np.ascontiguousarray(FRAMES[name]), STRIPS[name]
    h, w = rgb.shape[:2]
    oh, ow = ref["strip"].shape
    out = np.zeros((oh, ow), np.uint8)
    assert native.fm_crop_strip(rgb.ctypes.data_as(P), w * 3, 3, w, h, ow, oh, out.ctypes.data_as(P)) == 0
    assert (out == ref["strip"]).all(), f"{name}: {(out != ref['strip']).sum()} strip pixels differ"
    for x, win in ref["windows"]:
        o = (ctypes.c_uint8 * 32)()
        g = out[:, x:]                         # a window is the strip's rows: pointer + stride
        assert native.fm_phash(g.ctypes.data_as(P), ow, 1, win.shape[1], oh, 16, o) == 0
        _same_bits(f"{name} x={x}", "window phash", segments.compute_phash(win),
                   int.from_bytes(bytes(o), "big"), 256, _phash_decided(win, 16))
    tall = ref["tall"]
    o = (ctypes.c_uint8 * 32)()
    assert native.fm_phash(tall.ctypes.data_as(P), tall.shape[1] * 3, 3, tall.shape[1], tall.shape[0], 16, o) == 0
    _same_bits(name, "tall phash", segments.compute_phash(tall), int.from_bytes(bytes(o), "big"), 256,
               _phash_decided(tall, 16))


def test_native_core_refuses_bad_frames(native):
    P = ctypes.c_void_p
    buf = np.zeros((10, 10, 3), np.uint8)
    out = (ctypes.c_uint8 * 32)()
    assert native.fm_phash(buf.ctypes.data_as(P), 30, 5, 10, 10, 16, out) == -1     # channels
    assert native.fm_phash(buf.ctypes.data_as(P), 20, 3, 10, 10, 16, out) == -1     # stride
    assert native.fm_phash(buf.ctypes.data_as(P), 30, 3, 10, 10, 12, out) == -1     # hash size
    sb = (ctypes.c_double * 64)()
    assert native.fm_soft_bits(buf.ctypes.data_as(P), 30, 3, 10, 10, sb) == -3      # < 512x288


# -- the WASM build and the JS modules, in node -------------------------------------------------

def _wasm_toolchain() -> tuple[str, str] | None:
    clang = os.environ.get("CLANG") or shutil.which("clang")
    ld = os.environ.get("WASM_LD") or shutil.which("wasm-ld")
    if ld is None:
        for cand in sorted(Path("/usr/bin").glob("wasm-ld-*")) + [Path("/opt/homebrew/opt/lld/bin/wasm-ld")]:
            if cand.exists():
                ld = str(cand)
    return (clang, ld) if clang and ld else None


@pytest.fixture(scope="module")
def wasm(tmp_path_factory) -> Path:
    """The WASM core built from the current source when a toolchain is here (CI), else the
    committed build if there is one."""
    tools = _wasm_toolchain()
    if tools is not None:
        out = tmp_path_factory.mktemp("wasm") / "verifier.wasm"
        env = {**os.environ, "CLANG": tools[0], "WASM_LD": tools[1]}
        subprocess.run(["bash", str(EXT / "wasm" / "build.sh"), str(out)], check=True, env=env)
        return out
    built = EXT / "lib" / "verifier.wasm"
    if built.exists():
        return built
    if os.environ.get("FRAMEMARK_REQUIRE_WASM"):        # CI: a missing toolchain is a failure
        pytest.fail("FRAMEMARK_REQUIRE_WASM is set but clang + wasm-ld were not found")
    pytest.skip("no WASM toolchain (clang + wasm-ld) and no built extension/lib/verifier.wasm")


def _signed_manifest(tiles: bool, hash_bits: int = 256, crops: bool = False,
                     audio: str = "unsigned") -> tuple[CreatorKey, dict]:
    key = CreatorKey.generate()
    rng = np.random.default_rng(7)
    n = 70
    phashes = [int(rng.integers(0, 2 ** 62)) << (hash_bits - 62) for _ in range(n)]
    tile_hashes = [[int(rng.integers(0, 2 ** 62)) for _ in range(16)] for _ in range(n)] if tiles else None
    # v4 (--crops): a 256-bit pHash and 16 tile hashes of the center crop window per frame.
    crop_hashes = [(int(rng.integers(0, 2 ** 62)) << 194, [int(rng.integers(0, 2 ** 62)) for _ in range(16)])
                   for _ in range(n)] if crops else None
    # v5: one 33-bit audio value per frame ("sound"), or signed as silent ("silent").
    values = {"unsigned": False, "silent": None,
              "sound": [int(rng.integers(0, 2 ** 33)) for _ in range(n)]}[audio]
    m = SegmentManifest.build(key, "example.com", "clip-é", phashes, hash_bits=hash_bits,
                              tile_hashes=tile_hashes, crop_hashes=crop_hashes,
                              source_size=(1920, 1080) if crops else None, audio=values)
    return key, m.to_dict()


def _cases() -> tuple[dict, dict]:
    """Inputs for the JS side, and what Python says about each."""
    manifests, expect_manifests = [], []
    for tiles, bits, crops, audio in ((True, 256, True, "unsigned"), (True, 256, False, "unsigned"),
                                      (False, 256, False, "unsigned"), (False, 64, False, "unsigned"),
                                      (True, 256, False, "sound"), (True, 256, True, "sound"),
                                      (True, 256, False, "silent")):
        _, d = _signed_manifest(tiles, bits, crops, audio)
        m = SegmentManifest.from_dict(d)
        manifests.append(d)
        expect_manifests.append({"parsed": True, "valid": True, "errors": [],
                                 "anchor": m.anchor_bytes().hex(), "videoTag": m.video_tag})
    _, base = _signed_manifest(True)
    tampers = []
    t = json.loads(json.dumps(base)); t["segments"][1]["phashes"][3] = "0" * 64; tampers.append(t)
    t = json.loads(json.dumps(base)); t["segments"][0]["tiles"][0] = "f" * 256; tampers.append(t)
    t = json.loads(json.dumps(base)); t["seal"]["total_frames"] -= 1; tampers.append(t)
    t = json.loads(json.dumps(base)); t["segments"] = t["segments"][:-1]; tampers.append(t)   # trimmed
    t = json.loads(json.dumps(base)); t["video_id"] = "other"; tampers.append(t)
    t = json.loads(json.dumps(base)); t["public_key_b64"] = CreatorKey.generate().public_key.to_base64()
    tampers.append(t)
    for t in tampers:
        check = SegmentManifest.from_dict(t).verify()
        assert not check.valid
        manifests.append(t)
        expect_manifests.append({"parsed": True, "valid": False, "errors": check.errors})
    # v4: the crop hashes and the crop geometry are signed too.
    _, v4 = _signed_manifest(True, crops=True)
    v4_tampers = []
    t = json.loads(json.dumps(v4)); t["segments"][1]["crop_phashes"][3] = "0" * 64; v4_tampers.append(t)
    t = json.loads(json.dumps(v4)); t["segments"][0]["crop_tiles"][0] = "f" * 256; v4_tampers.append(t)
    t = json.loads(json.dumps(v4)); t["crop"]["source"] = [2560, 1080]; v4_tampers.append(t)
    t = json.loads(json.dumps(v4)); t["segments"][0]["crop_phashes"].pop(); v4_tampers.append(t)
    t = json.loads(json.dumps(v4)); t["format"] = "framemark-segments/3"; v4_tampers.append(t)    # downgrade
    for t in v4_tampers:
        check = SegmentManifest.from_dict(t).verify()
        assert not check.valid
        manifests.append(t)
        expect_manifests.append({"parsed": True, "valid": False, "errors": check.errors})
    # v5: the sound, and whether there was any, are signed.
    _, v5 = _signed_manifest(True, audio="sound")
    _, v5s = _signed_manifest(True, audio="silent")
    v5_tampers = []
    t = json.loads(json.dumps(v5)); t["segments"][1]["audio"][3] = f"{int(t['segments'][1]['audio'][3], 16) ^ 1:09x}"
    v5_tampers.append(t)
    t = json.loads(json.dumps(v5)); t["audio"]["present"] = False; v5_tampers.append(t)      # relabeled silent
    t = json.loads(json.dumps(v5)); t["format"] = "framemark-segments/3"; v5_tampers.append(t)  # downgrade
    t = json.loads(json.dumps(v5)); t["segments"][0]["audio"].pop(); v5_tampers.append(t)
    t = json.loads(json.dumps(v5s)); t["audio"]["present"] = True
    t["segments"] = [dict(x, audio=["0" * 9] * len(x["phashes"])) for x in t["segments"]]; v5_tampers.append(t)
    for t in v5_tampers:
        check = SegmentManifest.from_dict(t).verify()
        assert not check.valid
        manifests.append(t)
        expect_manifests.append({"parsed": True, "valid": False, "errors": check.errors})
    for change in ({"version": 99}, {"present": "yes"}, None):
        bad = json.loads(json.dumps(v5))
        if change is None:
            del bad["audio"]
        else:
            bad["audio"].update(change)
        with pytest.raises((ValueError, KeyError)):
            SegmentManifest.from_dict(bad)
        manifests.append(bad)
        expect_manifests.append({"parsed": False})
    bad = json.loads(json.dumps(v5)); bad["segments"][0]["audio"][0] = "3" + "0" * 8     # 34 bits
    manifests.append(bad)
    expect_manifests.append({"parsed": False})
    for change in ({"aspect": [1, 1]}, {"inner_permille": 500}, {"source": [1080, 1920]},
                   {"source": [1280, 719]}, None):
        bad = json.loads(json.dumps(v4))
        if change is None:
            del bad["crop"]
        else:
            bad["crop"].update(change)
        with pytest.raises((ValueError, KeyError)):
            SegmentManifest.from_dict(bad)
        manifests.append(bad)
        expect_manifests.append({"parsed": False})
    bad = json.loads(json.dumps(v4)); bad["segments"][0]["crop_tiles"][0] = "ab"
    manifests.append(bad)
    expect_manifests.append({"parsed": False})
    bad = json.loads(json.dumps(base)); bad["format"] = "framemark-segments/9"
    manifests.append(bad)
    expect_manifests.append({"parsed": False})
    bad = json.loads(json.dumps(base)); bad["segments"][0]["tiles"][0] = "ab"
    manifests.append(bad)
    expect_manifests.append({"parsed": False})

    tree = MerkleTree()
    entries = [f"entry {i}".encode() for i in range(37)]
    for e in entries:
        tree.append(leaf_hash(e))
    b = lambda x: base64.b64encode(x).decode()     # noqa: E731
    inclusion, expect_inclusion = [], []
    for idx, size in ((0, 1), (0, 37), (5, 37), (36, 37), (16, 32), (31, 32), (12, 13)):
        p = {"entry": b(entries[idx]), "index": idx, "size": size,
             "proof": [b(x) for x in tree.inclusion_proof(idx, size)], "root": b(tree.root(size))}
        inclusion.append(p)
        expect_inclusion.append(True)
        wrong = dict(p, entry=b(b"forged"))
        inclusion.append(wrong)
        expect_inclusion.append(False)
        if p["proof"]:
            flipped = dict(p, proof=[b(bytes([base64.b64decode(p["proof"][0])[0] ^ 1])
                                         + base64.b64decode(p["proof"][0])[1:])] + p["proof"][1:])
            inclusion.append(flipped)
            expect_inclusion.append(False)
        inclusion.append(dict(p, index=size))       # out of range
        expect_inclusion.append(False)
    consistency, expect_consistency = [], []
    for first, second in ((1, 37), (16, 37), (17, 37), (32, 37), (36, 37), (37, 37), (0, 37), (8, 16)):
        p = {"first": first, "second": second,
             "proof": [b(x) for x in tree.consistency_proof(first, second)],
             "first_root": b(tree.root(first)), "second_root": b(tree.root(second))}
        consistency.append(p)
        expect_consistency.append(True)
        if p["proof"]:
            consistency.append(dict(p, proof=p["proof"][:-1]))
            expect_consistency.append(False)
            consistency.append(dict(p, first_root=b(tree.root(second))))
            expect_consistency.append(False)
    consistency.append({"first": 37, "second": 16, "proof": [], "first_root": b(tree.root(37)),
                        "second_root": b(tree.root(16))})
    expect_consistency.append(False)

    log_key, witness, other = CreatorKey.generate(), CreatorKey.generate(), CreatorKey.generate()
    cp = Checkpoint.create("registry.example", 37, tree.root(), log_key, timestamp=1_760_000_000)
    cp.add_signature(witness)
    pub = lambda k: k.public_key.to_base64()     # noqa: E731
    checkpoints = [
        {"checkpoint": cp.to_dict(), "log_key": pub(log_key)},
        {"checkpoint": cp.to_dict(), "log_key": pub(log_key), "origin": "registry.example"},
        {"checkpoint": cp.to_dict(), "log_key": pub(log_key), "origin": "elsewhere"},
        {"checkpoint": cp.to_dict(), "log_key": pub(other)},
        {"checkpoint": cp.to_dict(), "log_key": pub(log_key), "witness_keys": [pub(witness)], "min_witnesses": 1},
        {"checkpoint": cp.to_dict(), "log_key": pub(log_key), "witness_keys": [pub(log_key)], "min_witnesses": 1},
        {"checkpoint": dict(cp.to_dict(), tree_size=38), "log_key": pub(log_key)},
        # A junk signature listed first under the log's key id must not hide the real one.
        {"checkpoint": dict(cp.to_dict(), signatures=[{"key_id": key_id_for(pub(log_key)), "sig": b(bytes(64))}]
                            + cp.to_dict()["signatures"]), "log_key": pub(log_key)},
    ]
    expect_checkpoints = [True, True, False, False, True, False, False, True]

    canonical = [
        {"type": "register", "creator_id": "twitch:44322889", "prev": None, "supersedes": [],
         "note": "Café é \"quoted\" \n tab\t\u0001", "zeta": [1, True, None], "n": -12},
        {"b": {"\U0001f600": 1, "～": 2, "a": {"z": [], "y": {}}}},
    ]
    key_ids = [pub(log_key), pub(witness)]
    video_tags = [["example.com", "clip-é"], ["twitch:44322889", "v/1?x"], ["", ""]]
    cases = {
        "manifests": manifests, "inclusion": inclusion, "consistency": consistency,
        "checkpoints": checkpoints, "canonical": canonical, "key_ids": key_ids,
        "video_tags": video_tags,
        "sequences": {
            "portrait": ["black_854x480"] + ["apollo_1080x1920_bars"] * 10,
            "pillarbox": ["apollo_1280x720_pillarbox"] * 9,
            "plain": ["apollo_480p_a", "apollo_480p_b", "apollo_480p_c_unmarked", "apollo_480p_a"],
            "unstable": ["apollo_1080x1920_bars", "apollo_1280x720_pillarbox", "apollo_480p_a"],
        },
    }
    expect = {
        "manifests": expect_manifests, "proofs": expect_inclusion, "consistency": expect_consistency,
        "checkpoints": expect_checkpoints,
        "canon": [canonical_json(r).decode() for r in canonical],
        "keyIds": [key_id_for(k) for k in key_ids],
        "videoTags": [video_tag(c, v) for c, v in video_tags],
        "sequences": {name: _sequence(seq) for name, seq in cases["sequences"].items()},
    }
    return cases, expect


def _sequence(names: list[str]) -> list[dict]:
    cropper, acc, out = BarCropper(), TagAccumulator(), []
    for n in names:
        rgb = FRAMES[n]
        crop = cropper.crop if cropper.locked else cropper._observe(rgb)
        view = rgb if crop is None else crop.apply(rgb)
        x, y = (0, 0) if crop is None or view is rgb else (crop.left, crop.top)
        tag = acc.push_rgb(view) if view.shape[0] >= 288 and view.shape[1] >= 512 else None
        out.append({"x": x, "y": y, "width": view.shape[1], "height": view.shape[0],
                    "tag": None if tag is None else {"videoTag": tag.video_tag, "frameNumber": tag.frame_number}})
    return out


def _run_node(tmp_path: Path, wasm_path: str) -> tuple[dict, dict]:
    cases, expect = _cases()
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(cases))
    out = subprocess.run(["node", str(EXT / "tests" / "parity.mjs"), wasm_path, str(FIXTURE), str(path)],
                         capture_output=True, text=True, timeout=300)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout), expect


def _from_js(d: dict) -> dict:
    b = d["bars"]
    return {
        "flat": d["flat"],
        "bars": None if b is None else [b["top"], b["bottom"], b["left"], b["right"]],
        "phash256": int(d["phash256"], 16), "phash64": int(d["phash64"], 16),
        "tiles": [int(t, 16) for t in d["tiles"]], "tiles16": [int(t, 16) for t in d["tiles16"]],
        "phash256_mask": int(d["phash256_mask"], 16), "tiles_mask": [int(t, 16) for t in d["tiles_mask"]],
        "contrast": d["contrast"], "soft": d["soft"],
        "tag": None if d["tag"] is None else [d["tag"]["videoTag"], d["tag"]["frameNumber"]],
    }


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_js_crypto_matches_python(tmp_path):
    """Manifest signatures, proofs, checkpoints, canonical JSON: no WASM needed."""
    got, expect = _run_node(tmp_path, "-")
    for g, e in zip(got["manifests"], expect["manifests"], strict=True):
        assert {k: g.get(k) for k in e} == e
    assert got["proofs"] == expect["proofs"]
    assert got["consistency"] == expect["consistency"]
    assert got["checkpoints"] == expect["checkpoints"]
    assert got["canon"] == expect["canon"]
    assert got["keyIds"] == expect["keyIds"]
    assert got["videoTags"] == expect["videoTags"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_wasm_core_matches_python(wasm, tmp_path):
    got, expect = _run_node(tmp_path, str(wasm))
    for name, ref in REFS.items():
        assert_matches(name + " (rgb)", ref, _from_js(got["frames"][name]["rgb"]))
        assert_matches(name + " (rgba)", ref, _from_js(got["frames"][name]["rgba"]))
    assert got["sequences"] == expect["sequences"]
    for name, ref in STRIPS.items():
        g = got["strips"][name]
        assert g["width"] == ref["strip"].shape[1], name
        assert g["sha256"] == hashlib.sha256(ref["strip"].tobytes()).hexdigest(), f"{name}: strip differs"
        assert g["rgbaSame"], name
        assert [w["x"] for w in g["windows"]] == [x for x, _ in ref["windows"]], name
        for gw, (x, win) in zip(g["windows"], ref["windows"]):
            _same_bits(f"{name} x={x}", "window phash", segments.compute_phash(win), int(gw["phash"], 16),
                       256, _phash_decided(win, 16))
            for i, (want, t) in enumerate(zip(_tile_ints(win), gw["tiles"])):
                _same_bits(f"{name} x={x}", f"window tile {i}", want, int(t, 16), 64, _tiles_decided(win, 64)[i])
        tall = ref["tall"]
        assert g["tall"]["width"] == tall.shape[1], name
        _same_bits(name, "tall phash", segments.compute_phash(tall), int(g["tall"]["phash"], 16), 256,
                   _phash_decided(tall, 16))
        for i, (want, t) in enumerate(zip(_tile_ints(tall), g["tall"]["tiles"])):
            _same_bits(name, f"tall tile {i}", want, int(t, 16), 64, _tiles_decided(tall, 64)[i])


def test_committed_wasm_is_built_from_current_source():
    """A committed verifier.wasm must come from today's verifier.c and tables.h."""
    built = EXT / "lib" / "verifier.wasm"
    if not built.exists():
        pytest.skip("no committed build")
    digest = hashlib.sha256((EXT / "wasm" / "verifier.c").read_bytes()
                            + (EXT / "wasm" / "tables.h").read_bytes()).hexdigest()
    assert (EXT / "lib" / "verifier.wasm.source-sha256").read_text().strip() == digest
