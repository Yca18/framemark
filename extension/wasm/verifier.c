/*
 * framemark per-frame verifier core, compiled to WebAssembly for the browser extension
 * (roadmap #20, docs/extension.md). Freestanding C: no libc, no libm.
 *
 * What runs on every frame has to give the same answer as the Python core, bit for bit:
 *
 *   fm_soft_bits   dctmark.soft_bits: float32 luma, OpenCV INTER_AREA to 512x288 (its linear
 *                  path for smaller frames), 8x8 DCT, chip correlation. The tag decode (CRC)
 *                  is in JS (lib/frametag.mjs).
 *   fm_phash       imagehash.phash(hash_size=16 or 8): Pillow convert("L"), Pillow Lanczos
 *                  resize (fixed point), DCT-II as scipy.fftpack computes it, median.
 *   fm_tiles       segments.tile_hashes_and_contrast: one Lanczos resize, per-tile DCT.
 *   fm_phash_mask  segments.phash_and_mask and tile_hashes_contrast_masks: the same hashes
 *   fm_tiles_mask  plus, per hash, segments.confident_mask (the bits the verifier counts).
 *   fm_detect_bars bars.detect_bars, and fm_is_flat bars._flat. BarCropper's state machine
 *                  is in JS (lib/bars.mjs).
 *   fm_crop_strip  segments.crop_strip: convert("L"), Lanczos to (width, 128). The crop search
 *                  then hashes windows of the strip with fm_phash / fm_tiles (channels=1).
 *
 * Exactness: Pillow's grey conversion and resample are integer arithmetic with
 * double-precision coefficients, reproduced here operation for operation, so the 64x64 grey
 * image is identical. The DCTs and OpenCV's float32 resize can differ from numpy/scipy/OpenCV
 * in the last bits (summation order, FMA), so a hash bit can differ only where a coefficient
 * sits within ~1e-9 of the median, which tests/test_extension_parity.py checks does not
 * happen on its fixture. Tables that depend on libm cos or numpy's RNG come from
 * gen_tables.py. Build with -ffp-contract=off so no compiler fuses a multiply-add.
 *
 * Pixels: any buffer of RGB (channels=3) or RGBA (channels=4, alpha ignored) rows, `stride`
 * bytes apart; fm_phash, fm_tiles and fm_crop_strip also take grey (channels=1), which Pillow's
 * convert("L") leaves as it is. A crop is a pointer offset plus a smaller width and height.
 */

#include <stdint.h>
#include <stddef.h>

#include "tables.h"

#define EXPORT __attribute__((visibility("default")))

enum {
    FM_OK = 0,
    FM_E_ARGS = -1,      /* bad size, channels or stride */
    FM_E_MEMORY = -2,    /* frame too large for the scratch arena */
};

#define MAX_SIDE 8192

/* ---- scratch arena: reset at the start of every exported call ------------------------ */

#define ARENA_BYTES (6u << 20)
static unsigned char arena[ARENA_BYTES] __attribute__((aligned(16)));
static size_t arena_top;

static void *take(size_t n) {
    n = (n + 15u) & ~(size_t)15u;
    if (n > ARENA_BYTES - arena_top) return NULL;
    void *p = arena + arena_top;
    arena_top += n;
    return p;
}

static int check_frame(int stride, int channels, int w, int h) {
    if (channels != 3 && channels != 4) return FM_E_ARGS;
    if (w <= 0 || h <= 0 || w > MAX_SIDE || h > MAX_SIDE) return FM_E_ARGS;
    if (stride < w * channels) return FM_E_ARGS;
    return FM_OK;
}

static int check_frame_or_grey(int stride, int channels, int w, int h) {
    if (channels != 1) return check_frame(stride, channels, w, h);
    if (w <= 0 || h <= 0 || w > MAX_SIDE || h > MAX_SIDE) return FM_E_ARGS;
    if (stride < w) return FM_E_ARGS;
    return FM_OK;
}

/* ---- small math, no libm -------------------------------------------------------------- */

static double fm_sqrt(double x) { return __builtin_sqrt(x); }

static int ceil_pos(double x) {             /* ceil for x >= 0 */
    int i = (int)x;
    return (double)i < x ? i + 1 : i;
}

static int fm_floor(double x) {             /* cvFloor */
    int i = (int)x;
    return (double)i > x ? i - 1 : i;
}

static int fm_ceil(double x) {              /* cvCeil */
    int i = (int)x;
    return (double)i < x ? i + 1 : i;
}

static int fm_round(double x) {             /* cvRound / saturate_cast<int>: half to even */
    double r = (x + 0x1.8p52) - 0x1.8p52;
    return (int)r;
}

static uint32_t high_word(double x) {
    union { double d; uint64_t u; } v = { x };
    return (uint32_t)(v.u >> 32);
}

/* sin(x) for |x| < ~1e5, after FreeBSD msun (fdlibm): k_sin.c, k_cos.c, e_rem_pio2.c's
 * medium path. Pillow's Lanczos weights call libm sin(); every correct implementation agrees
 * to within an ulp, and a weight is then rounded to 22 fractional bits. */
static double k_sin(double x, double y, int iy) {
    const double S1 = -1.66666666666666324348e-01, S2 = 8.33333333332248946124e-03,
                 S3 = -1.98412698298579493134e-04, S4 = 2.75573137070700676789e-06,
                 S5 = -2.50507602534068634195e-08, S6 = 1.58969099521155010221e-10;
    double z = x * x, w = z * z;
    double r = S2 + z * (S3 + z * S4) + z * w * (S5 + z * S6);
    double v = z * x;
    if (iy == 0) return x + v * (S1 + z * r);
    return x - ((z * (0.5 * y - v * r) - y) - v * S1);
}

