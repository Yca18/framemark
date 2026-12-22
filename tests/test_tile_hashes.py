"""Tile hashes (segment manifest format v3, roadmap P8b(b)): overlays drawn over the edges of
a signed frame read as an amber partial match; an edit in the middle still fails; v1/v2 manifests
behave exactly as before."""

import hashlib
import shutil
import subprocess
from pathlib import Path

import cv2
import numpy as np
import pytest

from framemark.keys import CreatorKey
from framemark.segment_playback import SegmentPlayback
from framemark.segments import (
    CONTENT_MISMATCH, FORMAT, FORMAT_V3, OK, PARTIAL, SegmentManifest, SegmentStreamVerifier, _seal_payload,
    _segment_payload, compute_phash, compute_tile_hashes, tile_verdict,
)

SAMPLE = Path(__file__).resolve().parents[1] / "samples" / "apollo11_one_small_step.mp4"


def _natural(n: int, seed: int = 1, size=(180, 320)) -> list[np.ndarray]:
    """Smooth random pictures, a slow pan between frames (nearby frames look alike, as in video)."""
    rng = np.random.default_rng(seed)
    base = cv2.resize(rng.integers(0, 256, (30, 30 + n, 3), dtype=np.uint8).astype(np.float32),
                      (size[1] * (30 + n) // 30, size[0]), interpolation=cv2.INTER_CUBIC)
    step = size[1] // 30
    return [np.clip(base[:, i * step:i * step + size[1]], 0, 255).astype(np.uint8) for i in range(n)]


def caption(rgb: np.ndarray) -> np.ndarray:
    out = rgb.copy()
    h, w = out.shape[:2]
    out[int(h * 0.82):int(h * 0.97), int(w * 0.08):int(w * 0.92)] = 15
    out[int(h * 0.86):int(h * 0.90), int(w * 0.15):int(w * 0.8)] = 240
    return out


def buttons(rgb: np.ndarray) -> np.ndarray:
    out = rgb.copy()
    h, w = out.shape[:2]
    yy, xx = np.ogrid[:h, :w]
    for k in range(5):
        cy, cx, r = int(h * (0.3 + 0.13 * k)), int(w * 0.93), int(h * 0.045)
        out[(yy - cy) ** 2 + (xx - cx) ** 2 <= r * r] = 250
    return out


def center_swap(rgb: np.ndarray, other: np.ndarray) -> np.ndarray:
    out = rgb.copy()
    h, w = out.shape[:2]
    out[int(h * .35):int(h * .65), int(w * .38):int(w * .62)] = other[int(h * .35):int(h * .65),
                                                                       int(w * .38):int(w * .62)]
    return out


@pytest.fixture(scope="module")
def key():
    return CreatorKey.generate()


@pytest.fixture(scope="module")
def frames():
    return _natural(60)


def _build(key, frames, tiles=True):
    return SegmentManifest.build(
        key, "studio.example", "ep1", [compute_phash(f) for f in frames], fps=30, segment_frames=30,
        tile_hashes=[compute_tile_hashes(f) for f in frames] if tiles else None)


@pytest.fixture(scope="module")
def frames270():
    """Tall enough for the interior rule (INTERIOR_MIN_HEIGHT)."""
    return _natural(60, size=(270, 480))


@pytest.fixture(scope="module")
def v3(key, frames):
    return _build(key, frames)


# -- the rule ----------------------------------------------------------------

def test_rule_all_match_and_edge_bands():
    assert tile_verdict([True] * 16).partial
    bottom = [r < 3 for r in range(4) for _ in range(4)]
    assert tile_verdict(bottom).partial and tile_verdict(bottom).share == 0.75
    bottom_right = [r < 3 and c < 3 for r in range(4) for c in range(4)]   # caption + buttons
    assert tile_verdict(bottom_right).partial


def test_rule_rejects_middle_three_sides_and_too_few():
    middle = [not (r in (1, 2) and c == 1) for r in range(4) for c in range(4)]
    assert not tile_verdict(middle).partial
    one_middle = [i != 5 for i in range(16)]           # a single interior tile is enough to fail
    assert not tile_verdict(one_middle).partial
    three_sides = [not (r == 0 or r == 3 or c == 3) or (r, c) == (0, 0) for r in range(4) for c in range(4)]
    assert not tile_verdict(three_sides).partial
    left_right_and_bottom = [not (c in (0, 3) or r == 3) for r in range(4) for c in range(4)]
    assert not tile_verdict(left_right_and_bottom).partial


# -- format v3 ---------------------------------------------------------------

def test_v3_roundtrip_and_verify(v3, key):
    assert v3.format == FORMAT_V3 and v3.has_tiles
    assert v3.verify(key.public_key).valid
    again = SegmentManifest.from_compact(v3.to_compact())
    assert again.verify(key.public_key).valid
    assert again.all_tiles() == v3.all_tiles()
    assert again.anchor_bytes() == v3.anchor_bytes()


def test_v3_tile_hashes_are_signed(v3, key):
    d = v3.to_dict()
    row = d["segments"][1]["tiles"][4]
    d["segments"][1]["tiles"][4] = ("0" if row[0] != "0" else "1") + row[1:]
    assert not SegmentManifest.from_dict(d).verify(key.public_key).valid


def test_v3_cannot_be_relabelled_as_v2(v3, key):
    d = v3.to_dict()
    d["format"] = FORMAT
    assert not SegmentManifest.from_dict(d).verify(key.public_key).valid


def test_v3_manifest_size_stays_small(v3, frames):
    """Kept small enough for MP4 metadata and the registry (docs/verification-markers.md)."""
    per_frame = len(v3.to_compact()) / len(frames)
    assert per_frame < 200


# -- verification ------------------------------------------------------------

def test_clean_frames_still_ok(v3, frames):
    sv = SegmentStreamVerifier(v3)
    assert [sv.check(f).status for f in frames] == [OK] * len(frames)


@pytest.mark.parametrize("draw", [caption, buttons, lambda f: buttons(caption(f))],
                         ids=["caption", "buttons", "caption+buttons"])
def test_edge_overlay_is_amber_partial(v3, frames, draw):
    sv = SegmentStreamVerifier(v3)
    checks = [sv.check(draw(f)) for f in frames]
    # Small icons can leave the full-frame pHash within threshold (OK, as before); every other
    # frame must be PARTIAL, never a failure, and PARTIAL is never valid.
    assert {c.status for c in checks} <= {OK, PARTIAL}, {c.status for c in checks}
    partial = [c for c in checks if c.partial]
    assert len(partial) >= 0.8 * len(checks)
    assert all(not c.valid and 0.5 <= c.tile_share <= 1 for c in partial)
    assert [c.frame_number for c in checks] == list(range(len(frames)))
    assert sv.partials == len(partial) and sv.failures == 0


def test_central_edit_fails(key, frames270):
    """Tiles never upgrade a central edit, and since roadmap #16 a v3 frame whose full pHash passes
    must also match its interior tiles: no edited frame is OK.  A v2 manifest is unchanged."""
    frames = frames270
    edited = [center_swap(f, frames[(i + 30) % 60][::-1, ::-1]) for i, f in enumerate(frames)]
    sv3 = SegmentStreamVerifier(_build(key, frames))
    sv2 = SegmentStreamVerifier(_build(key, frames, tiles=False))
    got3 = [sv3.check(f) for f in edited]
    got2 = [sv2.check(f).status for f in edited]
    assert PARTIAL not in {c.status for c in got3}
    assert OK not in {c.status for c in got3}
    assert sv3.failures == len(frames)
    assert got2.count(OK) < len(frames) // 4


def small_swap(rgb: np.ndarray, other: np.ndarray) -> np.ndarray:
    """A face-sized edit: the center 20 % x 20 % replaced (roadmap #16)."""
    out = rgb.copy()
    h, w = out.shape[:2]
    y0, y1, x0, x1 = int(h * .4), int(h * .6), int(w * .4), int(w * .6)
    out[y0:y1, x0:x1] = other[y0:y1, x0:x1]
    return out


@pytest.fixture(scope="module")
def apollo():
    if not SAMPLE.exists():
        pytest.skip("needs the Apollo sample")
    return [cv2.resize(f, (640, 360), interpolation=cv2.INTER_AREA) for f in _read(SAMPLE)[:60]]


@pytest.mark.parametrize("tiles", [True, False], ids=["v3", "v2"])
def test_face_sized_central_swap(key, apollo, tiles):
    """roadmap #16: the full pHash alone passes nearly every 20 % central swap on real
    footage.  v3 must fail them as a content mismatch (red), never OK or amber; v2 has no tiles
    and is unchanged (the full-pHash result)."""
    edited = [small_swap(f, apollo[(i + 30) % 60][::-1, ::-1]) for i, f in enumerate(apollo)]
    sv = SegmentStreamVerifier(_build(key, apollo, tiles=tiles))
    got = [sv.check(f) for f in edited]
    oks = sum(c.valid for c in got)
    if not tiles:
        assert oks >= 0.8 * len(got) and all(c.method != "tiles" for c in got)
        return
    assert oks == 0 and not any(c.partial for c in got), [c.status for c in got]
    mism = [c for c in got if c.status == CONTENT_MISMATCH]
    assert len(mism) >= 0.8 * len(got) and all(c.method == "tiles" for c in mism)
    assert sv.failures == len(got)
    pb = SegmentPlayback(_build(key, apollo))
    sf = pb.check_rgb(edited[0])
    assert sf.invalid and not sf.unread and not sf.partial


def _black_tile(rgb: np.ndarray, r: int = 2, c: int = 2) -> np.ndarray:
    out = rgb.copy()
    h, w = out.shape[:2]
    my, mx = h // 40, w // 40      # a little past the tile, so resampling sees one flat color
    out[h * r // 4 - my:h * (r + 1) // 4 + my, w * c // 4 - mx:w * (c + 1) // 4 + mx] = 0
    return out


@pytest.mark.parametrize("flat", [True, False], ids=["flat-tile", "textured-tile"])
def test_flat_interior_tile_is_not_compared(key, frames270, flat):
    """A flat (one-color) tile has no structure: its pHash bits are float rounding noise and
    differ between machines and encoders (CI's x86 libx264 vs. macOS), so the interior check
    skips tiles that are flat in the frame being verified.  A textured tile is still compared.
    Simulated by signing a tile hash with every bit flipped for tile 10 (row 2, col 2)."""
    frames = frames270
    shown = [_black_tile(f) for f in frames] if flat else frames
    tiles = [compute_tile_hashes(f) for f in shown]
    for t in tiles:
        t[10] ^= (1 << 64) - 1
    m = SegmentManifest.build(key, "studio.example", "ep1", [compute_phash(f) for f in shown],
                              fps=30, segment_frames=30, tile_hashes=tiles)
    sv = SegmentStreamVerifier(m)
    got = {sv.check(f).status for f in shown}
    assert got == ({OK} if flat else {CONTENT_MISMATCH}), got


def test_interior_rule_needs_240_rows(key, apollo):
    """Below INTERIOR_MIN_HEIGHT rows the tiles are too small to be stable across encoders
    (x86 libx264 drifted 16-20 bits at 180 rows and below, as much as a swap), so a frame that
    small gets the full-pHash result, as v2 does.  At 240 rows the rule applies."""
    from framemark.segments import INTERIOR_MIN_HEIGHT
    assert INTERIOR_MIN_HEIGHT == 240
    edited = [small_swap(f, apollo[(i + 30) % 60][::-1, ::-1]) for i, f in enumerate(apollo)]
    m = _build(key, apollo)
    for size, expect_caught in [((426, 240), True), ((320, 180), False)]:
        sv = SegmentStreamVerifier(m)
        got = [sv.check(cv2.resize(f, size, interpolation=cv2.INTER_AREA)) for f in edited]
        tiles_used = any(c.method == "tiles" for c in got)
        assert tiles_used == expect_caught, (size, [c.status for c in got])


def test_old_formats_ignore_interior_rule(key, frames):
    """v1/v2 manifests have no tiles: the 20 % swap gives exactly the full-pHash result."""
    edited = [small_swap(f, frames[(i + 30) % 60][::-1, ::-1]) for i, f in enumerate(frames)]
    for bits in (64, 256):
        m = SegmentManifest.build(key, "s", "e", [compute_phash(f, bits) for f in frames],
                                  fps=30, segment_frames=30, hash_bits=bits)
        sv = SegmentStreamVerifier(m)
        got = [sv.check(f) for f in edited]
        assert all(c.method != "tiles" for c in got)
        # The full pHash alone still passes some of these frames: no interior rule applied.
        assert any(c.status == OK for c in got)


def test_caption_on_another_video_does_not_match(v3):
    other = _natural(20, seed=99)
    sv = SegmentStreamVerifier(v3)
    assert not any(sv.check(caption(f)).status in (OK, PARTIAL) for f in other)


def test_playback_reports_partial_amber(v3, frames):
    pb = SegmentPlayback(v3)
    sf = pb.check_rgb(caption(frames[0]))
    assert sf.partial and not sf.invalid and not sf.unread
    assert "drawn over" in sf.detail and "%" in sf.detail


# -- old formats -------------------------------------------------------------

def test_v2_manifest_unchanged_no_partial(key, frames):
    """A manifest without tiles gives exactly the pre-v3 results: an overlay fails."""
    m = _build(key, frames, tiles=False)
    assert m.format == FORMAT and "tile_grid" not in m.to_dict()
    assert all("tiles" not in s for s in m.to_dict()["segments"])
    sv = SegmentStreamVerifier(m)
    checks = [sv.check(caption(f)) for f in frames]
    assert not any(c.status in (OK, PARTIAL) for c in checks)
    assert all(c.tile_share is None for c in checks)


def test_v1_v2_signed_bytes_unchanged():
    """Golden hashes of the v2 segment and seal pre-images, computed before format v3 existed."""
    p = _segment_payload("studio.example", "ep1", 3, 90, [(1 << 255) | i for i in range(30)], bytes(range(16)))
    q = _seal_payload("studio.example", "ep1", 95, 4, bytes(range(16)))
    assert hashlib.sha256(p).hexdigest() == "c28a965845a85f8d01680ebe71b7f8b5622086c1d69d2e2712ce2237aa2b02ee"
    assert hashlib.sha256(q).hexdigest() == "2ed15f4aca18e614544476cab843546d24c2e5ec30265e1e1f624e72197806e4"


# -- real codec --------------------------------------------------------------

def _read(path):
    cap, out = cv2.VideoCapture(str(path)), []
    while True:
        ok, bgr = cap.read()
        if not ok:
            return out
        out.append(np.ascontiguousarray(bgr[:, :, ::-1]))


def _encode(frames, path, crf, scale=None):
    h, w = frames[0].shape[:2]
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}",
           "-r", "30", "-i", "pipe:0"] + (["-vf", f"scale={scale}"] if scale else []) + [
           "-c:v", "libx264", "-crf", str(crf), "-pix_fmt", "yuv420p", str(path)]
    subprocess.run(cmd, input=b"".join(np.ascontiguousarray(f).tobytes() for f in frames), check=True)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
@pytest.mark.skipif(not SAMPLE.exists(), reason="needs the Apollo sample")
def test_real_codec_caption_partial_and_center_edit_fails(key, tmp_path):
    src = _read(SAMPLE)[:60]
    src = [cv2.resize(f, (640, 360), interpolation=cv2.INTER_AREA) for f in src]
    _encode(src, tmp_path / "signed.mp4", 18)
    signed = _read(tmp_path / "signed.mp4")
    m = _build(key, signed)
    _encode([buttons(caption(f)) for f in signed], tmp_path / "ov.mp4", 28, "480:270")
    sv = SegmentStreamVerifier(m)
    checks = [sv.check(f) for f in _read(tmp_path / "ov.mp4")]
    assert sum(c.status == PARTIAL for c in checks) >= 0.9 * len(checks)
    assert not any(c.status == OK for c in checks)
    rev = signed[::-1]
    _encode([center_swap(f, rev[i]) for i, f in enumerate(signed)], tmp_path / "sw.mp4", 28, "480:270")
    sv = SegmentStreamVerifier(m)
    assert not any(sv.check(f).status == PARTIAL for f in _read(tmp_path / "sw.mp4"))


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
@pytest.mark.skipif(not SAMPLE.exists(), reason="needs the Apollo sample")
def test_real_codec_interior_rule(key, tmp_path):
    """Apollo sample through libx264: honest re-encodes, a downscale and a pillarboxed copy stay
    OK; a caption stays OK/amber; a 20 % central swap fails on most frames."""
    src = [cv2.resize(f, (640, 360), interpolation=cv2.INTER_AREA) for f in _read(SAMPLE)[:60]]
    _encode(src, tmp_path / "signed.mp4", 18)
    signed = _read(tmp_path / "signed.mp4")
    m = _build(key, signed)

    def statuses(frames):
        sv = SegmentStreamVerifier(m)
        return [sv.check(f).status for f in frames]

    for name, crf, scale, draw in [("crf23", 23, None, None), ("crf28", 28, None, None),
                                   ("360x202", 23, "360:202", None), ("caption", 23, "480:270", caption)]:
        _encode([draw(f) if draw else f for f in signed], tmp_path / f"{name}.mp4", crf, scale)
        got = statuses(_read(tmp_path / f"{name}.mp4"))
        assert set(got) <= {OK, PARTIAL}, (name, got)
    _encode(signed, tmp_path / "pb.mp4", 23, "202:114,pad=202:360:0:123:black")
    got = statuses(_read(tmp_path / "pb.mp4"))
    assert set(got) <= {OK}, got
    rev = signed[::-1]
    _encode([small_swap(f, rev[i][::-1, ::-1]) for i, f in enumerate(signed)], tmp_path / "sw.mp4", 23)
    got = statuses(_read(tmp_path / "sw.mp4"))
    assert got.count(OK) <= 0.2 * len(got) and PARTIAL not in got, got


# -- displays: amber, never green --------------------------------------------

def test_hud_partial_is_amber_not_green():
    from framemark import hud
    s = hud.Status.from_counts(checked=30, invalid=0, unread=0, creator="studio.example", partial=3)
    assert s.state == "overlaid" and "drawn over" in s.text()
    assert hud._COLORS["overlaid"] != hud._COLORS["verified"]
    assert hud._COLORS["overlaid"] == hud._COLORS["warning"]
    assert hud.Status.from_counts(checked=30, invalid=1, unread=0, creator="x", partial=3).state == "invalid"


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_cli_sign_writes_v3_and_verify_reports_overlay_amber(tmp_path):
    import click.testing
    from framemark.cli import cli
    src = tmp_path / "in.mp4"
    _encode(_natural(40, size=(360, 640)), src, 18)
    k = CreatorKey.generate()
    k.save(tmp_path / "k.pem")
    k.public_key.save(tmp_path / "k.pub.pem")
    out = tmp_path / "signed.mp4"
    runner = click.testing.CliRunner()
    r = runner.invoke(cli, ["sign", str(src), "-k", str(tmp_path / "k.pem"), "--creator-id", "studio.example",
                            "-o", str(out), "--style", "phash"])
    assert r.exit_code == 0, r.output
    m = SegmentManifest.load(out.with_suffix(".segments.json"))
    assert m.has_tiles and not m.has_crops      # format 5: v3's picture, and the sound (silent here)
    r = runner.invoke(cli, ["verify", str(out), "--key", str(tmp_path / "k.pub.pem")])
    assert r.exit_code == 0 and "PASS" in r.output, r.output

    ov = tmp_path / "overlaid.mp4"
    _encode([caption(f) for f in _read(out)], ov, 23)
    ov.with_suffix(".segments.json").write_text(out.with_suffix(".segments.json").read_text())
    r = runner.invoke(cli, ["verify", str(ov), "--key", str(tmp_path / "k.pub.pem")])
    assert r.exit_code == 3, r.output
    assert "PARTLY UNVERIFIED" in r.output and "drawn" in r.output and "PASS" not in r.output
