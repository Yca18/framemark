# Demo videos

The [framemark YouTube channel](https://www.youtube.com/@framemark-io) has signed and
deliberately tampered copies of the same public-domain clips, so you can see what the
[Chrome extension](https://chromewebstore.google.com/detail/framemark/oidcgmdcclcmgnbkncjkbbdoanmliieg) shows on each. Play one with the extension installed: a
signed video should show a green badge, a trimmed one amber, and a tampered one red. Use version
0.2.8 or later: 0.2.7 shows a trimmed copy as plain green, and earlier versions could show red
on a signed video played at 720p or below, and gray on a dctmark center swap.

These clips have no sound and were signed before framemark 0.3.0, which added the sound, so the
badge reads "Picture signed by" and says the sound isn't checked.

All clips are from NASA's Artemis I launch from Kennedy Space Center, November 16, 2022
(Artemis I Isolated Launch Views). NASA, public domain. NASA does not endorse framemark.

## Signed (expect green)

Each clip is signed by `identity.framemark.io` in both styles: dctmark (an invisible tag in the
picture) and edgestrip (a thin tag strip along the frame edge).

| Video | Style | Link |
|---|---|---|
| Artemis I launch | dctmark | [Watch](https://youtu.be/66LkcECnNAw) |
| Artemis I launch | edgestrip | [Watch](https://youtu.be/_UZ9BWx91PA) |
| Artemis I liftoff, vertical (Short) | dctmark | [Watch](https://youtube.com/shorts/rLa16jxM00Q) |
| Artemis I liftoff, vertical (Short) | edgestrip | [Watch](https://youtube.com/shorts/EKt8K4DD6BA) |
| Artemis I from Banana Creek, vertical (Short) | dctmark | [Watch](https://youtube.com/shorts/ixfm23L6T-4) |
| Artemis I from Banana Creek, vertical (Short) | edgestrip | [Watch](https://youtube.com/shorts/ehvYMCqip74) |

## Tampered (expect red)

Each one is a signed video above, edited after signing in one of two ways:

- **Center swapped:** the center of the picture is replaced with footage from 10 seconds later,
  for the whole video. The frames no longer match what was signed.
- **Shuffled:** the video is cut into one-second pieces and put back in a different order. Every
  frame is unedited, but they no longer play in the signed order.

| Video | Style | Edit | Link |
|---|---|---|---|
| Artemis I launch | dctmark | center swapped | [Watch](https://youtu.be/1JoCK6qD5pE) |
| Artemis I launch | edgestrip | center swapped | [Watch](https://youtu.be/Bb_UxniCGEs) |
| Artemis I launch | dctmark | shuffled | [Watch](https://youtu.be/STgYG3jAXDg) |
| Artemis I launch | edgestrip | shuffled | [Watch](https://youtu.be/IaL1EUQMeWw) |
| Artemis I liftoff, vertical (Short) | dctmark | center swapped | [Watch](https://youtube.com/shorts/9PdKA1SlK9o) |
| Artemis I liftoff, vertical (Short) | edgestrip | center swapped | [Watch](https://youtube.com/shorts/dVEXZqJg7WI) |
| Artemis I liftoff, vertical (Short) | dctmark | shuffled | [Watch](https://youtube.com/shorts/gNPd2zg52yM) |
| Artemis I liftoff, vertical (Short) | edgestrip | shuffled | [Watch](https://youtube.com/shorts/UC7ESSB5CFU) |

## Trimmed (expect amber)

Each one is the signed launch video above with 8 of its 25 seconds cut from one end, and nothing
else changed. Every frame left is signed and plays in order, so nothing shown was changed, but
the viewer is told what was left out: the badge reads "Excerpt · picture signed by identity.framemark.io"
and names the part of the signed video the copy is.

| Video | Style | Cut | Badge says | Link |
|---|---|---|---|---|
| Artemis I launch | dctmark | first 8 seconds | 0:08–0:25 of a 0:25 video; the first 0:08 is not in it | [Watch](https://youtu.be/yzEdxaSnUh8) |
| Artemis I launch | edgestrip | last 8 seconds | 0:00–0:17 of a 0:25 video; the last 0:08 is not in it | [Watch](https://youtu.be/yj2Neij8GGE) |

## How they were checked

Every upload file was checked with the CLI against the production registry
(`framemark verify FILE --registry https://registry.framemark.io`) before it went to YouTube.
The signed copies verify as TRUSTED. The tampered copies fail, including after being
re-encoded to 720p and 480p. The trimmed copies fail too, by design: on a file, the CLI checks
for the complete signed video, so a cut opening is a discontinuity at frame 0 and a cut ending
never reaches the last signed frame.

Every video was then played on YouTube with the store's extension 0.2.7 (December 18, 2026).
The signed videos showed green from the first check to the end, and the tampered ones showed
red, "Changed since signing". The landscape videos were played at 1080p and 720p, and the
Shorts at 720p.

The trimmed videos were played on YouTube with the store's extension 0.2.8 (December 21, 2026).
Both showed amber "Excerpt", with the ranges in the table, from the first check to the end.
