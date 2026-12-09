`apollo11_one_small_step.mp4`, 300 frames, arm64 arm 16 CPUs, Python 3.13.13.

| style | height | encoder | workers | wall | ms/frame | × real time | file | verifies | same bytes as first |
|---|---|---|---|---|---|---|---|---|---|
| edgestrip | 480p | libx264:medium | 1 | 3.16 s | 10.54 | 3.16× | 1.3 MB | 300/300 intact | yes |
| edgestrip | 480p | libx264:medium | 8 | 3.47 s | 11.55 | 2.88× | 1.3 MB | 300/300 intact | yes |
| edgestrip | 480p | libx264:veryfast | 1 | 1.64 s | 5.46 | 6.1× | 1.2 MB | 300/300 intact | yes |
| edgestrip | 480p | libx264:veryfast | 8 | 2.84 s | 9.47 | 3.52× | 1.2 MB | 300/300 intact | yes |
| edgestrip | 480p | videotoolbox | 1 | 1.54 s | 5.15 | 6.47× | 3.6 MB | 300/300 intact | yes |
| edgestrip | 480p | videotoolbox | 8 | 2.37 s | 7.89 | 4.22× | 3.6 MB | 300/300 intact | yes |
| edgestrip | 720p | libx264:medium | 1 | 3.1 s | 10.35 | 3.22× | 2.8 MB | 300/300 intact | yes |
| edgestrip | 720p | libx264:medium | 8 | 5.72 s | 19.05 | 1.75× | 2.8 MB | 300/300 intact | yes |
| edgestrip | 720p | libx264:veryfast | 1 | 2.93 s | 9.78 | 3.41× | 2.5 MB | 300/300 intact | yes |
| edgestrip | 720p | libx264:veryfast | 8 | 3.68 s | 12.27 | 2.72× | 2.5 MB | 300/300 intact | yes |
| edgestrip | 720p | videotoolbox | 1 | 2.61 s | 8.7 | 3.83× | 6.8 MB | 300/300 intact | yes |
| edgestrip | 720p | videotoolbox | 8 | 2.92 s | 9.73 | 3.43× | 6.8 MB | 300/300 intact | yes |
| edgestrip | 1080p | libx264:medium | 1 | 9.66 s | 32.19 | 1.04× | 5.9 MB | 300/300 intact | yes |
| edgestrip | 1080p | libx264:medium | 8 | 10.37 s | 34.55 | 0.96× | 5.9 MB | 300/300 intact | yes |
| edgestrip | 1080p | libx264:veryfast | 1 | 5.72 s | 19.05 | 1.75× | 5.3 MB | 300/300 intact | yes |
| edgestrip | 1080p | libx264:veryfast | 8 | 6.02 s | 20.06 | 1.66× | 5.3 MB | 300/300 intact | yes |
| edgestrip | 1080p | videotoolbox | 1 | 4.25 s | 14.16 | 2.35× | 12.8 MB | 300/300 intact | yes |
| edgestrip | 1080p | videotoolbox | 8 | 4.0 s | 13.34 | 2.5× | 12.8 MB | 300/300 intact | yes |

| stage (one process), ms/frame | 480p | 720p | 1080p |
|---|---|---|---|
| pHash-256 (imagehash) | 1.71 | 4.95 | 4.93 |
| tile hashes 4x4 | 1.28 | 4.69 | 4.86 |
| decode (OpenCV) | 0.25 | 2.04 | 1.12 |
| BGR to RGB + badge | 0.25 | 0.59 | 0.36 |
| edgestrip embed | 0.17 | 0.54 | 0.56 |
| frame to bytes | 0.03 | 0.21 | 0.19 |
| manifest build + sign | 0.01 | 0.01 | 0.01 |
| python stages total | 3.69 | 13.04 | 12.01 |
| ffmpeg libx264:medium (separate process) | 5.57 | 11.50 | 25.27 |
| ffmpeg libx264:veryfast (separate process) | 2.37 | 2.85 | 10.77 |
