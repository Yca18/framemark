Benchmark: 300 frames of the Apollo 11 sample, master 1280x720.

| scheme | footprint | PSNR | SSIM | sign ms/f | embed ms/f | verify ms/f | master | crf28 | crf35 | crf40 | 480p | 360p | yt720 | yt360 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| qr | 3.44% | 18.8 dB | 0.9646 | 1.77 | 15.5 | 12.3 | 100% | 100% | 100% | 0% | 93% | 61% | 100% | 15% |
| chromawave | 2.64% | 24.8 dB | 0.9749 | 1.13 | 4.4 | 4.5 | 100% | 0% | 0% | 0% | 0% | 0% | 2% | 0% |
| pixelcode | 0.00% | 29.2 dB | 0.5390 | 1.19 | 24.2 | 40.8 | 100% | 2% | 1% | 0% | 1% | 0% | 3% | 0% |
| dctmark | 0.00% | 37.4 dB | 0.9464 | 2.65 | 19.5 | 7.0 | 100% | 100% | 100% (tag 68%) | 100% (tag 2%) | 100% | 100% (tag 99%) | 100% | 100% (tag 99%) |
| edgestrip | 1.11% | 24.9 dB | 0.9844 | 1.83 | 0.2 | 2.6 | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| phash | 0.00% | 99.0 dB | 1.0000 | 5.76 | 0.0 | 1.3 | 100% | 100% | 100% | 100% | 100% | 100% | 100% | 100% |

pHash same-video collision rate (frames whose 256-bit pHash is within 12 bits of a signed frame >2 s away): 34.3%
