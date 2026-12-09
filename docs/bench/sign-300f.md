`apollo11_one_small_step.mp4`, 300 frames, arm64 arm 16 CPUs, Python 3.13.13.

| height | encoder | workers | wall | ms/frame | × real time | file | verifies | same bytes as first |
|---|---|---|---|---|---|---|---|---|
| 480p | libx264:medium | 1 | 5.47 s | 18.22 | 1.83× | 1.7 MB | 300/300 intact | yes |
| 480p | libx264:medium | 8 | 4.53 s | 15.11 | 2.21× | 1.7 MB | 300/300 intact | yes |
| 480p | libx264:veryfast | 1 | 7.57 s | 25.25 | 1.32× | 1.5 MB | 300/300 intact | yes |
| 480p | libx264:veryfast | 8 | 3.48 s | 11.59 | 2.88× | 1.5 MB | 300/300 intact | yes |
| 480p | videotoolbox | 1 | 5.01 s | 16.71 | 2.0× | 5.3 MB | 300/300 intact | yes |
| 480p | videotoolbox | 8 | 3.24 s | 10.8 | 3.09× | 5.3 MB | 300/300 intact | yes |
| 720p | libx264:medium | 1 | 10.1 s | 33.66 | 0.99× | 3.4 MB | 300/300 intact | yes |
| 720p | libx264:medium | 8 | 7.55 s | 25.15 | 1.33× | 3.4 MB | 300/300 intact | yes |
| 720p | libx264:veryfast | 1 | 8.58 s | 28.61 | 1.17× | 3.0 MB | 300/300 intact | yes |
| 720p | libx264:veryfast | 8 | 5.62 s | 18.73 | 1.78× | 3.0 MB | 300/300 intact | yes |
| 720p | videotoolbox | 1 | 8.58 s | 28.61 | 1.17× | 9.6 MB | 300/300 intact | yes |
| 720p | videotoolbox | 8 | 4.62 s | 15.39 | 2.17× | 9.6 MB | 300/300 intact | yes |
| 1080p | libx264:medium | 1 | 19.95 s | 66.52 | 0.5× | 6.9 MB | 300/300 intact | yes |
| 1080p | libx264:medium | 8 | 13.85 s | 46.18 | 0.72× | 6.9 MB | 300/300 intact | yes |
| 1080p | libx264:veryfast | 1 | 15.82 s | 52.73 | 0.63× | 6.0 MB | 300/300 intact | yes |
| 1080p | libx264:veryfast | 8 | 9.8 s | 32.66 | 1.02× | 6.0 MB | 300/300 intact | yes |
| 1080p | videotoolbox | 1 | 15.66 s | 52.2 | 0.64× | 17.5 MB | 300/300 intact | yes |
| 1080p | videotoolbox | 8 | 7.83 s | 26.11 | 1.28× | 17.5 MB | 300/300 intact | yes |

| stage (one process), ms/frame | 480p | 720p | 1080p |
|---|---|---|---|
| dctmark embed | 12.95 | 22.75 | 41.32 |
| pHash-256 (imagehash) | 2.28 | 1.82 | 3.52 |
| tile hashes 4x4 | 1.14 | 2.04 | 3.72 |
| decode (OpenCV) | 0.28 | 0.42 | 0.86 |
| BGR to RGB + badge | 0.24 | 0.23 | 0.31 |
| frame to bytes | 0.03 | 0.07 | 0.14 |
| manifest build + sign | 0.01 | 0.00 | 0.00 |
| python stages total | 16.92 | 27.33 | 49.87 |
| ffmpeg libx264:medium (separate process) | 5.33 | 11.20 | 25.29 |
| ffmpeg libx264:veryfast (separate process) | 2.11 | 4.48 | 10.16 |