static double k_cos(double x, double y) {
    const double C1 = 4.16666666666666019037e-02, C2 = -1.38888888888741095749e-03,
                 C3 = 2.48015872894767294178e-05, C4 = -2.75573143513906633035e-07,
                 C5 = 2.08757232129817482790e-09, C6 = -1.13596475577881948265e-11;
    double z = x * x, w = z * z;
    double r = z * (C1 + z * (C2 + z * C3)) + w * w * (C4 + z * (C5 + z * C6));
    double hz = 0.5 * z;
    w = 1.0 - hz;
    return w + (((1.0 - w) - hz) + (z * r - x * y));
}

static int rem_pio2(double x, double *y) {
    const double invpio2 = 6.36619772367581382433e-01,
                 pio2_1 = 1.57079632673412561417e+00, pio2_1t = 6.07710050650619224932e-11,
                 pio2_2 = 6.07710050630396597660e-11, pio2_2t = 2.02226624879595063154e-21,
                 pio2_3 = 2.02226624871116645580e-21, pio2_3t = 8.47842766036889956997e-32;
    uint32_t ix = high_word(x) & 0x7fffffffu;
    double fn = (x * invpio2 + 0x1.8p52) - 0x1.8p52;
    int n = (int)fn;
    double r = x - fn * pio2_1, w = fn * pio2_1t, t;
    int j = (int)(ix >> 20), i;
    y[0] = r - w;
    i = j - (int)((high_word(y[0]) >> 20) & 0x7ff);
    if (i > 16) {
        t = r; w = fn * pio2_2; r = t - w;
        w = fn * pio2_2t - ((t - r) - w);
        y[0] = r - w;
        i = j - (int)((high_word(y[0]) >> 20) & 0x7ff);
        if (i > 49) {
            t = r; w = fn * pio2_3; r = t - w;
            w = fn * pio2_3t - ((t - r) - w);
            y[0] = r - w;
        }
    }
    y[1] = (r - y[0]) - w;
    return n;
}

static double fm_sin(double x) {
    uint32_t ix = high_word(x) & 0x7fffffffu;
    if (ix <= 0x3fe921fbu) {
        if (ix < 0x3e500000u) return x;           /* |x| < 2^-26 */
        return k_sin(x, 0.0, 0);
    }
    double y[2];
    int n = rem_pio2(x, y);
    switch (n & 3) {
    case 0: return k_sin(y[0], y[1], 1);
    case 1: return k_cos(y[0], y[1]);
    case 2: return -k_sin(y[0], y[1], 1);
    default: return -k_cos(y[0], y[1]);
    }
}

/* ---- Pillow: convert("L") and resize(LANCZOS) for 8-bit images ----------------------- */

#define PRECISION_BITS (32 - 8 - 2)

static inline uint8_t pil_l(const uint8_t *p, int ch) {  /* Convert.c rgb2l: L24(rgb) >> 16 */
    if (ch == 1) return p[0];                                /* already "L" */
    return (uint8_t)(((uint32_t)p[0] * 19595u + (uint32_t)p[1] * 38470u
                      + (uint32_t)p[2] * 7471u + 0x8000u) >> 16);
}

static double sinc_filter(double x) {
    if (x == 0.0) return 1.0;
    x = x * 3.14159265358979323846;
    return fm_sin(x) / x;
}

static double lanczos_filter(double x) {
    if (-3.0 <= x && x < 3.0) return sinc_filter(x) * sinc_filter(x / 3);
    return 0.0;
}

typedef struct { int ksize; int *bounds; int32_t *kk; } coeffs_t;

/* Resample.c precompute_coeffs + normalize_coeffs_8bpc, box = (0, insize). */
static int precompute_coeffs(int insize, int outsize, coeffs_t *c) {
    float in0 = 0.0f, in1 = (float)insize;
    double scale, filterscale, support, center, ww, ss;
    filterscale = scale = (double)(in1 - in0) / outsize;
    if (filterscale < 1.0) filterscale = 1.0;
    support = 3.0 * filterscale;
    int ksize = ceil_pos(support) * 2 + 1;
    double *pre = take((size_t)outsize * ksize * sizeof(double));
    c->kk = take((size_t)outsize * ksize * sizeof(int32_t));
    c->bounds = take((size_t)outsize * 2 * sizeof(int));
    if (!pre || !c->kk || !c->bounds) return FM_E_MEMORY;
    c->ksize = ksize;
    for (int xx = 0; xx < outsize; xx++) {
        center = in0 + (xx + 0.5) * scale;
        ww = 0.0;
        ss = 1.0 / filterscale;
        int xmin = (int)(center - support + 0.5);
        if (xmin < 0) xmin = 0;
        int xmax = (int)(center + support + 0.5);
        if (xmax > insize) xmax = insize;
        xmax -= xmin;
        double *k = &pre[(size_t)xx * ksize];
        int x;
        for (x = 0; x < xmax; x++) {
            double wgt = lanczos_filter((x + xmin - center + 0.5) * ss);
            k[x] = wgt;
            ww += wgt;
        }
        for (x = 0; x < xmax; x++) {
            if (ww != 0.0) k[x] /= ww;
        }
        for (; x < ksize; x++) k[x] = 0;
        c->bounds[xx * 2 + 0] = xmin;
        c->bounds[xx * 2 + 1] = xmax;
    }
    for (size_t i = 0; i < (size_t)outsize * ksize; i++) {
        if (pre[i] < 0) c->kk[i] = (int32_t)(-0.5 + pre[i] * (1 << PRECISION_BITS));
        else c->kk[i] = (int32_t)(0.5 + pre[i] * (1 << PRECISION_BITS));
    }
    return FM_OK;
}

