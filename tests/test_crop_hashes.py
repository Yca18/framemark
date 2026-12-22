"""Vertical and square re-cuts of a landscape video (roadmap #24, manifest format 4).

A landscape video re-posted as a 9:16 (or 1:1) crop fails every frame against the full-frame
pHash. Format 4 also signs, per frame, the pHash and tile hashes of a narrow inner window: the
middle ``CROP_INNER`` of the center 9:16 crop, full height. A verifier slides that window across
a frame narrower than the signed one, so any full-height crop that contains the window verifies,
reported as CROPPED (amber "a crop of <creator>'s video"), never as a pass. Measurements:
``scripts/bench_crops.py``, ``docs/bench/crops.md``.
"""

import shutil
import subprocess

import click.testing
import numpy as np
import pytest

from framemark import segments as sg
from framemark.cli import cli
from framemark.keys import CreatorKey
from framemark.sdk import CROPPED_FRAMES_REASON, KeyStore, VerifyStatus, VideoVerifier
from framemark.segment_playback import check_segment_video
from framemark.segment_sign import sign_segment_video
from framemark.segments import CROPPED, OK, SegmentManifest, compute_crop_hashes, compute_phash, compute_tile_hashes
from tests.test_registry import CID
from tests.test_tile_hashes import SAMPLE, _encode, _natural, _read

ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None or not SAMPLE.exists(),
                            reason="needs ffmpeg and the Apollo sample")
N = 40
HD = (720, 1280)          # crops are signed only from frames at least 720 px tall


@pytest.fixture(scope="module")
def key():
    return CreatorKey.generate()


def _build(key, frames, crops=True):
    h, w = frames[0].shape[:2]
    return SegmentManifest.build(
        key, CID, "ep1", [compute_phash(f) for f in frames], fps=30, segment_frames=30,
        tile_hashes=[compute_tile_hashes(f) for f in frames],
        crop_hashes=[compute_crop_hashes(f) for f in frames] if crops else None,
        source_size=(w, h) if crops else None)


def _crop(frames, aspect=(9, 16), offset=0.0):
    h, w = frames[0].shape[:2]
    cw = int(h * aspect[0] / aspect[1]) // 2 * 2
    x = max(0, min(w - cw, int(round((w - cw) / 2 + offset * w)))) // 2 * 2
    return [np.ascontiguousarray(f[:, x:x + cw]) for f in frames]


# -- the manifest -----------------------------------------------------------------------------

def test_v4_manifest_round_trips_and_verifies(key):
    frames = _natural(N, size=HD)
    m = _build(key, frames)
    assert m.format == sg.FORMAT_V4 and m.has_crops and m.has_tiles
    assert (m.source_width, m.source_height) == (1280, 720)
    back = SegmentManifest.from_dict(m.to_dict())
    assert back.verify().valid
    assert back.all_crop_phashes() == m.all_crop_phashes()
    assert SegmentManifest.from_compact(m.to_compact()).verify().valid


def test_crop_hashes_are_signed(key):
    m = _build(key, _natural(N, size=HD))
    d = m.to_dict()
    row = d["segments"][0]["crop_phashes"][3]
    d["segments"][0]["crop_phashes"][3] = ("0" if row[0] != "0" else "1") + row[1:]
    assert not SegmentManifest.from_dict(d).verify().valid
    d = m.to_dict()
    d["crop"]["source"] = [1440, 720]
    assert not SegmentManifest.from_dict(d).verify().valid


def test_v4_signature_never_verifies_as_v3(key):
    """Each format has its own domain tag: stripping the crop hashes doesn't leave a valid v3."""
    d = _build(key, _natural(N, size=HD)).to_dict()
    d["format"] = sg.FORMAT_V3
    for seg in d["segments"]:
        seg.pop("crop_phashes"), seg.pop("crop_tiles")
    d.pop("crop")
    assert not SegmentManifest.from_dict(d).verify().valid


