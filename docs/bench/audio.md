# Audio hash benchmark (roadmap #30)

Made by `scripts/bench_audio.py`; read with `docs/design-30-audio.md`. Clips: `apollo11`, `jfk-inaugural`, `sung-cellos`, `tts-daniel-campfire`, `tts-daniel`, `tts-karen`, `tts-samantha`.

Hash: 32 band-energy bits + 1 quiet bit per video frame at 30 fps = 123.8 bytes a second before compression.

Each cell is the worst sliding-window bit error rate (BER). *Honest max* is the highest over every honest copy of every clip, leaving out AAC at 32 kbit/s (below what platforms serve; its worst is in *AAC 32*). A threshold just above it passes them all. *Caught* counts edited copies whose worst window is above it, leaving out `louder500` (a level change, not a change of words). *Margin* is the hardest edit's BER minus the honest max: above zero, one threshold separates them. For each edit, the lowest worst-window BER over the clips (the hardest case) is shown.

| Window | Skip weakest bits | Sliding window | Honest max | AAC 32 | Margin | Caught | cut250 | insert300 | splice500 | splice150 | voice500 | mute400 | louder500 | shift120 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 64 ms | 0 of 32 | 200 ms | 0.208 | 0.255 | +0.177 | 49/49 | 0.594 | 0.599 | 0.505 | 0.385 | 0.510 | 0.443 | 0.057 | 0.703 |
| 64 ms | 0 of 32 | 500 ms | 0.158 | 0.202 | +0.008 | 49/49 | 0.558 | 0.554 | 0.444 | 0.167 | 0.471 | 0.346 | 0.027 | 0.604 |
| 64 ms | 8 of 32 | 200 ms | 0.146 | 0.201 | +0.201 | 49/49 | 0.611 | 0.618 | 0.500 | 0.347 | 0.500 | 0.438 | 0.028 | 0.729 |
| 64 ms | 8 of 32 | 500 ms | 0.092 | 0.142 | +0.053 | 49/49 | 0.569 | 0.558 | 0.453 | 0.144 | 0.461 | 0.336 | 0.011 | 0.639 |
| 128 ms | 0 of 32 | 200 ms | 0.203 | 0.240 | +0.203 | 49/49 | 0.599 | 0.604 | 0.531 | 0.406 | 0.505 | 0.443 | 0.078 | 0.620 |
| 128 ms | 0 of 32 | 500 ms | 0.146 | 0.183 | +0.031 | 49/49 | 0.550 | 0.550 | 0.460 | 0.177 | 0.479 | 0.362 | 0.037 | 0.552 |
| 128 ms | 8 of 32 | 200 ms | 0.132 | 0.174 | +0.250 | 49/49 | 0.618 | 0.611 | 0.535 | 0.382 | 0.479 | 0.451 | 0.028 | 0.639 |
| 128 ms | 8 of 32 | 500 ms | 0.083 | 0.122 | +0.075 | 49/49 | 0.572 | 0.567 | 0.447 | 0.158 | 0.464 | 0.339 | 0.014 | 0.558 |
| 256 ms | 0 of 32 | 200 ms | 0.224 | 0.245 | +0.125 | 49/49 | 0.604 | 0.609 | 0.479 | 0.349 | 0.500 | 0.458 | 0.068 | 0.443 |
| 256 ms | 0 of 32 | 500 ms | 0.152 | 0.173 | +0.031 | 49/49 | 0.575 | 0.573 | 0.440 | 0.183 | 0.467 | 0.375 | 0.046 | 0.390 |
| 256 ms | 8 of 32 | 200 ms | 0.181 | 0.160 | +0.146 | 49/49 | 0.632 | 0.660 | 0.486 | 0.326 | 0.500 | 0.431 | 0.028 | 0.417 |
| 256 ms | 8 of 32 | 500 ms | 0.092 | 0.103 | +0.067 | 49/49 | 0.583 | 0.608 | 0.433 | 0.158 | 0.464 | 0.339 | 0.011 | 0.350 |

**Hand-made edits** (`--pair`): the edited copy went through every honest re-encode; *Lowest* is its lowest worst-window BER over those, against the same honest max.

| Window | Skip weakest bits | Sliding window | Honest max | Lowest | Caught |
|---|---|---|---|---|---|
| 64 ms | 0 of 32 | 200 ms | 0.208 | 0.604 | yes |
| 64 ms | 0 of 32 | 500 ms | 0.158 | 0.558 | yes |
| 64 ms | 8 of 32 | 200 ms | 0.146 | 0.618 | yes |
| 64 ms | 8 of 32 | 500 ms | 0.092 | 0.550 | yes |
| 128 ms | 0 of 32 | 200 ms | 0.203 | 0.589 | yes |
| 128 ms | 0 of 32 | 500 ms | 0.146 | 0.546 | yes |
| 128 ms | 8 of 32 | 200 ms | 0.132 | 0.604 | yes |
| 128 ms | 8 of 32 | 500 ms | 0.083 | 0.561 | yes |
| 256 ms | 0 of 32 | 200 ms | 0.224 | 0.594 | yes |
| 256 ms | 0 of 32 | 500 ms | 0.152 | 0.560 | yes |
| 256 ms | 8 of 32 | 200 ms | 0.181 | 0.625 | yes |
| 256 ms | 8 of 32 | 500 ms | 0.092 | 0.572 | yes |

Seconds to hash 60 s of audio (one core, numpy): 64 ms window 0.008 s, 128 ms window 0.016 s, 256 ms window 0.031 s.