static inline uint8_t clip8(int32_t in) {
    int32_t v = in >> PRECISION_BITS;           /* arithmetic shift, as clip8_lookups */
    return v < 0 ? 0 : v > 255 ? 255 : (uint8_t)v;
}

/* Image.fromarray(rgb).convert("L").resize((ow, oh), LANCZOS) into out (ow*oh bytes). */
static int pil_grey_resize(const uint8_t *px, int stride, int ch, int w, int h,
                           int ow, int oh, uint8_t *out) {
    if (ow == w && oh == h) {                    /* Image.resize returns a copy */
        for (int y = 0; y < h; y++)
            for (int x = 0; x < w; x++) out[y * ow + x] = pil_l(px + (size_t)y * stride + x * ch, ch);
        return FM_OK;
    }
    coeffs_t ch_, cv_;
    int need_h = ow != w, need_v = oh != h, rc;
    if ((rc = precompute_coeffs(w, ow, &ch_)) || (rc = precompute_coeffs(h, oh, &cv_))) return rc;
    /* Resample.c ImagingResampleInner: "If height is being scaled down more than twice the
     * amount the width is, run the vertical pass first" (full width, no row window). */
    if ((h - oh) > 0 && (h - oh) > (w - ow) * 2) {
        uint8_t *mid = take((size_t)w * oh);
        if (!mid) return FM_E_MEMORY;
        for (int yy = 0; yy < oh; yy++) {
            int ymin = cv_.bounds[yy * 2], ymax = cv_.bounds[yy * 2 + 1];
            const int32_t *k = &cv_.kk[(size_t)yy * cv_.ksize];
            for (int xx = 0; xx < w; xx++) {
                int32_t ss0 = 1 << (PRECISION_BITS - 1);
                for (int y = 0; y < ymax; y++)
                    ss0 += (int32_t)pil_l(px + (size_t)(y + ymin) * stride + xx * ch, ch) * k[y];
                mid[(size_t)yy * w + xx] = clip8(ss0);
            }
        }
        if (!need_h) {
            for (int i = 0; i < ow * oh; i++) out[i] = mid[i];
            return FM_OK;
        }
        for (int yy = 0; yy < oh; yy++)
            for (int xx = 0; xx < ow; xx++) {
                int xmin = ch_.bounds[xx * 2], xmax = ch_.bounds[xx * 2 + 1];
                const int32_t *k = &ch_.kk[(size_t)xx * ch_.ksize];
                int32_t ss0 = 1 << (PRECISION_BITS - 1);
                for (int x = 0; x < xmax; x++) ss0 += (int32_t)mid[(size_t)yy * w + x + xmin] * k[x];
                out[yy * ow + xx] = clip8(ss0);
            }
        return FM_OK;
    }
    int ybox_first = cv_.bounds[0];
    int ybox_last = cv_.bounds[oh * 2 - 2] + cv_.bounds[oh * 2 - 1];
    int th = need_h ? ybox_last - ybox_first : h;
    uint8_t *tmp = take((size_t)ow * th);
    if (!tmp) return FM_E_MEMORY;
    if (need_h) {
        for (int i = 0; i < oh; i++) cv_.bounds[i * 2] -= ybox_first;
        uint8_t *row = take((size_t)w);
        if (!row) return FM_E_MEMORY;
        for (int yy = 0; yy < th; yy++) {
            const uint8_t *src = px + (size_t)(yy + ybox_first) * stride;
            for (int x = 0; x < w; x++) row[x] = pil_l(src + x * ch, ch);
            for (int xx = 0; xx < ow; xx++) {
                int xmin = ch_.bounds[xx * 2], xmax = ch_.bounds[xx * 2 + 1];
                const int32_t *k = &ch_.kk[(size_t)xx * ch_.ksize];
                int32_t ss0 = 1 << (PRECISION_BITS - 1);
                for (int x = 0; x < xmax; x++) ss0 += (int32_t)row[x + xmin] * k[x];
                tmp[(size_t)yy * ow + xx] = clip8(ss0);
            }
        }
    } else {
        for (int y = 0; y < h; y++)
            for (int x = 0; x < w; x++) tmp[(size_t)y * ow + x] = pil_l(px + (size_t)y * stride + x * ch, ch);
    }
    if (!need_v) {
        for (int i = 0; i < ow * oh; i++) out[i] = tmp[i];
        return FM_OK;
    }
    for (int yy = 0; yy < oh; yy++) {
        int ymin = cv_.bounds[yy * 2], ymax = cv_.bounds[yy * 2 + 1];
        const int32_t *k = &cv_.kk[(size_t)yy * cv_.ksize];
        for (int xx = 0; xx < ow; xx++) {
            int32_t ss0 = 1 << (PRECISION_BITS - 1);
            for (int y = 0; y < ymax; y++) ss0 += (int32_t)tmp[(size_t)(y + ymin) * ow + xx] * k[y];
            out[yy * ow + xx] = clip8(ss0);
        }
    }
    return FM_OK;
}

/* ---- pHash ---------------------------------------------------------------------------- */

static void sort_doubles(double *a, int n) {   /* insertion sort: n <= 256 */
    for (int i = 1; i < n; i++) {
        double v = a[i];
        int j = i - 1;
        while (j >= 0 && a[j] > v) { a[j + 1] = a[j]; j--; }
        a[j + 1] = v;
    }
}