def test_v3_unchanged_and_anchor_bytes_cover_crops(key):
    frames = _natural(N, size=HD)
    v3, v4 = _build(key, frames, crops=False), _build(key, frames)
    assert v3.format == sg.FORMAT_V3 and not v3.has_crops
    assert SegmentManifest.from_dict(v3.to_dict()).verify().valid
    assert v3.anchor_bytes() != v4.anchor_bytes()


def test_build_refuses_crops_for_portrait_or_mismatched_input(key):
    for size in [(1280, 720), (360, 640)]:     # portrait (nothing narrower), or too small
        with pytest.raises(ValueError):
            _build(key, _natural(4, size=size))
    land = _natural(N, size=HD)
    with pytest.raises(ValueError):
        SegmentManifest.build(key, CID, "ep1", [compute_phash(f) for f in land],
                              tile_hashes=[compute_tile_hashes(f) for f in land],
                              crop_hashes=[compute_crop_hashes(f) for f in land[:-1]], source_size=(1280, 720))
    with pytest.raises(ValueError):          # crops without tiles
        SegmentManifest.build(key, CID, "ep1", [compute_phash(f) for f in land],
                              crop_hashes=[compute_crop_hashes(f) for f in land], source_size=(1280, 720))


def test_signs_crops_only_for_frames_wide_enough():
    assert sg.signs_crops(1280, 720) and sg.signs_crops(1080, 1080) and sg.signs_crops(1080, 1350)
    assert not sg.signs_crops(720, 1280) and not sg.signs_crops(640, 360)


# -- verifying crops ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def signed(tmp_path_factory, key):
    """40 frames of the Apollo sample (1280x720) as signed (CRF 18), their v4 and v3 manifests,
    and the decoded frames."""
    d = tmp_path_factory.mktemp("crops")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", "10", "-i", str(SAMPLE), "-frames:v", str(N),
                    "-vf", "scale=1280:720", "-an", "-c:v", "libx264", "-crf", "18", str(d / "signed.mp4")],
                   check=True)
    frames = _read(d / "signed.mp4")
    v4, v3 = _build(key, frames), _build(key, frames, crops=False)
    v4.save(d / "v4.segments.json")
    v3.save(d / "v3.segments.json")
    return d, frames, v4, v3


def _rendition(d, frames, name):
    path = d / f"{name}.mp4"
    _encode(_crop(frames), path, 26)
    return path


@ffmpeg
@pytest.mark.parametrize("aspect,offset", [((9, 16), 0.0), ((9, 16), 0.03), ((1, 1), 0.0), ((1, 1), 0.12)])
def test_crop_rendition_is_cropped_never_ok(signed, aspect, offset):
    d, frames, v4, _ = signed
    path = d / f"crop-{aspect[0]}x{aspect[1]}-{offset}.mp4"
    _encode(_crop(frames, aspect, offset), path, 26)
    res = check_segment_video(path, v4)
    assert res.counts.get(CROPPED, 0) == N, res.counts
    assert res.counts.get(OK, 0) == 0
    assert res.intact and res.cropped_frames == N


@ffmpeg
@pytest.mark.parametrize("scale", ["1080:1920", "360:640"])
def test_rescaled_vertical_crop_is_cropped(signed, scale):
    d, frames, v4, _ = signed
    path = d / f"crop-{scale.replace(':', 'x')}.mp4"
    _encode(_crop(frames), path, 26, scale=scale)
    assert check_segment_video(path, v4).counts.get(CROPPED, 0) == N


@ffmpeg
def test_crop_against_v3_manifest_still_fails(signed):
    d, frames, _, v3 = signed
    path = d / "crop-v3.mp4"
    _encode(_crop(frames), path, 26)
    res = check_segment_video(path, v3)
    assert not res.intact and res.counts.get(CROPPED, 0) == 0


