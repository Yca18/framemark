"""The badge's sound check (format 5): sound.mjs cuts a tab's captured sound into blocks and
compares them, soundsession.mjs folds the blocks into the video's state, verdict.mjs words it.

The captured sound is simulated: the Apollo 11 sample (public domain) at 44.1 kHz in 1024-sample
chunks, with a capture clock and currentTime as Chrome gives them (tests/test_extension_audio.py
pins the comparison itself to framemark/audio.py).
"""

from __future__ import annotations

import base64
import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from framemark import audio as A

ROOT = Path(__file__).resolve().parent.parent
EXT = ROOT / "extension"
SAMPLE = ROOT / "samples" / "apollo11_one_small_step.mp4"
NODE = shutil.which("node")
FPS, RATE = 30.0, 44100

pytestmark = pytest.mark.skipif(NODE is None, reason="node not installed")


def _decode(rate: int) -> np.ndarray:
    out = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(SAMPLE), "-map", "0:a:0",
                          "-ac", "1", "-ar", str(rate), "-f", "f32le", "-"], capture_output=True, check=True)
    return np.frombuffer(out.stdout, dtype=np.float32).astype(np.float64)


@pytest.fixture(scope="module")
def sound():
    if shutil.which("ffmpeg") is None:
        pytest.skip("needs ffmpeg")
    x8 = _decode(A.FS)
    values = A.frame_values(x8, FPS, int(len(x8) / A.FS * FPS))
    return _decode(RATE), [f"{v:09x}" for v in values]


def _run(tmp_path: Path, cases: list[dict]) -> dict:
    p = tmp_path / "cases.json"
    p.write_text(json.dumps(cases))
    out = subprocess.run([NODE, str(EXT / "tests" / "sound.mjs"), str(p)], capture_output=True, text=True, timeout=600)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def _case(name, pcm, values, pieces, present=True, frame_offset=0, bias=-0.04, **late):
    return {"name": name, "rate": RATE, "bias": bias, "pieces": pieces, **late,
            "pcm": base64.b64encode(np.asarray(pcm, "<f4").tobytes()).decode(),
            "plan": {"fps": FPS, "present": present, "values": values if present else [], "frameOffset": frame_offset}}


def test_blocks_of_honest_and_edited_sound(tmp_path, sound):
    x, values = sound
    n, s = len(x), lambda t: int(t * RATE)
    spliced = x.copy()
    spliced[s(9.6):s(10.1)] = x[s(2.0):s(2.5)]
    muted = x.copy()
    muted[s(12):s(15)] = 0
    cut = np.concatenate([x[:s(9.0)], x[s(9.08):], np.zeros(s(0.08))])      # 80 ms cut: within the search
    out = _run(tmp_path, [
        _case("honest", x, values, [[0, n, 0.0]]),
        _case("late", np.concatenate([np.zeros(s(0.096)), x[:-s(0.096)]]), values, [[0, n, 0.0]]),
        _case("seek", x, values, [[0, s(8), 0.0], [s(13), n, 13.0]]),
        _case("excerpt", x[s(5):], values, [[0, n - s(5), 0.0]], frame_offset=150),
        _case("spliced", spliced, values, [[0, n, 0.0]]),
        _case("muted", muted, values, [[0, n, 0.0]]),
        _case("cut", cut, values, [[0, n, 0.0]]),
        _case("stripped", np.zeros(n), values, [[0, n, 0.0]]),
    ])
    for k in ("honest", "late", "seek", "excerpt"):
        assert out[k]["summary"]["status"] == "match", (k, out[k])
        assert out[k]["summary"]["seconds"] > 8, (k, out[k]["summary"])
    assert {b["run"] for b in out["seek"]["blocks"]} == {1, 2}
    assert out["spliced"]["summary"]["status"] == "changed"
    assert any(a - 0.3 <= 9.6 <= b for a, b in out["spliced"]["summary"]["changed"]), out["spliced"]["summary"]
    assert out["muted"]["summary"]["status"] == "muted" and not out["muted"]["summary"]["changed"], out["muted"]
    assert out["cut"]["summary"]["status"] in ("out_of_sync", "changed"), out["cut"]
    assert out["stripped"]["summary"]["status"] == "missing", out["stripped"]