static double median(const double *v, int n, double *scratch) {   /* numpy.median, n even */
    for (int i = 0; i < n; i++) scratch[i] = v[i];
    sort_doubles(scratch, n);
    return (scratch[n / 2 - 1] + scratch[n / 2]) / 2.0;
}

static void pack_bits(const double *v, int n, double med, uint8_t *out) {
    for (int i = 0; i < n / 8; i++) out[i] = 0;
    for (int i = 0; i < n; i++)
        if (v[i] > med) out[i >> 3] |= (uint8_t)(0x80u >> (i & 7));
}

/* segments.confident_mask: every bit set except up to `cap` whose coefficient is within
 * `margin` of the median, smallest gap first, then lowest index (a stable sort, as numpy's
 * argsort(kind="stable") over the indices in order); all bits if fewer than `min_low` are.
 * margin <= 0 or cap <= 0: all bits. */
static void pack_mask(const double *v, int n, double med, double margin, int cap, int min_low,
                      uint8_t *out) {
    for (int i = 0; i < n / 8; i++) out[i] = 0xff;
    if (margin <= 0.0 || cap <= 0) return;
    int idx[256], m = 0;
    double gap[256];
    for (int i = 0; i < n; i++) {
        double g = v[i] - med;
        if (g < 0) g = -g;
        if (g < margin) { idx[m] = i; gap[m] = g; m++; }
    }
    if (m < min_low) return;
    if (m > cap) {
        for (int i = 1; i < m; i++) {           /* insertion sort by gap: stable */
            double gv = gap[i];
            int iv = idx[i], j = i - 1;
            while (j >= 0 && gap[j] > gv) { gap[j + 1] = gap[j]; idx[j + 1] = idx[j]; j--; }
            gap[j + 1] = gv;
            idx[j + 1] = iv;
        }
        m = cap;
    }
    for (int k = 0; k < m; k++) out[idx[k] >> 3] &= (uint8_t)~(0x80u >> (idx[k] & 7));
}

/* imagehash.phash(Image.fromarray(rgb), hash_size): hash_size 16 (256 bits, formats v2/v3)
 * or 8 (64 bits, format v1). out: hash_size^2/8 bytes, big-endian like int(str(hash), 16).
 * out_mask (fm_phash_mask; may be 0): the same size, confident_mask(margin, cap, min_low). */
static int phash_impl(const uint8_t *px, int stride, int channels, int w, int h, int hash_size,
                      double margin, int cap, int min_low, uint8_t *out, uint8_t *out_mask) {
    arena_top = 0;
    int rc = check_frame_or_grey(stride, channels, w, h);
    if (rc) return rc;
    if (hash_size != 16 && hash_size != 8) return FM_E_ARGS;
    const int n = hash_size * 4;
    const double *T = hash_size == 16 ? PHASH_DCT64 : PHASH_DCT32;
    uint8_t *img = take((size_t)n * n);
    if (!img) return FM_E_MEMORY;
    if ((rc = pil_grey_resize(px, stride, channels, w, h, n, n, img))) return rc;
    double a[16 * 64], d[256], scratch[256];
    for (int k = 0; k < hash_size; k++)          /* dct(axis=0): rows k of T @ pixels */
        for (int c = 0; c < n; c++) {
            double s = 0.0;
            for (int r = 0; r < n; r++) s += T[k * n + r] * (double)img[r * n + c];
            a[k * n + c] = s;
        }
    for (int k = 0; k < hash_size; k++)          /* dct(axis=1) */
        for (int l = 0; l < hash_size; l++) {
            double s = 0.0;
            for (int c = 0; c < n; c++) s += a[k * n + c] * T[l * n + c];
            d[k * hash_size + l] = s;
        }
    int bits = hash_size * hash_size;
    double med = median(d, bits, scratch);
    pack_bits(d, bits, med, out);
    if (out_mask) pack_mask(d, bits, med, margin, cap, min_low, out_mask);
    return FM_OK;
}

EXPORT int fm_phash(const uint8_t *px, int stride, int channels, int w, int h,
                    int hash_size, uint8_t *out) {
    return phash_impl(px, stride, channels, w, h, hash_size, 0.0, 0, 0, out, 0);
}

EXPORT int fm_phash_mask(const uint8_t *px, int stride, int channels, int w, int h,
                         int hash_size, double margin, int cap, int min_low, uint8_t *out,
                         uint8_t *out_mask) {
    return phash_impl(px, stride, channels, w, h, hash_size, margin, cap, min_low, out, out_mask);
}

/* segments.tile_hashes_and_contrast(rgb, grid, bits). out_hashes: grid^2 * bits/8 bytes
 * (each tile big-endian, row-major from the top left); out_std: grid^2 doubles.
 * out_masks (fm_tiles_mask; may be 0): laid out as out_hashes, confident_mask(margin, cap,
 * min_low). */
