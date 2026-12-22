"""Signing the sound (manifest format 5, roadmap #30, docs/design-30-audio.md).

The audio hashes are perceptual, like the picture's: platforms re-encode every soundtrack, so
honest copies (AAC, Opus, MP3, loudness normalization) must match, and edits that change what
is said must not. The clip is the repo's Apollo 11 sample (NASA, public domain), a real
recording with radio noise. scripts/bench_audio.py measures the same settings on more clips.
"""

from __future__ import annotations

import json
import random
import shutil
import subprocess
from pathlib import Path

import click.testing
import numpy as np
import pytest

from framemark import audio as A
from framemark.keys import CreatorKey
from framemark.segments import FORMAT_V3, FORMAT_V5, SegmentManifest

ROOT = Path(__file__).resolve().parent.parent
SAMPLE = ROOT / "samples" / "apollo11_one_small_step.mp4"
HAS_FFMPEG = shutil.which("ffmpeg") is not None
FPS = 30.0
needs_ffmpeg = pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")


def _ff(*args: str) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


def _wav(x: np.ndarray, path: Path) -> Path:
    pcm = (np.clip(x, -1, 1) * 32767).astype("<i2").tobytes()
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "s16le", "-ar", str(A.FS),
                    "-ac", "1", "-i", "-", str(path)], input=pcm, check=True)
    return path


@pytest.fixture(scope="module")
def signed():
    x = A.decode(SAMPLE)
    n = int(len(x) / A.FS * FPS)
    return x, A.frame_values(x, FPS, n)


# -- the hash ------------------------------------------------------------------

@needs_ffmpeg
def test_one_33_bit_value_per_frame_and_quiet_frames_are_marked(signed):
    x, values = signed
    assert len(values) == int(len(x) / A.FS * FPS) and all(0 <= v >> 33 == 0 for v in values)
    quiet = sum(v >> 32 for v in values)
    assert 0 < quiet < len(values) / 2          # the pauses between words, not the speech
    assert A.frame_values(x, FPS, len(values)) == values                  # deterministic


@needs_ffmpeg
@pytest.mark.parametrize("args", [
    ["-c:a", "aac", "-b:a", "64k"],
    ["-c:a", "libopus", "-b:a", "32k"],
    ["-c:a", "libmp3lame", "-b:a", "96k"],
    ["-af", "loudnorm=I=-14", "-c:a", "aac", "-b:a", "128k"],
    ["-af", "volume=-6dB", "-c:a", "aac", "-b:a", "128k"],
], ids=["aac64", "opus32", "mp3_96", "loudnorm", "gain-6dB"])
def test_honest_re_encodes_match(tmp_path, signed, args):
    _, values = signed
    ext = ".ogg" if "libopus" in args else ".mp3" if "libmp3lame" in args else ".m4a"
    out = tmp_path / f"copy{ext}"
    _ff("-i", str(SAMPLE), "-vn", *args, str(out))
    r = A.compare(values, A.decode(out), FPS)
    assert r.status == "match" and r.worst <= A.THRESHOLD, r.to_dict()


@needs_ffmpeg
def test_a_delayed_copy_matches_within_150_ms(tmp_path, signed):
    x, values = signed
    late = np.concatenate([np.zeros(int(0.096 * A.FS)), x])         # YouTube's HE-AAC: +96 ms
    r = A.compare(values, A.decode(_wav(late, tmp_path / "late.wav")), FPS)
    assert r.status == "match" and abs(r.offset_ms - 96) <= 4, r.to_dict()


def _speech_point(values: list[int], at: float) -> float:
    """The first loud frame at or after `at` seconds (an edit on speech, not a pause)."""
    i = int(at * FPS)
    while values[i] >> 32:
        i += 1
    return i / FPS


@needs_ffmpeg
def test_words_replaced_from_elsewhere_in_the_clip_fail_at_the_right_time(tmp_path, signed):
    x, values = signed
    t = _speech_point(values, 9.0)
    a, b = int(t * A.FS), int((t + 0.5) * A.FS)
    y = x.copy()
    y[a:b] = x[int(2.0 * A.FS):int(2.0 * A.FS) + (b - a)]          # 500 ms of other speech
    r = A.compare(values, A.decode(_wav(y, tmp_path / "splice.wav")), FPS)
    assert r.status == "changed", r.to_dict()
    assert any(lo - 0.3 <= t <= hi for lo, hi in r.ranges), (t, r.ranges)