def test_sound_kept_until_the_picture_check_says_which_video(tmp_path, sound):
    """Capture starts with the picture check, before the plan: what was kept is compared once it
    comes, so the first seconds are checked too, and an edit there is caught."""
    x, values = sound
    n, s = len(x), lambda t: int(t * RATE)
    spliced = x.copy()
    spliced[s(1.0):s(1.5)] = x[s(6.0):s(6.5)]
    out = _run(tmp_path, [
        _case("honest", x, values, [[0, n, 0.0]]),
        _case("plan at 2.5 s", x, values, [[0, n, 0.0]], planAt=2.5),
        _case("plan at 25 s", x, values, [[0, n, 0.0]], planAt=25),
        _case("seek before the plan", x, values, [[0, s(8), 0.0], [s(13), n, 13.0]], planAt=10),
        _case("short clip, plan after it ended", x[:s(6)], values, [[0, s(6), 0.0]], planAt="end"),
        _case("spliced at 1 s, plan at 2.5 s", spliced, values, [[0, n, 0.0]], planAt=2.5),
        _case("no track before the plan", np.zeros(0), values, [], planAt="end", noTrackAt=0.0),
    ])
    first = lambda k: min(b["span"][0] for b in out[k]["blocks"])
    for k in ("plan at 2.5 s", "plan at 25 s", "seek before the plan", "short clip, plan after it ended"):
        assert out[k]["summary"]["status"] == "match", (k, out[k])
        assert first(k) == first("honest") < 0.5, (k, first(k))             # from the first frame
    assert out["plan at 2.5 s"]["blocks"] == out["honest"]["blocks"]        # as if the plan was there
    assert out["plan at 25 s"]["summary"]["seconds"] > 18, out["plan at 25 s"]["summary"]
    assert {b["run"] for b in out["seek before the plan"]["blocks"]} == {1, 2}
    sp = out["spliced at 1 s, plan at 2.5 s"]["summary"]
    assert sp["status"] == "changed" and any(a - 0.3 <= 1.0 <= b for a, b in sp["changed"]), sp
    assert out["no track before the plan"]["summary"]["status"] == "missing"


def test_silent_signed(tmp_path, sound):
    x, _ = sound
    out = _run(tmp_path, [_case("quiet", np.zeros(len(x)), [], [[0, len(x), 0.0]], present=False),
                          _case("narrated", x, [], [[0, len(x), 0.0]], present=False)])
    assert out["quiet"]["summary"]["status"] == "match"
    assert out["narrated"]["summary"]["status"] == "added"


FOLD = """
import { addSoundBlock, newSound, soundSummary } from "%s";
const ok = (offset, span, run = 1) => ({ run, span, signedLoud: true,
  result: { status: "match", worst: 0.05, offset_ms: offset, changed: [], shifted: [], muted: [] } });
const silent = (span) => ({ run: 1, span, signedLoud: true,
  result: { status: "missing", worst: 0, offset_ms: 0, changed: [], shifted: [], muted: [] } });
const fold = (blocks, present = true) => { const s = newSound(present); const took = blocks.map((b) => addSoundBlock(s, b)); return { took, summary: soundSummary(s) }; };
console.log(JSON.stringify({
  steady: fold([ok(-40, [0, 10]), ok(-36, [8, 18]), ok(-44, [16, 26])]),
  jump: fold([ok(-40, [0, 10]), ok(-40, [8, 18]), ok(60, [16, 26])]),
  newRun: fold([ok(-40, [0, 10]), ok(20, [30, 40], 2)]),
  partSilent: fold([ok(-40, [0, 10]), silent([8, 18])]),
  allSilent: fold([silent([0, 10]), silent([8, 18])]),
  junk: fold([{ run: 1, span: [5, 1], result: { status: "match" } }, { run: 1, span: [0, 1], result: { status: "fine" } },
              { run: "x", span: [0, 1], result: { status: "match" } }, null]),
}));
"""