@ffmpeg
def test_crop_too_far_off_centre_fails(signed):
    """The window must be inside the crop: a 9:16 crop 20 % off center misses it."""
    d, frames, v4, _ = signed
    path = d / "crop-far.mp4"
    _encode(_crop(frames, offset=0.2), path, 26)
    assert check_segment_video(path, v4).counts.get(CROPPED, 0) == 0


@ffmpeg
def test_captioned_vertical_crop_is_cropped(signed):
    """A caption bar over the bottom of the crop moves the window's pHash far out of reach, but
    it covers only edge tiles: the tile fallback still finds every frame."""
    d, frames, v4, _ = signed
    captioned = []
    for f in _crop(frames):
        f = f.copy()
        h, w = f.shape[:2]
        f[int(h * 0.80):int(h * 0.92), int(w * 0.06):int(w * 0.94)] = 20
        f[int(h * 0.83):int(h * 0.86), int(w * 0.12):int(w * 0.8)] = 235
        captioned.append(f)
    path = d / "crop-caption.mp4"
    _encode(captioned, path, 26)
    res = check_segment_video(path, v4)
    assert res.counts.get(CROPPED, 0) == N and res.intact, res.counts


@ffmpeg
def test_face_sized_swap_inside_the_crop_fails(signed):
    d, frames, v4, _ = signed
    crops = _crop(frames)
    other = _natural(N, seed=9, size=HD)
    edited = []
    for f, o in zip(crops, other):
        f = f.copy()
        h, w = f.shape[:2]
        f[int(h * 0.4):int(h * 0.6), int(w * 0.35):int(w * 0.65)] = o[int(h * 0.4):int(h * 0.6), 100:100 + int(w * 0.65) - int(w * 0.35)]
        edited.append(f)
    path = d / "crop-swap.mp4"
    _encode(edited, path, 26)
    res = check_segment_video(path, v4)
    assert res.counts.get(CROPPED, 0) == 0 and not res.intact


@ffmpeg
def test_unrelated_crop_fails(signed):
    d, _, v4, _ = signed
    path = d / "unrelated.mp4"
    _encode(_crop(_natural(N, seed=5, size=HD)), path, 26)
    res = check_segment_video(path, v4)
    assert res.counts.get(CROPPED, 0) == 0 and not res.intact


@ffmpeg
def test_same_shape_copy_with_edited_edges_is_never_cropped(signed):
    """Only frames narrower than the signed one take the crop path: a full-width copy whose
    sides were replaced keeps the center intact, and must still fail, not pass as a "crop"."""
    d, frames, v4, _ = signed
    other = _natural(N, seed=7, size=HD)
    edited = []
    for f, o in zip(frames, other):
        f = f.copy()
        f[:, :200], f[:, -200:] = o[:, :200], o[:, -200:]
        edited.append(f)
    path = d / "edges.mp4"
    _encode(edited, path, 26)
    res = check_segment_video(path, v4)
    assert res.counts.get(CROPPED, 0) == 0 and res.cropped_frames == 0
    assert res.counts.get(OK, 0) < N


@ffmpeg
def test_full_frame_copy_still_passes_with_v4(signed):
    d, frames, v4, _ = signed
    path = d / "full.mp4"
    _encode(frames, path, 26)
    res = check_segment_video(path, v4)
    assert res.counts.get(OK, 0) == N and res.cropped_frames == 0


# -- what callers see -------------------------------------------------------------------------

@ffmpeg
def test_sdk_reports_a_crop_as_unverified_cropped(signed, key):
    d, frames, _, _ = signed
    path = _rendition(d, frames, "sdk-crop")
    r = VideoVerifier(KeyStore.from_dict({CID: key.public_key.to_base64()})).verify_segment_video(
        path, d / "v4.segments.json")
    assert r.status == VerifyStatus.UNVERIFIED and not r.valid
    assert r.reason == CROPPED_FRAMES_REASON and r.cropped and r.cropped_frames == N
    assert "crop" in r.message