@needs_ffmpeg
def test_a_cut_fails(tmp_path, signed):
    x, values = signed
    t = _speech_point(values, 9.0)
    y = np.concatenate([x[:int(t * A.FS)], x[int((t + 0.25) * A.FS):], np.zeros(int(0.25 * A.FS))])
    r = A.compare(values, A.decode(_wav(y, tmp_path / "cut.wav")), FPS)
    assert r.status in ("changed", "out_of_sync"), r.to_dict()


@needs_ffmpeg
def test_a_muted_stretch_is_muted_not_changed(tmp_path, signed):
    x, values = signed
    t = _speech_point(values, 9.0)
    for scale in (0.0, 0.0005):                    # silence, or turned down until inaudible
        y = x.copy()
        y[int(t * A.FS):int((t + 1.0) * A.FS)] *= scale
        r = A.compare(values, A.decode(_wav(y, tmp_path / "mute.wav")), FPS)
        assert r.status == "muted" and r.muted and not r.ranges, (scale, r.to_dict())


@needs_ffmpeg
def test_no_sound_and_added_sound(tmp_path, signed):
    _, values = signed
    assert A.compare(values, None, FPS).status == "missing"
    assert A.compare(values, np.zeros(A.FS * 5), FPS).status == "missing"   # a silent track
    assert A.check_added(None).status == "match"
    assert A.check_added(A.decode(SAMPLE)).status == "added"


# -- format 5 ------------------------------------------------------------------

def _hashes(n: int):
    rng = random.Random(5)
    return ([rng.getrandbits(256) for _ in range(n)], [[rng.getrandbits(64) for _ in range(16)] for _ in range(n)],
            [rng.getrandbits(33) for _ in range(n)])


def test_format_5_signs_the_sound_or_its_absence():
    key = CreatorKey.generate()
    ph, tiles, audio = _hashes(70)
    kw = dict(tile_hashes=tiles, tile_grid=4, tile_bits=64)
    with_sound = SegmentManifest.build(key, "example.com", "v", ph, audio=audio, **kw)
    silent = SegmentManifest.build(key, "example.com", "v", ph, audio=None, **kw)
    unsigned = SegmentManifest.build(key, "example.com", "v", ph, **kw)
    assert (with_sound.format, silent.format, unsigned.format) == (FORMAT_V5, FORMAT_V5, FORMAT_V3)
    assert (with_sound.audio_present, silent.audio_present, unsigned.audio_present) == (True, False, None)
    for m in (with_sound, silent, unsigned):
        back = SegmentManifest.from_dict(json.loads(json.dumps(m.to_dict())))
        assert back.verify().valid and back.anchor_bytes() == m.anchor_bytes()
        assert back.all_audio() == (audio if m.audio_present else [])
    # The sound is under the segments' signatures, and the seal says whether there was any.
    assert with_sound.anchor_bytes() != silent.anchor_bytes() != unsigned.anchor_bytes()
    d = with_sound.to_dict()
    d["segments"][1]["audio"][0] = f"{audio[30] ^ 1:09x}"
    assert SegmentManifest.from_dict(d).verify().errors == ["segment 1: bad signature"]
    d = with_sound.to_dict()
    d["audio"]["present"] = False                  # relabeled as signed without sound
    assert "seal: bad signature" in SegmentManifest.from_dict(d).verify().errors
    d = silent.to_dict()
    d["audio"]["present"] = True
    d["segments"] = [dict(s, audio=["0" * 9] * len(s["phashes"])) for s in d["segments"]]
    assert not SegmentManifest.from_dict(d).verify().valid


def test_format_5_rejects_bad_input():
    key = CreatorKey.generate()
    ph, tiles, audio = _hashes(10)
    with pytest.raises(ValueError):
        SegmentManifest.build(key, "example.com", "v", ph, audio=audio)            # needs tiles
    with pytest.raises(ValueError):
        SegmentManifest.build(key, "example.com", "v", ph, tile_hashes=tiles, tile_grid=4, tile_bits=64,
                              audio=audio[:-1])
    m = SegmentManifest.build(key, "example.com", "v", ph, tile_hashes=tiles, tile_grid=4, tile_bits=64,
                              audio=audio).to_dict()
    m["audio"]["version"] = 99
    with pytest.raises(ValueError):
        SegmentManifest.from_dict(m)


# -- sign and verify, end to end ------------------------------------------------

