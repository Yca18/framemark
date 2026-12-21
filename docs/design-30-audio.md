# Design: signing the soundtrack (roadmap #30)

Status: **proposed** 2026-12-21. Nothing here is built; the signing format is unchanged.
Measurements: `docs/bench/audio.md`, made by `scripts/bench_audio.py`.

## 1. Problem

framemark signs the picture only. A signed speech whose soundtrack was edited still verifies,
because every frame matches. The cheapest fake of a real speech is often a sound edit. A
"not" can be cut, a phrase can be spliced in from elsewhere in the same speech, or a cloned
voice can be dubbed over a few words.

The check has to pass what platforms do to audio honestly: AAC or Opus re-encoding,
resampling, loudness normalization and mono downmix. It has to flag a changed word.
Fingerprints built for song identification, such as Shazam's, are designed to forgive
differences, which is the wrong direction for catching a changed word. The benchmark asks
whether one threshold can separate honest copies from edits, and at what window size.

## 2. Proposal

**P1. One 33-bit audio hash per video frame, inside the segments we already sign.**
- **The 32 bits:** compare the energy in 33 frequency bands, spaced evenly on a log scale from
  300 to 3,400 Hz. Take the 32 differences between neighboring bands, and keep the sign of
  how each difference changes from the previous frame. This is the Haitsma–Kalker
  fingerprint.
- **The input:** each frame's 64 ms of audio, mixed to mono at 8 kHz, centered on the middle
  of the frame.
- **The quiet bit:** set when the frame is more than 30 dB quieter than the clip's loud parts
  (its 95th percentile).
- **Why one hash per video frame:** the hashes then ride in the same segments as the frame
  hashes, under the same signature, with no new signatures. Sync is checked for free: audio
  that has slipped against the picture misaligns just as reordered frames do.

**P2. Size: about 124 bytes a second, 7.4 KB a minute.** That's 33 bits × 30 frames a second,
before compression. Hashes like these don't compress much. Today's manifest runs about
1–2 KB a second, so audio adds roughly 5–10%.

**P3. Checking a copy:**
1. **Find the offset.** Find the copy's constant audio offset within ±80 ms; encoder delay and
   container edit lists shift honest copies by a few milliseconds. In the benchmark, every
   honest copy and every edit except the 120 ms shift aligned at 0 ms.
2. **Compare each frame.** Take each frame's bit error rate over the copy's 24 most confident
   bits, skipping its 8 weakest. When the quiet bits differ, the frame counts as 0.5. When
   both are quiet, it counts as 0.
3. **Average over 200 ms.** Average over a sliding window of 6 frames. If any window is above
   the threshold, the sound changed.
4. **Set the threshold.** About 0.33 on this benchmark (honest worst 0.285, hardest edit
   0.375). It needs more clips before it's fixed (section 4).

**P4. The sound gets its own verdict.** A sound mismatch never turns the picture's verdict red
by itself; the badge says which part failed:
- "The picture matches; the sound was changed."
- "The sound is out of sync."
- "Can't check the sound": no audio, or a video signed before audio was covered.

Platforms legitimately replace sound: copyright mutes, music swaps on Shorts, and auto-dubbed
or extra language tracks. A plain red badge would teach viewers to ignore warnings. A
derived-work record, like #24's, could later cover dubbing.

**P5. A new manifest version.** Older clients keep checking the picture of new videos and say
they can't check the sound. Signing needs no new dependency: ffmpeg already decodes the
audio, and the hash is a few FFTs. The 64 ms window hashed 60 s of audio in 8 ms on one core
(numpy, M3 Max).

**P6. Order of work:** the CLI and SDK first, for whole files. Then the extension, which reads
the playing sound through Web Audio. That has its own limits: muted or autoplay-muted tabs,
cross-origin media, and DRM video, which is out as it is for the picture.

## 3. What the benchmark shows