def test_folding_blocks(tmp_path):
    src = FOLD % (EXT / "lib" / "soundsession.mjs").as_uri()
    out = subprocess.run([NODE, "--input-type=module", "-e", src], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)
    assert got["steady"]["summary"]["status"] == "match"
    assert got["jump"]["summary"]["status"] == "out_of_sync" and got["jump"]["summary"]["shifted"] == [[16, 26]]
    assert got["newRun"]["summary"]["status"] == "match"            # a seek's run has its own delay
    assert got["partSilent"]["summary"]["status"] == "muted" and got["partSilent"]["summary"]["muted"] == [[8, 18]]
    assert got["allSilent"]["summary"]["status"] == "missing"       # no sound anywhere: none to check
    assert got["junk"]["took"] == [False, False, False, False] and got["junk"]["summary"]["status"] == "pending"


WORDS = """
import { verdict, SOUND_NOTE } from "%s";
const m = { creatorId: "example.com", fps: 25, totalFrames: 250 };
const check = (o = {}) => ({ bad: 0, checked: 50, counts: { ok: 50 }, partialFrames: 0, croppedFrames: 0,
  tileShare: null, trimStart: 0, trimEnd: 0, extra: 0, foreignMarks: false, complete: false, ...o });
const base = { kind: "checked", manifest: m, status: "active", identity: { level: "domain" }, seconds: 2, check: check() };
const s = (status, o = {}) => ({ status, seconds: 42, present: true, changed: [], shifted: [], muted: [], ...o });
const cases = {
  match: { ...base, sound: s("match") },
  pending: { ...base, sound: s("pending") },
  missing: { ...base, sound: s("missing") },
  silentSigned: { ...base, sound: s("match", { present: false }) },
  changed: { ...base, sound: s("changed", { changed: [[9.1, 14.1]] }) },
  sync: { ...base, sound: s("out_of_sync", { shifted: [[16, 26]] }) },
  added: { ...base, sound: s("added", { present: false }) },
  muted: { ...base, sound: s("muted", { muted: [[12, 15]] }) },
  excerpt: { ...base, check: check({ trimStart: 50 }), sound: s("match") },
  screen: { ...base, screen: true, sound: { status: "unchecked" } },
  untrusted: { ...base, status: "revoked", sound: s("changed", { changed: [[1, 2]] }) },
  pictureChanged: { ...base, check: check({ bad: 3, counts: { ok: 47, mismatch: 3 } }), sound: s("match") },
  bothChanged: { ...base, check: check({ bad: 3, counts: { ok: 47, mismatch: 3 } }), sound: s("changed", { changed: [[9.1, 14.1]] }) },
  bothSync: { ...base, check: check({ bad: 3, counts: { ok: 47, mismatch: 3 } }), sound: s("out_of_sync", { shifted: [[20, 30]] }) },
  bothAdded: { ...base, check: check({ bad: 3, counts: { ok: 47, mismatch: 3 } }), sound: s("added", { present: false }) },
  bothMuted: { ...base, check: check({ bad: 3, counts: { ok: 47, mismatch: 3 } }), sound: s("muted", { muted: [[1, 2]] }) },
  warning: { ...base, status: "retired_unanchored", sound: s("match") },
  old: base,
};
console.log(JSON.stringify({ note: SOUND_NOTE, out: Object.fromEntries(Object.entries(cases).map(([k, v]) => [k, verdict(v)])) }));
"""


