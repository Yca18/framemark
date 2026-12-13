# Design: a quick first verdict, then continuous checking (extension, roadmap #20 phase 4)

Status: **decided** 2026-12-12. Builds on phases 0–3 (`docs/extension.md`).

## 1. Problem

The badge reads a video's tag, then collects 10 s of frames once and checks them. So:

- **It's slow.** The badge appears about 11–12 s into playback. Most clips on social sites are
  watched for less than that before the viewer moves on.
- **It checks a sample, then stops.** Frames after those 10 s are never compared. A video with
  an edit at 3:00 gets a green badge if the viewer started at 0:00.
- **It's off until switched on per site.** Badges run only on YouTube, TikTok and Instagram, and
  only after the user turns each one on. It never feels automatic.

The toolbar check ("Check the video on this page") has the same 10 s window.

## 2. Decisions

**D1. A "checking" badge as soon as a tag is read.** Once a CRC-valid tag has been read on 3
frames (the privacy gate, unchanged), the badge shows `framemark · checking…` in a neutral
style. It tells the viewer this video carries a signature and is being checked. Unsigned
videos still show nothing.

**D2. A first verdict after about 1.5 s of frames.** After the gate, collect `FIRST_SECONDS` =
1.5 s at 8 frames a second (12 frames, above the selection rule's minimum of 8,
`stream.MIN_SCORE_FRAMES`). Check them exactly as today: choose the manifest, check the key and
identity, compare the frames. The badge turns green, amber or red. The scan stays at 4 frames
a second, so the gate takes about half a second on a signed video, and the verdict lands
about 2–2.5 s into playback. Scanning at 8 was tried and dropped: it doubles what every
unsigned video costs (11% of a fast core at 1080p for 20 s) to save about 0.3 s.

**D3. Then keep checking while the video plays, at most 200 ms between frames checked.**
After the first verdict, collect frames at the **following rate**, and send them in stretches
of `FOLLOW_SECONDS` = 2 s.
- **Gaps:** at least `MIN_FOLLOW_FPS` = 5 frames a second (≤ 200 ms gaps), rising to
  `FOLLOW_FPS` = 20 (50 ms) while the measured cost fits `FOLLOW_BUDGET_MS` = 100 ms of feature
  time per second of video (~10% of a core). The page measures what a frame actually costs on
  that machine and video (`watch.followRate`).
- **Follow-up frames are read at most 480p tall** (`capture.FOLLOW_MAX_HEIGHT`). The GPU shrinks
  them as they're copied off the video, in steps of at most 2× (`capture.shrinkSteps`). A 480p
  copy hashes ~3–5× faster than 1080p and matches the same manifest, as a 480p stream does.
- **Why steps:** a single bilinear shrink of more than 2× skips pixels. In
  the end-to-end test `test_following_at_480p_matches_a_manifest_signed_at_full_size` (run against the registry server),
  that aliasing made an honest 1080p clip read red from its 480p copies. Halving first, so each
  step averages 2×2 blocks (area averaging), reads every stretch green, and an edit still reads
  red.
- **Measured on an M3 Max** (`docs/bench/extension-cpu.md`): 77 ms gaps at 480p and 576p, 125 ms
  at 720p, 200 ms at 1080p with bars, 50 ms for portrait 1080×1920, each at about 10% of a core
  or less. A core 3× slower keeps the 200 ms floor at roughly 10–25%.
- **Not yet done:** for barred video, follow-up frames are hashed both cropped and uncropped
  until the session settles which matches. Sending the settled choice back to the page would
  halve that work.
- An edit shorter than the gap can still fall between frames checked. Under 200 ms that's a
  few frames at 30 fps.
- The service worker keeps one **session** per watched video: the chosen manifest, its key
  status and identity, and the frame checker's state (where in the signed video the frames
  are). Each stretch is checked against that state, with no refetch and no new manifest
  choice. It costs milliseconds.
- The verdict covers everything checked so far. The tooltip says how much: "Verified ·
  2:40 of video checked, all frames match".
- If Chrome has restarted the service worker and the session is gone, the page starts over
  with a fresh first check (D2).

**D4. The strict rule stays: any frame that doesn't match turns it red.** This is the same rule
as the CLI and today's extension, and it holds up under platform compression in the existing
end-to-end tests against the registry server. A "sustained
mismatch" threshold was considered and rejected: it would let a single inserted frame through,
which weakens the core promise. Revisit only with field data showing false reds.

**D5. Get the network out of the way first.** As soon as the badge script starts on a page,
the service worker brings its log copy up to date and fetches the manifest bucket. That's the
whole store while it's small (#26), cached for the session. So the first verdict isn't held up
by a download.

**D6. Watching everywhere is one click (option B).** The install keeps today's small
permissions, so the store page shows no "all your data on all websites" warning. The popup
offers **"Check videos on every site"**. Clicking it asks Chrome once for the optional
`https://*/*` permission (already declared in `optional_host_permissions`). After that, badges
run on every https site by default, with **"Turn off on this site"** in the popup (an exclude
list, applied as `excludeMatches` on the registered script). The existing per-site switches
for YouTube, TikTok and Instagram stay, for users who want only those. Option A (all sites at
install) was rejected: the install warning and Chrome Web Store's in-depth review for broad
host access, for no real gain over one click.

