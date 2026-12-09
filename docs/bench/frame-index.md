# Frame index: finding crops by their pixels

`scripts/bench_frame_index.py`. A lookup needs 4 of 10 query frames.

| Clip | Offset | Bucket = signed | Bucket = nearest indexed | Query hits (trim 0 / 37 / 150) |
|---|---|---|---|---|
| apollo11_one_small_step | 0.0% | 93% | 85% | 9 / 8 / 10 |
| apollo11_one_small_step | 0.3% | 57% | 53% | 9 / 8 / 10 |
| apollo11_one_small_step | 0.5% | 14% | 13% | 6 / 5 / 10 |
| apollo11_one_small_step | 1.0% | 0% | 0% | 0 / 0 / 0 |
| earth-spin-a.signed | 0.0% | 92% | 74% | 10 / 10 / 10 |
| earth-spin-a.signed | 0.3% | 14% | 16% | 10 / 10 / 10 |
| earth-spin-a.signed | 0.5% | 4% | 3% | 10 / 10 / 10 |
| earth-spin-a.signed | 1.0% | 0% | 0% | 8 / 10 / 10 |
| earth-spin-b.signed | 0.0% | 91% | 77% | 10 / 10 / 10 |
| earth-spin-b.signed | 0.3% | 19% | 18% | 10 / 10 / 10 |
| earth-spin-b.signed | 0.5% | 7% | 6% | 9 / 10 / 10 |
| earth-spin-b.signed | 1.0% | 0% | 0% | 6 / 8 / 9 |
| earth-spin-c.signed | 0.0% | 85% | 71% | 10 / 9 / 10 |
| earth-spin-c.signed | 0.3% | 23% | 21% | 9 / 10 / 10 |
| earth-spin-c.signed | 0.5% | 11% | 10% | 8 / 9 / 10 |
| earth-spin-c.signed | 1.0% | 0% | 0% | 6 / 9 / 9 |