static int tiles_impl(const uint8_t *px, int stride, int channels, int w, int h, int grid,
                      int bits, double margin, int cap, int min_low, uint8_t *out_hashes,
                      double *out_std, uint8_t *out_masks) {
    arena_top = 0;
    int rc = check_frame_or_grey(stride, channels, w, h);
    if (rc) return rc;
    if (grid < 2 || grid > 8 || (bits != 64 && bits != 16)) return FM_E_ARGS;
    const int tpx = bits == 64 ? 32 : 16, side = bits == 64 ? 8 : 4, n = grid * tpx;
    const double *C = bits == 64 ? TILE_DCT32 : TILE_DCT16;
    uint8_t *img = take((size_t)n * n);
    if (!img) return FM_E_MEMORY;
    if ((rc = pil_grey_resize(px, stride, channels, w, h, n, n, img))) return rc;
    double a[8 * 32], d[64], scratch[64];
    for (int t = 0; t < grid * grid; t++) {
        const uint8_t *blk = img + (size_t)(t / grid) * tpx * n + (t % grid) * tpx;
        for (int k = 0; k < side; k++)
            for (int c = 0; c < tpx; c++) {
                double s = 0.0;
                for (int r = 0; r < tpx; r++) s += C[k * tpx + r] * (double)blk[r * n + c];
                a[k * tpx + c] = s;
            }
        for (int k = 0; k < side; k++)
            for (int l = 0; l < side; l++) {
                double s = 0.0;
                for (int c = 0; c < tpx; c++) s += a[k * tpx + c] * C[l * tpx + c];
                d[k * side + l] = s;
            }
        double med = median(d, side * side, scratch);
        pack_bits(d, side * side, med, out_hashes + t * (bits / 8));
        double sum = 0.0, sq = 0.0;
        for (int r = 0; r < tpx; r++)
            for (int c = 0; c < tpx; c++) sum += blk[r * n + c];
        double mean = sum / (tpx * tpx);
        for (int r = 0; r < tpx; r++)
            for (int c = 0; c < tpx; c++) {
                double dv = blk[r * n + c] - mean;
                sq += dv * dv;
            }
        out_std[t] = fm_sqrt(sq / (tpx * tpx));
        if (out_masks) pack_mask(d, side * side, med, margin, cap, min_low, out_masks + t * (bits / 8));
    }
    return FM_OK;
}

EXPORT int fm_tiles(const uint8_t *px, int stride, int channels, int w, int h,
                    int grid, int bits, uint8_t *out_hashes, double *out_std) {
    return tiles_impl(px, stride, channels, w, h, grid, bits, 0.0, 0, 0, out_hashes, out_std, 0);
}

EXPORT int fm_tiles_mask(const uint8_t *px, int stride, int channels, int w, int h, int grid,
                         int bits, double margin, int cap, int min_low, uint8_t *out_hashes,
                         double *out_std, uint8_t *out_masks) {
    return tiles_impl(px, stride, channels, w, h, grid, bits, margin, cap, min_low, out_hashes,
                      out_std, out_masks);
}

/* segments.crop_strip(rgb): grey, Lanczos to (ow, oh) = (round(w * 720 / h), 128); the caller
 * passes both. out: ow * oh bytes, outside the arena (fm_input's buffer). */
EXPORT int fm_crop_strip(const uint8_t *px, int stride, int channels, int w, int h,
                         int ow, int oh, uint8_t *out) {
    arena_top = 0;
    int rc = check_frame_or_grey(stride, channels, w, h);
    if (rc) return rc;
    if (ow <= 0 || oh <= 0 || ow > MAX_SIDE || oh > MAX_SIDE) return FM_E_ARGS;
    return pil_grey_resize(px, stride, channels, w, h, ow, oh, out);
}

/* ---- dctmark soft bits ------------------------------------------------------------------ */

#define CANON_W 512
#define CANON_H 288

static void luma_row(const uint8_t *row, int ch, int w, float *out) {   /* dctmark._luma */
    for (int x = 0; x < w; x++) {
        const uint8_t *p = row + x * ch;
        out[x] = (float)p[0] * 0.299f + (float)p[1] * 0.587f + (float)p[2] * 0.114f;
    }
}

typedef struct { int di, si; float alpha; } decimate_t;

/* OpenCV resize.cpp computeResizeAreaTab, cn = 1. */
static int area_tab(int ssize, int dsize, double scale, decimate_t *tab) {
    int k = 0;
    for (int dx = 0; dx < dsize; dx++) {
        double fsx1 = dx * scale, fsx2 = fsx1 + scale;
        double cell = scale < ssize - fsx1 ? scale : ssize - fsx1;
        int sx1 = fm_ceil(fsx1), sx2 = fm_floor(fsx2);
        if (sx2 > ssize - 1) sx2 = ssize - 1;
        if (sx1 > sx2) sx1 = sx2;
        if (sx1 - fsx1 > 1e-3) {
            tab[k].di = dx; tab[k].si = sx1 - 1;
            tab[k++].alpha = (float)((sx1 - fsx1) / cell);
        }
        for (int sx = sx1; sx < sx2; sx++) {
            tab[k].di = dx; tab[k].si = sx;
            tab[k++].alpha = (float)(1.0 / cell);
        }
        if (fsx2 - sx2 > 1e-3) {
            double a = fsx2 - sx2;
            if (a > 1.0) a = 1.0;
            if (a > cell) a = cell;
            tab[k].di = dx; tab[k].si = sx2;
            tab[k++].alpha = (float)(a / cell);
        }
    }
    return k;
}

/* OpenCV resize.cpp's coefficients for INTER_AREA where it doesn't shrink (area_mode): source
 * index ofs[d], weight alpha[d] for index ofs[d] + 1 and 1 - alpha[d] for ofs[d]. */
static void area_linear_tab(int ssize, int dsize, int *ofs, float *alpha) {
    double inv = (double)dsize / ssize, scale = 1.0 / inv;
    for (int d = 0; d < dsize; d++) {
        int s = fm_floor(d * scale);
        float f = (float)((d + 1) - (s + 1) * inv);
        f = f <= 0 ? 0.f : f - (float)fm_floor(f);
        ofs[d] = s;
        alpha[d] = f;
    }
}