def test_verdict_words_for_the_sound(tmp_path):
    src = WORDS % (EXT / "lib" / "verdict.mjs").as_uri()
    out = subprocess.run([NODE, "--input-type=module", "-e", src], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)
    o, note = got["out"], got["note"]
    who = "example.com · domain verified"
    assert (o["match"]["level"], o["match"]["title"]) == ("green", f"Picture and sound signed by {who}")
    assert o["match"]["lines"][0] == "The sound matches what was signed (about 42 s checked)."
    assert (o["pending"]["level"], o["pending"]["title"]) == ("green", f"Picture signed by {who}")
    assert o["pending"]["lines"][0] == "Checking the sound…"
    assert o["missing"]["title"] == f"Picture signed by {who}" and "no sound" in o["missing"]["lines"][0]
    assert o["silentSigned"]["title"] == f"Picture and sound signed by {who}"
    for k in ("changed", "sync"):
        assert (o[k]["level"], o[k]["title"]) == ("red", "Sound changed since signing"), k
        assert o[k]["lines"][0].startswith("The picture matches what example.com signed, but the sound"), k
    assert "0:09–0:14" in o["changed"]["lines"][0]
    assert (o["added"]["level"], o["added"]["title"]) == ("red", "Sound added since signing")
    assert (o["muted"]["level"], o["muted"]["title"]) == ("amber", f"Sound muted in places · picture signed by {who}")
    assert o["excerpt"]["title"] == f"Excerpt · picture and sound signed by {who}"
    assert o["screen"]["level"] == "amber" and "tab capture" in o["screen"]["lines"][0]
    assert o["screen"]["title"] == f"Partly matches · picture signed by {who}"
    assert o["untrusted"]["title"] == "Signature not trusted"           # who signed comes first
    assert o["pictureChanged"]["title"] == "Changed since signing"      # and the picture
    assert len(o["pictureChanged"]["lines"]) == 1                       # a matching sound adds nothing
    # Both changed: the picture's title, and what the sound check found, so the red badge keeps it.
    for k in ("bothChanged", "bothSync", "bothAdded", "bothMuted"):
        assert (o[k]["level"], o[k]["title"]) == ("red", "Changed since signing"), k
        assert o[k]["lines"][0] == o["pictureChanged"]["lines"][0], k
    assert o["bothChanged"]["lines"][1] == "The sound doesn't match either, at 0:09–0:14."
    assert o["bothSync"]["lines"][1] == "The sound is out of sync too, at 0:20–0:30."
    assert o["bothAdded"]["lines"][1] == "The video was signed without sound, and this copy has sound."
    assert len(o["bothMuted"]["lines"]) == 1                            # a mute is amber's news, not red's
    assert o["warning"]["title"] == f"Partly unverified · picture and sound signed by {who}"
    # Manifests before format 5: picture only, with the note that the sound isn't checked.
    assert o["old"]["title"] == f"Picture signed by {who}" and o["old"]["lines"][0] == note
    for k, v in o.items():
        if k != "old":
            assert note not in v["lines"], k


