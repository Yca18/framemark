`apollo11_one_small_step.mp4`, 300 frames, arm64 arm 16 CPUs, Python 3.13.13.

| style | height | encoder | workers | wall | ms/frame | × real time | file | verifies | same bytes as first |
|---|---|---|---|---|---|---|---|---|---|
| dctmark | 480p | libx264:medium | 1 | 6.39 s | 21.31 | 1.56× | 1.7 MB | 300/300 intact | yes |
| dctmark | 480p | libx264:medium | 8 | 4.82 s | 16.05 | 2.08× | 1.7 MB | 300/300 intact | yes |
| dctmark | 480p | libx264:veryfast | 1 | 5.32 s | 17.74 | 1.88× | 1.5 MB | 300/300 intact | yes |
| dctmark | 480p | libx264:veryfast | 8 | 3.77 s | 12.56 | 2.65× | 1.5 MB | 300/300 intact | yes |
| dctmark | 480p | videotoolbox | 1 | 5.25 s | 17.5 | 1.9× | 5.3 MB | 300/300 intact | yes |
| dctmark | 480p | videotoolbox | 8 | 3.61 s | 12.04 | 2.77× | 5.3 MB | 300/300 intact | yes |
| dctmark | 720p | libx264:medium | 1 | 11.56 s | 38.54 | 0.86× | 3.4 MB | 300/300 intact | yes |
| dctmark | 720p | libx264:medium | 8 | 7.93 s | 26.44 | 1.26× | 3.4 MB | 300/300 intact | yes |
| dctmark | 720p | libx264:veryfast | 1 | 9.69 s | 32.31 | 1.03× | 3.0 MB | 300/300 intact | yes |
| dctmark | 720p | libx264:veryfast | 8 | 5.96 s | 19.88 | 1.68× | 3.0 MB | 300/300 intact | yes |
| dctmark | 720p | videotoolbox | 1 | 9.22 s | 30.72 | 1.09× | 9.6 MB | 300/300 intact | yes |
| dctmark | 720p | videotoolbox | 8 | 5.18 s | 17.26 | 1.93× | 9.6 MB | 300/300 intact | yes |
| dctmark | 1080p | libx264:medium | 1 | 23.25 s | 77.51 | 0.43× | 6.9 MB | 300/300 intact | yes |
| dctmark | 1080p | libx264:medium | 8 | 14.78 s | 49.27 | 0.68× | 6.9 MB | 300/300 intact | yes |
| dctmark | 1080p | libx264:veryfast | 1 | 19.03 s | 63.44 | 0.53× | 5.9 MB | 300/300 intact | yes |
| dctmark | 1080p | libx264:veryfast | 8 | 10.23 s | 34.11 | 0.98× | 5.9 MB | 300/300 intact | yes |
| dctmark | 1080p | videotoolbox | 1 | 17.79 s | 59.3 | 0.56× | 17.5 MB | 300/300 intact | yes |
| dctmark | 1080p | videotoolbox | 8 | 8.44 s | 28.13 | 1.19× | 17.5 MB | 300/300 intact | yes |

| stage (one process), ms/frame | 480p | 720p | 1080p |
|---|---|---|---|
| dctmark embed | 14.67 | 24.69 | 45.11 |
| pHash-256 (imagehash) | 1.66 | 1.92 | 3.84 |
| tile hashes 4x4 | 1.28 | 2.23 | 3.95 |
| decode (OpenCV) | 0.30 | 0.44 | 0.88 |
| BGR to RGB + badge | 0.23 | 0.25 | 0.33 |
| frame to bytes | 0.03 | 0.07 | 0.15 |
| manifest build + sign | 0.01 | 0.01 | 0.01 |
| python stages total | 18.17 | 29.60 | 54.26 |
| ffmpeg libx264:medium (separate process) | 5.34 | 11.66 | 24.65 |
| ffmpeg libx264:veryfast (separate process) | 2.15 | 5.05 | 10.70 |