**D7. The toolbar check shows the live result.** *(0.2.0 follow-up: the popup was simplified
to the status, "Check videos on all websites", "Enabled on <site>" (any https site, not only
YouTube, TikTok and Instagram) and the video file link check. The manual check and "Check
what's on screen" were removed, and with them `activeTab` and `tabCapture`; see
docs/extension.md "The popup". The text below describes the first version.)* On a page where badges run, the popup shows
the badge's current verdict and what's been checked, updating while it's open. Elsewhere,
"Check the video on this page" gives a first verdict after about 2 s of frames, then keeps
checking while the popup stays open. There's no fixed 10 s window anywhere. "Check what's on
screen" (tab capture) keeps its fixed capture; it's a fallback for players that can't be read.

## 3. Budgets

- **Privacy: unchanged.** Nothing leaves the page until one tag has been read on 3 frames, and
  the service worker applies the gate again. Follow-up stretches carry only frame features
  (hashes) for a video already looked up, and reveal nothing new: no further lookups happen.
- **CPU.** Scanning reads only the tag, at today's rate. While a signed video plays,
  fingerprinting stays within about 10% of a fast core at ≤ 200 ms gaps (D3). The 200 ms floor
  wins over the budget on slow machines. Unsigned videos cost what they do today: the scan, then
  4 s a minute. Measured in `docs/bench/extension-cpu.md`.
- **Memory.** Stretches are checked and dropped. The session keeps counts and the checker's
  position, not frames.

## 4. Phones (the main use case; this extension is the proof of concept)

Most video is watched on phones. The desktop extension comes first because it's the easiest to
build and distribute. What carries over, and what changes:

- **Carries over:**
  - the C verifier core (`extension/wasm/verifier.c` compiles natively for iOS and Android, not
    only to WASM);
  - the session and continuous-checking logic, and the strict rule;
  - reading small frames, which matters more on phones.
- **Changes:**
  - **Nothing can read frames inside the TikTok, Instagram or YouTube apps.** The phone path is
    roadmap P9: a share-sheet app that checks a file or link on the device. Checking a file isn't
    live playback, so it can decode with the phone's hardware decoder at its own pace and check
    **every frame**, with no gaps at all.
  - **Live checking while watching** would need screen recording, which stays an experiment
    (threat model §4).
  - **Budgets mean battery and heat.** A phone core is 2–5× slower than a desktop core, and
    sustained work throttles. Read at 360p rather than 480p, and set the budget in battery terms,
    possibly relaxing the floor on battery. The adaptive shape (measure, then pick the rate)
    stays.

## 5. Known gaps (later)

Written down so they're designed for, not forgotten. For now the badge assumes a video plays
straight through.

- **Seeking and scrubbing.** A seek back starts over today. A seek forward re-syncs the checker
  (it finds its place by pHash), but the "checked so far" figure doesn't yet say which parts
  were skipped.
- **Pausing.** Costs nothing (no frames are presented), but a long pause doesn't expire the
  verdict.
- **Ads and mid-roll content** played in the same `<video>` element. They read as unsigned
  frames (red) unless the source changes (`loadstart`, which starts over).
- **Sources swapped without `loadstart`.** Some players change streams in place.
- **Players outside the tested three** under "every site": the badge works on ordinary
  `<video>` players and quietly does nothing on DRM video or players in cross-origin frames
  (`allFrames` is off).
- **Very long videos.** The session and the "checked so far" counts are unbounded in time, though
  small.

## 6. What changes

- **`extension/lib/watch.mjs`:**
  - new stages `first` (D2) and `following` (D3) replace the single collection;
  - `onChecking`, `onReady(frames)` and `onMore(frames)` callbacks;
  - `followRate` for the CPU budget.
- **`extension/lib/capture.mjs`:** `FrameReader` reads at most 480p tall, in steps of at most 2×
  (`readSize`, `shrinkSteps`).
- **`extension/lib/stream.mjs`:** `checkSampled` becomes an incremental `SampledCheck` (add
  frames, read the result). The one-shot function stays for the CLI-parity tests.
- **`extension/background.js`:**
  - page sessions, keyed by tab and video, kept in memory;
  - a `check-more` message, which needs a session and a matching tag;
  - the prewarm (D5);
  - the "every site" switch and exclude list (D6).
- **`extension/lib/badge.mjs`:** the `checking` style; the tooltip says how much was checked.
- **`extension/popup.*`:** the live result (D7), the every-site switch, and "Turn off on this
  site".
- **Docs:**
  - `docs/extension.md`;
  - the store listing (`docs/chrome-web-store.md`: description and permission justifications);
  - the popup text (no "about 10 seconds");
  - a "while you watch" line on the landing page.

## 7. Tests

- **Watcher:** stage timings by media time (gate, first verdict, stretches), and that unsigned
  videos never leave the scan.
- **Sessions:**
  - follow-up stretches use the chosen manifest;
  - a stretch with one mismatching frame turns the verdict red;
  - a missing session asks for a restart;
  - `check-more` from another tab, or for another tag, is refused.
- **Incremental check:** `SampledCheck` fed in stretches gives the same result as
  `checkSampled` on all the frames at once.
- **Every-site switch:** registration with `excludeMatches`, the off list, and removal when the
  permission is revoked.
- **CPU benchmark** for the follow-up rate.
