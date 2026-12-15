# Sample video

`apollo11_one_small_step.mp4` — a 20-second, 854×480 clip covering Neil
Armstrong's descent down the LM ladder through "That's one small step for
man..." and the first bootprint in the lunar dust.

- **Source**: NASA official footage, hosted on the Internet Archive at
  <https://archive.org/details/Apollo11MoonLanding> (original file
  `161993main_06c_arrivemoon_wmvV9_512kb.mp4`, originally published on
  nasa.gov).
- **License**: Public domain — created by NASA, a U.S. federal government
  agency, in the course of official duties.
- **Trim**: seconds 78–98 of the source file, re-encoded to H.264/AAC.

This is the quickstart sample: `scripts/setup_local_testing.sh` copies it
into `local_testing/input/`, so `scripts/sign_local_test.sh`,
`scripts/play_local_test.sh` and `scripts/make_invalid_test_videos.sh` work on
a fresh clone without any setup. It plays the part of a publisher's original
footage: real news-style video worth protecting from re-attribution and
selective trimming. See "Local testing" in the main [README](../README.md). It's small and checked into git deliberately, as a
base everyone gets; drop your own videos into `local_testing/input/` (which
is gitignored) to test against anything else.

## Demo videos on YouTube (not checked in)

The "Earth A", "Earth B" and "Earth C" example videos on the framemark demo
YouTube channel, signed by identity.framemark.io, are cut from one NASA
visualization. Only the Apollo clip above is in the repo.

- **Source**: "Spinning Earth with clouds, atmosphere, and night lights",
  NASA's Scientific Visualization Studio, item 5570
  (<https://svs.gsfc.nasa.gov/5570/>), file
  `Earth_wAtmos_spin_02_1080p60.mp4` (1920×1080, 60 fps, 33.1 MB).
- **License**: Public domain, made by NASA. Credit: NASA's Scientific
  Visualization Studio. The clips have no audio, music or NASA insignia.
- **Cuts**: 12 seconds each, starting at 5 s (A), 40 s (B) and 75 s (C), a
  centered 1280×720 crop with audio and metadata removed, encoded as H.264 at
  60 fps (`ffmpeg -ss <start> -t 12 -vf crop=1280:720 -an -map_metadata -1`).

The three Artemis I launch videos on the same channel, signed by
identity.framemark.io, are cut from one NASA video.

- **Source**: "Artemis I Isolated Launch Views", Kennedy Space Center,
  November 16, 2022, NASA Image and Video Library item
  `KSC-20221116-MH-AJN01-0001-Artemis_I_Isolated_Launch_Views-3314595`
  (<https://images.nasa.gov/details/KSC-20221116-MH-AJN01-0001-Artemis_I_Isolated_Launch_Views-3314595>),
  original 3840×2160 file.
- **License**: Public domain, made by NASA. Credit: NASA. The clips have no
  audio. The NASA logo appears only as painted on the rocket; the videos
  don't suggest NASA endorses framemark.
- **Cuts**: 25 seconds each, with audio and metadata removed, encoded as H.264:
  - Launch: from 242 s, scaled to 1920×1080.
  - Vertical, pad: from 242 s, a centered 9:16 crop scaled to 1080×1920.
  - Vertical, Banana Creek: from 318 s, a centered 9:16 crop scaled to
    1080×1920.
