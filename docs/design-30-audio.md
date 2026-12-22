# Design: signing the soundtrack (roadmap #30)

Status: **accepted** 2026-12-21. **Built:** signing and checking in the CLI and the Python SDK
(manifest format 5, `framemark/audio.py`; section 5), and in the Chrome extension from 0.3.0
(section 6). Measurements: `docs/bench/audio.md`, made by
`scripts/bench_audio.py`.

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
- **The input:** each frame's 128 ms of audio, mixed to mono at 8 kHz, centered on the middle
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
1. **Find the offset.** Find the copy's constant audio offset within ±150 ms. Encoders and
   containers delay honest copies: YouTube's own streams of the Kennedy clip arrive 0 ms
   (Opus), 36 ms (AAC) and 96 ms (HE-AAC) late. A search limited to ±80 ms turned that
   HE-AAC stream into a false alarm.
2. **Compare each frame.**
   - **Signed loud:** take the bit error rate over the copy's 24 most confident bits,
     skipping its 8 weakest. A muted or replaced word fails here.
   - **Signed quiet:** skip the frame, unless the copy is at least 6 dB above the quiet line
     there (sound added to a pause), which counts as 0.5.
3. **Average over 200 ms.** Average over a sliding window of 6 frames. If any window is above
   the threshold, the sound changed.
4. **Set the threshold.** About 0.29 on this benchmark (honest worst 0.20, hardest edit 0.38).
   It needs more clips before it's fixed (section 4).

**P4. The sound gets its own verdict.** A sound mismatch never turns the picture's verdict red
by itself; the badge says which part failed:
- "The picture matches; the sound was changed."
- "The sound is out of sync."
- "Can't check the sound": no audio, or a video signed before audio was covered.

Platforms legitimately replace sound: copyright mutes, music swaps on Shorts, and auto-dubbed
or extra language tracks. A plain red badge would teach viewers to ignore warnings. A
derived-work record, like #24's, could later cover dubbing.

**P5. A new manifest version.** Older clients keep checking the picture of new videos and say
they can't check the sound. *As built (section 5), older clients can't read format 5 at all:
extensions before 0.3.0 show a format 5 video as gray "No framemark signature found".* Signing needs no new dependency: ffmpeg already decodes the
audio, and the hash is a few FFTs. The 128 ms window hashed 60 s of audio in 16 ms on one core
(numpy, M3 Max).

**P6. Order of work:** the CLI and SDK first, for whole files. Then the extension, which reads
the playing sound through Web Audio. That has its own limits: muted or autoplay-muted tabs,
cross-origin media, and DRM video, which is out as it is for the picture.

**P7. Later: an inaudible audio tag, as a second way to find the manifest.** The picture's tag
carries only a short video ID, enough to find the signed manifest from any copy. An inaudible
watermark in the sound could carry the same ID.
- **What it adds:**
  - **Copies with only the sound can be checked.** A podcast clip, a voice memo, or a
    re-upload with a new picture has no picture tag, so today it can't find its manifest at all.
  - **A second finder when the picture's tag is lost.** Heavy cropping, an overlay over the
    tag, a screen recording or a very low-quality re-encode can destroy the picture's tag. If
    the sound's tag survives, the manifest is still found, and both the picture and the sound
    are checked against it.
- **What it doesn't add:** proof that anything is unchanged. Integrity still comes only from
  comparing the copy with the signed hashes (P3). A watermark survives edits that rearrange
  the audio, and it can be copied onto other audio. So, like the picture's tag, it's a
  pointer, never evidence.
- **Why not put the signature itself in the sound:** watermarks that survive AAC or Opus carry
  a few to a few dozen bits a second. The audio hashes need about 1,000 bits a second, and a
  signature is 512 bits. Even the ID, which is far smaller, has to repeat every second or two
  so that a short clip still holds one.
- **The order of signing:** the tag goes into the sound first, and the hashes are taken from
  the tagged sound, as for the picture.
