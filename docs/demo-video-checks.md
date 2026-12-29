# How the demo videos were made and checked

Background for the [demo videos page](demo-videos.md).

## Which extension version

The store's current version shows every badge on the page. Older copies don't:

- **Before 0.2.7:** could show red on a signed video played at 720p or below, and gray on a dctmark
  center swap.
- **0.2.7:** shows a trimmed copy as plain green.
- **Before 0.3.0:** doesn't check sound, so the Kennedy videos need 0.3.0 or later.
- **0.3.0:** adds "· domain verified" after the name in a badge. 0.4.0 leaves it out: a click on the
  badge says who checked the domain, how and when.

## The clips

- **Kennedy videos:** signed with framemark 0.3.0, which signs the sound as well as the picture. The
  tag in the picture, dctmark or edgestrip, only finds the signed record. Nothing is added to the
  sound: it is checked against signed fingerprints in that record. The film is President John F.
  Kennedy's Inaugural Address, January 20, 1961 (USG-17), from the John F. Kennedy Presidential
  Library and Museum, public domain. The Library does not endorse framemark.
- **Artemis I videos:** no sound, signed before framemark 0.3.0. They are from NASA's Artemis I
  launch from Kennedy Space Center, November 16, 2022 (Artemis I Isolated Launch Views). NASA,
  public domain. NASA does not endorse framemark.
- Every clip is signed by `identity.framemark.io`. The changed copies are the signed videos, edited
  after signing.

## How they were checked

Every upload file was checked with the CLI against the production registry
(`framemark verify FILE --registry https://registry.framemark.io`) before it went to YouTube.
The signed copies verify as TRUSTED. The tampered copies fail; the picture-only ones were also
checked after being re-encoded to 720p and 480p. The trimmed copies fail too, by design: on a file,
the CLI checks for the complete signed video, so a cut opening is a discontinuity at frame 0 and a
cut ending never reaches the last signed frame.

Then each was played on YouTube with the store's extension:

| Videos | Extension | Played at | Result |
|---|---|---|---|
| Kennedy, all eight | 0.3.0 (December 23, 2026) | 720p, and again at 360p or 240p | Each showed the badge on the page |
| Artemis I, signed and tampered | 0.2.7 (December 18, 2026) | Landscape at 1080p and 720p, Shorts at 720p | Signed: green from the first check to the end. Tampered: red, "Changed since signing" |
| Artemis I, trimmed | 0.2.8 (December 21, 2026) | Not recorded | Amber "Excerpt", with the ranges below, from the first check to the end |

The trimmed launch videos keep every remaining frame, in order. Their badges name the part shown:

- **edgestrip, last 8 seconds cut:** 0:00–0:17 of a 0:25 video; the last 0:08 is not in it.
- **dctmark, first 8 seconds cut:** 0:08–0:25 of a 0:25 video; the first 0:08 is not in it.
