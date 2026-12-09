Hash benchmark: 600 frames of the Apollo 11 sample at 1280x720 (hash of each rendition vs. the CRF 18 master).

| hash | bits | ms/frame | max drift | threshold T | same-video collisions @T | next frame resolved @T | collisions @conventional | median distance to nearest frame >2 s away |
|---|---|---|---|---|---|---|---|---|
| phash64 | 64 | 2.4 | 4 (6.2%) | 5 | 64.7% | 1.0% | 83.3% (T=10) | 4 |
| phash256 | 256 | 1.8 | 8 (3.1%) | 9 | 6.2% | 6.0% | 81.8% (T=40) | 28 |
| pdq | 256 | 13.4 | 16 (6.2%) | 17 | 26.0% | 1.3% | 53.0% (T=31) | 30 |

Drift per rendition (mean / p99 / max bits):

| hash | crf28 | crf35 | crf40 | 480p | 360p | yt720 | yt360 |
|---|---|---|---|---|---|---|---|
| phash64 | 0.1 / 2 / 2 | 0.2 / 2 / 2 | 0.5 / 2 / 4 | 0.1 / 2 / 2 | 0.1 / 2 / 2 | 0.1 / 2 / 2 | 0.1 / 2 / 2 |
| phash256 | 0.9 / 4 / 4 | 1.7 / 4 / 6 | 2.8 / 8 / 8 | 0.9 / 4 / 4 | 1.0 / 4 / 4 | 0.7 / 2 / 4 | 0.9 / 4 / 4 |
| pdq | 1.1 / 4 / 6 | 2.1 / 6 / 8 | 3.3 / 8 / 16 | 4.8 / 10 / 12 | 4.3 / 10 / 10 | 0.6 / 2 / 6 | 4.2 / 10 / 10 |

PDQ quality: min 100, median 100, 100% of frames >= 50; collisions @T among those: 26.0%.