/* One source row resized to CANON_W: linear, and the last source pixel alone past the edge. */
static void linear_row(const float *row, int w, const int *xofs, const float *xalpha, float *out) {
    for (int dx = 0; dx < CANON_W; dx++) {
        int sx = xofs[dx];
        out[dx] = sx >= w - 1 ? row[w - 1] : row[sx] * (1.f - xalpha[dx]) + row[sx + 1] * xalpha[dx];
    }
}

/* cv2.resize(luma, (512, 288), interpolation=INTER_AREA) for a frame narrower or shorter than
 * that. OpenCV averages areas only when it shrinks both ways (scale_x >= 1 && scale_y >= 1);
 * otherwise it interpolates linearly with area-mode weights, both ways, and so does this. A
 * 4:3 frame at 360p (480x360) and every frame at 240p land here. */
static int to_canon_linear(const uint8_t *px, int stride, int ch, int w, int h, float *canon) {
    int *xofs = take(sizeof(int) * CANON_W), *yofs = take(sizeof(int) * CANON_H);
    float *xalpha = take(sizeof(float) * CANON_W), *yalpha = take(sizeof(float) * CANON_H);
    float *luma = take(sizeof(float) * (size_t)w);
    float *r0 = take(sizeof(float) * CANON_W), *r1 = take(sizeof(float) * CANON_W);
    if (!xofs || !yofs || !xalpha || !yalpha || !luma || !r0 || !r1) return FM_E_MEMORY;
    area_linear_tab(w, CANON_W, xofs, xalpha);
    area_linear_tab(h, CANON_H, yofs, yalpha);
    int have0 = -1, have1 = -1;
    for (int dy = 0; dy < CANON_H; dy++) {
        int s0 = yofs[dy] < h - 1 ? yofs[dy] : h - 1, s1 = yofs[dy] + 1 < h - 1 ? yofs[dy] + 1 : h - 1;
        if (s0 == have1) {                       /* the next row down: reuse it */
            float *t = r0; r0 = r1; r1 = t;
            have0 = have1; have1 = -1;
        }
        if (s0 != have0) {
            luma_row(px + (size_t)s0 * stride, ch, w, luma);
            linear_row(luma, w, xofs, xalpha, r0);
            have0 = s0;
        }
        if (s1 != have1) {
            luma_row(px + (size_t)s1 * stride, ch, w, luma);
            linear_row(luma, w, xofs, xalpha, r1);
            have1 = s1;
        }
        float b1 = yalpha[dy], b0 = 1.f - b1;
        for (int dx = 0; dx < CANON_W; dx++) canon[dy * CANON_W + dx] = r0[dx] * b0 + r1[dx] * b1;
    }
    return FM_OK;
}

/* cv2.resize(luma, (512, 288), interpolation=INTER_AREA) for a frame at least that large. */
static int to_canon(const uint8_t *px, int stride, int ch, int w, int h, float *canon) {
    double inv_sx = (double)CANON_W / w, inv_sy = (double)CANON_H / h;
    double sx = 1.0 / inv_sx, sy = 1.0 / inv_sy;
    int isx = fm_round(sx), isy = fm_round(sy);
    double ex = sx - isx, ey = sy - isy;
    if (ex < 0) ex = -ex;
    if (ey < 0) ey = -ey;
    if (ex < 2.220446049250313e-16 && ey < 2.220446049250313e-16) {      /* resizeAreaFast */
        float *rows = take(sizeof(float) * (size_t)w * isy);
        if (!rows) return FM_E_MEMORY;
        int area = isx * isy;
        float scale = 1.f / (float)area;
        for (int dy = 0; dy < CANON_H; dy++) {
            for (int r = 0; r < isy; r++)
                luma_row(px + (size_t)(dy * isy + r) * stride, ch, w, rows + (size_t)r * w);
            for (int dx = 0; dx < CANON_W; dx++) {
                const float *s0 = rows + dx * isx;
                if (isx == 2 && isy == 2) {          /* ResizeAreaFastVec_SIMD_32f */
                    canon[dy * CANON_W + dx] = ((s0[0] + s0[1]) + (s0[w] + s0[w + 1])) * 0.25f;
                    continue;
                }
                float sum = 0;
                int k = 0;
                for (; k <= area - 4; k += 4) {
                    float v[4];
                    for (int q = 0; q < 4; q++) v[q] = s0[(size_t)((k + q) / isx) * w + (k + q) % isx];
                    sum += v[0] + v[1] + v[2] + v[3];
                }
                for (; k < area; k++) sum += s0[(size_t)(k / isx) * w + k % isx];
                canon[dy * CANON_W + dx] = sum * scale;
            }
        }
        return FM_OK;
    }
    decimate_t *xtab = take(sizeof(decimate_t) * (size_t)w * 2);
    decimate_t *ytab = take(sizeof(decimate_t) * (size_t)h * 2);
    float *row = take(sizeof(float) * (size_t)w);
    float *buf = take(sizeof(float) * CANON_W), *sum = take(sizeof(float) * CANON_W);
    if (!xtab || !ytab || !row || !buf || !sum) return FM_E_MEMORY;
    int nx = area_tab(w, CANON_W, sx, xtab), ny = area_tab(h, CANON_H, sy, ytab);
    int prev_dy = ytab[0].di, have = -1;
    for (int dx = 0; dx < CANON_W; dx++) sum[dx] = 0;
    for (int j = 0; j < ny; j++) {
        float beta = ytab[j].alpha;
        int dy = ytab[j].di, syy = ytab[j].si;
        if (syy != have) { luma_row(px + (size_t)syy * stride, ch, w, row); have = syy; }
        for (int dx = 0; dx < CANON_W; dx++) buf[dx] = 0;
        for (int k = 0; k < nx; k++) {
            float t = row[xtab[k].si] * xtab[k].alpha;
            buf[xtab[k].di] += t;
        }
        if (dy != prev_dy) {
            for (int dx = 0; dx < CANON_W; dx++) {
                canon[prev_dy * CANON_W + dx] = sum[dx];
                sum[dx] = beta * buf[dx];
            }
            prev_dy = dy;
        } else {
            for (int dx = 0; dx < CANON_W; dx++) {
                float t = beta * buf[dx];
                sum[dx] += t;
            }
        }
    }
    for (int dx = 0; dx < CANON_W; dx++) canon[prev_dy * CANON_W + dx] = sum[dx];
    return FM_OK;
}

