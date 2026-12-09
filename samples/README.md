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