@pytest.fixture(scope="module")
def cli_signed(tmp_path_factory):
    from framemark.cli import cli

    d = tmp_path_factory.mktemp("audio_cli")
    src = d / "src.mp4"
    _ff("-ss", "6", "-t", "6", "-i", str(SAMPLE), "-c:v", "libx264", "-crf", "20", "-c:a", "aac", "-b:a", "128k", str(src))
    silent_src = d / "silent_src.mp4"
    _ff("-i", str(src), "-an", "-c:v", "copy", str(silent_src))
    key = CreatorKey.generate()
    key.save(d / "k.pem")
    key.public_key.save(d / "k.pub.pem")
    runner = click.testing.CliRunner()
    for name, path in (("signed", src), ("silent", silent_src)):
        r = runner.invoke(cli, ["sign", str(path), "-k", str(d / "k.pem"), "--creator-id", "studio.example",
                                "-o", str(d / f"{name}.mp4"), "--style", "dctmark", "--workers", "1"])
        assert r.exit_code == 0, r.output
    return d, runner, cli


def _verify(cli_signed, name: str, manifest: str = "signed"):
    d, runner, cli = cli_signed
    return runner.invoke(cli, ["verify", str(d / f"{name}.mp4"), "--key", str(d / "k.pub.pem"),
                               "-s", str(d / f"{manifest}.segments.json")])


@needs_ffmpeg
def test_sign_writes_format_5_with_the_sound(cli_signed):
    d, _, _ = cli_signed
    m = SegmentManifest.load(d / "signed.segments.json")
    assert m.format == FORMAT_V5 and m.audio_present and len(m.all_audio()) == m.total_frames
    assert SegmentManifest.load(d / "silent.segments.json").audio_present is False


@needs_ffmpeg
def test_verify_passes_the_signed_video_and_an_honest_re_encode(cli_signed):
    d, _, _ = cli_signed
    _ff("-i", str(d / "signed.mp4"), "-c:v", "libx264", "-crf", "26", "-c:a", "libopus", "-b:a", "48k",
        str(d / "honest.mp4"))
    for name in ("signed", "honest"):
        r = _verify(cli_signed, name)
        assert r.exit_code == 0 and "PASS" in r.output and "Sound          : matches" in r.output, r.output


def _dubbed(d: Path) -> Path:
    """The signed video with other words, from the same recording, as its soundtrack."""
    out = d / "dubbed.mp4"
    if not out.exists():
        other = d / "other.wav"
        _ff("-ss", "0", "-t", "6", "-i", str(SAMPLE), "-vn", str(other))
        _ff("-i", str(d / "signed.mp4"), "-i", str(other), "-map", "0:v", "-map", "1:a", "-c:v", "copy",
            "-c:a", "aac", "-shortest", str(out))
    return out


@needs_ffmpeg
def test_verify_fails_a_copy_with_its_sound_replaced(cli_signed):
    _dubbed(cli_signed[0])
    r = _verify(cli_signed, "dubbed")
    assert r.exit_code == 1 and "the picture matches, but the sound was changed" in r.output, r.output


@needs_ffmpeg
def test_verify_passes_a_copy_without_sound_and_fails_sound_added_to_a_silent_video(cli_signed):
    d, _, _ = cli_signed
    _ff("-i", str(d / "signed.mp4"), "-an", "-c:v", "copy", str(d / "stripped.mp4"))
    r = _verify(cli_signed, "stripped")
    assert r.exit_code == 0 and "not checked: this copy has none" in r.output, r.output
    r = _verify(cli_signed, "silent", "silent")
    assert r.exit_code == 0 and "Sound          : none, as signed" in r.output, r.output
    _ff("-i", str(d / "silent.mp4"), "-i", str(d / "src.mp4"), "-map", "0:v", "-map", "1:a", "-c:v", "copy",
        "-c:a", "aac", "-shortest", str(d / "narrated.mp4"))
    r = _verify(cli_signed, "narrated", "silent")
    assert r.exit_code == 1 and "sound was added since signing" in r.output, r.output


@needs_ffmpeg
def test_the_sdk_reports_the_sound(cli_signed):
    from framemark.sdk import SOUND_CHANGED_REASON, KeyStore, VideoVerifier

    d, _, _ = cli_signed
    store = KeyStore()
    store.add("studio.example", CreatorKey.load(d / "k.pem").public_key)
    v = VideoVerifier(store)
    ok = v.verify_segment_video(d / "signed.mp4", d / "signed.segments.json")
    assert ok.valid and ok.sound["status"] == "match", (ok.message, ok.sound)
    bad = v.verify_segment_video(_dubbed(d), d / "signed.segments.json")
    assert not bad.valid and bad.reason == SOUND_CHANGED_REASON and bad.sound["changed"], bad.sound
    assert "The picture matches" in bad.message
