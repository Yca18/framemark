# Audio hash benchmark (roadmap #30)

Made by `scripts/bench_audio.py`; read with `docs/design-30-audio.md`. Clips: `apollo11`, `sung-cellos`, `tts-daniel-campfire`, `tts-daniel`, `tts-karen`, `tts-samantha`.

Hash: 32 band-energy bits + 1 quiet bit per video frame at 30 fps = 123.8 bytes a second before compression.

Each cell is the worst sliding-window bit error rate (BER). *Honest max* is the highest over every honest copy of every clip, leaving out AAC at 32 kbit/s (below what platforms serve; its worst is in *AAC 32*). A threshold just above it passes them all. *Caught* counts edited copies whose worst window is above it, leaving out `louder500` (a level change, not a change of words). *Margin* is the hardest edit's BER minus the honest max: above zero, one threshold separates them. For each edit, the lowest worst-window BER over the clips (the hardest case) is shown.

| Window | Skip weakest bits | Sliding window | Honest max | AAC 32 | Margin | Caught | cut250 | insert300 | splice500 | splice150 | voice500 | mute400 | louder500 | shift120 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 64 ms | 0 of 32 | 200 ms | 0.312 | 0.365 | +0.094 | 42/42 | 0.589 | 0.594 | 0.500 | 0.406 | 0.510 | 0.427 | 0.104 | 0.698 |
| 64 ms | 0 of 32 | 500 ms | 0.198 | 0.248 | -0.031 | 39/42 | 0.558 | 0.546 | 0.444 | 0.167 | 0.487 | 0.333 | 0.046 | 0.596 |
| 64 ms | 8 of 32 | 200 ms | 0.285 | 0.319 | +0.090 | 42/42 | 0.604 | 0.618 | 0.500 | 0.375 | 0.500 | 0.410 | 0.083 | 0.729 |
| 64 ms | 8 of 32 | 500 ms | 0.139 | 0.208 | +0.011 | 42/42 | 0.575 | 0.553 | 0.453 | 0.150 | 0.461 | 0.317 | 0.033 | 0.625 |
| 128 ms | 0 of 32 | 200 ms | 0.349 | 0.365 | +0.057 | 42/42 | 0.599 | 0.604 | 0.531 | 0.406 | 0.505 | 0.500 | 0.104 | 0.620 |
| 128 ms | 0 of 32 | 500 ms | 0.200 | 0.292 | -0.023 | 40/42 | 0.550 | 0.550 | 0.460 | 0.177 | 0.479 | 0.356 | 0.052 | 0.544 |
| 128 ms | 8 of 32 | 200 ms | 0.326 | 0.333 | +0.056 | 42/42 | 0.618 | 0.611 | 0.549 | 0.382 | 0.479 | 0.500 | 0.042 | 0.639 |
| 128 ms | 8 of 32 | 500 ms | 0.150 | 0.253 | +0.008 | 42/42 | 0.572 | 0.567 | 0.447 | 0.158 | 0.464 | 0.331 | 0.019 | 0.558 |
| 256 ms | 0 of 32 | 200 ms | 0.422 | 0.370 | -0.047 | 37/42 | 0.604 | 0.609 | 0.484 | 0.375 | 0.500 | 0.500 | 0.088 | 0.443 |
| 256 ms | 0 of 32 | 500 ms | 0.208 | 0.229 | -0.025 | 38/42 | 0.575 | 0.573 | 0.440 | 0.183 | 0.467 | 0.394 | 0.046 | 0.390 |
| 256 ms | 8 of 32 | 200 ms | 0.417 | 0.361 | -0.070 | 37/42 | 0.632 | 0.660 | 0.500 | 0.347 | 0.500 | 0.500 | 0.083 | 0.424 |
| 256 ms | 8 of 32 | 500 ms | 0.178 | 0.200 | -0.019 | 39/42 | 0.583 | 0.608 | 0.433 | 0.158 | 0.464 | 0.367 | 0.033 | 0.350 |

Seconds to hash 60 s of audio (one core, numpy): 64 ms window 0.008 s, 128 ms window 0.015 s, 256 ms window 0.03 s.