/* dctmark.soft_bits(rgb): 64 per-bit correlations, positive means 1. */
EXPORT int fm_soft_bits(const uint8_t *px, int stride, int channels, int w, int h, double *out) {
    arena_top = 0;
    int rc = check_frame(stride, channels, w, h);
    if (rc) return rc;
    float *canon = take(sizeof(float) * CANON_W * CANON_H);
    if (!canon) return FM_E_MEMORY;
    rc = w < CANON_W || h < CANON_H ? to_canon_linear(px, stride, channels, w, h, canon)
                                    : to_canon(px, stride, channels, w, h, canon);
    if (rc) return rc;
    static const int rows[5] = { 0, 1, 1, 0, 2 }, cols[5] = { 1, 0, 1, 2, 0 };
    for (int b = 0; b < FM_TAG_BITS; b++) out[b] = 0.0;
    int chip = 0;
    for (int by = 0; by < CANON_H / 8; by++)
        for (int bx = 0; bx < CANON_W / 8; bx++) {
            /* rp[j][l] = sum_k block[j][k] * D[l][k], for l = 0..2 */
            double rp[8][3];
            for (int j = 0; j < 8; j++) {
                const float *src = canon + (by * 8 + j) * CANON_W + bx * 8;
                for (int l = 0; l < 3; l++) {
                    double s = 0.0;
                    for (int k = 0; k < 8; k++) s += DCT8[l * 8 + k] * (double)src[k];
                    rp[j][l] = s;
                }
            }
            for (int c = 0; c < 5; c++, chip++) {
                double s = 0.0;
                for (int j = 0; j < 8; j++) s += DCT8[rows[c] * 8 + j] * rp[j][cols[c]];
                out[CHIP_BIT[chip]] += CHIP_NEG[chip] ? -s : s;
            }
        }
    for (int b = 0; b < FM_TAG_BITS; b++) out[b] = out[b] / SQRT_CHIPS[0];
    return FM_OK;
}

/* ---- bars.py ------------------------------------------------------------------------------ */

#define FLAT_STD 6.0
#define COLOUR_TOL 10.0
#define MIN_BAR 0.02
#define MIN_BAR_PX 4
#define MIN_PICTURE 0.25
#define BALANCE_PX 4
#define STRIDE 4

/* bars._flat: max per-channel std of frame[::8, ::8] <= FLAT_STD. */
EXPORT int fm_is_flat(const uint8_t *px, int stride, int channels, int w, int h) {
    if (check_frame(stride, channels, w, h)) return FM_E_ARGS;
    double sum[3] = { 0, 0, 0 }, mean[3], sq[3] = { 0, 0, 0 }, best = 0;
    long n = 0;
    for (int y = 0; y < h; y += STRIDE * 2)
        for (int x = 0; x < w; x += STRIDE * 2, n++)
            for (int c = 0; c < 3; c++) sum[c] += px[(size_t)y * stride + x * channels + c];
    for (int c = 0; c < 3; c++) mean[c] = sum[c] / n;
    for (int y = 0; y < h; y += STRIDE * 2)
        for (int x = 0; x < w; x += STRIDE * 2)
            for (int c = 0; c < 3; c++) {
                double d = px[(size_t)y * stride + x * channels + c] - mean[c];
                sq[c] += d * d;
            }
    for (int c = 0; c < 3; c++) {
        double s = fm_sqrt(sq[c] / n);
        if (s > best) best = s;
    }
    return best <= FLAT_STD;
}

static inline float px_f(const uint8_t *px, int stride, int ch, int y, int x, int c) {
    return (float)px[(size_t)y * stride + x * ch + c];
}

/* Per-row stats of frame[:, ::4] (cv2.reduce to a column, REDUCE_AVG, float32). */
static void row_stats(const uint8_t *px, int stride, int ch, int w, int h, float *mean, float *sd) {
    int ncol = (w + STRIDE - 1) / STRIDE;
    float inv = (float)(1.0 / ncol);
    for (int y = 0; y < h; y++) {
        float best = 0;
        for (int c = 0; c < 3; c++) {
            float s, q;
            if (ncol == 1) {
                s = px_f(px, stride, ch, y, 0, c);
                q = s * s;
            } else {                               /* ReduceC_Invoker: two accumulators */
                float a0 = px_f(px, stride, ch, y, 0, c), a1 = px_f(px, stride, ch, y, STRIDE, c);
                float q0 = a0 * a0, q1 = a1 * a1;
                int i = 2;
                for (; i <= ncol - 4; i += 4) {
                    float v0 = px_f(px, stride, ch, y, i * STRIDE, c);
                    float v1 = px_f(px, stride, ch, y, (i + 1) * STRIDE, c);
                    float v2 = px_f(px, stride, ch, y, (i + 2) * STRIDE, c);
                    float v3 = px_f(px, stride, ch, y, (i + 3) * STRIDE, c);
                    a0 += v0; a1 += v1; a0 += v2; a1 += v3;
                    float s0 = v0 * v0, s1 = v1 * v1, s2 = v2 * v2, s3 = v3 * v3;
                    q0 += s0; q1 += s1; q0 += s2; q1 += s3;
                }
                for (; i < ncol; i++) {
                    float v = px_f(px, stride, ch, y, i * STRIDE, c);
                    float vv = v * v;
                    a0 += v; q0 += vv;
                }
                s = a0 + a1;
                q = q0 + q1;
            }
            float m = s * inv, mq = q * inv, mm = m * m;
            float var = mq - mm;
            if (var < 0) var = 0;
            float sdv = __builtin_sqrtf(var);
            mean[y * 3 + c] = m;
            if (sdv > best) best = sdv;
        }
        sd[y] = best;
    }
}