- **Open:** whether the tag is truly inaudible on quiet speech, which is where watermarks are
  easiest to hear. Its own robustness benchmark against the honest copies in section 3.
  Whether an existing open watermarking method is good enough, or a framemark one is needed.
  Whether a tag read from the sound alone should count toward the privacy gate (3 reads)
  before anything is looked up.

## 3. What the benchmark shows

**The clips.** There are seven clips, 20–32 s each:
- two real recordings, both public domain: the Apollo 11 "one small step" radio audio
  (NASA), crackle included, and the "ask not" passage of Kennedy's 1961 inaugural address.
  The Kennedy passage comes from the Joint Inaugural Committee's film, which the JFK Library
  lists as USG-17 and marks "Public Domain";
- three text-to-speech voices;
- one of those voices over a campfire recording at −12 dB;
- a sung, tonal voice, standing in for music.

**The honest copies:** AAC at 128, 64 and 32 kbit/s, HE-AAC at 48 (macOS's encoder), Opus at 96
and 32, MP3 at 96, a 6 dB gain change, loudness normalization to −14 LUFS (YouTube's target),
and AAC → Opus → AAC in a row.

**The edits.** Each is re-encoded to AAC 128 as a re-upload would be, with 10 ms crossfades:
- a 250 ms cut, and 300 ms inserted from elsewhere;
- 500 ms and 150 ms replaced with the same voice from 2 s later;
- 500 ms replaced with a different voice, matched for loudness;
- 400 ms muted;
- the whole track delayed 250 ms;
- 500 ms made 6 dB louder.

**Two hand-made edits invert Kennedy's meaning in his own voice.** Each keeps the clip's
length, so the picture would still match: only the sound changed. Each went through every
honest re-encode above. The original is "ask not what your country can do for you — ask what
you can do for your country".
- **Swapped:** the two clauses trade places at the pauses: "ask not what you can do for your
  country — ask what your country can do for you". Every word is his, in the same order of
  "ask not … ask".
- **Cut:** "ask what your country can do for you". "Not" is replaced with the room tone from
  the pause before it, the second half is cut, and the applause comes forward to fill the gap.

| Window | Skip weakest | Averaged over | Honest worst | Hardest edit | Margin | Edits caught | Kennedy edits |
|---|---|---|---|---|---|---|---|
| **128 ms** | **8 of 32** | **200 ms** | **0.201** | **0.382** | **+0.181** | **49 of 49** | **0.604** |
| 64 ms | 8 of 32 | 200 ms | 0.181 | 0.347 | +0.167 | 49 of 49 | 0.618 |
| 128 ms | none | 200 ms | 0.229 | 0.406 | +0.177 | 49 of 49 | 0.589 |
| 256 ms | 8 of 32 | 200 ms | 0.264 | 0.326 | +0.063 | 49 of 49 | 0.618 |
| 128 ms | 8 of 32 | 500 ms | 0.117 | 0.158 | +0.042 | 49 of 49 | 0.553 |

- **What the columns mean:** "Hardest edit" is a 150 ms same-voice splice in every row.
  "Edits caught" leaves out the louder word. "Honest worst" leaves out AAC at 32 kbit/s,
  which scored 0.174 on the proposed setting, still under the threshold.
  `docs/bench/audio.md` has every setting and edit.

- **Both Kennedy edits fail clearly.** On the proposed setting, the swap scores 0.71–0.75 and
  the cut 0.60–0.63 on every re-encode, against an honest worst of 0.20. The "Kennedy edits"
  column shows the lower of the two.
- **The quiet bit needs a margin.** Without one, room hiss sitting near the quiet line flipped
  back and forth in honest copies. That doubled the honest worst (0.33 on the Kennedy film after
  loudness normalization) and nearly closed the margin. With the 6 dB margin in P3, the same
  copy scores 0.
- **Averaging longer dilutes short edits.** Over 500 ms, the 150 ms splice almost reaches the
  honest level. A 200 ms average is the setting that keeps it clear.
- **The window length matters less.** Windows of 64 and 128 ms separate honest copies from
  edits about equally well; 256 ms leaves a thin margin.
- **The hardest honest copies:** macOS's HE-AAC at 48 kbit/s (0.20 on speech over background
  noise), then Opus at 32 kbit/s and the three-encode chain. HE-AAC rebuilds the high
  frequencies from a few hints, and an encoder's guesses differ from the original.
- **A word made 6 dB louder passes** (at most 0.06). The hash compares energies, so a level
  change cancels out. That's the same property that makes loudness normalization pass.
  Emphasis changes meaning only slightly, so this is accepted rather than fixed.
- **Sync: a shift under 150 ms passes, a 250 ms shift fails** (0.63 or more). Honest copies
  arrive up to ~100 ms late, so the check can't be stricter than that. It also doesn't need to
  be: viewers notice sound more than about 45 ms early or 125 ms late (ITU-R BT.1359), and a
  shift changes no words. Beyond ±150 ms, the verdict is "the sound is out of sync". The badge
  is looser on one side: it can't tell a soundtrack that is early as a whole from the output
  device's delay, so it accepts one up to 2.5 s early (§6).

**YouTube's own copies.** The Kennedy clip, signed for its picture, was uploaded to YouTube.
YouTube's three audio streams were downloaded and compared, as they are, with the audio hashes
of the original sound. Those hashes stand in for what a signature would carry; today's
signature covers the picture only.

| YouTube stream | Delay | Worst 200 ms window |
|---|---|---|
| AAC, 130 kbit/s (itag 140) | 36 ms | 0.000 |
| Opus, 95 kbit/s (itag 251) | 0 ms | 0.014 |
| HE-AAC, 49 kbit/s (itag 139) | 96 ms | 0.014 |

YouTube's processing is far gentler than the benchmark's own copies; even its lowest stream
scores about a twentieth of the threshold. The swapped edit was uploaded as a private, labeled test,
but its YouTube streams can't be fetched without signing in, so they aren't measured.

## 4. Open before building

- **More real recordings.** Two of the seven clips are real, and one has made the YouTube round
  trip. The margin needs to hold on many more public-domain recordings: speeches, interviews,
  press briefings, crowd and wind noise. It also needs other platforms' streams, such as
  TikTok, Instagram and X, and messaging apps.
- **Music.** The 300–3,400 Hz band is a speech band. Songs and scores may want a wider one,
  but a wider band costs no extra bits.
- **A real cloned voice.** The "different voice" here is a stock text-to-speech voice. A clone
  of the speaker's own voice saying a short word is the case that matters, although the
  Kennedy edits show that the speaker's own words, rearranged, are caught.
- **The tail.** Seven clips give a handful of worst cases. The threshold should come from
  hundreds of honest copies, as the picture's tolerances did.
- **The browser.** Whether Web Audio capture in the extension gives the same hashes as the
  CLI's ffmpeg decode, and what it costs per second of playback.

## 5. As built (CLI and SDK)

**Format 5** (`framemark-segments/5`) is format 3 or 4 plus the sound.
- **Each segment** signs its frames' audio values, 5 bytes each (`quiet << 32 | bits`), after
  the picture's hashes, under the domain tag `FMSEG5`. A flag byte says whether the picture part
  is v3 or v4.
- **The seal** (`FMSEAL5`) signs the audio hash version and whether the video had sound. A
  manifest can't be relabeled as "signed without sound", and a video signed silent can show
  that sound was added later.
- **Size:** about 4% more than format 3 or 4 (305 KB against 293 KB for the 29 s Kennedy clip).
- **`framemark sign`** signs the sound by default (`--no-audio` leaves it unsigned, format 3/4).
  A video with no sound, or a track quieter than −55 dBFS throughout, is signed as silent.
  Hosted signing does the same.

**Checking** (`framemark.audio.compare`), changed from section 2 where the first real tests
showed it was needed:
- **The offset is chosen by the median frame error, not the mean,** so an edited stretch can't
  pull it away from the rest of the clip.
- **Four outcomes besides a match**, each with its time ranges:

| Outcome | What it means | CLI | SDK |
|---|---|---|---|
| changed | a stretch matches the signed sound at no offset | FAIL, exit 1 | INVALID, `sound_changed` |
| out of sync | a stretch matches, but shifted against the rest: something was cut or inserted | FAIL, exit 1 | INVALID, `sound_out_of_sync` |
| muted | the copy is silent where the signed sound wasn't, as a copyright mute leaves it | PARTLY UNVERIFIED, exit 3 | UNVERIFIED, `sound_muted` |
| added | the video was signed silent and the copy has sound | FAIL, exit 1 | INVALID, `sound_added` |

- **A copy with no sound at all passes,** with "Sound: not checked: this copy has none". Nothing
  it says was changed.
- **A frame signed loud that the copy has turned down more than 6 dB under its quiet line counts
  as a mismatch.** The band bits alone miss it, because a band shape survives any gain: a word
  turned down 66 dB passed before this rule.
- **The picture is checked first, and the output says which part failed.** The sound is
  checked when the picture passes in full. Cropped, overlaid and trimmed copies aren't
  sound-checked yet.

**Measured with the built module** on the benchmark's seven clips, with every honest encode
and every edit through AAC 128 and Opus 32:
- **Honest:** all 70 copies match; the worst is 0.21 (HE-AAC 48 on speech over background
  noise), against the threshold of 0.29.
- **Edits:** all caught, as "changed", except the 400 ms mute, now "muted" on every clip, and
  the one-word level change, which still passes (section 3).
- **Kennedy:** YouTube's three streams match at 0.000–0.014. The clauses swap fails as
  "changed" at 9.1–14.1 s, exactly the moved clauses. The rest of that copy reads "out of
  sync": the edit's crossfades shortened it by 80 ms.

Tests: `tests/test_audio.py`, on the repo's Apollo 11 sample (NASA, public domain).

## 6. As built (the extension, 0.3.0)

The extension checks the sound of format 5 videos as they play. How it captures, compares and
folds the results, and what each verdict says: `docs/extension.md`, "The sound".

- **Capture:** `video.captureStream()`'s audio track, read with `MediaStreamTrackProcessor`. It
  needs no AudioContext, changes nothing the viewer hears, and delivers the sound when the video
  or tab is muted. On YouTube the track ends when the player swaps its source, and the
  extension takes the new one.
- **Placement:** `currentTime` against the chunks' timestamps places the sound in media time,
  apart from the output device's delay: `currentTime` follows what the viewer hears, about 50 ms
  behind the decoded sound on built-in speakers and about 170 ms on AirPods, past the ±152 ms
  search. So each run calibrates: one wide search on its first block (down to −2.5 s, coarse,
  then fine) finds the delay, and every block is compared ±150 ms around it. A run ends where the
  device changes or capture chunks were dropped, judged on the median of recent chunks.
  (`docs/extension.md`, "The output device's delay".)
- **Blocks:** 10 s, every 8 s, at the place in the signed video the picture check found, so
  excerpts are sound-checked too (the CLI doesn't yet). Capture starts with the picture check
  and keeps the sound until the first verdict says which signed video it is, so the opening
  seconds are compared too; an unsigned video's sound is dropped unread.
- **Parity:** `extension/lib/audio.mjs` gives `framemark/audio.py`'s values bit for bit and the
  same outcomes (`tests/test_extension_audio.py`, `tests/test_extension_sound.py`).
- **Cost:** about 130 ms of CPU per block, run in slices of about 2 ms, plus about 0.7 s once per
  run for the calibration.