def test_which_first_verdicts_check_the_sound():
    """Green and amber, and a red picture (frames changed or cut): its red badge then says what the
    sound check found too. A key that isn't trusted, or gray, has nothing to compare."""
    src = """
import { wantsSound } from "%s";
const c = (bad) => ({ bad });
console.log(JSON.stringify({
  green: wantsSound({ level: "green" }, c(0)), amber: wantsSound({ level: "amber" }, c(0)),
  pictureRed: wantsSound({ level: "red", title: "Changed since signing" }, c(3)),
  untrusted: wantsSound({ level: "red", title: "Signature not trusted" }, c(0)),
  grey: wantsSound({ level: "grey" }, null),
}));
""" % (EXT / "lib" / "check.mjs").as_uri()
    out = subprocess.run([NODE, "--input-type=module", "-e", src], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == {"green": True, "amber": True, "pictureRed": True, "untrusted": False, "grey": False}


def test_the_output_devices_delay_is_calibrated_per_playback(tmp_path, sound):
    """currentTime is what the viewer hears, held back by the output latency: ~50 ms on speakers,
    150-250 ms on Bluetooth headphones, up to 2 s on AirPlay. The captured sound is ahead of it
    by that much (bias), so each run first finds that delay over a wide window and compares
    around it: an honest copy matches on any device, and edits still read as edits."""
    x, values = sound
    n, s = len(x), lambda t: int(t * RATE)
    spliced = x.copy()
    spliced[s(9.6):s(10.1)] = x[s(2.0):s(2.5)]
    muted = x.copy()
    muted[s(12):s(15)] = 0
    late = np.concatenate([np.zeros(s(0.4)), x[:-s(0.4)]])                    # the whole soundtrack 400 ms late
    out = _run(tmp_path, [
        _case("speakers", x, values, [[0, n, 0.0]], bias=-0.05),
        _case("bluetooth", x, values, [[0, n, 0.0]], bias=-0.17),
        _case("slow bluetooth", x, values, [[0, n, 0.0]], bias=-0.3),
        _case("airplay", x, values, [[0, n, 0.0]], bias=-2.0),
        _case("seek on bluetooth", x, values, [[0, s(8), 0.0], [s(9), n, 9.0]], bias=-0.17),
        _case("spliced on bluetooth", spliced, values, [[0, n, 0.0]], bias=-0.2),
        _case("muted on bluetooth", muted, values, [[0, n, 0.0]], bias=-0.2),
        _case("beyond the window", x, values, [[0, n, 0.0]], bias=-3.0),
        _case("headphones connected at 9 s", x, values, [[0, n, 0.0]], bias=-0.05, biasFrom=[[9.0, -0.2]]),
        _case("headphones off at 9 s", x, values, [[0, n, 0.0]], bias=-0.2, biasFrom=[[9.0, -0.05]]),
        _case("spliced after a switch", spliced, values, [[0, n, 0.0]], bias=-0.05, biasFrom=[[5.0, -0.2]]),
        _case("jittery bluetooth", x, values, [[0, n, 0.0]], bias=-0.17, jitter=0.035),
        _case("chunks dropped at 11 s", x, values, [[0, n, 0.0]], bias=-0.05, drops=[[11.0, 0.023], [11.1, 0.023], [11.2, 0.023]]),
        _case("soundtrack 400 ms late", late, values, [[0, n, 0.0]], bias=-0.04),
    ])
    for k, bias in (("speakers", -0.05), ("bluetooth", -0.17), ("slow bluetooth", -0.3), ("airplay", -2.0),
                    ("seek on bluetooth", -0.17)):
        assert out[k]["summary"]["status"] == "match", (k, out[k])
        assert all(abs(b["offset"] - bias * 1000) <= 8 for b in out[k]["blocks"]), (k, out[k]["blocks"])
    assert out["bluetooth"]["summary"]["seconds"] > 15, out["bluetooth"]["summary"]
    assert {b["run"] for b in out["seek on bluetooth"]["blocks"]} == {1, 2}        # each run calibrates
    for k in ("headphones connected at 9 s", "headphones off at 9 s"):            # a new run, recalibrated
        assert out[k]["summary"]["status"] == "match", (k, out[k])
        assert {b["run"] for b in out[k]["blocks"]} == {1, 2}, (k, out[k]["blocks"])
        assert out[k]["summary"]["seconds"] > 12, (k, out[k]["summary"])
    jb = out["jittery bluetooth"]
    assert jb["summary"]["status"] == "match" and {b["run"] for b in jb["blocks"]} == {1}, jb   # jitter ends nothing
    dr = out["chunks dropped at 11 s"]
    assert dr["summary"]["status"] == "match" and len({b["run"] for b in dr["blocks"]}) == 2, dr   # a new run, not a shift
    sw = out["spliced after a switch"]["summary"]
    assert sw["status"] == "changed" and any(a - 0.3 <= 9.6 <= b for a, b in sw["changed"]), sw
    sp = out["spliced on bluetooth"]["summary"]
    assert sp["status"] == "changed" and any(a - 0.3 <= 9.6 <= b for a, b in sp["changed"]), sp
    mu = out["muted on bluetooth"]["summary"]
    assert mu["status"] == "muted" and not mu["changed"], mu
    # Past the window, or late rather than early (a device never delays what's heard that way),
    # nothing is calibrated and the sound doesn't match.
    for k in ("beyond the window", "soundtrack 400 ms late"):
        assert out[k]["summary"]["status"] != "match", (k, out[k]["summary"])
