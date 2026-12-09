`apollo11_one_small_step.mp4`, 300 frames, arm64 arm 16 CPUs, Python 3.13.13.

| height | workers | wall | ms/frame | × real time | verifies | same bytes as first |
|---|---|---|---|---|---|---|
| 480p | 1 | 8.59 s | 28.62 | 1.16× | 300/300 intact | yes |
| 480p | 4 | 3.22 s | 10.74 | 3.1× | 300/300 intact | yes |
| 480p | 8 | 2.61 s | 8.71 | 3.83× | 300/300 intact | yes |
| 720p | 1 | 22.63 s | 75.44 | 0.44× | 300/300 intact | yes |
| 720p | 4 | 6.1 s | 20.33 | 1.64× | 300/300 intact | yes |
| 720p | 8 | 4.71 s | 15.7 | 2.12× | 300/300 intact | yes |
| 1080p | 1 | 34.42 s | 114.72 | 0.29× | 300/300 intact | yes |
| 1080p | 4 | 15.27 s | 50.89 | 0.65× | 300/300 intact | yes |
| 1080p | 8 | 9.56 s | 31.85 | 1.05× | 300/300 intact | yes |

| stage (one process), ms/frame | 480p | 720p | 1080p |
|---|---|---|---|
| dctmark embed | 22.33 | 44.80 | 92.90 |
| badge (PIL) | 2.23 | 4.72 | 10.78 |
| pHash-256 (imagehash) | 1.43 | 1.69 | 3.49 |
| tile hashes 4x4 | 1.08 | 1.98 | 3.59 |
| decode (OpenCV) | 0.30 | 0.45 | 0.89 |
| frame to bytes | 0.03 | 0.17 | 0.27 |
| manifest build + sign | 0.00 | 0.00 | 0.00 |
| python stages total | 27.39 | 53.83 | 111.92 |
| ffmpeg libx264:medium (separate process) | 2.82 | 9.72 | 11.07 |
| ffmpeg libx264:veryfast (separate process) | 1.09 | 4.94 | 4.23 |