@ffmpeg
def test_sdk_wrong_key_fails_before_crops(signed):
    d, frames, _, _ = signed
    path = _rendition(d, frames, "sdk-crop-wrong-key")
    r = VideoVerifier(KeyStore.from_dict({CID: CreatorKey.generate().public_key.to_base64()})
                      ).verify_segment_video(path, d / "v4.segments.json")
    assert r.status == VerifyStatus.INVALID and r.cropped_frames == 0


@ffmpeg
def test_sign_with_crops_writes_v4_and_cli_says_cropped(tmp_path, key):
    src = tmp_path / "in.mp4"
    _encode(_natural(N, size=HD), src, 18)
    priv, pub = tmp_path / "k.pem", tmp_path / "k.pub.pem"
    key.save(priv)
    key.public_key.save(pub)
    out = tmp_path / "signed.mp4"
    runner = click.testing.CliRunner()
    r = runner.invoke(cli, ["sign", str(src), "-k", str(priv), "--creator-id", "studio.example",
                            "-o", str(out), "--style", "edgestrip", "--crops", "--no-anchor",
                            "--no-publish", "--no-c2pa", "--registry", "off"])
    assert r.exit_code == 0, r.output
    m = SegmentManifest.load(out.with_suffix(".segments.json"))
    assert m.format == sg.FORMAT_V5 and m.has_crops      # v4's picture, and the sound
    crop = tmp_path / "crop.mp4"
    _encode(_crop(_read(out)), crop, 26)
    r = runner.invoke(cli, ["verify", str(crop), "-s", str(out.with_suffix(".segments.json")),
                            "--key", str(pub)])
    assert r.exit_code == 3, r.output
    assert "CROPPED" in r.output


@ffmpeg
def test_crops_are_on_by_default_where_the_source_allows(tmp_path, key):
    src = tmp_path / "in.mp4"
    _encode(_natural(20, size=HD), src, 18)
    sign = lambda path, w, h, **kw: sign_segment_video(path, None, key, CID, "ep1", "phash", width=w,
                                                        height=h, fps=30, has_audio=False, audio=False, **kw)
    assert sign(src, 1280, 720, crops=False).format == sg.FORMAT_V3
    m = sign(src, 1280, 720)
    assert m.format == sg.FORMAT_V4 and len(m.all_crop_phashes()) == 20
    small = tmp_path / "small.mp4"
    _encode(_natural(10, size=(360, 640)), small, 18)
    assert sign(small, 640, 360).format == sg.FORMAT_V3        # too small: v3, no error
    with pytest.raises(ValueError):
        sign(small, 640, 360, crops=True)
    pooled = sign_segment_video(src, None, key, CID, "ep1", "phash", width=1280, height=720, fps=30,
                                has_audio=False, crops=True, workers=2)
    assert pooled.all_crop_phashes() == m.all_crop_phashes() and pooled.all_crop_tiles() == m.all_crop_tiles()


def test_hud_cropped_is_amber_never_green():
    from framemark import hud
    s = hud.Status.from_counts(checked=30, invalid=0, unread=0, creator="studio.example", cropped=30, partial=2)
    assert s.state == "cropped" and "cropped" in s.text() and "studio.example" in s.text()
    assert hud._COLORS["cropped"] == hud._COLORS["warning"] != hud._COLORS["verified"]
    # Anything worse still wins: an invalid frame is red; an unchecked signer is never "Signed by".
    assert hud.Status.from_counts(checked=30, invalid=1, unread=0, creator="x", cropped=29).state == "invalid"
    assert hud.Status.from_counts(checked=30, invalid=0, unread=0, creator="x", cropped=30,
                                  identity_severity="unchecked").state == "unchecked"
    assert hud.Status.from_counts(checked=30, invalid=0, unread=0, creator="x", partial=3,
                                  identity_severity="unchecked").state == "unchecked"
