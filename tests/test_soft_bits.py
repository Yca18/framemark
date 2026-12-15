"""segments.confident_mask: which hash bits the verifier counts (docs/verification-markers.md,
"Low-confidence bits"). The extension's WASM gives the same masks: tests/test_extension_parity.py."""

from __future__ import annotations

import numpy as np

from framemark.segments import (
    PHASH_SOFT, TILE_SOFT, compute_phash, compute_tile_hashes, confident_mask, masked_hamming,
    phash_and_mask, tile_hashes_and_contrast, tile_hashes_contrast_masks,
)


def _skipped(mask: int, n: int) -> list[int]:
    return [i for i in range(n) if not (mask >> (n - 1 - i)) & 1]


def test_skips_near_median_bits_up_to_the_cap_nearest_first():
    coefs = np.array([0.0, 100.0, -100.0, 1.0, -2.0, 3.0, 500.0, -500.0])     # median 0.5
    assert _skipped(confident_mask(coefs, (10.0, 8, 0)), 8) == [0, 3, 4, 5]
    assert _skipped(confident_mask(coefs, (10.0, 2, 0)), 8) == [0, 3]       # gaps 0.5, 0.5, then 2.5
    assert confident_mask(coefs, None) == 0xff


def test_textured_blocks_count_every_bit():
    coefs = np.array([0.0, 100.0, -100.0, 1.0, -2.0, 3.0, 500.0, -500.0])
    assert confident_mask(coefs, (10.0, 8, 5)) == 0xff                       # only 4 near the median
    assert _skipped(confident_mask(coefs, (10.0, 8, 4)), 8) == [0, 3, 4, 5]


def test_masked_hamming():
    assert masked_hamming(0b1111, 0b0000, 0b0101) == 2


def test_hashes_are_the_signed_ones_and_textured_tiles_skip_nothing():
    rng = np.random.default_rng(3)
    textured = rng.integers(0, 256, (360, 640, 3), dtype=np.uint8)
    blank = np.full((360, 640, 3), 40, np.uint8)
    blank[170:190, 310:330] = 255                                           # a bright dot on dark
    for rgb in (textured, blank):
        ph, _ = phash_and_mask(rgb)
        assert ph == compute_phash(rgb)
        hashes, contrast, masks = tile_hashes_contrast_masks(rgb)
        assert (hashes, contrast) == tuple(tile_hashes_and_contrast(rgb))
        assert hashes == compute_tile_hashes(rgb)
    _, _, masks = tile_hashes_contrast_masks(textured)
    assert all(m == (1 << 64) - 1 for m in masks)
    _, pmask = phash_and_mask(blank)
    _, _, bmasks = tile_hashes_contrast_masks(blank)
    assert 256 - pmask.bit_count() == PHASH_SOFT[256][1]                    # capped
    assert all(64 - m.bit_count() <= TILE_SOFT[64][1] for m in bmasks)
    assert any(m != (1 << 64) - 1 for m in bmasks)
