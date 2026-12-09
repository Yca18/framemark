# Vertical and square crops (roadmap #24)

`scripts/bench_crops.py`, 300 frames per clip at 720p; pHash threshold 12 of 256 bits, tile threshold 11 of 64.

## Frames that verify against the signed crop hashes (pHash / tiles), and against today's full-frame hash

| Rendition | apollo11_one_small_step | earth-spin-a.signed | earth-spin-b.signed | earth-spin-c.signed |
|---|---|---|---|---|
| 9:16 1080x1920 3M | 100% / 100% (full: 0%; d p50 2, max 8) | 100% / 100% (full: 0%; d p50 0, max 4) | 100% / 100% (full: 0%; d p50 2, max 6) | 100% / 100% (full: 0%; d p50 0, max 4) |
| 9:16 720x1280 1.2M | 100% / 100% (full: 0%; d p50 0, max 4) | 100% / 100% (full: 0%; d p50 0, max 6) | 100% / 100% (full: 0%; d p50 0, max 6) | 100% / 100% (full: 0%; d p50 0, max 4) |
| 9:16 360x640 400k | 100% / 96% (full: 0%; d p50 2, max 8) | 100% / 100% (full: 0%; d p50 2, max 6) | 100% / 100% (full: 0%; d p50 2, max 6) | 100% / 100% (full: 0%; d p50 2, max 6) |
| 1:1 1080x1080 2M | 100% / 100% (full: 0%; d p50 2, max 6) | 100% / 100% (full: 0%; d p50 0, max 4) | 100% / 100% (full: 0%; d p50 0, max 6) | 100% / 100% (full: 0%; d p50 0, max 4) |
| 9:16 off 0.5% | 0% / 0% (full: 0%; d p50 24, max 42) | 0% / 0% (full: 0%; d p50 30, max 42) | 0% / 0% (full: 0%; d p50 28, max 40) | 0% / 0% (full: 0%; d p50 28, max 38) |
| 9:16 off 1% | 0% / 0% (full: 0%; d p50 56, max 70) | 0% / 0% (full: 0%; d p50 58, max 74) | 0% / 0% (full: 0%; d p50 54, max 66) | 0% / 0% (full: 0%; d p50 56, max 64) |
| 9:16 off 2% | 0% / 0% (full: 0%; d p50 118, max 134) | 0% / 0% (full: 0%; d p50 122, max 130) | 0% / 0% (full: 0%; d p50 116, max 126) | 0% / 0% (full: 0%; d p50 120, max 130) |
| 9:16 off 3% | 0% / 0% (full: 0%; d p50 126, max 142) | 0% / 0% (full: 0%; d p50 140, max 158) | 0% / 0% (full: 0%; d p50 136, max 146) | 0% / 0% (full: 0%; d p50 138, max 150) |
| 9:16 off 5% | 0% / 0% (full: 0%; d p50 104, max 140) | 0% / 0% (full: 0%; d p50 112, max 126) | 0% / 0% (full: 0%; d p50 116, max 130) | 0% / 0% (full: 0%; d p50 116, max 128) |
| 9:16 off 10% | 0% / 0% (full: 0%; d p50 124, max 138) | 0% / 0% (full: 0%; d p50 128, max 144) | 0% / 0% (full: 0%; d p50 125, max 136) | 0% / 0% (full: 0%; d p50 122, max 140) |
| 9:16 + caption | 0% / 99% (full: 0%; d p50 66, max 78) | 0% / 100% (full: 0%; d p50 38, max 48) | 0% / 100% (full: 0%; d p50 38, max 50) | 0% / 100% (full: 0%; d p50 42, max 56) |
| 9:16 + face-sized swap | 39% / 0% (full: 0%; d p50 14, max 42) | 2% / 0% (full: 0%; d p50 26, max 46) | 0% / 0% (full: 0%; d p50 38, max 54) | 0% / 0% (full: 0%; d p50 38, max 50) |

## False matches (9:16 720x1280 rendition against unrelated crop hashes)

| Against | Hits | Pairs | Rate |
|---|---|---|---|
| same_clip_far | 126 | 1200 | 1.05e-01 |
| other_clips | 0 | 2160000 | 0.00e+00 |
| tiles_other_clips | 0 | 21600 | 0.00e+00 |

## Shift-tolerant variant: sign the middle 70% of the 9:16 crop, search every pixel

Every 5th frame of every clip.

| Rendition | pHash passes | pHash and tiles pass |
|---|---|---|
| 9:16 1080x1920 3M | 100% | 100% |
| 9:16 720x1280 1.2M | 100% | 100% |
| 9:16 360x640 400k | 100% | 97% |
| 9:16 off 0.5% | 100% | 100% |
| 9:16 off 1% | 100% | 100% |
| 9:16 off 2% | 100% | 100% |
| 9:16 off 3% | 100% | 100% |
| 9:16 off 5% | 8% | 4% |
| 9:16 off 10% | 0% | 0% |

| False matches with the search, against | Hits | Pairs | Rate |
|---|---|---|---|
| same_clip_far | 631 | 45888 | 1.38e-02 |
| other_clips | 0 | 216000 | 0.00e+00 |

## In-picture tags after a 9:16 crop (share of frames read correctly)

| Clip | dctmark uncropped | dctmark 9:16 | edgestrip uncropped | edgestrip 9:16 |
|---|---|---|---|---|
| apollo11_one_small_step | 100% | 0% | 100% | 0% |
| earth-spin-a.signed | 100% | 0% | 100% | 0% |
| earth-spin-b.signed | 100% | 0% | 100% | 0% |
| earth-spin-c.signed | 100% | 0% | 100% | 0% |

## Cost

| Clip | Full-frame hashes ms/frame | Both crops, extra ms/frame | Extra bytes/frame raw | Extra bytes/frame gzip |
|---|---|---|---|---|
| apollo11_one_small_step | 4.3 | 5.1 | 320 | 134 |
| earth-spin-a.signed | 3.8 | 5.2 | 320 | 61 |
| earth-spin-b.signed | 3.5 | 5.0 | 320 | 61 |
| earth-spin-c.signed | 3.6 | 4.9 | 320 | 59 |
