# Verification markers: what goes in the frame

framemark has to answer two questions for every frame a viewer sees: *was this
frame signed by the creator*, and *is it in the right place in the video*. This
document compares the ways of doing that, both the ones framemark already had and
three new ones, measured with a repeatable benchmark (`scripts/bench_markers.py`).

**All six methods are supported**, and creators choose one with
`framemark sign --style …`. `framemark verify` and `framemark-player` detect
which one a video uses. There is no single right answer: the methods trade
visibility, robustness to re-encoding, and how self-contained the file is. The
[choosing a method](#choosing-a-method) section says which fits which situation.

| `--style` | What's in the picture | Where the signatures live |
|---|---|---|
| `qr` | QR code in a corner (~3.4 % of the frame at 720p) | in every frame |
| `chromawave` | 176 px ring seal in the bottom-right corner (2.6 %) | in every frame |
| `pixelcode` | fine grain (a luma pattern over the whole frame) | in every frame |
| `dctmark` *(new)* | visible texture (a low-frequency pattern over the whole frame, PSNR ≈ 37 dB) | segment manifest |
| `edgestrip` *(new)* | strip along the bottom edge, 1/90 of the frame height (8 px at 720p, 1.1 %) | segment manifest |
| `phash` *(new)* | nothing at all | segment manifest |

## What each method looks like

Frame 300 of the Apollo 11 sample (854×480), signed with each style. (These
screenshots predate the removal of the faint `demo.example` creator badge at
bottom left; signing no longer draws it.)

![All six styles side by side](screenshots/markers/overview.jpg)

| `--style` | Signed frame | Close-up | In `framemark-player` |
|---|---|---|---|
| `qr` | [frame](screenshots/markers/qr.jpg) | ![QR close-up](screenshots/markers/qr-detail.png) | [player](screenshots/markers/qr-player.jpg) |
| `chromawave` | [frame](screenshots/markers/chromawave.jpg) | ![chromawave close-up](screenshots/markers/chromawave-detail.png) | [player](screenshots/markers/chromawave-player.jpg) |
| `edgestrip` | [frame](screenshots/markers/edgestrip.jpg) | ![edgestrip close-up](screenshots/markers/edgestrip-detail.png) | [player](screenshots/markers/edgestrip-player.jpg) |
| `pixelcode` | [frame](screenshots/markers/pixelcode.jpg) | [difference ×20](screenshots/markers/pixelcode-detail.jpg) | [player](screenshots/markers/pixelcode-player.jpg) |
| `dctmark` | [frame](screenshots/markers/dctmark.jpg) | [difference ×20](screenshots/markers/dctmark-detail.jpg) | [player](screenshots/markers/dctmark-player.jpg) |
| `phash` | [frame](screenshots/markers/phash.jpg) | [difference ×20](screenshots/markers/phash-detail.jpg) | [player](screenshots/markers/phash-player.jpg) |

* **Close-ups** of `qr`, `chromawave` and `edgestrip` are the marker area at 4×
  zoom. The other styles have no one area to zoom into, so the close-up is the
  difference from the unsigned source frame, amplified 20×. That difference
  includes ordinary re-encode noise. `phash` adds no marker, so its image shows
  the noise floor; anything beyond it in `pixelcode` or `dctmark` is the mark.
* **Player** shots are the `framemark-player` view: baked-in markers painted
  over, status bar underneath. The status reflects a real `framemark verify` run
  on the same file. Painting over the chromawave seal leaves a visible smear,
  and it can cut into subtitles.

Regenerate them with `scripts/make_marker_screenshots.py`.

## Results

`scripts/bench_markers.py --frames 300` on the Apollo 11 sample, upscaled to a
1280×720 "master", marked, and encoded exactly as `framemark sign` does (libx264
CRF 18). Each condition then re-encodes that master the way a platform would.
The cell shows the share of frames that **verify**:

* `qr` / `chromawave` / `pixelcode`: the in-frame signature decodes, its Ed25519
  signature is valid, and it is the expected frame number.
* `dctmark` / `edgestrip` / `phash`: the frame's pHash matches the signed manifest
  entry it aligns to, and that entry is the expected frame (or one with an
  identical signed pHash, i.e. visually indistinguishable content).

edgestrip only reads a tag when every bit's two cells are at least
`edgestrip.MIN_MARGIN` (24) luma levels apart. Painted strips keep at least 92
(CRF 35 at 360p, CRF 28 at 240p), while reads off unmarked pictures always have a
pair within 1 level. Without that gate, about one read in 2^24 passes the CRC by
chance. On a dctmark video that showed up as a "foreign tag" and failed a
genuine frame. With the gate, edgestrip still reads its tag on 100% of frames in
every column below.

| scheme | footprint | PSNR | SSIM | sign ms/f | embed ms/f | verify ms/f | master | crf28 | crf35 | crf40 | 480p | 360p | yt720 | yt360 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| qr | 3.44% | 18.8 dB | 0.9646 | 1.77 | 15.5 | 12.3 | 100% | 100% | 100% | 0% | 93% | 61% | 100% | 15% |
| chromawave | 2.64% | 24.8 dB | 0.9749 | 1.13 | 4.4 | 4.5 | 100% | 0% | 0% | 0% | 0% | 0% | 2% | 0% |
| pixelcode | 0.00% | 29.2 dB | 0.5390 | 1.19 | 24.2 | 40.8 | 100% | 2% | 1% | 0% | 1% | 0% | 3% | 0% |
| dctmark | 0.00% | 37.4 dB | 0.9464 | 2.65 | 19.5 | 7.0 | 100% | 100% | 100% (tag 68%) | 100% (tag 2%) | 100% | 100% (tag 99%) | 100% | 100% (tag 99%) |
| edgestrip | 1.11% | 24.9 dB | 0.9844 | 1.83 | 0.2 | 2.6 | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| phash | 0.00% | 99.0 dB | 1.0000 | 5.76 | 0.0 | 1.3 | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 100% |

pHash same-video collision rate (frames within the match threshold of a signed frame >2 s away): 34.3 % with the 256-bit pHash at threshold 12 (format v2, current), vs. 99.7 % with the 64-bit pHash at threshold 10 (v1)

Notes on reading the table:

* **Footprint** is the share of the picture a marker covers up. PSNR/SSIM
  compare the marked frame with the unmarked one *before* encoding, so they
  measure the marker's own distortion. The markers that cover part of the
  picture have low PSNR because they replace pixels outright; the number says
  nothing about how distracting they are.
* **After encoding, on another clip.** On a 720p60 example (NASA SVS 5570, Earth), the signed
  file measured against the unsigned one gave about 36 dB for `dctmark` and about 40 dB above
  the strip for `edgestrip`, where the only change is one H.264 encode.
* **The legacy schemes got an assist.** `qr`, `chromawave` and `pixelcode` are
  tied to the master's pixel grid, so for the 480p/360p rows the frame was resized
  back to 1280×720 before decoding. A real verifier would have to guess that size.
  Without the assist they score 0 % on every downscale. The new schemes decode at
  whatever resolution arrives.
* **Cost.** "sign" is per-frame signing (Ed25519 + pHash; for segment schemes,
  one signature per 30 frames plus a per-frame pHash). "embed" is drawing or
  embedding the marker. "verify" is the per-frame decode + check, averaged over
  conditions. dctmark's embed is ~20 ms/frame at 720p and runs once at signing
  time; its decode is ~5.5 ms/frame. (Embed was 178 ms and decode 15 ms before the
  speed-ups in roadmap #21. The block DCT as matmuls left the marked pixels
  unchanged; the leaner full-resolution passes move a few pixels in a million by one
  level, and every survival figure stayed at 100 %. Tag-only shares at CRF 35/40 and 360p
  move by a few frames either way between such runs: x264 makes slightly different
  decisions when any input pixel changes.)

### What the numbers say

1. **chromawave and pixelcode only verify the as-signed file.** They hit 100 % on
   the CRF 18 master and roughly 0 % after *any* second encode, even the mild
   CRF 28 or a YouTube-like 720p re-encode. chromawave's decoder reads absolute
   luma levels of 3–4 px cells. pixelcode's reads the sign of neighboring-pixel
   differences. A second generation of quantization destroys both. The CLI help
   text used to call chromawave "robust to re-encoding/resizing"; it is not, and
   the help text now says so. Its seal is also 176×176 px (2.6 % of a 720p frame,
   6 % of a 480p one), not the ~32×32 px it is sometimes described as.
2. **QR is the most robust of the legacy schemes** (to CRF 35 and 720p bitrate
   caps), but it is also the most visible marker, and it falls apart at 360p.
3. **Carrying the full 64-byte signature in every frame is the root problem.**
   ~1000 bits/frame needs either a big visible block or a fine, fragile pattern.
   Moving the signatures out of the frame (one per second, in a manifest) and
   putting at most 64 bits in the picture is what makes the new schemes survive.
4. **dctmark needed one non-obvious design change.** A whole-picture mark whose
   payload changes every frame does not survive a re-encode at any strength
   that is still comfortable to watch. The encoder's inter-frame prediction
   treats the frame-to-frame change of the mark as residual noise and quantizes
   it away. On 30 sample
   frames at CRF 40, a per-frame pattern kept only ~10 % of its energy while the
   picture itself came through almost untouched. Holding the payload constant
   for a whole signed segment (the tag carries the *segment* index) lets
   prediction carry it forward. Soft-combining the last 8 frames at the
   verifier (`dctmark.TagAccumulator`) does the rest. The exact frame inside the
   segment comes from pHash alignment.
   Tag decode rate by embedding strength (720p). The per-frame rows used 30
   frames spread across the clip with blind single-frame decoding. The
   per-segment rows used 150 consecutive frames with `TagAccumulator`:

   | alpha | PSNR | CRF 28 | CRF 35 | CRF 40 | 480p | 360p | yt720 | yt360 |
   |---|---|---|---|---|---|---|---|---|
   | 24, per-frame payload | 44 dB | 0 % | – | 0 % | – | 0 % | – | 0 % |
   | 200, per-frame payload | 34 dB | – | – | 10 % | – | 70 % | – | 30 % |
   | 80, per-segment payload | 39.6 dB | 88 % | 13 % | 0 % | 89 % | 83 % | 99 % | 93 % |
   | **120, per-segment payload** (default) | 37 dB | 97 % | 56 % | 0 % | 100 % | 96 % | 100 % | 100 % |

   Where the tag fails, nothing breaks: those frames fall back to pHash-only
   alignment, which is why dctmark's *verified* column can be higher than its
   *tag* column.
5. **pHash survives everything, which is also its weakness.** Re-encodes move a
   frame's 64-bit pHash by at most 4 bits (CRF 40) and usually 0–2, so
   alignment by pHash "verifies" under every condition. But on this footage
   pHash barely tells frames apart. **99.7 % of the 300 benchmark frames (84 % of
   the full 600-frame clip) have a pHash within the 10-bit match threshold of
   some frame more than 2 s away.** Even at a 2-bit threshold it is 37 %.
   A 100 % "verified" for `phash` therefore means "consistent with the signed
   video", not "provably this exact frame". This affects every scheme that uses
   pHash as the content binding, including the per-frame ones once
   `check_content` is turned on. An exact in-frame index (`edgestrip`, and
   `dctmark` at segment granularity) restores ordering checks that pHash alone
   can't make. **Segment manifests now sign a 256-bit pHash** (format v2), which
   cuts this to 34 % of these 300 frames (~19 % of the full 600-frame clip) at its threshold of 12, with verification still at 100 % under every re-encode. See
   [Which perceptual hash](#which-perceptual-hash-pdq-vs-phash).

## Attack coverage

The README's table, per method. "Per-frame" = `qr`/`chromawave`/`pixelcode`;
"segment" = `dctmark`/`edgestrip`/`phash`.

| Attack | Per-frame signatures | Segment manifest |
|---|---|---|
| Reorder frames | `prev_hash` chain mismatch | Index discontinuity (tag or pHash alignment); segment chain for whole segments. **Gap:** reorders among frames with identical pHash (static shots) are invisible, and harmless for the same reason |
| Insert frames | Needs the creator's key | Inserted frame matches no signed pHash → `no_match`. Duplicating an adjacent near-identical frame is not flagged |
| Trim from beginning | Genesis hash mismatch on frame 0 | First frame aligns to index > 0 → `discontinuity` |
| Remove frames from middle | Chain break + seal | `discontinuity` at the gap |
| Trim from end | Seal `total_frames` mismatch / missing seal | Manifest seal signs `total_frames`; player/CLI report "last signed frame not reached" |
| Replace the seal | Ed25519 failure | Seal and every segment are Ed25519-signed and chained; any edit fails `SegmentManifest.verify()` |
| **Copy a valid marker onto other footage** | **Not detected today**: `check_content` defaults to `False` in `StreamVerifier`, so the CLI, player and viewer never compare the frame's pixels with its signed pHash | Always checked: every frame's pHash must match its signed entry |
| **Platform re-encode / resize** | `chromawave`/`pixelcode`: every frame unreadable (fails safe, but unverifiable). `qr`: survives mild re-encodes | Survives every condition in the table except dctmark's tag at CRF 40 (pHash still verifies) |
| **Re-sign someone else's copy** | The re-signer's QR / pixelcode replaces the original's. Payloads from another video or signer than the seal's are counted, and the CLI, SDK (`VerifyResult.foreign_frames`), player and viewer say "also carries another framemark signature" (amber) | The re-signer's dctmark / edgestrip tag goes over the original's. Checked against the original manifest, frames whose tag belongs to another video are counted (`SegmentStreamVerifier.foreign`, reported from `FOREIGN_MIN_FRAMES` = 3) and shown the same way. Pass/fail of the frames that match is unchanged. **Gap:** checked against the re-signer's manifest, the original's tag is overwritten and not seen |
| Strip the signatures | Can't, without removing the marker | **Platform re-encodes drop MP4 metadata.** The manifest then has to come from the sidecar or a creator-hosted URL (see below) |

Limits that apply to the segment schemes:

* **pHash is a weak content binding, both accidentally and adversarially.**
  Accidentally: see the collision rates above. Swapping in or splicing frames
  from elsewhere in the same video (or similar-looking footage) often lands
  within threshold of the expected frame, so with `--style phash` such edits
  can go unflagged in low-detail footage. Adversarially: someone who controls
  the pixels can craft different content with a nearby 64-bit hash. The
  per-frame schemes share this once `check_content` is on. A 256-bit pHash with
  a threshold of ~12 cuts accidental collisions roughly 4×; see
  [Which perceptual hash](#which-perceptual-hash-pdq-vs-phash).
* **Frame-rate conversion** (e.g. 60 → 30 fps) skips indices and reads as
  `discontinuity`. A tolerant mode that accepts constant-stride skips would fix
  this.
* **Letterboxing and pillarboxing** (a platform padding the picture to its canvas) are
  undone before hashing: `framemark.bars.BarCropper` finds uniform bars that are stable over
  the first frames and crops them in every segment verifier (CLI, player, viewer, SDK). The
  tags and the pHash then see the signed picture again (roadmap P6). The cost is about 15 ms for
  each of the first 8 frames at 1080×1920, then a slice per frame.

  <a id="bars"></a>**Bars that were signed.** Black above and below the subject can be part of
  the picture as signed (space footage: NASA's spinning Earth read as 62 px bars top and bottom,
  and the untouched signed file failed on all 720 frames, 2026-12-07). So the crop is settled
  against the manifest: each frame with bars is compared both ways against every signed pHash
  until only the full frame matches (the bars were signed: nothing is cropped from then on) or
  only the cropped one does (padding: keep cropping), for at most 90 such frames
  (`segments.SegmentStreamVerifier.crop`; the extension sends both feature sets and decides in
  `stream.settleBars`). Both are pictures of the same decoded frame and either must still match
  the manifest, so this only picks which picture is checked. Its cost is two pHashes per frame
  until settled, usually on the first frame. A signed picture with bars that a platform pads
  again in the same color still fails, since neither geometry is the signed one.
* **Cropping into the picture and aspect-ratio changes** shift dctmark's canonical
  grid and edgestrip's bottom edge, so both tags fail, and they change every pHash. This
  needs a crop-tolerant fingerprint (tile hashes).
* **Where the manifest comes from.** `framemark sign` writes it next to the video
  (`<video>.segments.json`) *and* into the MP4's metadata
  (`framemark_segments`, gzip+base64, ~45 bytes/frame). That keeps an
  as-distributed file self-authenticating, as the seal frame did. A
  platform re-encode drops container metadata, so for re-uploaded copies the
  verifier needs the manifest from somewhere else: the creator's site, or the
  key registry being built in parallel (look it up by creator id + video id; the
  in-frame tag carries a 16-bit video tag to pick the right one). This is the
  real cost of the segment approach. The in-frame per-frame schemes don't
  survive those re-encodes either, so in practice nothing is lost relative to
  today.

## Which perceptual hash? (PDQ vs. pHash)

`scripts/bench_hashes.py` compares the hash framemark signs today (`imagehash.phash`,
64 bits) with Meta's PDQ (256 bits, via the `pdqhash` package) and with a
256-bit pHash (`imagehash.phash(hash_size=16)`, same algorithm with 4× the
bits, to separate "more bits" from "a better algorithm"). All 600 frames of the
Apollo sample at 720p, hashed on the CRF 18 master and on every rendition from
the marker benchmark. Raw results: `docs/bench/hashes-720p-600f.{json,md}`.

| hash | bits | ms/frame | max drift under re-encode | threshold (drift + 1) | same-video collisions at that threshold | at the usual threshold |
|---|---|---|---|---|---|---|
| pHash-64 (today) | 64 | 2.4 | 4 (CRF 40) | 5 | 64.7 % | 83 % at 10 |
| **pHash-256** | 256 | 1.8 | 8 (CRF 40) | 9 | **6.3 %** | 82 % at 40 |
| PDQ | 256 | 13.4 | 16 (CRF 40), 12 at 480p | 17 | 26.7 % | 53 % at 31 |

"Same-video collisions" is the share of frames whose hash is within the
threshold of some frame more than 2 s away, i.e. a frame an attacker could
swap in without the content check noticing. How collisions grow as the
threshold is loosened for safety margin:

| threshold | pHash-64 | pHash-256 | PDQ |
|---|---|---|---|
| tight (drift + 1) | 64.8 % (5) | 6.3 % (9) | 26.7 % (17) |
| ~1.5× drift | 81.8 % (8) | 18.8 % (12) | 31.5 % (20) |
| 2× drift | 83.7 % (10) | 25.5 % (16) | 37.0 % (24) |

Findings:

* **More bits is what helps, not PDQ specifically.** pHash-256 separates frames
  about as well as PDQ (the median distance to the nearest frame more than 2 s
  away is 28 vs. 30 bits) but drifts *half* as much under re-encoding. PDQ is
  notably sensitive to downscaling (10–12 bits at 480p/360p, vs. 4 for
  pHash-256). So pHash-256's threshold can be tighter, and at any safe threshold
  it has fewer collisions than PDQ.
* **PDQ's quality score didn't help here.** It scored every frame 100 (the
  archival film grain gives it texture everywhere), so it flagged none of the
  frames that collide.
* **PDQ is 7× slower** (13 ms vs. 2 ms per frame at 720p) and adds a native
  dependency. pHash-256 is a one-argument change to a library framemark already
  uses.
* **No hash resolves adjacent frames.** Consecutive frames are within the
  threshold of each other 94–99 % of the time for every hash. The exact frame
  order still has to come from an in-frame index (`edgestrip`, `dctmark`'s
  segment tag) or from the chain, never from the hash.
* **Neither is attack-proof.** Both are public, differentiable-ish functions,
  and published attacks forge PDQ matches. These numbers are about *accidental*
  matches on real footage.

**Decision: PDQ was not added. Segment manifests now sign pHash-256 with a
threshold of 12** (1.5× the worst drift measured, ~19 % collisions vs. 84 % before).
This is manifest format `framemark-segments/2` (32 bytes of hash per frame
instead of 8, ~1 KB/s of video at 30 fps; v2 segment and seal signatures use their
own domain tags, so a v1 signature can't be relabeled as v2). Format
`framemark-segments/1` manifests (64-bit, threshold 10) still load and verify.
Caveat: this
is one clip of grainy, low-contrast archival footage, the hard case for any
perceptual hash. Re-run `bench_hashes.py` on a sharper modern clip before
settling the threshold. PDQ is still the right choice if framemark ever needs
to *interoperate* with industry hash-sharing (ThreatExchange, StopNCII), since
those exchange PDQ specifically.

## Tile hashes: UI drawn over the picture (format v3)

A screen recording of an app shows captions, a button column or a top bar over the video, and
the full-frame pHash then fails on every frame (docs/threat-model-adoption.md §4). Manifest
format `framemark-segments/3` also signs, per frame, a **4×4 grid of 64-bit tile pHashes**
(`segments.compute_tile_hashes`; the same DCT pHash as imagehash, batched). The v3 segment and
seal pre-images have their own domain tags (`FMSEG3`, `FMSEAL3`), so a v3 signature can't be
relabeled as v2. v1 and v2 manifests load and verify exactly as before, and with no tiles there
is no fallback. `framemark sign` writes v3.

**Rule** (`segments.tile_verdict`). The tile fallback is only consulted when the full-frame pHash fails, and
only for the expected frame (or the tagged one) and its ±2 s window, never the whole video.
A frame is **PARTIAL** when all three hold:

- every interior tile (the middle 2×2, covering the central 50 %×50 %) is within T = 11 bits;
- at least half the tiles match;
- every tile that differs lies on at most two sides of the frame.

A PARTIAL frame is never `OK`/valid. The CLI prints "PARTLY UNVERIFIED — … match except where
something is drawn over them (median N % of tiles matched)" in amber and exits 3. The player and
viewer show "~ Signed by …, except where something is drawn over it" in amber. Any failed frame
still makes the video red. Known limit: an edit confined to the outer ring (a corner, an edge
band) reads as an overlay. It is amber, not green, and its tile share is reported.

**Measurement** (`scripts/bench_tile_hashes.py`, 300 frames of the Apollo sample at 720p; raw
results in `docs/bench/tiles-720p-300f.json`). T is the worst tile drift over crf28, 480p, 360p
and YouTube-style 720p/360p, plus 1. At crf35/40, 64-bit tiles drift 14/32 bits, and those
tiles just fail (red, fail closed). Overlays were drawn on the master and re-encoded to 480p
crf23. "Partial" is the share of frames that pass the rule.

| grid / tile bits | T | sign ms/frame | nearby frames (1–5 apart) pass | same shot >2 s away pass | unrelated (mirrored) pass | caption | buttons | top bar | caption+buttons | central swap 30×30 % | face-size swap 20×20 % | compact bytes/frame (v2 → v3) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 3×3 / 64 | 7 | 2.0 | 85 % | 65 % | 0 % | 100 % | 100 % | 100 % | 93 % | 0 % | 0 % | 14 → 36 |
| 4×4 / 16 | 5 | 2.5 | 97 % | 92 % | 0 % | 100 % | 100 % | 100 % | 100 % | 29 % | **72 %** | 14 → 20 |
| **4×4 / 64** | 11 | 2.7 | 53 % | 10 % | 0 % | 100 % | 99.7 % | 100 % | 100 % | **0 %** | **0 %** | 14 → 67 |

4×4/16 is too coarse: it passes most central swaps. 3×3 has only one interior tile and
confuses far frames of the same shot. 4×4/64 tells far frames apart best, passes every overlay
and no swap, and adds ~67 bytes/frame compact (~2 KB/s at 30 fps, ~120 KB a minute), so no
sampling is needed for MP4 metadata. The registry stores only the anchor hash. Nearby frames
passing is expected (the index comes from continuity, as with the full hash). Since roadmap #16,
frames whose full pHash matches also hash their tiles for the interior check below.

### Interior tiles on frames whose full hash passes (roadmap #16)

The 256-bit full-frame pHash reports `OK` for most frames with a face-sized central swap
(20 %×20 %, another frame's pixels pasted in the middle): 84–89 % below. So for a **v3**
manifest, a frame whose full pHash matches signed frame N must also match N's **interior tiles**
(the middle 2×2 of the 4×4 grid, `segments.interior_tiles`), each within
`INTERIOR_THRESHOLDS[64]` = **15 bits**, none allowed to miss (`INTERIOR_MAX_MISSES = 0`).
Otherwise the frame is `content_mismatch` (method `tiles`): red, a failed frame in the CLI
(exit 1), the player, the viewer and the SDK (`FrameCheck.valid` is False). It is never amber.

**Re-sync in still shots.** In a near-static shot, consecutive frames have nearly the same pHash,
so alignment can't tell N from N+1 and keeps the expected position. After a dropped frame, or in
the extension's sampled playback, that position can be a frame or two off, and the interior
check then compares the wrong signed frame. On YouTube this turned 15 genuine frames of a valid
video red. So when the interior tiles miss frame N, the signed frames up to `RESYNC_FRAMES` = 2
away whose pHash also matches are tried, best pHash match first (nearest the expected position on
ties, as alignment does); the first whose interior tiles pass is where the stream
moves (`ok`, or `discontinuity` if that frame isn't the same content as the expected one).
Pixels that match none of them still fail. (Taking the nearest neighbor, lower index first, moved
a YouTube capture backwards behind playback; it stuck there and later jumped ahead, a false
discontinuity: `tests/fixtures/youtube_still_opening.json`.) A frame placed by an exact frame tag isn't moved. The
reach is kept at 2 so that frames can't be reordered within a still shot (a talking head)
unnoticed. Tests: `tests/test_interior_resync.py`, including a libx264 round trip.

The interior threshold is its own, looser than the fallback's T = 11, because here a miss means
*fail*, not "not amber": every honest rendition must clear it. Two exceptions keep honest copies
from failing on encoders that drift more (CI's Ubuntu x86_64 libx264 drifts further than macOS):

- **Flat tiles are skipped.** An interior tile whose gray standard deviation in the frame being
  verified is below `INTERIOR_FLAT_STD` = 2 (one flat color, such as a black sky) has no
  structure, so its pHash bits are float rounding noise: a black tile flipped 32 of 64 bits on
  x86 and none on macOS. Such a tile is not compared here, and it doesn't block a PARTIAL in the
  fallback. To hide an edit this way, the whole tile (a 25 %×25 % area) has to be painted one
  color.
- **Frames under 240 rows aren't checked.** Below `INTERIOR_MIN_HEIGHT` = 240 rows (after bar
  cropping) the tiles are too small to hash stably. On x86, honest copies of a 360p source drifted
  16 bits at 320×180 and 18–20 at 202×114 and 160×90, as far as a swap. Those frames get the
  full-pHash result only, as v2 does, so **a face swap in a video viewed below 240p is caught
  only as often as the full pHash catches it** (the "before" column). Bars are cropped first, so
  a 1080×1920 portrait copy of a landscape video counts at its picture height, not 1920.

**v1 and v2 manifests have no tiles and are unchanged**: the same frames pass as before. So
does any caller that passes only a precomputed pHash (`manifest_lookup.content_score`, which
ranks candidate manifests; the verdict is then computed from pixels).

**Measurement** (`scripts/bench_interior_tiles.py`, 150 frames of the Apollo sample; the
verifier end to end, letterbox crop included), on two encoders: macOS arm64 (ffmpeg 7.1) and
Ubuntu 24.04 x86_64 (apt ffmpeg 6.1.1, as in CI). Raw results: `docs/bench/interior-{1080,720}p-150f.json`
(macOS) and `interior-{1080,720}p-150f-linux-x86.json`. Cells are OK / amber (PARTIAL) / fail.
Overlays are drawn on the master and re-encoded to 480p CRF 23. The pillarbox copy is the master
scaled into 1080×1920 with black bars. "Worst" is the largest interior-tile distance on honest
frames (it must stay ≤ 15) and the smallest on swaps (it must stay above), over frames whose full
hash passed.

| rendition | master | macOS before → after | x86 before → after | worst interior bits (mac / x86) |
|---|---|---|---|---|
| master | 1080p | 100% / 0% / 0% → **100% / 0% / 0%** | 100% / 0% / 0% → **100% / 0% / 0%** | 0 / 0 |
| crf23 | 1080p | 100% / 0% / 0% → **100% / 0% / 0%** | 100% / 0% / 0% → **100% / 0% / 0%** | 6 / 6 |
| crf28 | 1080p | 100% / 0% / 0% → **100% / 0% / 0%** | 100% / 0% / 0% → **100% / 0% / 0%** | 6 / 8 |
| crf35 | 1080p | 100% / 0% / 0% → **100% / 0% / 0%** | 100% / 0% / 0% → **100% / 0% / 0%** | 14 / 12 |
| 720p | 1080p | 100% / 0% / 0% → **100% / 0% / 0%** | 100% / 0% / 0% → **100% / 0% / 0%** | 8 / 6 |
| 480p | 1080p | 100% / 0% / 0% → **100% / 0% / 0%** | 100% / 0% / 0% → **100% / 0% / 0%** | 10 / 8 |
| 360p | 1080p | 100% / 0% / 0% → **100% / 0% / 0%** | 100% / 0% / 0% → **100% / 0% / 0%** | 12 / 12 |
| 240p | 1080p | 100% / 0% / 0% → **100% / 0% / 0%** | 100% / 0% / 0% → **100% / 0% / 0%** | 12 / 12 |
| 180p | 1080p | 100% / 0% / 0% → **100% / 0% / 0%** | 100% / 0% / 0% → **100% / 0% / 0%** | 16 / 12 |
| yt720 | 1080p | 100% / 0% / 0% → **100% / 0% / 0%** | 100% / 0% / 0% → **100% / 0% / 0%** | 6 / 6 |
| yt360 | 1080p | 100% / 0% / 0% → **100% / 0% / 0%** | 100% / 0% / 0% → **100% / 0% / 0%** | 8 / 12 |
| pillarbox | 1080p | 100% / 0% / 0% → **100% / 0% / 0%** | 100% / 0% / 0% → **100% / 0% / 0%** | 10 / 10 |
| caption | 1080p | 0% / 100% / 0% → **0% / 100% / 0%** | 0% / 100% / 0% → **0% / 100% / 0%** | – / – |
| buttons | 1080p | 0% / 100% / 0% → **0% / 100% / 0%** | 0% / 100% / 0% → **0% / 100% / 0%** | – / – |
| topbar | 1080p | 0% / 100% / 0% → **0% / 100% / 0%** | 0% / 100% / 0% → **0% / 100% / 0%** | – / – |
| caption+buttons | 1080p | 0% / 99% / 1% → **0% / 99% / 1%** | 0% / 100% / 0% → **0% / 100% / 0%** | – / – |
| swap20 | 1080p | 89% / 0% / 11% → **0% / 0% / 100%** | 85% / 0% / 15% → **0% / 0% / 100%** | ≥16 / ≥18 |
| swap20 360p | 1080p | 87% / 0% / 13% → **0% / 0% / 100%** | 85% / 0% / 15% → **0% / 0% / 100%** | ≥18 / ≥16 |
| swap20 240p | 1080p | 85% / 0% / 15% → **0% / 0% / 100%** | 86% / 0% / 14% → **0% / 0% / 100%** | ≥18 / ≥16 |
| swap20 180p | 1080p | 87% / 0% / 13% → **87% / 0% / 13%** | 87% / 0% / 13% → **87% / 0% / 13%** | ≥18 / ≥18 |
| swap30 | 1080p | 43% / 0% / 57% → **0% / 0% / 100%** | 45% / 0% / 55% → **0% / 0% / 100%** | ≥20 / ≥20 |
| swap30x40 | 1080p | 9% / 0% / 91% → **0% / 0% / 100%** | 8% / 0% / 92% → **0% / 0% / 100%** | ≥26 / ≥26 |
| master | 720p | 100% / 0% / 0% → **100% / 0% / 0%** | 100% / 0% / 0% → **100% / 0% / 0%** | 0 / 0 |
| crf23 | 720p | 100% / 0% / 0% → **100% / 0% / 0%** | 100% / 0% / 0% → **100% / 0% / 0%** | 8 / 6 |
| crf28 | 720p | 100% / 0% / 0% → **100% / 0% / 0%** | 100% / 0% / 0% → **100% / 0% / 0%** | 8 / 8 |
| crf35 | 720p | 100% / 0% / 0% → **100% / 0% / 0%** | 100% / 0% / 0% → **99% / 0% / 1%** | 14 / 18 |
| 720p | 720p | 100% / 0% / 0% → **100% / 0% / 0%** | 100% / 0% / 0% → **100% / 0% / 0%** | 8 / 6 |
| 480p | 720p | 100% / 0% / 0% → **100% / 0% / 0%** | 100% / 0% / 0% → **100% / 0% / 0%** | 8 / 6 |
| 360p | 720p | 100% / 0% / 0% → **100% / 0% / 0%** | 100% / 0% / 0% → **100% / 0% / 0%** | 10 / 8 |
| 240p | 720p | 100% / 0% / 0% → **100% / 0% / 0%** | 100% / 0% / 0% → **100% / 0% / 0%** | 12 / 14 |
| 180p | 720p | 100% / 0% / 0% → **100% / 0% / 0%** | 100% / 0% / 0% → **100% / 0% / 0%** | 16 / 20 |
| yt720 | 720p | 100% / 0% / 0% → **100% / 0% / 0%** | 100% / 0% / 0% → **100% / 0% / 0%** | 6 / 6 |
| yt360 | 720p | 100% / 0% / 0% → **100% / 0% / 0%** | 100% / 0% / 0% → **100% / 0% / 0%** | 8 / 8 |
| pillarbox | 720p | 100% / 0% / 0% → **100% / 0% / 0%** | 100% / 0% / 0% → **100% / 0% / 0%** | 8 / 6 |
| caption | 720p | 0% / 100% / 0% → **0% / 100% / 0%** | 0% / 100% / 0% → **0% / 100% / 0%** | – / – |
| buttons | 720p | 0% / 99% / 1% → **0% / 99% / 1%** | 0% / 100% / 0% → **0% / 100% / 0%** | – / – |
| topbar | 720p | 0% / 100% / 0% → **0% / 100% / 0%** | 0% / 100% / 0% → **0% / 100% / 0%** | – / – |
| caption+buttons | 720p | 0% / 100% / 0% → **0% / 100% / 0%** | 0% / 100% / 0% → **0% / 100% / 0%** | – / – |
| swap20 | 720p | 84% / 0% / 16% → **0% / 0% / 100%** | 80% / 0% / 20% → **0% / 0% / 100%** | ≥18 / ≥18 |
| swap20 360p | 720p | 83% / 0% / 17% → **0% / 0% / 100%** | 85% / 0% / 15% → **0% / 0% / 100%** | ≥18 / ≥16 |
| swap20 240p | 720p | 86% / 0% / 14% → **0% / 0% / 100%** | 81% / 0% / 19% → **0% / 0% / 100%** | ≥18 / ≥18 |
| swap20 180p | 720p | 83% / 0% / 17% → **83% / 0% / 17%** | 81% / 0% / 19% → **81% / 0% / 19%** | ≥16 / ≥18 |
| swap30 | 720p | 45% / 0% / 55% → **0% / 0% / 100%** | 39% / 0% / 61% → **0% / 0% / 100%** | ≥24 / ≥18 |
| swap30x40 | 720p | 8% / 0% / 92% → **0% / 0% / 100%** | 9% / 0% / 91% → **0% / 0% / 100%** | ≥26 / ≥26 |

At CRF 35 (outside the realistic set) one x86 frame of the 720p master drifted 18 bits and fails:
fail closed. Timing is from the macOS run; the x86 run was emulated.

Cost: one tile-hash pass per verified frame, which was zero before (tiles were only hashed on
the failure path). Measured inside the bench: ~3.7 ms at 1080p, ~2.0 ms at 720p, ~1 ms at 480p
and below.

Known limits: an edit smaller than a face (a few % of the frame), one on the outer ring of tiles,
one that paints a whole interior tile flat, or any edit in a copy under 240 rows can still pass
the interior check. Edits on the outer ring read as amber at best.

### Low-confidence bits: near-blank footage

A pHash bit says whether one DCT coefficient is above or below the median of its block. Where
the picture is nearly blank (glare, a dark sky, a bright dot on black) many coefficients sit
close to the median, and any re-encode flips their bits. Honest copies of NASA's Artemis I
launch footage drifted 10–18 bits on the full pHash in the dark sky after liftoff and 10–22 on
an interior tile in sun glare, and every one of the 18 re-encodes below failed.

So the verifier doesn't count a bit whose coefficient, **in the frame being checked**, is within a
margin of its block's median (`segments.confident_mask`):

- **Full pHash** (`PHASH_SOFT[256]`): margin 400, at most **96** of the 256 bits skipped.
- **Tiles** (`TILE_SOFT[64]`): margin 60, at most **32** of 64 bits skipped, and only when at
  least **24** of the tile's coefficients are within the margin. Any small change flips the
  near-median bits first, an edit as much as a re-encode. Skipping them on every tile let 19 %
  of face-swapped Apollo frames pass the interior check, because those tiles drift 16–20 bits,
  just over the limit. A tile with fewer near-median coefficients is textured, and textured
  tiles count every bit as before. (A gray-std cutoff in place of the count didn't work:
  Apollo's dark interior tiles have std 4–20, the same as the Artemis glare.)

The bits nearest the median are skipped first, ties to the lower index. Thresholds are
unchanged. Margins are in each hash's own DCT units. The signed hashes and the manifest format
are unchanged too, so **videos already signed benefit**. v1's 64-bit pHash, 16-bit tiles, the crop
path (format v4) and a caller passing only a precomputed pHash count every bit. The extension
computes the same masks in WASM (`fm_phash_mask`, `fm_tiles_mask`), and
`tests/test_extension_parity.py` checks they are bit for bit the same.

**Whole videos** (`scripts/bench_soft_bits.py`). Each clip is signed with a throwaway key in
both styles, re-encoded with libx264 (short side 1080 at CRF 23, 720 at CRF 28 and 480 at
CRF 30), and attacked: `swap20` replaces the center 20 %×20 % with the picture 10 s later, and
`blur30` blurs the center 30 %×30 %. Each copy is then verified as `framemark verify` does. The
table shows frames not ok; raw results are in `docs/bench/soft-bits.json` and
`soft-bits-main.json`. Run on macOS arm64.

| clip (1,499 frames; Apollo 600) | honest copies, before → after | swap20, before → after | blur30, before → after |
|---|---|---|---|
| Artemis launch, 1920×1080 | 6–133 → **0** (all 6 fail → pass) | 1,498 → 1,494–1,496 (fail) | 21–38 → 0 |
| Artemis pad, 1080×1920 | 1–58 → **0** (all 6 fail → pass) | 1,497–1,498 → 1,497 (fail) | 37–85 → 0 |
| Artemis Banana Creek, 1080×1920 | 115–719 → **0** (all 6 fail → pass) | 1,498 → 1,498 (fail) | 235–377 → 0 |
| Apollo sample | 0 → 0 | 369–383 → 361–364 (fail) | 0–1 → 0–1 |

Before this change, the Artemis blur copies failed only on the same near-blank frames that
failed the honest copies, so they were never caught on their own. **A blurred center isn't
detected, before or after**: blur removes fine detail, which a pHash mostly ignores (Apollo:
0 frames flagged before and after). Swapped Apollo frames are flagged slightly less often
(about 2–5 % fewer); every swapped video still fails.

**Face-sized swaps** (`scripts/bench_interior_tiles.py`, 720p master, 150 frames; raw results in
`docs/bench/interior-720p-150f-soft-bits.json` and `-linux-x86.json`). On macOS every
swap20/swap30/swap30x40 frame at 240 rows and above still fails, as before. On CI's x86
libx264, 1 of 150 swap20 frames at 720p now passes; the video still fails. Below 240 rows,
where only the full pHash is checked, 140 of 150 swap20 frames pass (125 before; x86: 143
against 121). Honest renditions are unchanged, except that one frame of the `topbar` overlay
reads ok instead of amber, and the CRF 35 copy's one false discontinuity on macOS is gone.

## Vertical and square crops (format v4)

Most landscape video is re-posted as a center-cropped 9:16 (Shorts, Reels, TikTok) or 1:1 copy,
and every frame of such a copy fails the full-frame hash and the tiles (roadmap #24). Manifest
format `framemark-segments/4` also signs, per frame, the
pHash and 4×4 tile hashes of a **crop window**: the middle 70 % of the center 9:16 crop, full
height (`segments.compute_crop_hashes`; 0.39 × the frame height wide, about 22 % of a 16:9
frame). The window geometry and the signed frame size are part of the signed payload (domain
tags `FMSEG4`, `FMSEAL4`); v1-v3 manifests load and verify exactly as before. `framemark sign`
writes format 4 by default for any landscape or square source at least 720 px tall
(`segments.signs_crops`), format 3 otherwise; `--no-crops` turns it off. It costs ~5 ms and
~60-130 gzip bytes per frame.

**Verifier.** A frame clearly narrower than the signed one (`CROP_NARROWER`) is reduced once to
its **crop strip** (`segments.crop_strip`: gray, 128 rows, as wide as it would be at 720 rows),
and a signed-window-wide cut is slid across the strip a pixel at a time, nearest the last
position found first, so after the first frame only a few positions are tried. The strip is
all the search needs, so the browser extension keeps one per frame instead of pixels. A position counts when its
pHash is within 12 bits of a signed window near the expected frame (that frame is tried first:
in a pan, the next frame's window sits a few pixels away), and its tiles pass: the worst
interior tile within 24 bits, the others within 18 (`CROP_INTERIOR_WORST`, `CROP_INTERIOR_REST`),
and edge tiles as in `tile_verdict`. A caption over the crop moves the window's pHash too far to
locate it, so when no position matches, the expected frame's tiles are tried near the last
position (or the center) without the pHash, as full frames fall back to tiles; only if some
edge tile differs, so that an overlay explains the pHash miss (with every edge intact the
change is in the middle, which the pHash gate is there to catch). The frame is then
**CROPPED**: amber, never green, because what was cut away wasn't checked. Any full-height crop
that contains the window qualifies: 9:16 up to ~3 % of the width off center, 1:1 much further.
A frame the same shape as the signed one never takes this path, so a full-width copy with its
sides replaced still fails.

Results (`scripts/bench_crops.py`, 4 clips × 300 frames at 720p; [docs/bench/crops.md](bench/crops.md)):

| Copy | Full-frame hashes | Crop window + search (pHash / verifier accepts) |
|---|---|---|
| 9:16 1080×1920 3 Mb/s, 720×1280 1.2 Mb/s | 0 % | 100 % / 100 % |
| 9:16 360×640 400 kb/s | 0 % | 100 % / 100 % |
| 9:16 0.5-3 % off center | 0 % | 100 % / 100 % |
| 9:16 5 % / 10 % off center | 0 % | 5 % / 2 %, 0 % |
| 9:16 with a caption | 0 % | 0 % / 100 % (tile fallback) |
| 9:16 with a face-sized swap | 0 % | 7 % / 5 % (the video fails) |
| Unrelated clips (2.16 M pairs) | | 0 false matches |

Same clip more than 2 s away: 1.2 % of window positions within the pHash threshold (low-detail footage), so
the search only looks near the expected frame, as the full-frame alignment does.

The interior rule (`scripts/bench_crop_interior.py`, 150 frames of the Apollo sample; a whole
video fails on one bad frame, so honest copies must pass every frame and swaps only need to
fail on most):

| Copy | CRF | pHash passes | Worst interior tile p95 / max | 2nd worst p95 / max | Frames passing |
|---|---|---|---|---|---|
| honest | 26 | 100 % | 16 / 20 | 12 / 16 | 100 % |
| honest | 32 | 99 % | 20 / 22 | 16 / 18 | 99 % |
| swap 30 % × 20 % of the crop | 26 | 3 % | 38 / 40 | 32 / 34 | 0 % |
| swap 20 % × 15 % | 26 | 11 % | 36 / 38 | 28 / 36 | 3 % |
| swap 15 % × 10 % | 26 | 29 % | 36 / 42 | 28 / 30 | 5 % |

The window's tiles are narrow (70 × 180 px at 720 rows), so they drift more than full-frame
tiles; at 360 rows honest copies drifted 16-22 bits, as far as a swap, which is why crops are
only signed from 720p sources.

**Finding a crop's manifest.** Neither in-picture tag survives a 9:16 crop (dctmark and
edgestrip both read 0 %), and platforms strip the MP4 metadata. So when no tag decodes,
verifiers ask the registry's **frame index** (docs/trust-registry.md §4.15, phase 2;
`manifest_lookup.lookup_by_frames`): 16-bit buckets of the window hash of 10 frames, at the
center of the strip and 3 px either side, matched against every 6th frame of each published
format-4 manifest. Trimmed copies work; centered crops are found 8-10 query frames out of 10
([bench/frame-index.md](bench/frame-index.md)). A crop more than ~0.5-1 % off center may not be
found that way, though it still verifies with a manifest from a sidecar or metadata.

Known limits: a crop that also zooms, and a letterboxed 9:16 copy that keeps the full width, fail
as before. The search costs up to ~120 window pHashes on a frame that matches nothing.

## Choosing a method

| If you… | Use | Why |
|---|---|---|
| distribute the file yourself and want it fully self-contained, with nothing drawn on it | `dctmark` | A visible texture, no graphic. Manifest rides in the MP4 metadata. Survives the CDN/player re-encodes you control |
| have no special need, expect re-uploads to social platforms, or want the cleanest picture | `edgestrip` + publish the manifest (both the default) | 1.1 % of the frame along the bottom edge (where a player's progress bar sits), survives everything tested including CRF 40 |
| can't modify the pixels at all | `phash` | Zero change to the picture. Relies entirely on the manifest *and* on pHash discriminating frames, which is weak for low-detail footage (see above) |
| need compatibility with existing signed videos / verifiers | `qr` | The most robust legacy scheme. Biggest visual cost |
| — | `chromawave` | **Deprecated** for signing (`framemark sign` warns; removal planned). Existing videos still verify |
| — | `pixelcode` | Kept for compatibility. Only verifies the exact as-signed file |

**`edgestrip`** is the default for new videos (since framemark 0.4.0). Its exact
per-frame index read on 100 % of frames in every condition tested, including
CRF 40, and it leaves everything above the bottom 1.1 % of the picture alone.
**`dctmark`** is the alternative when a strip isn't wanted. It covers nothing
up but adds a visible texture (PSNR 37 dB, low-frequency, luma-only); it also
verifies on 100 % of frames under every tested condition, falling back to pHash
wherever its own tag doesn't read (CRF 35–40). Its tag survives something laid
over the bottom edge, which `edgestrip`'s doesn't; cropping that edge off
breaks both. `dctmark` was the default before 0.4.0, and `qr` before segment
manifests became anchorable; pass `--style` to pick either.

## Player and viewer

Verification state no longer sits on top of the picture.

* `framemark-player` draws a one-line **status bar below the video**:
  `✓ Signed by creator · creator (registry) · domain verified · frame 120 via segment-tag`
  in green, amber for "partly unverified" or a lookalike name ("! looks like …"), red for
  "changed since signing / not from creator". It says *signed by*, never "verified":
  a signature proves who published the frames, not that they are true. This
  replaces the label block, the identity pill and the full-width red warning
  banner that used to cover the middle of the frame.
* A video whose frames also carry a mark from another video or signer (a re-signed
  copy) reads `! Signed by creator · also carries another framemark signature`, amber.
  A failure stays red and gets the same note.
* Signing no longer draws the **moving creator badge**. It was never part of what is
  signed or verified, so videos that still carry it verify as before.
* Baked-in visible markers (chromawave's seal, edgestrip) are **painted over for
  display** (cheap quarter-resolution inpaint, ~1 ms). Verification always runs on
  the untouched frame.
* **`M` toggles "show marker"** (or start with `--show-marker` / `--debug`). It
  shows the raw marker, outlines where it is, and adds the per-frame debug label
  (status, index, pHash distance, tag vs. pHash).
* The player finds a segment manifest automatically (`<video>.segments.json` or
  the MP4 metadata), or takes `--segments PATH`.
* `framemark-viewer` (Tk) got the same treatment: a status label under the video
  instead of the on-frame badge and the overlay banner, plus the `M` toggle. It
  verifies segment-manifest videos the same way as the player, through the shared
  `framemark/segment_playback.py`: the manifest is found automatically or given with
  `--segments PATH`, the key comes from the manifest when `--key` is omitted, and the
  end of the video reports "reached last signed frame" or "TRIMMED (last signed
  frame not seen)".

## When the metadata is gone: fetching the manifest by tag

A re-encode (any platform upload, or `ffmpeg -map_metadata -1`) keeps the in-picture tag but
drops the `udta` manifest. `framemark sign` with a registry publishes the manifest
(`POST /v1/manifests`); `framemark verify`, the player and the viewer decode the tag from the
first frames and fetch candidates from `--manifest-mirror` and then the registry. Because the
tag is only 16 bits, several manifests can share it; the verifier keeps the one whose
signatures verify, whose key it trusts, and whose pHashes match the frames, then verifies it
fully. Fetching never relaxes verification: a forged manifest served for the tag fails
(`tests/test_manifest_lookup.py`). Details, privacy trade-off: `trust-registry.md` §4.14.
`phash`-style videos carry no tag, so they can't be looked up.

## C2PA (Content Credentials) record

With `framemark[c2pa]` installed (`c2pa-python`), `framemark sign` also embeds a C2PA manifest
in the output MP4 (`framemark/c2pa_export.py`), next to the `udta` manifest. It records:

- the creator id as author (`stds.schema-org.CreativeWork`);
- `c2pa.opened` (the unsigned input, as a `parentOf` ingredient) then `c2pa.edited` (framemark
  embedded its marker). C2PA requires a `digitalSourceType` on `c2pa.created`, and framemark
  makes no provenance claim until roadmap P5, so it uses opened/edited and makes none;
- `org.framemark.manifest`: `{format: "framemark-c2pa/1", seal_hash, video_tag, creator_id,
  key_id, registry, manifest_format}`, pointing at the framemark manifest.

It is signed with the creator's Ed25519 key (C2PA allows Ed25519) under a certificate chain
framemark makes at signing time: an end-entity certificate for the creator's key, issued by a
throwaway CA key that is discarded. **C2PA validators therefore report
`signingCredential.untrusted`** (Adobe's inspect tool shows an unknown signer). That is the
accurate reading: the record is the creator's claim. `framemark verify` reports it as
"untrusted signer (not on the C2PA trust list)", says whether it names this framemark
manifest, and never lets it change the verdict.

To be shown as a known signer later, the record must be signed with a certificate that chains
to a CA on the C2PA trust list: either one issued to each creator (the creator's Ed25519 key in
a CSR, if the CA accepts Ed25519; many issue only ECDSA, which would need a second key), or one
issued to framemark as a hosted signer that signs on the creator's behalf. Either is a change
to `_cert_chain` and a new setting, not to the framemark formats.

**Interaction with `udta`, measured** (`tests/test_c2pa_export.py`): the C2PA box is added last,
after `embed_in_mp4`, and the `udta` manifest survives it. Any later ffmpeg pass, even a
lossless remux (`-c copy`), drops the C2PA record (ffmpeg doesn't copy the C2PA `uuid` box) while
keeping `udta`; embedding `udta` after C2PA would drop the record the same way. A re-encode
drops both. So C2PA covers untouched files only; the in-picture tag plus the manifest lookup
covers the rest. Editing any byte of the media makes the C2PA record invalid (its hash binding),
which `verify` reports.

## Signing speed

`framemark sign --style dctmark` (the default before 0.4.0) on 300 frames of the Apollo sample scaled to each
height, on an M3 Max (`scripts/bench_sign.py`, roadmap #21). The first table is end to
end: decode, badge, mark, hash, encode, manifest. Every output verifies with the stock
verifier and is byte-identical whatever the worker count. The second table times each stage
in one process. The encoder runs in its own process, in parallel with the rest.

`apollo11_one_small_step.mp4`, 300 frames, arm64 arm 16 CPUs, Python 3.13.13.

| height | workers | wall | ms/frame | × real time | verifies | same bytes as first |
|---|---|---|---|---|---|---|
| 480p | 1 | 8.59 s | 28.62 | 1.16× | 300/300 intact | yes |
| 480p | 4 | 3.22 s | 10.74 | 3.1× | 300/300 intact | yes |
| 480p | 8 | 2.61 s | 8.71 | 3.83× | 300/300 intact | yes |
| 720p | 1 | 22.63 s | 75.44 | 0.44× | 300/300 intact | yes |
| 720p | 4 | 6.1 s | 20.33 | 1.64× | 300/300 intact | yes |
| 720p | 8 | 4.71 s | 15.7 | 2.12× | 300/300 intact | yes |
| 1080p | 1 | 34.42 s | 114.72 | 0.29× | 300/300 intact | yes |
| 1080p | 4 | 15.27 s | 50.89 | 0.65× | 300/300 intact | yes |
| 1080p | 8 | 9.56 s | 31.85 | 1.05× | 300/300 intact | yes |

| stage (one process), ms/frame | 480p | 720p | 1080p |
|---|---|---|---|
| dctmark embed | 22.33 | 44.80 | 92.90 |
| badge (PIL) | 2.23 | 4.72 | 10.78 |
| pHash-256 (imagehash) | 1.43 | 1.69 | 3.49 |
| tile hashes 4x4 | 1.08 | 1.98 | 3.59 |
| decode (OpenCV) | 0.30 | 0.45 | 0.89 |
| frame to bytes | 0.03 | 0.17 | 0.27 |
| manifest build + sign | 0.00 | 0.00 | 0.00 |
| python stages total | 27.39 | 53.83 | 111.92 |
| ffmpeg libx264:medium (separate process) | 2.82 | 9.72 | 11.07 |
| ffmpeg libx264:veryfast (separate process) | 1.09 | 4.94 | 4.23 |

- **Real time is 33.3 ms/frame** (30 fps). With 8 workers, 1080p just makes it; 480p and 720p
  run at 3.8× and 2.1×.
- **12 workers is no faster than 8.** Past 8 the parent process (decode, copy into shared
  memory, pipe to ffmpeg) and the x264 encoder are the limit, so the default stops at 8.
- **Step 3 of #21** (after this table was measured) roughly halves the per-frame work in one
  process: the full-resolution passes in `embed_bits` run on uint8 with OpenCV, and the badge
  is drawn once. One process, ms/frame, before → after:

  | stage | 480p | 720p | 1080p |
  |---|---|---|---|
  | dctmark embed | 22.3 → 13.0 | 44.8 → 23.0 | 92.9 → 41.3 |
  | badge (with the BGR→RGB copy) | 2.2 → 0.2 | 4.7 → 0.2 | 10.8 → 0.3 |
  | all Python stages | 27.4 → 16.4 | 53.8 → 27.6 | 111.9 → 49.8 |

Raw results: `docs/bench/sign-300f-step2.{json,md}`.

**After all four steps** (the matmul DCT, parallel frames, the leaner embed and badge, and
the opt-in encoders): the same benchmark with `--repeat 2 --codecs
libx264:medium,libx264:veryfast,videotoolbox`. **This run was not on a quiet machine**: a
game was using about 1.5 cores and the GPU, and the load average was 5–24. The step 2 table
above, on an idle machine, is the cleaner baseline. Run back to back under the same load,
the whole stack signed 1080p with 8 workers in 27 s against 39–48 s for step 2 alone.

`apollo11_one_small_step.mp4`, 300 frames, arm64 arm 16 CPUs, Python 3.13.13.

| height | encoder | workers | wall | ms/frame | × real time | file | verifies | same bytes as first |
|---|---|---|---|---|---|---|---|---|
| 480p | libx264:medium | 1 | 5.47 s | 18.22 | 1.83× | 1.7 MB | 300/300 intact | yes |
| 480p | libx264:medium | 8 | 4.53 s | 15.11 | 2.21× | 1.7 MB | 300/300 intact | yes |
| 480p | libx264:veryfast | 1 | 7.57 s | 25.25 | 1.32× | 1.5 MB | 300/300 intact | yes |
| 480p | libx264:veryfast | 8 | 3.48 s | 11.59 | 2.88× | 1.5 MB | 300/300 intact | yes |
| 480p | videotoolbox | 1 | 5.01 s | 16.71 | 2.0× | 5.3 MB | 300/300 intact | yes |
| 480p | videotoolbox | 8 | 3.24 s | 10.8 | 3.09× | 5.3 MB | 300/300 intact | yes |
| 720p | libx264:medium | 1 | 10.1 s | 33.66 | 0.99× | 3.4 MB | 300/300 intact | yes |
| 720p | libx264:medium | 8 | 7.55 s | 25.15 | 1.33× | 3.4 MB | 300/300 intact | yes |
| 720p | libx264:veryfast | 1 | 8.58 s | 28.61 | 1.17× | 3.0 MB | 300/300 intact | yes |
| 720p | libx264:veryfast | 8 | 5.62 s | 18.73 | 1.78× | 3.0 MB | 300/300 intact | yes |
| 720p | videotoolbox | 1 | 8.58 s | 28.61 | 1.17× | 9.6 MB | 300/300 intact | yes |
| 720p | videotoolbox | 8 | 4.62 s | 15.39 | 2.17× | 9.6 MB | 300/300 intact | yes |
| 1080p | libx264:medium | 1 | 19.95 s | 66.52 | 0.5× | 6.9 MB | 300/300 intact | yes |
| 1080p | libx264:medium | 8 | 13.85 s | 46.18 | 0.72× | 6.9 MB | 300/300 intact | yes |
| 1080p | libx264:veryfast | 1 | 15.82 s | 52.73 | 0.63× | 6.0 MB | 300/300 intact | yes |
| 1080p | libx264:veryfast | 8 | 9.8 s | 32.66 | 1.02× | 6.0 MB | 300/300 intact | yes |
| 1080p | videotoolbox | 1 | 15.66 s | 52.2 | 0.64× | 17.5 MB | 300/300 intact | yes |
| 1080p | videotoolbox | 8 | 7.83 s | 26.11 | 1.28× | 17.5 MB | 300/300 intact | yes |

| stage (one process), ms/frame | 480p | 720p | 1080p |
|---|---|---|---|
| dctmark embed | 12.95 | 22.75 | 41.32 |
| pHash-256 (imagehash) | 2.28 | 1.82 | 3.52 |
| tile hashes 4x4 | 1.14 | 2.04 | 3.72 |
| decode (OpenCV) | 0.28 | 0.42 | 0.86 |
| BGR to RGB + badge | 0.24 | 0.23 | 0.31 |
| frame to bytes | 0.03 | 0.07 | 0.14 |
| manifest build + sign | 0.01 | 0.00 | 0.00 |
| python stages total | 16.92 | 27.33 | 49.87 |
| ffmpeg libx264:medium (separate process) | 5.33 | 11.20 | 25.29 |
| ffmpeg libx264:veryfast (separate process) | 2.11 | 4.48 | 10.16 |

- **x264 is now the limit at 1080p.** The Python work is ~50 ms/frame in one process, spread
  over 8 workers. x264 medium alone needs ~25 ms/frame. `--preset veryfast` (~10 ms/frame)
  or `--encoder videotoolbox` (off the CPU) reach 1.0–1.3× real time at 1080p even under
  this load.
- **720p doesn't reach the 3× target yet** (best: 2.2× with VideoToolbox here, 2.1× with
  x264 medium on an idle machine after step 2). Of what is left, the parent process
  (decode, copy into shared memory, pipe to ffmpeg) and the encoder are the largest parts.

Raw results: `docs/bench/sign-300f.{json,md}`.

A run that adds 4K (dctmark, 8 workers, best of 3) is in `docs/bench/sign-300f-2026-12.md`:
9.6, 16.2, 28.7 and 106.3 ms per frame at 480p, 720p, 1080p and 2160p, so 4K signs at 0.31×
real time. It ran on an M3 Max (16-core CPU) with 64 GB of RAM while other work was running,
so the figures are conservative.

### By style: dctmark vs. edgestrip

The tables above are dctmark. `bench_sign.py --style edgestrip` times edgestrip, now the
default, the same way. Both styles were run back to back (2026-12-07, M3 Max, same command as above plus
`--style`), so the numbers compare with each other; they are not a rerun of the tables above.
Wall time, best of 2, 300 frames:

| height | encoder | dctmark, 1 worker | dctmark, 8 workers | edgestrip, 1 worker | edgestrip, 8 workers |
|---|---|---|---|---|---|
| 480p | libx264:medium | 6.39 s (1.56×) | 4.82 s (2.08×) | 3.16 s (3.16×) | 3.47 s (2.88×) |
| 480p | libx264:veryfast | 5.32 s (1.88×) | 3.77 s (2.65×) | 1.64 s (6.1×) | 2.84 s (3.52×) |
| 480p | videotoolbox | 5.25 s (1.9×) | 3.61 s (2.77×) | 1.54 s (6.47×) | 2.37 s (4.22×) |
| 720p | libx264:medium | 11.56 s (0.86×) | 7.93 s (1.26×) | 3.1 s (3.22×) | 5.72 s (1.75×) |
| 720p | libx264:veryfast | 9.69 s (1.03×) | 5.96 s (1.68×) | 2.93 s (3.41×) | 3.68 s (2.72×) |
| 720p | videotoolbox | 9.22 s (1.09×) | 5.18 s (1.93×) | 2.61 s (3.83×) | 2.92 s (3.43×) |
| 1080p | libx264:medium | 23.25 s (0.43×) | 14.78 s (0.68×) | 9.66 s (1.04×) | 10.37 s (0.96×) |
| 1080p | libx264:veryfast | 19.03 s (0.53×) | 10.23 s (0.98×) | 5.72 s (1.75×) | 6.02 s (1.66×) |
| 1080p | videotoolbox | 17.79 s (0.56×) | 8.44 s (1.19×) | 4.25 s (2.35×) | 4.0 s (2.5×) |

Every run verified 300/300 intact, and each worker count gave the same signed manifest (and,
with libx264, the same bytes).

- **The edgestrip mark is nearly free:** 0.17 / 0.54 / 0.56 ms per frame at 480p / 720p /
  1080p, against 14.7 / 24.7 / 45.1 ms for dctmark's embed. Edgestrip's Python stages total
  4–13 ms per frame, so the encoder sets its speed (x264 medium alone is ~25 ms/frame at
  1080p).
- **Workers don't help edgestrip.** With so little per-frame work, the pool's overhead
  (shared memory, process start) outweighs it: one worker was as fast or faster everywhere.
  `framemark sign` still defaults to one worker per CPU for every segment style; a per-style
  default is a possible follow-up, not changed here.
- edgestrip reaches the 3× target at 480p and 720p with one worker; dctmark doesn't yet.

Raw results: `docs/bench/sign-300f-{dctmark,edgestrip}.{json,md}`.

## Encoders

`framemark sign` encodes the signed video with libx264 `-preset medium -crf 18` unless told
otherwise. `--preset` (faster x264 presets) and `--encoder videotoolbox` (the Mac's hardware
encoder) are opt-in. The marked pixels and the signed hashes are the same whichever is used;
only the encoded file differs, and with it how much of the mark the encoder keeps. Each
option was offered only after `bench_markers.py` showed the mark surviving it as it survives
the default: 300 frames at 720p, the as-signed master encoded each way, then re-encoded as a
platform would. Cells are frames verified / frames whose tag decoded on its own.

| master encode | master size | master | crf28 | crf35 | crf40 | 480p | 360p | yt720 | yt360 |
|---|---|---|---|---|---|---|---|---|---|
| libx264 medium (default) | 3.19 MB | 100% / 100% | 100% / 100% | 100% / 68% | 100% / 2% | 100% / 100% | 100% / 99% | 100% / 100% | 100% / 99% |
| libx264 ultrafast | 6.95 MB | 100% / 100% | 100% / 99% | 100% / 66% | 100% / 2% | 100% / 99% | 100% / 99% | 100% / 100% | 100% / 98% |
| libx264 superfast | 4.67 MB | 100% / 100% | 100% / 100% | 100% / 60% | 100% / 2% | 100% / 99% | 100% / 99% | 100% / 100% | 100% / 99% |
| libx264 veryfast | 2.80 MB | 100% / 100% | 100% / 99% | 100% / 60% | 100% / 2% | 100% / 99% | 100% / 98% | 100% / 100% | 100% / 98% |
| libx264 faster | 3.26 MB | 100% / 100% | 100% / 99% | 100% / 60% | 100% / 3% | 100% / 100% | 100% / 99% | 100% / 100% | 100% / 99% |
| libx264 fast | 3.41 MB | 100% / 100% | 100% / 99% | 100% / 63% | 100% / 2% | 100% / 100% | 100% / 99% | 100% / 100% | 100% / 98% |
| videotoolbox q65 | 1.82 MB | 100% / 100% | 100% / 96% | 100% / 38% | 100% / 2% | 100% / 97% | 100% / 92% | 100% / 100% | 100% / 95% |
| videotoolbox q75 | 3.63 MB | 100% / 100% | 100% / 99% | 100% / 51% | 100% / 2% | 100% / 99% | 100% / 97% | 100% / 100% | 100% / 98% |
| videotoolbox q85 | 9.14 MB | 100% / 100% | 100% / 100% | 100% / 59% | 100% / 2% | 100% / 100% | 100% / 99% | 100% / 100% | 100% / 100% |

- **Every listed encode verifies 100 % of frames in every condition.** The tag-only share is
  what changes. At CRF 35 it moves within 59–68 % between runs whenever any pixel changes,
  and the CRF 40 tag reads are always ~2 %: there the verifier aligns by pHash.
- **x264 presets ultrafast to fast** keep the tags as medium does. `veryfast` is the useful
  one: about 2.5× faster than medium at 1080p and no larger at this CRF. `ultrafast` doubles
  the file.
- **VideoToolbox** loses tags at `-q:v` 65 and 75: 92 % and 97 % at 360p, 38 % and 51 % at
  CRF 35. At 85 it matches x264, for about 3× the file size, so `--encoder videotoolbox`
  uses 85. NVENC isn't offered: it couldn't be measured here (no NVIDIA GPU).

Raw results: `docs/bench/markers-720p-300f-encoders.{json,md}`.

## Reproducing

```bash
.venv/bin/python scripts/bench_markers.py                        # 300 frames, ~10 min
.venv/bin/python scripts/bench_markers.py --frames 60 --schemes dctmark,edgestrip
.venv/bin/python scripts/bench_markers.py --json out.json --md out.md
```

Raw results for the table above: `docs/bench/markers-720p-300f.{json,md}`.

Interior tiles: `.venv/bin/python scripts/bench_interior_tiles.py --frames 150 --height 1080 --json docs/bench/interior-1080p-150f.json`
(and `--height 720`; a few minutes each).

Low-confidence bits: `.venv/bin/python scripts/bench_soft_bits.py --out /tmp/softbits clip.mp4 ... --json docs/bench/soft-bits.json`
(the Artemis clips are cut from NASA's "Artemis I Isolated Launch Views", Kennedy Space Center;
about a minute per 1,500 frames for each sign and verify).

Encoders: `.venv/bin/python scripts/bench_markers.py --schemes dctmark --preset veryfast` (or
`--encoder videotoolbox --vt-quality 85`), ~3 min each.

Signing speed: `.venv/bin/python scripts/bench_sign.py --frames 300 --workers 1,8 --repeat 2 --codecs libx264:medium,libx264:veryfast,videotoolbox --json docs/bench/sign-300f.json --md docs/bench/sign-300f.md`
(about 10 minutes; run it on an otherwise idle machine).
Signing speed by style: the same command with `--style dctmark` and `--style edgestrip`, writing
`docs/bench/sign-300f-<style>.{json,md}`.

Tile hashes: `.venv/bin/python scripts/bench_tile_hashes.py --frames 300 --json docs/bench/tiles-720p-300f.json`
(~10 min).

Screenshots in [What each method looks like](#what-each-method-looks-like):

```bash
.venv/bin/python scripts/make_marker_screenshots.py              # sample video, frame 300 → docs/screenshots/markers/
.venv/bin/python scripts/make_marker_screenshots.py --frame 120 --keep /tmp/signed   # also keep the signed videos
```

New code: `framemark/frametag.py` (64-bit tag + CRC-16), `framemark/dctmark.py`,
`framemark/edgestrip.py`, `framemark/segments.py` (manifest, MP4 metadata,
`SegmentStreamVerifier`), `framemark/segment_playback.py` (segment checks shared by the
player and viewer), `framemark/hud.py` (status bar / marker hiding). Tests:
`tests/test_segments.py`, `tests/test_low_payload_markers.py`, `tests/test_viewer_segments.py`.
