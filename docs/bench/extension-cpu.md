CPU cost of the extension's in-page badge watcher (`extension/lib/watch.mjs`, docs/extension.md "Badges"),
per frame, in the WASM core under node v22.23.5 on an Apple M3 Max. Median of 100 calls after warm-up, with
the bar cropper locked as it is in steady state. Raw numbers: `extension-cpu-m3max.json`.

Rerun: `node extension/tests/bench.mjs extension/lib/verifier.wasm tests/fixtures/extension 100`.
`tests/test_extension_watch.py::test_cpu_benchmark_runs_and_stays_in_budget` runs it in CI with ceilings about 10× these.

- **Scan** is what every watched video costs: bars, dctmark soft bits and the tag accumulator, 4
  times a second of media time, for at most 20 s per source, then 4 s a minute.
- **First verdict** is the one-off cost once a tag has been read on 3 frames: scan plus
  pHash-256 and 4×4 tiles at the video's own size, 8 frames a second for 1.5 s.
- **Following** is continuous checking for as long as a signed video plays
  (docs/design-20-continuous-badges.md D3). Frames are read at most 480p tall (shrunk on the GPU
  in steps of at most 2×; box-averaged here), at the rate `watch.followRate` picks for their
  measured cost: as many as fit 100 ms of work per second of video, between 5 (200 ms gaps) and
  20 (50 ms). The rate below is what this machine gets; a slower core gets fewer, never below 5.

| frame | scan ms | share of one core while scanning | features ms (own size) | first verdict total | follow read size | follow ms | follow rate (gap) | share of one core while following |
|---|---|---|---|---|---|---|---|---|
| 854×480 (apollo_480p_a) | 4.08 | 1.63% | 7.52 | 0.09 s | 854×480 | 7.53 | 13 (77 ms) | 9.79% |
| 854×480 (apollo_480p_b) | 4.05 | 1.62% | 7.5 | 0.09 s | 854×480 | 7.52 | 13 (77 ms) | 9.77% |
| 854×480 (apollo_480p_c_unmarked) | 3.78 | 1.51% | 7.21 | 0.09 s | 854×480 | 7.24 | 13 (77 ms) | 9.41% |
| 1080×1920 (apollo_1080x1920_bars) | 12.58 | 5.03% | 10.47 | 0.13 s | 270×480 | 0.7 | 20 (50 ms) | 1.4% |
| 1280×720 (apollo_1280x720_pillarbox) | 5.2 | 2.08% | 23.16 | 0.28 s | 854×480 | 11.46 | 8 (125 ms) | 9.17% |
| 1024×576 (apollo_1024x576) | 4.41 | 1.76% | 5.6 | 0.07 s | 854×480 | 7.48 | 13 (77 ms) | 9.72% |
| 1920×1080 (apollo_1280x720_pillarbox_as_1920x1080) | 14.48 | 5.79% | 48.28 | 0.58 s | 854×480 | 16.71 | 5 (200 ms) | 8.35% |

The barred frames (1080×1920, 1280×720 and its 1920×1080 upscale) follow slower than their
read size suggests: until the session settles whether the bars are part of the signed picture,
each frame is hashed both cropped and uncropped.

The 1024×576 frame scans faster because it is exactly 2× the 512×288 grid the tag is read at, so
the resize takes OpenCV's integer-ratio path (`resizeAreaFast`, ported in `verifier.c`). 1080p is
3.75×, the general path.

**Not included: the browser's share.** Each read frame also costs a `drawImage` and `getImageData`:
2.7 ms for a 960×540 frame measured in Chromium (roadmap #20), so roughly 8–10 ms at 1080p. At 4
reads a second that adds 1–4% of a core. To measure it on a real page: load the extension unpacked,
switch badges on for a site, open DevTools on the page, Performance → record 30 s of playback, and
sum the `requestVideoFrameCallback` tasks from the extension's content script.

Reading: an unsigned 1080p video costs about 5–10% of one fast core for its first 20 s and then
well under 1% on average. A slower laptop core (3–4× slower) makes that 20–40% for those 20 s, which
is why scanning stops rather than running for the whole video. A signed video is checked for as
long as it plays, at most 200 ms between frames checked: about 10% of a fast core, and more on a
slow one (the 200 ms floor wins over the budget there).