/* Per-column stats of frame[::4, :] (cv2.reduce to a row, REDUCE_AVG, float32). */
static void col_stats(const uint8_t *px, int stride, int ch, int w, int h, float *mean, float *sd) {
    int nrow = (h + STRIDE - 1) / STRIDE;
    float inv = (float)(1.0 / nrow);
    for (int x = 0; x < w; x++) {
        float best = 0;
        for (int c = 0; c < 3; c++) {
            float s = 0, q = 0;
            for (int r = 0; r < nrow; r++) {
                float v = px_f(px, stride, ch, r * STRIDE, x, c);
                float vv = v * v;
                if (r == 0) { s = v; q = vv; } else { s += v; q += vv; }
            }
            float m = s * inv, mq = q * inv, mm = m * m;
            float var = mq - mm;
            if (var < 0) var = 0;
            float sdv = __builtin_sqrtf(var);
            mean[x * 3 + c] = m;
            if (sdv > best) best = sdv;
        }
        sd[x] = best;
    }
}

static float colour_dist(const float *a, const float *b) {
    float best = 0;
    for (int c = 0; c < 3; c++) {
        float d = a[c] - b[c];
        if (d < 0) d = -d;
        if (d > best) best = d;
    }
    return best;
}

/* bars._run, forwards (dir = 1) or from the far end (dir = -1). */
static int run_len(const float *mean, const float *sd, int n, int dir) {
    const float *ref = mean + (dir > 0 ? 0 : (n - 1) * 3);
    for (int i = 0; i < n; i++) {
        int idx = dir > 0 ? i : n - 1 - i;
        if (!(sd[idx] <= FLAT_STD && colour_dist(mean + idx * 3, ref) <= COLOUR_TOL)) return i;
    }
    return n;
}

static int pair_ok(int a, int b, int n) {       /* bars._pair */
    int lo = (int)(MIN_BAR * n);
    if (lo < MIN_BAR_PX) lo = MIN_BAR_PX;
    int bal = n / 100 > BALANCE_PX ? n / 100 : BALANCE_PX;
    int diff = a - b < 0 ? b - a : a - b;
    if (a < lo || b < lo || diff > bal) return 0;
    if (n - a - b < MIN_PICTURE * n) return 0;
    return 1;
}

/* bars.detect_bars: 1 and out = {top, bottom, left, right} when bars were found, else 0. */
EXPORT int fm_detect_bars(const uint8_t *px, int stride, int channels, int w, int h, int *out) {
    arena_top = 0;
    if (check_frame(stride, channels, w, h)) return FM_E_ARGS;
    out[0] = out[1] = out[2] = out[3] = 0;
    if (fm_is_flat(px, stride, channels, w, h)) return 0;
    float *rmean = take(sizeof(float) * 3 * (size_t)h), *rsd = take(sizeof(float) * (size_t)h);
    float *cmean = take(sizeof(float) * 3 * (size_t)w), *csd = take(sizeof(float) * (size_t)w);
    if (!rmean || !rsd || !cmean || !csd) return FM_E_MEMORY;
    row_stats(px, stride, channels, w, h, rmean, rsd);
    col_stats(px, stride, channels, w, h, cmean, csd);
    int top = 0, bottom = 0, left = 0, right = 0;
    int t = run_len(rmean, rsd, h, 1), b = run_len(rmean, rsd, h, -1);
    if (pair_ok(t, b, h) && colour_dist(rmean, rmean + (h - 1) * 3) <= COLOUR_TOL) { top = t; bottom = b; }
    int l = run_len(cmean, csd, w, 1), r = run_len(cmean, csd, w, -1);
    if (pair_ok(l, r, w) && colour_dist(cmean, cmean + (w - 1) * 3) <= COLOUR_TOL) { left = l; right = r; }
    if (!(top || left)) return 0;
    const uint8_t *inner = px + (size_t)top * stride + (size_t)left * channels;
    if (fm_is_flat(inner, stride, channels, w - left - right, h - top - bottom)) return 0;
    out[0] = top; out[1] = bottom; out[2] = left; out[3] = right;
    return 1;
}

/* ---- memory for the JS side ---------------------------------------------------------------- */

#ifdef __wasm__
extern unsigned char __heap_base;
static size_t input_cap;

/* A buffer of at least n bytes past the arena, for frames and outputs; valid until the next
 * call. Grows linear memory as needed; returns 0 if it can't. */
EXPORT uint8_t *fm_input(size_t n) {
    size_t base = ((size_t)&__heap_base + 15u) & ~(size_t)15u;
    size_t need = base + n;
    size_t have = __builtin_wasm_memory_size(0) * 65536u;
    if (need > have) {
        size_t pages = (need - have + 65535u) / 65536u;
        if (__builtin_wasm_memory_grow(0, pages) == (size_t)-1) return 0;
    }
    input_cap = n;
    return (uint8_t *)base;
}
#endif
