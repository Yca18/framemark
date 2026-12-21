#!/usr/bin/env python3
"""
scripts/bench_audio.py — could a per-frame audio hash pass honest re-encodes and still catch edits?

A prototype for roadmap #30 (docs/design-30-audio.md). Nothing here is in the signing format.
For each clip it computes one 32-bit band-energy hash per video frame (30 fps): the sign of how
the energy difference between neighboring frequency bands changes from one frame to the next,
the classic Haitsma-Kalker fingerprint, plus a 1-bit "quiet" flag (signed frames more than 30 dB under the clip's loud parts). Then it compares:

* honest copies: AAC 128/64/32 kbit/s, HE-AAC 48 (macOS only), Opus 96/32, MP3 96, a 6 dB gain change, EBU loudness
  normalization to -14 LUFS (what YouTube aims at), and AAC -> Opus -> AAC in a row;
* edited copies, each then re-encoded to AAC 128 the way a re-upload would be: a 250 ms cut,
  300 ms inserted from elsewhere in the clip, 500 ms and 150 ms replaced with the same voice from
  2 s later, 500 ms replaced with a different voice, 400 ms muted, 500 ms made 6 dB louder, and
  the whole track delayed 250 ms (out of sync). Edits use 10 ms crossfades, as a careful editor
  would.

The verifier finds the copy's constant offset (encoder delay) within +-150 ms, then takes the
bit error rate (BER) per frame over the bits it trusts, and the mean over a sliding window of
K frames. A copy is flagged when any window's BER is above a threshold. The question is whether
one threshold passes every honest copy and flags every edit.

Usage::

    .venv/bin/python scripts/bench_audio.py clip1.wav clip2.wav ... --other other-voice.wav \\
        --json docs/bench/audio.json --md docs/bench/audio.md
"""

from __future__ import annotations

import argparse
import json
import subprocess
import tempfile
import time
from pathlib import Path

import numpy as np

FS = 8000                      # analysis rate: speech band, cheap
FPS = 30.0
BAND_LO, BAND_HI, NBANDS = 300.0, 3400.0, 33   # 33 bands -> 32 band differences -> 32 bits
WINDOWS_MS = (64, 128, 256)
SOFT = (0, 8)                  # how many of the copy's least confident bits per frame to skip
KS = (6, 15)                   # sliding window: 200 ms, 500 ms
OFFSETS_MS = range(-152, 153, 4)   # YouTube's HE-AAC stream arrives 96 ms late
QUIET_DB = 30.0                # quiet = more than 30 dB under the clip's 95th-percentile level
QUIET_MARGIN_DB = 6.0          # a copy counts as loud where signed was quiet only this far above the line
MASTER_SR = 44100

HONEST = {
    "aac128": ["-c:a", "aac", "-b:a", "128k"],
    "aac64": ["-c:a", "aac", "-b:a", "64k"],
    "aac32": ["-c:a", "aac", "-b:a", "32k"],
    "opus96": ["-ar", "48000", "-c:a", "libopus", "-b:a", "96k"],
    "opus32": ["-ar", "48000", "-c:a", "libopus", "-b:a", "32k"],
    "mp3_96": ["-c:a", "libmp3lame", "-b:a", "96k"],
    "heaac48": ["-c:a", "aac_at", "-profile:a", "4", "-b:a", "48k"],   # macOS AudioToolbox
    "gain-6dB": ["-af", "volume=-6dB", "-c:a", "aac", "-b:a", "128k"],
    "loudnorm": ["-af", "loudnorm=I=-14:TP=-1", "-ar", "44100", "-c:a", "aac", "-b:a", "128k"],
    "chain": None,             # aac128 -> opus96 -> aac64
}
EXT = {"aac": ".m4a", "aac_at": ".m4a", "libopus": ".ogg", "libmp3lame": ".mp3"}


def _has_encoder(name: str) -> bool:
    out = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
    return any(line.split()[1:2] == [name] for line in out.splitlines() if line.strip())


def _run(*args: str) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


def load(path: Path, sr: int = FS) -> np.ndarray:
    out = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(path), "-ac", "1",
                          "-ar", str(sr), "-f", "f32le", "-"], check=True, capture_output=True).stdout
    return np.frombuffer(out, dtype=np.float32).astype(np.float64)


def write_wav(x: np.ndarray, path: Path, sr: int = MASTER_SR) -> None:
    pcm = (np.clip(x, -1, 1) * 32767).astype("<i2").tobytes()
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "s16le", "-ar", str(sr),
                    "-ac", "1", "-i", "-", str(path)], input=pcm, check=True)