**The clips.** There are six clips, 20–32 s each. Most of them are synthetic, so section 4
matters:
- the Apollo 11 "one small step" radio audio (NASA, public domain), crackle included;
- three text-to-speech voices;
- one of those voices over a campfire recording at −12 dB;
- a sung, tonal voice, standing in for music.

**The honest copies:** AAC at 128, 64 and 32 kbit/s, Opus at 96 and 32, MP3 at 96, a 6 dB gain
change, loudness normalization to −14 LUFS (YouTube's target), and AAC → Opus → AAC in a row.

**The edits.** Each is re-encoded to AAC 128 as a re-upload would be, with 10 ms crossfades:
- a 250 ms cut, and 300 ms inserted from elsewhere;
- 500 ms and 150 ms replaced with the same voice from 2 s later;
- 500 ms replaced with a different voice, matched for loudness;
- 400 ms muted;
- the whole track delayed 120 ms;
- 500 ms made 6 dB louder.

| Window | Skip weakest | Averaged over | Honest worst | Hardest edit | Margin | Edits caught |
|---|---|---|---|---|---|---|
| 64 ms | 8 of 32 | 200 ms | 0.285 | 0.375 (150 ms splice) | +0.090 | 42 of 42 |
| 64 ms | none | 200 ms | 0.312 | 0.406 | +0.094 | 42 of 42 |
| 128 ms | 8 of 32 | 200 ms | 0.326 | 0.382 | +0.056 | 42 of 42 |
| 64 ms | 8 of 32 | 500 ms | 0.139 | 0.150 | +0.011 | 42 of 42 |
| 256 ms | 8 of 32 | 200 ms | 0.417 | 0.347 | −0.070 | 37 of 42 |

"Edits caught" leaves out the louder word; "Honest worst" leaves out AAC at 32 kbit/s.
`docs/bench/audio.md` has every setting and edit.

- **Short windows win.** A 256 ms window smears each frame's hash over ±128 ms, so honest
  noise rises and a 150 ms splice blurs away: it misses edits. The same holds for averaging:
  500 ms dilutes a 150 ms splice almost to the honest level.
- **The hardest honest copies are low-bitrate and repeated encodes:** Opus at 32 kbit/s on the
  Apollo radio audio, and the three-encode chain. Background noise under speech came next.
- **AAC at 32 kbit/s** (worst 0.319) is close to the threshold. That's below YouTube's lowest
  audio stream (about 48 kbit/s), but a copy made by a messaging app might be that low.
- **The quiet bit is what catches a muted word.** Muted frames turn quiet while the signed ones
  aren't, so they score 0.5. Without it, a verifier that skips silence would pass a deleted word.
- **A word made 6 dB louder passes** (at most 0.17). The hash compares energies, so a level
  change cancels out. That's the same property that makes loudness normalization pass.
  Emphasis changes meaning only slightly, so this is accepted rather than fixed.
- **A 120 ms shift fails** (0.73): the offset search stops at ±80 ms. Where that limit should
  sit is open: honest copies needed 0 ms here, and lip-sync tolerance is about 45 ms early to
  125 ms late (ITU-R BT.1359).

## 4. Open before building

- **Real recordings.** The clips are mostly synthetic speech, which is cleaner than a
  microphone in a room. The margin needs to hold on public-domain recordings: speeches,
  interviews, press briefings, crowd and wind noise. That includes a real round trip through
  YouTube: our demo videos already carry the Apollo 11 soundtrack.
- **HE-AAC.** YouTube's lowest stream uses HE-AAC, which rebuilds the high frequencies; it
  isn't in this run.
- **Music.** The 300–3,400 Hz band is a speech band. Songs and scores may want a wider one,
  but a wider band costs no extra bits.
- **A real cloned voice.** The "different voice" here is a stock text-to-speech voice. A clone
  of the speaker's own voice saying a short word is the case that matters most.
- **The tail.** Six clips give a handful of worst cases. The threshold should come from
  hundreds of honest copies, as the picture's tolerances did.
- **The browser.** Whether Web Audio capture in the extension gives the same hashes as the
  CLI's ffmpeg decode, and what it costs per second of playback.
