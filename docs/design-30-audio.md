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
1. **Find the offset.** Find the copy's constant audio offset within ±80 ms; encoder delay and
   container edit lists shift honest copies by a few milliseconds. In the benchmark, every
   honest copy and every edit except the 120 ms shift aligned at 0 ms.
2. **Compare each frame.**
   - **Signed loud:** take the bit error rate over the copy's 24 most confident bits,
     skipping its 8 weakest. A muted or replaced word fails here.
   - **Signed quiet:** skip the frame, unless the copy is at least 6 dB above the quiet line
     there (sound added to a pause), which counts as 0.5.
3. **Average over 200 ms.** Average over a sliding window of 6 frames. If any window is above
   the threshold, the sound changed.
4. **Set the threshold.** About 0.25 on this benchmark (honest worst 0.13, hardest edit 0.38).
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
they can't check the sound. Signing needs no new dependency: ffmpeg already decodes the
audio, and the hash is a few FFTs. The 128 ms window hashed 60 s of audio in 15 ms on one core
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

**The honest copies:** AAC at 128, 64 and 32 kbit/s, Opus at 96 and 32, MP3 at 96, a 6 dB gain
change, loudness normalization to −14 LUFS (YouTube's target), and AAC → Opus → AAC in a row.

**The edits.** Each is re-encoded to AAC 128 as a re-upload would be, with 10 ms crossfades:
- a 250 ms cut, and 300 ms inserted from elsewhere;
- 500 ms and 150 ms replaced with the same voice from 2 s later;
- 500 ms replaced with a different voice, matched for loudness;
- 400 ms muted;
- the whole track delayed 120 ms;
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
| **128 ms** | **8 of 32** | **200 ms** | **0.132** | **0.382** | **+0.250** | **49 of 49** | **0.604** |
| 64 ms | 8 of 32 | 200 ms | 0.146 | 0.347 | +0.201 | 49 of 49 | 0.618 |
| 128 ms | none | 200 ms | 0.203 | 0.406 | +0.203 | 49 of 49 | 0.589 |
| 256 ms | 8 of 32 | 200 ms | 0.181 | 0.326 | +0.146 | 49 of 49 | 0.625 |
| 128 ms | 8 of 32 | 500 ms | 0.083 | 0.158 | +0.075 | 49 of 49 | 0.561 |

- **What the columns mean:** "Hardest edit" is a 150 ms same-voice splice in every row.
  "Edits caught" leaves out the louder word. "Honest worst" leaves out AAC at 32 kbit/s,
  which scored 0.174 on the proposed setting, still under the threshold.
  `docs/bench/audio.md` has every setting and edit.

- **Both Kennedy edits fail clearly.** The swap scores 0.63–0.75 and the cut 0.56–0.63 on every
  re-encode and setting, against an honest worst of 0.13. The "Kennedy edits" column shows the
  lower of the two.
- **The quiet bit needs a margin.** Without one, room hiss sitting near the quiet line flipped
  back and forth in honest copies. That doubled the honest worst (0.33 on the Kennedy film after
  loudness normalization) and nearly closed the margin. With the 6 dB margin in P3, the same
  copy scores 0.
- **Averaging longer dilutes short edits.** Over 500 ms, the 150 ms splice almost reaches the
  honest level. A 200 ms average is the setting that keeps it clear.
- **The window length matters less.** Windows of 64, 128 and 256 ms all separate honest copies
  from edits; 128 ms has the widest margin.
- **The hardest honest copies:** low bitrates and repeated encodes, such as Opus at 32 kbit/s,
  the three-encode chain and AAC at 32 kbit/s, and speech over background noise.
- **A word made 6 dB louder passes** (at most 0.06). The hash compares energies, so a level
  change cancels out. That's the same property that makes loudness normalization pass.
  Emphasis changes meaning only slightly, so this is accepted rather than fixed.
- **A 120 ms shift fails** (0.64): the offset search stops at ±80 ms. Where that limit should
  sit is open: honest copies needed 0 ms here, and lip-sync tolerance is about 45 ms early to
  125 ms late (ITU-R BT.1359).

## 4. Open before building

- **More real recordings.** Two of the seven clips are real. The margin needs to hold on many
  more public-domain recordings: speeches, interviews, press briefings, crowd and wind noise.
  That includes a real round trip through YouTube: our demo videos already carry the Apollo 11
  soundtrack.
- **HE-AAC.** YouTube's lowest stream uses HE-AAC, which rebuilds the high frequencies; it
  isn't in this run.
- **Music.** The 300–3,400 Hz band is a speech band. Songs and scores may want a wider one,
  but a wider band costs no extra bits.
- **A real cloned voice.** The "different voice" here is a stock text-to-speech voice. A clone
  of the speaker's own voice saying a short word is the case that matters, although the
  Kennedy edits show that the speaker's own words, rearranged, are caught.
- **The tail.** Seven clips give a handful of worst cases. The threshold should come from
  hundreds of honest copies, as the picture's tolerances did.
- **The browser.** Whether Web Audio capture in the extension gives the same hashes as the
  CLI's ffmpeg decode, and what it costs per second of playback.