def encode(src: Path, name: str, work: Path) -> Path:
    if name == "chain":
        a = encode(src, "aac128", work)
        b = encode(a, "opus96", work)
        return encode(b, "aac64", work)
    args = HONEST[name]
    codec = args[args.index("-c:a") + 1]
    out = work / f"{src.stem}.{name}{EXT[codec]}"
    _run("-i", str(src), *args, str(out))
    return out


_BANDS: dict[int, np.ndarray] = {}


def _band_matrix(nfft: int) -> np.ndarray:
    if nfft not in _BANDS:
        freqs = np.fft.rfftfreq(nfft, 1 / FS)
        edges = np.geomspace(BAND_LO, BAND_HI, NBANDS + 1)
        m = np.zeros((len(freqs), NBANDS))
        for b in range(NBANDS):
            m[(freqs >= edges[b]) & (freqs < edges[b + 1]), b] = 1.0
        _BANDS[nfft] = m
    return _BANDS[nfft]


def fingerprint(x: np.ndarray, win_ms: int, n_frames: int | None = None, offset_s: float = 0.0):
    """Per video frame n: 32 bits, their confidence, and a quiet flag. Frame n's window is
    centered on the middle of frame n, (n + 0.5) / FPS (+ offset) seconds."""
    if n_frames is None:
        n_frames = int(len(x) / FS * FPS)
    win = int(win_ms / 1000 * FS) // 2 * 2
    nfft = 1 << (win - 1).bit_length()
    pad = np.pad(x, (win, win))
    centers = (((np.arange(-1, n_frames) + 0.5) / FPS + offset_s) * FS).astype(int) + win
    idx = centers[:, None] + np.arange(-win // 2, win // 2)[None, :]
    idx = np.clip(idx, 0, len(pad) - 1)
    frames = pad[idx] * np.hanning(win)[None, :]
    energy = (np.abs(np.fft.rfft(frames, nfft)) ** 2) @ _band_matrix(nfft) + 1e-12   # (N+1, 33)
    d = energy[:, :-1] - energy[:, 1:]
    f = d[1:] - d[:-1]                                                                 # (N, 32)
    scale = energy[1:, :-1] + energy[1:, 1:] + energy[:-1, :-1] + energy[:-1, 1:]
    conf = np.abs(f) / scale
    level = 10 * np.log10(energy[1:].sum(axis=1))
    above = level - (np.percentile(level, 95) - QUIET_DB)     # dB above the quiet line
    return f > 0, conf, above


def frame_ber(signed, copy, soft: int) -> np.ndarray:
    sb, _, sq = signed
    cb, cc, cq = copy
    n = min(len(sb), len(cb))
    sb, cb, cc, sq, cq = sb[:n], cb[:n], cc[:n], sq[:n], cq[:n]
    trust = np.ones_like(cb)
    if soft:
        weakest = np.argsort(cc, axis=1)[:, :soft]
        np.put_along_axis(trust, weakest, False, axis=1)
    ber = ((sb != cb) & trust).sum(axis=1) / trust.sum(axis=1)
    # Signed quiet: skip the frame unless the copy is clearly loud there (sound added to a
    # pause). Room hiss near the line flips back and forth in honest copies, hence the margin.
    # Signed loud: always compare the bits; a muted or replaced word fails on them.
    signed_quiet = sq < 0
    ber = np.where(signed_quiet & (cq < QUIET_MARGIN_DB), 0.0, ber)
    ber = np.where(signed_quiet & (cq >= QUIET_MARGIN_DB), 0.5, ber)
    return ber


def worst_window(ber: np.ndarray, k: int) -> float:
    if len(ber) < k:
        return float(ber.mean())
    return float(np.convolve(ber, np.ones(k) / k, mode="valid").max())


def find_offset(signed128, x: np.ndarray, n: int) -> float:
    best = (9.0, 0.0)
    for ms in OFFSETS_MS:
        c = fingerprint(x, 128, n, ms / 1000)
        best = min(best, (float(frame_ber(signed128, c, 0).mean()), ms / 1000))
    return best[1]


def edit_point(x: np.ndarray, sr: int) -> float:
    """A loud moment (speech, not a pause) between 35 % and 55 % of the clip."""
    hop = sr // 20
    rms = np.sqrt(np.convolve(x ** 2, np.ones(hop) / hop, mode="same"))
    lo, hi = int(len(x) * 0.35), int(len(x) * 0.55)
    return (lo + int(np.argmax(rms[lo:hi]))) / sr - 0.1


def _xfade_replace(x: np.ndarray, start: int, seg: np.ndarray, sr: int) -> np.ndarray:
    y = x.copy()
    n, f = len(seg), int(0.010 * sr)
    ramp = np.linspace(0, 1, f)
    seg = seg.copy()
    seg[:f] = seg[:f] * ramp + y[start:start + f] * (1 - ramp)
    seg[-f:] = seg[-f:] * ramp[::-1] + y[start + n - f:start + n] * ramp
    y[start:start + n] = seg
    return y


def tamper(name: str, x: np.ndarray, other: np.ndarray, sr: int) -> np.ndarray:
    t = edit_point(x, sr)
    s = int(t * sr)
    ms = lambda v: int(v / 1000 * sr)                      # noqa: E731
    later = s + 2 * sr if s + 2 * sr + ms(600) < len(x) else s - 2 * sr
    f = ms(10)
    if name == "cut250":
        ramp = np.linspace(1, 0, f)
        head, tail = x[:s].copy(), x[s + ms(250):].copy()
        head[-f:] = head[-f:] * ramp + tail[:f] * (1 - ramp)
        return np.concatenate([head, tail[f:]])
    if name == "insert300":
        ins = x[later:later + ms(300)].copy()
        ramp = np.linspace(0, 1, f)
        ins[:f] *= ramp
        ins[-f:] *= ramp[::-1]
        return np.concatenate([x[:s], ins, x[s:]])
    if name in ("splice500", "splice150"):
        n = ms(500 if name == "splice500" else 150)
        return _xfade_replace(x, s, x[later:later + n], sr)
    if name == "voice500":
        n = ms(500)
        seg = other[np.argmax(np.abs(other) > 0.02):][:n]
        seg = seg * (np.sqrt(np.mean(x[s:s + n] ** 2)) / (np.sqrt(np.mean(seg ** 2)) + 1e-9))
        return _xfade_replace(x, s, seg, sr)
    if name == "mute400":
        return _xfade_replace(x, s, np.zeros(ms(400)), sr)
    if name == "louder500":
        return _xfade_replace(x, s, x[s:s + ms(500)] * 2.0, sr)
    if name == "shift250":
        return np.concatenate([np.zeros(ms(250)), x])[:len(x)]
    raise ValueError(name)


STRESS = {"aac32"}         # below what platforms serve: reported, but doesn't set the threshold
NOT_MEANING = {"louder500"}  # a level change on one word: reported, not counted as a miss
TAMPERS = ("cut250", "insert300", "splice500", "splice150", "voice500", "mute400", "louder500", "shift250")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("clips", nargs="+", type=Path)
    ap.add_argument("--other", type=Path, required=True, help="a different voice, for voice500")
    ap.add_argument("--pair", nargs=2, action="append", default=[], metavar=("SIGNED", "EDITED"),
                    help="a hand-made edit: the signed original and the edited copy, same length; "
                         "the edited copy goes through every honest re-encode")
    ap.add_argument("--copy", nargs=2, action="append", default=[], metavar=("SIGNED", "COPY"),
                    help="an honest copy made elsewhere, such as a platform's own stream of an upload; "
                         "compared as it is, without re-encoding")
    ap.add_argument("--json", type=Path)
    ap.add_argument("--md", type=Path)
    a = ap.parse_args()

    other = load(a.other, MASTER_SR)
    honest = [h for h in HONEST if h != "heaac48" or _has_encoder("aac_at")]   # aac_at: macOS only
    rows = []          # one per (clip, copy): worst window BER per setting
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        for clip in a.clips:
            master = load(clip, MASTER_SR)
            src = work / f"{clip.stem}.wav"
            write_wav(master, src)
            x = load(src)
            n = int(len(x) / FS * FPS)
            signed = {w: fingerprint(x, w, n) for w in WINDOWS_MS}
            copies = [("honest", h, encode(src, h, work)) for h in honest]
            for t in TAMPERS:
                tw = work / f"{clip.stem}.{t}.wav"
                write_wav(tamper(t, master, other, MASTER_SR), tw)
                copies.append(("tampered", t, encode(tw, "aac128", work)))
            for kind, name, path in copies:
                y = load(path)
                off = find_offset(signed[128], y, n)
                row = {"clip": clip.stem, "kind": kind, "copy": name, "offset_ms": round(off * 1000)}
                for w in WINDOWS_MS:
                    c = fingerprint(y, w, n, off)
                    for soft in SOFT:
                        ber = frame_ber(signed[w], c, soft)
                        for k in KS:
                            row[f"w{w}_s{soft}_k{k}"] = round(worst_window(ber, k), 4)
                        row[f"w{w}_s{soft}_mean"] = round(float(ber.mean()), 4)
                rows.append(row)
                print(f"{clip.stem:22} {kind:8} {name:10} off={row['offset_ms']:+4d}ms  "
                      f"w128/s8/k6={row['w128_s8_k6']:.3f}", flush=True)

        for signed_path, edited_path in a.pair:
            sx = load(signed_path)
            n = int(len(sx) / FS * FPS)
            signed = {w: fingerprint(sx, w, n) for w in WINDOWS_MS}
            src = work / f"{Path(edited_path).stem}.wav"
            write_wav(load(edited_path, MASTER_SR), src)
            for h in honest:
                y = load(encode(src, h, work))
                off = find_offset(signed[128], y, n)
                row = {"clip": Path(signed_path).stem, "kind": "named", "copy": f"{Path(edited_path).stem}/{h}",
                       "offset_ms": round(off * 1000)}
                for w in WINDOWS_MS:
                    c = fingerprint(y, w, n, off)
                    for soft in SOFT:
                        ber = frame_ber(signed[w], c, soft)
                        for k in KS:
                            row[f"w{w}_s{soft}_k{k}"] = round(worst_window(ber, k), 4)
                rows.append(row)
                print(f"{row['clip']:22} named    {row['copy']:24} off={row['offset_ms']:+4d}ms  "
                      f"w64/s8/k6={row['w64_s8_k6']:.3f}", flush=True)

        for signed_path, copy_path in a.copy:
            sx = load(signed_path)
            n = int(len(sx) / FS * FPS)
            signed = {w: fingerprint(sx, w, n) for w in WINDOWS_MS}
            y = load(Path(copy_path))
            off = find_offset(signed[128], y, n)
            row = {"clip": Path(signed_path).stem, "kind": "real", "copy": Path(copy_path).name,
                   "offset_ms": round(off * 1000)}
            for w in WINDOWS_MS:
                c = fingerprint(y, w, n, off)
                for soft in SOFT:
                    ber = frame_ber(signed[w], c, soft)
                    for k in KS:
                        row[f"w{w}_s{soft}_k{k}"] = round(worst_window(ber, k), 4)
            rows.append(row)
            print(f"{row['clip']:22} real     {row['copy']:24} off={row['offset_ms']:+4d}ms  "
                  f"w128/s8/k6={row['w128_s8_k6']:.3f}", flush=True)

        x60 = np.tile(load(a.clips[0]), 4)[:60 * FS]
        speed = {}
        for w in WINDOWS_MS:
            t0 = time.perf_counter()
            fingerprint(x60, w)
            speed[w] = round(time.perf_counter() - t0, 3)

    settings = [f"w{w}_s{s}_k{k}" for w in WINDOWS_MS for s in SOFT for k in KS]
    summary = {}
    for st in settings:
        honest = [r[st] for r in rows if r["kind"] == "honest" and r["copy"] not in STRESS]
        thr = max(honest)
        stress = max(r[st] for r in rows if r["copy"] in STRESS)
        per_tamper = {}
        for t in TAMPERS:
            vals = [r[st] for r in rows if r["copy"] == t]
            per_tamper[t] = {"min": min(vals), "caught_at_honest_max": sum(v > thr for v in vals),
                             "of": len(vals)}
        counted = {t: p for t, p in per_tamper.items() if t not in NOT_MEANING}
        hardest = min(p["min"] for p in counted.values())
        named = [r[st] for r in rows if r["kind"] == "named"]
        real = [r[st] for r in rows if r["kind"] == "real"]
        summary[st] = {"honest_max": thr, "stress_max": stress, "tampers": per_tamper,
                       "named_min": min(named) if named else None,
                       "real_max": max(real) if real else None,
                       "margin": round(hardest - thr, 4),
                       "caught": sum(p["caught_at_honest_max"] for p in counted.values()),
                       "of": sum(p["of"] for p in counted.values())}

    result = {"fps": FPS, "bits_per_frame": 33, "bytes_per_second": round(33 * FPS / 8, 1),
              "seconds_to_hash_60s": speed, "summary": summary, "rows": rows}
    if a.json:
        a.json.write_text(json.dumps(result, indent=1) + "\n")
    if a.md:
        a.md.write_text(render_md(result, [c.stem for c in a.clips]))
    for st in settings:
        s = summary[st]
        print(f"{st:14} honest max {s['honest_max']:.3f}  margin {s['margin']:+.3f}  caught {s['caught']}/{s['of']}  " +
              " ".join(f"{t}={v['min']:.2f}" for t, v in s["tampers"].items()))


def r_rows(r: dict) -> list[dict]:
    return [row for row in r["rows"] if row["kind"] == "real"]


def render_md(r: dict, clips: list[str]) -> str:
    s = r["summary"]
    lines = ["# Audio hash benchmark (roadmap #30)", "",
             "Made by `scripts/bench_audio.py`; read with `docs/design-30-audio.md`. Clips: " +
             ", ".join(f"`{c}`" for c in clips) + ".", "",
             f"Hash: 32 band-energy bits + 1 quiet bit per video frame at {r['fps']:g} fps = "
             f"{r['bytes_per_second']} bytes a second before compression.", "",
             "Each cell is the worst sliding-window bit error rate (BER). *Honest max* is the "
             "highest over every honest copy of every clip, leaving out AAC at 32 kbit/s (below "
             "what platforms serve; its worst is in *AAC 32*). A threshold just above it passes "
             "them all. *Caught* counts edited copies whose worst window is above it, leaving out "
             "`louder500` (a level change, not a change of words). *Margin* is the hardest edit's "
             "BER minus the honest max: above zero, one threshold separates them. For each edit, "
             "the lowest worst-window BER over the clips (the hardest case) is shown.", "",
             "| Window | Skip weakest bits | Sliding window | Honest max | AAC 32 | Margin | Caught | " +
             " | ".join(next(iter(s.values()))["tampers"]) + " |",
             "|---|---|---|---|---|---|---|" + "---|" * len(next(iter(s.values()))["tampers"])]
    for st, v in s.items():
        w, so, k = st.split("_")
        lines.append(f"| {w[1:]} ms | {so[1:]} of 32 | {int(k[1:]) / 30 * 1000:.0f} ms | "
                     f"{v['honest_max']:.3f} | {v['stress_max']:.3f} | {v['margin']:+.3f} | {v['caught']}/{v['of']} | " +
                     " | ".join(f"{t['min']:.3f}" for t in v["tampers"].values()) + " |")
    if any(v["named_min"] is not None for v in s.values()):
        lines += ["", "**Hand-made edits** (`--pair`): the edited copy went through every honest re-encode; "
                  "*Lowest* is its lowest worst-window BER over those, against the same honest max.", "",
                  "| Window | Skip weakest bits | Sliding window | Honest max | Lowest | Caught |",
                  "|---|---|---|---|---|---|"]
        for st, v in s.items():
            w, so, k = st.split("_")
            lines.append(f"| {w[1:]} ms | {so[1:]} of 32 | {int(k[1:]) / 30 * 1000:.0f} ms | "
                         f"{v['honest_max']:.3f} | {v['named_min']:.3f} | "
                         f"{'yes' if v['named_min'] > v['honest_max'] else 'no'} |")
    if any(v["real_max"] is not None for v in s.values()):
        lines += ["", "**Real copies** (`--copy`), compared as they are: *Worst* is the highest "
                  "worst-window BER over them.", "", "| Copy | Offset |", "|---|---|"]
        lines += [f"| `{r['copy']}` ({r['clip']}) | {r['offset_ms']:+d} ms |" for r in r_rows(r)]
        lines += ["", "| Window | Skip weakest bits | Sliding window | Honest max | Worst real copy |",
                  "|---|---|---|---|---|"]
        for st, v in s.items():
            w, so, k = st.split("_")
            lines.append(f"| {w[1:]} ms | {so[1:]} of 32 | {int(k[1:]) / 30 * 1000:.0f} ms | "
                         f"{v['honest_max']:.3f} | {v['real_max']:.3f} |")
    lines += ["", "Seconds to hash 60 s of audio (one core, numpy): " +
              ", ".join(f"{w} ms window {t} s" for w, t in r["seconds_to_hash_60s"].items()) + ".", ""]
    return "\n".join(lines)


if __name__ == "__main__":
    main()
