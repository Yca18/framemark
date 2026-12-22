"""The sound isn't signed yet (roadmap #30, docs/design-30-audio.md), so a copy with its
soundtrack replaced matches as well as the original. Every verdict that names a signer says
"picture signed" and carries the sound note; red and grey verdicts, which vouch for nothing,
don't. `framemark verify` prints the same note after a PASS."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")

SCRIPT = """
import { verdict, SOUND_NOTE } from "%s";
const m = { creatorId: "example.com", fps: 25, totalFrames: 250 };
const check = (o = {}) => ({ bad: 0, checked: 50, counts: { ok: 50 }, partialFrames: 0, croppedFrames: 0,
  tileShare: null, trimStart: 0, trimEnd: 0, extra: 0, foreignMarks: false, complete: false, ...o });
const base = { kind: "checked", manifest: m, status: "active", identity: { level: "domain" }, seconds: 2 };
const cases = {
  green: base,
  retired: { ...base, status: "retired" },
  noted: { ...base, status: "anchored_identity_stale" },
  warning: { ...base, status: "retired_unanchored" },
  lookalike: { ...base, similar: ["examp1e.com"] },
  partial: { ...base, check: check({ partialFrames: 5 }) },
  cropped: { ...base, check: check({ croppedFrames: 5 }) },
  excerpt: { ...base, check: check({ trimStart: 50 }) },
  extra: { ...base, check: check({ extra: 25 }) },
  screen: { ...base, check: check(), screen: true },
  changed: { ...base, check: check({ bad: 3, counts: { ok: 47, mismatch: 3 } }) },
  untrusted: { ...base, status: "revoked" },
  unregistered: { ...base, status: null },
  no_match: { kind: "no_match" },
  no_signature: { kind: "no_signature" },
};
for (const [k, v] of Object.entries(cases)) if (!v.check && v.kind === "checked") v.check = check();
const out = Object.fromEntries(Object.entries(cases).map(([k, v]) => [k, verdict(v)]));
console.log(JSON.stringify({ note: SOUND_NOTE, out }));
"""


@pytest.fixture(scope="module")
def got():
    if NODE is None:
        pytest.skip("needs node")
    src = SCRIPT % (ROOT / "extension" / "lib" / "verdict.mjs").as_uri()
    out = subprocess.run([NODE, "--input-type=module", "-e", src], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_every_verdict_that_names_a_signer_says_the_sound_is_not_checked(got):
    note, out = got["note"], got["out"]
    assert "sound" in note and "picture" in note
    vouching = [k for k, v in out.items() if v["level"] in ("green", "amber")]
    assert set(vouching) >= {"green", "retired", "noted", "warning", "lookalike", "partial", "cropped",
                             "excerpt", "extra", "screen"}
    for k in vouching:
        v = out[k]
        assert "picture signed by" in v["title"].lower(), (k, v["title"])
        assert v["lines"][0] == note, (k, v["lines"])         # first, where it can't be missed
        assert v["lines"].count(note) == 1, k
    assert out["green"]["title"] == "Picture signed by example.com · domain verified"
    assert out["excerpt"]["title"] == "Excerpt · picture signed by example.com · domain verified"
    assert out["screen"]["title"] == "Partly matches · picture signed by example.com · domain verified"


def test_verdicts_that_vouch_for_nothing_carry_no_sound_note(got):
    note, out = got["note"], got["out"]
    for k in ("changed", "untrusted", "unregistered", "no_match", "no_signature"):
        assert out[k]["level"] in ("red", "grey"), k
        assert note not in out[k]["lines"], k
        assert "picture signed by" not in out[k]["title"].lower(), (k, out[k]["title"])


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_cli_pass_says_the_sound_is_not_checked(tmp_path):
    """A manifest from before format 5 (here --no-audio, format 3) signs the picture only:
    `framemark verify` passes it and says the sound wasn't checked."""
    import click.testing
    import cv2
    import numpy as np

    from framemark.cli import SOUND_NOTE, cli
    from framemark.keys import CreatorKey
    from framemark.segments import FORMAT_V3, SegmentManifest

    assert SOUND_NOTE.startswith("Sound not checked")
    src = tmp_path / "in.mp4"
    writer = cv2.VideoWriter(str(src), cv2.VideoWriter_fourcc(*"mp4v"), 30, (640, 360))
    rng = np.random.default_rng(3)
    base = cv2.resize(rng.integers(0, 255, (45, 80, 3), dtype=np.uint8), (640, 360), interpolation=cv2.INTER_CUBIC)
    for i in range(20):
        writer.write(np.roll(base, i * 4, axis=1))
    writer.release()
    key = CreatorKey.generate()
    key.save(tmp_path / "k.pem")
    key.public_key.save(tmp_path / "k.pub.pem")
    runner = click.testing.CliRunner()
    out = tmp_path / "signed.mp4"
    r = runner.invoke(cli, ["sign", str(src), "-k", str(tmp_path / "k.pem"), "--creator-id", "studio.example",
                            "-o", str(out), "--style", "phash", "--no-audio"])
    assert r.exit_code == 0 and "Sound        : not signed (--no-audio)" in r.output, r.output
    assert SegmentManifest.load(out.with_suffix(".segments.json")).format == FORMAT_V3
    r = runner.invoke(cli, ["verify", str(out), "--key", str(tmp_path / "k.pub.pem")])
    assert r.exit_code == 0 and "PASS" in r.output, r.output
    assert SOUND_NOTE in r.output, r.output
