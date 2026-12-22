"""The extension's sound check (extension/lib/audio.mjs) gives framemark/audio.py's answers.

At hop 1 the JS takes every window where Python does, so its frame values must equal Python's.
At the default hop (16 samples, 2 ms: what the extension runs) windows land up to 1 ms off, so
verdicts must agree, not every bit. The resampler, which turns a tab's 44.1 or 48 kHz sound into
8 kHz, must leave honest sound matching. Clip: the repo's Apollo 11 sample (public domain).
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
SAMPLE = ROOT / "samples" / "apollo11_one_small_step.mp4"
DRIVER = ROOT / "extension" / "tests" / "audio.mjs"
FPS = 30.0

pytestmark = [pytest.mark.skipif(shutil.which("node") is None, reason="node not installed"),
              pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")]


def _b64(x: np.ndarray) -> str:
    return base64.b64encode(np.asarray(x, dtype="<f4").tobytes()).decode()


def _hex(values: list[int]) -> list[str]:
    return [f"{v:09x}" for v in values]


def _run(tmp_path: Path, cases: list[dict]) -> dict:
    p = tmp_path / "cases.json"
    p.write_text(json.dumps(cases))
    out = subprocess.run(["node", str(DRIVER), str(p)], capture_output=True, text=True, check=True, timeout=600)
    return json.loads(out.stdout)


def _decode(path: Path, rate: int = A.FS) -> np.ndarray:
    out = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(path), "-map", "0:a:0",
                          "-ac", "1", "-ar", str(rate), "-f", "f32le", "-"], capture_output=True, check=True)
    return np.frombuffer(out.stdout, dtype=np.float32).astype(np.float64)


@pytest.fixture(scope="module")
def clip():
    # float32 round trip first: the JS gets float32, so Python must hash the same samples
    x = _decode(SAMPLE).astype(np.float32).astype(np.float64)
    n = int(len(x) / A.FS * FPS)
    return x, n, A.frame_values(x, FPS, n)


def test_frame_values_equal_pythons(tmp_path, clip):
    x, n, values = clip
    js = _run(tmp_path, [{"kind": "values", "name": "v", "x": _b64(x), "fps": FPS, "n": n, "hop": 1}])["v"]
    py = [(v & A.BITS_MASK, v >> 32) for v in values]
    assert [q for _, q in js] == [q for _, q in py]
    differ = sum(bin(a ^ b).count("1") for (a, _), (b, _) in zip(js, py))
    # Only a bit whose band difference is within float rounding of zero can differ.
    assert differ <= n * 32 * 1e-4, differ


def _copies(x: np.ndarray, tmp_path: Path) -> dict[str, np.ndarray]:
    def enc(args, ext):
        src, out = tmp_path / "src.wav", tmp_path / f"c{ext}"
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "f32le", "-ar", str(A.FS),
                        "-ac", "1", "-i", "-", str(src)], input=np.asarray(x, "<f4").tobytes(), check=True)
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), *args, str(out)], check=True)
        return _decode(out)
    t = 9.6
    spliced = x.copy()
    spliced[int(t * A.FS):int((t + 0.5) * A.FS)] = x[int(2 * A.FS):int(2.5 * A.FS)]
    muted = x.copy()
    muted[int(t * A.FS):int((t + 1) * A.FS)] = 0
    return {
        "aac64": enc(["-c:a", "aac", "-b:a", "64k"], ".m4a"),
        "opus32": enc(["-c:a", "libopus", "-b:a", "32k"], ".ogg"),
        "late96": np.concatenate([np.zeros(int(0.096 * A.FS)), x]),
        "spliced": spliced,
        "muted": muted,
        "silence": np.zeros(len(x)),
    }


def test_verdicts_equal_pythons(tmp_path, clip):
    x, n, values = clip
    copies = _copies(x, tmp_path)
    cases = [{"kind": "compare", "name": f"{name}@{hop}", "values": _hex(values), "x": _b64(y), "fps": FPS, "hop": hop}
             for name, y in copies.items() for hop in (1, 16)]
    # a capture that starts mid-video: signed frame 240 (8 s) onward
    cases.append({"kind": "compare", "name": "from8s@16", "values": _hex(values), "x": _b64(x[8 * A.FS:]),
                  "fps": FPS, "hop": 16, "first": 240})
    # a 10 s block cut from a longer capture, its first judged frame 0.267 s in (sound.mjs blocks)
    cases.append({"kind": "compare", "name": "block@16", "values": _hex(values[:530]), "x": _b64(x[8 * A.FS:18 * A.FS]),
                  "fps": FPS, "hop": 16, "first": 248, "lead": 248 / FPS - 8})
    js = _run(tmp_path, cases)
    py_block = A.compare(values[:530], x[8 * A.FS:18 * A.FS], FPS, first_frame=248, lead_s=248 / FPS - 8)
    assert py_block.status == js["block@16"]["status"] == "match" and py_block.worst == 0, (py_block, js["block@16"])
    assert js["block@16"]["worst"] < 0.02, js["block@16"]
    for name, y in copies.items():
        py = A.compare(values, y, FPS).to_dict()
        assert js[f"{name}@1"]["status"] == py["status"], (name, js[f"{name}@1"], py)
        assert abs(js[f"{name}@1"]["worst"] - py["worst"]) < 0.02, (name, js[f"{name}@1"], py)
        assert js[f"{name}@16"]["status"] == py["status"], (name, js[f"{name}@16"], py)
    assert {js[f"{k}@16"]["status"] for k in ("aac64", "opus32", "late96")} == {"match"}
    assert js["late96@16"]["offset_ms"] in range(88, 105)
    assert js["spliced@16"]["status"] == "changed" and js["muted@16"]["status"] == "muted"
    assert js["silence@16"]["status"] == "missing"
    assert js["from8s@16"]["status"] == "match", js["from8s@16"]
    # The extension's setting is the fast one: well under the clip's 20 s.
    assert js["aac64@16"]["ms"] < 4000, js["aac64@16"]["ms"]


@pytest.mark.parametrize("rate", [44100, 48000])
def test_resampled_tab_sound_matches(tmp_path, clip, rate):
    _, n, values = clip
    hi = _decode(SAMPLE, rate)
    stereo_mono = hi.astype(np.float32)
    js = _run(tmp_path, [{"kind": "resample", "name": "r", "rate": rate, "chunk": 1024, "x": _b64(stereo_mono)}])["r"]
    y = np.frombuffer(base64.b64decode(js["y"]), dtype="<f4").astype(np.float64)
    assert abs(len(y) - len(hi) * A.FS / rate) < 0.05 * A.FS          # all of it, minus the tail
    r = A.compare(values, y, FPS)
    assert r.status == "match" and r.worst < 0.1 and abs(r.offset_ms) <= 4, r.to_dict()


def test_resampler_is_flat_to_the_top_band_and_stops_aliasing(tmp_path):
    rate = 48000
    t = np.arange(rate * 2) / rate
    tones = {f: np.sin(2 * np.pi * f * t) * 0.5 for f in (1000, 3400, 4600, 7000)}
    cases = [{"kind": "resample", "name": str(f), "rate": rate, "chunk": 960, "x": _b64(s)} for f, s in tones.items()]
    js = _run(tmp_path, cases)
    rms = {f: float(np.sqrt(np.mean(np.frombuffer(base64.b64decode(js[str(f)]["y"]), "<f4")[800:-800] ** 2)))
           for f in tones}
    ref = 0.5 / np.sqrt(2)
    assert abs(20 * np.log10(rms[1000] / ref)) < 0.1 and abs(20 * np.log10(rms[3400] / ref)) < 0.1, rms
    assert 20 * np.log10(rms[4600] / ref) < -50 and 20 * np.log10(rms[7000] / ref) < -50, rms
