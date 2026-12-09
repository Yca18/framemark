/*
 * framemark chromawave decoder — pure C Python extension.
 *
 * decode_bgr(bgr_bytes, height, width) -> bytes | None
 *
 *   bgr_bytes : contiguous uint8 buffer, shape (height, width, 3), BGR
 *   Returns the raw FrameSignature payload bytes on success, None on CRC fail.
 *   Caller passes result to FrameSignature.from_bytes().
 *
 * Mirrors framemark/chromawave.py exactly — ring geometry, sample-point
 * derivation, palette luma targets, calibration and wire format must all
 * stay in lock-step with that file since neither side derives its
 * constants from the other.
 *
 * Seal layout: N_RINGS concentric data rings (innermost -> outermost)
 * around a solid, non-data center disc, anchored SEAL_MARGIN px from the
 * frame's bottom-right corner.  Each ring is divided into wedge cells of
 * ~CELL_ARC px arc length at its mid-radius.  Each cell encodes 3 bits via
 * one of 8 palette colors, chosen so C/M/Y contribute *luma* in a strict
 * 4:2:1 ratio matching their bit weight — the 8 colors land at exactly
 * evenly-spaced luma levels, and decode classifies each cell by luma only
 * (ignoring hue), because lossy video compression preserves luma far more
 * faithfully than fine color/chroma detail, even without chroma
 * subsampling.  Ring 0's cell 0 starts at 12 o'clock and cells read
 * clockwise — a fixed structural constant, not derived from any frame
 * data, so a single frame decodes standalone.
 *
 * Sample points are derived from the *same* pixel classification used to
 * render the seal (not a separately-computed continuous-angle formula),
 * eroded a couple of px away from any cell boundary — the renderer has
 * hard pixel edges (no antialiasing), so two independently-computed
 * geometries can disagree by a pixel after rounding, at this cell size.
 *
 * Calibration: video compression shifts overall brightness/contrast
 * (roughly affine), so the observed luma range is mapped onto the known
 * target range via robust percentile anchors (2nd/98th) before rounding
 * each cell to the nearest of the 8 known levels — percentile anchors
 * tolerate both the population skew from unused-capacity padding cells
 * (mostly value 0) and a handful of noisy outlier cells.
 *
 * Wire format: uint16 length | payload | uint32 CRC-32.
 */

#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <zlib.h>

/* ---- Ring geometry — must match the constants in chromawave.py ---- */
#define CENTER_RADIUS   20.0
#define RING_GAP         3.0
#define RING_THICKNESS  10.0
#define N_RINGS          5
#define CELL_ARC         3.0
#define SEAL_MARGIN      6

#define DRAW_INSET_ANGLE_FRAC 0.15
#define SAMPLES_PER_CELL      26
#define INTERIOR_MARGIN_PX    0

/* ---- Colour model — must match the constants in chromawave.py ---- */
static const double LUMA_WEIGHTS[3] = { 0.299, 0.587, 0.114 };   /* R, G, B */
static const double LUMA_STEP = 32.0;
static const double PALETTE_LUMA[8] = {
    16.184, 48.184, 80.184, 112.184, 144.184, 176.184, 208.184, 240.184,
};

#define MAX_TOTAL_CELLS 8192   /* generous upper bound for the static tables below */
#define MAX_SEAL_DIAMETER 1024 /* generous upper bound for the classification grid */
#define MAX_CELL_PIXELS 256    /* generous upper bound on raw pixels in a single cell */

typedef struct { int16_t row, col; } Sample;

static int     g_total_cells   = 0;
static int     g_seal_diameter = 0;
static Sample  g_samples[MAX_TOTAL_CELLS][SAMPLES_PER_CELL];
static int     g_geometry_ready = 0;

static int _cmp_float(const void *a, const void *b) {
    float fa = *(const float *)a;
    float fb = *(const float *)b;
    return (fa > fb) - (fa < fb);
}

/* Classify every pixel of the seal canvas: which flat cell (0..total-1) it
 * belongs to, or -1 for background/gaps.  Mirrors chromawave.py's
 * _build_render_lut() pixel-for-pixel. */
static void _classify_grid(int32_t *cell_index, int size) {
    double cx = size / 2.0;

    for (int i = 0; i < size * size; i++)
        cell_index[i] = -1;

    int offset = 0;
    for (int ring = 0; ring < N_RINGS; ring++) {
        double r_in  = CENTER_RADIUS + RING_GAP + ring * (RING_THICKNESS + RING_GAP);
        double r_out = r_in + RING_THICKNESS;
        double r_mid = (r_in + r_out) / 2.0;
        int n_cells   = (int)floor((2.0 * M_PI * r_mid) / CELL_ARC);
        if (n_cells < 1) n_cells = 1;
        double step  = 360.0 / n_cells;
        double inset = step * DRAW_INSET_ANGLE_FRAC;

        for (int y = 0; y < size; y++) {
            double dy = y - cx;
            for (int x = 0; x < size; x++) {
                double dx = x - cx;
                double r  = hypot(dx, dy);
                if (r < r_in || r >= r_out)
                    continue;
                double phi = fmod(atan2(dy, dx) * 180.0 / M_PI + 90.0, 360.0);
                if (phi < 0) phi += 360.0;
                int local_cell = (int)(phi / step);
                if (local_cell >= n_cells) local_cell = n_cells - 1;
                double within = phi - local_cell * step;
                if (within >= inset && within <= step - inset)
                    cell_index[y * size + x] = offset + local_cell;
            }
        }
        offset += n_cells;
    }
}

/* True where a pixel's cell_index agrees with itself out to
 * INTERIOR_MARGIN_PX in all 4 cardinal directions (mirrors
 * chromawave.py's _erode_interior). */
static void _erode_interior(const int32_t *cell_index, uint8_t *interior, int size) {
    for (int i = 0; i < size * size; i++)
        interior[i] = 1;

    for (int d = 1; d <= INTERIOR_MARGIN_PX; d++) {
        for (int y = 0; y < size; y++) {
            for (int x = 0; x < size; x++) {
                int idx = y * size + x;
                int32_t self = cell_index[idx];
                int32_t up    = (y - d >= 0)    ? cell_index[(y - d) * size + x] : -2;
                int32_t down  = (y + d < size)  ? cell_index[(y + d) * size + x] : -2;
                int32_t left  = (x - d >= 0)    ? cell_index[y * size + (x - d)] : -2;
                int32_t right = (x + d < size)  ? cell_index[y * size + (x + d)] : -2;
                if (up != self || down != self || left != self || right != self)
                    interior[idx] = 0;
            }
        }
    }
}

/* Build the per-cell sample-point table once.  Geometry is fixed — it
 * doesn't depend on any particular frame's dimensions, only on the
 * constants above — so this never needs to be rebuilt. */
static void _build_geometry(void) {
    if (g_geometry_ready)
        return;

    /* First pass: totals + outer radius, to size the classification grid. */
    double outer_radius = 0.0;
    int total_cells = 0;
    for (int ring = 0; ring < N_RINGS; ring++) {
        double r_in  = CENTER_RADIUS + RING_GAP + ring * (RING_THICKNESS + RING_GAP);
        double r_out = r_in + RING_THICKNESS;
        double r_mid = (r_in + r_out) / 2.0;
        int n_cells   = (int)floor((2.0 * M_PI * r_mid) / CELL_ARC);
        if (n_cells < 1) n_cells = 1;
        total_cells += n_cells;
        if (r_out > outer_radius) outer_radius = r_out;
    }
    /* Must match chromawave.py's VISIBLE_RADIUS = OUTER_RADIUS + RING_GAP —
     * no halo band beyond the last ring anymore (it was purely decorative,
     * always reading as a dark ring around the data with no locating
     * purpose). */
    int size = (int)ceil((outer_radius + RING_GAP) * 2.0);
    if (total_cells > MAX_TOTAL_CELLS) total_cells = MAX_TOTAL_CELLS; /* unreachable in practice */
    if (size > MAX_SEAL_DIAMETER) size = MAX_SEAL_DIAMETER;           /* unreachable in practice */

    g_total_cells   = total_cells;
    g_seal_diameter = size;

    int32_t *cell_index = (int32_t *)malloc((size_t)size * size * sizeof(int32_t));
    uint8_t *interior    = (uint8_t *)malloc((size_t)size * size * sizeof(uint8_t));
    if (!cell_index || !interior) {
        free(cell_index); free(interior);
        g_total_cells = 0; /* leave geometry not-ready-looking on OOM */
        return;
    }
    _classify_grid(cell_index, size);
    _erode_interior(cell_index, interior, size);

    for (int k = 0; k < total_cells; k++) {
        /* Must collect *every* matching pixel before downsampling, not
         * stop at SAMPLES_PER_CELL — cells can have more raw pixels than
         * that (18-28 typical here), and stopping early would sample only
         * the first few encountered in raster-scan order (a clustered,
         * biased subset) instead of SAMPLES_PER_CELL points evenly spread
         * across the whole cell like the Python side does. Invisible on
         * uniform-color synthetic frames (every pixel in a cell is
         * identical) — only shows up as an occasional C-vs-Python decode
         * mismatch once real video compression makes pixel values within
         * a cell vary slightly.
         */
        int16_t ys[MAX_CELL_PIXELS], xs[MAX_CELL_PIXELS];
        int found = 0;

        /* Prefer eroded-interior pixels for this cell. */
        for (int i = 0; i < size * size; i++) {
            if (cell_index[i] == k && interior[i]) {
                if (found < MAX_CELL_PIXELS) {
                    ys[found] = (int16_t)(i / size);
                    xs[found] = (int16_t)(i % size);
                }
                found++;
            }
        }
        if (found > MAX_CELL_PIXELS) found = MAX_CELL_PIXELS; /* unreachable in practice */
        if (found < SAMPLES_PER_CELL) {
            /* Not enough eroded interior (small cell) — fall back to the
             * full cell rather than leaving it under-sampled. */
            found = 0;
            for (int i = 0; i < size * size; i++) {
                if (cell_index[i] == k) {
                    if (found < MAX_CELL_PIXELS) {
                        ys[found] = (int16_t)(i / size);
                        xs[found] = (int16_t)(i % size);
                    }
                    found++;
                }
            }
            if (found > MAX_CELL_PIXELS) found = MAX_CELL_PIXELS;
        }
        if (found == 0) {
            /* Degenerate (unreachable for real geometry): sample the seal center. */
            ys[0] = xs[0] = (int16_t)(size / 2);
            found = 1;
        }
        for (int s = 0; s < SAMPLES_PER_CELL; s++) {
            int pick = (found == 1) ? 0 : (int)lroundf((float)s * (found - 1) / (SAMPLES_PER_CELL - 1));
            g_samples[k][s].row = ys[pick];
            g_samples[k][s].col = xs[pick];
        }
    }

    free(cell_index);
    free(interior);
    g_geometry_ready = 1;
}

/* Must match numpy's default (linear-interpolation) percentile exactly —
 * a plain nearest-rank version disagreed with numpy on real compressed
 * video often enough to occasionally misclassify a boundary cell
 * differently between the C and Python decode paths for the same frame. */
static double _percentile(float *sorted, int n, double p) {
    double idx     = p / 100.0 * (n - 1);
    int    lo_idx  = (int)floor(idx);
    int    hi_idx  = (int)ceil(idx);
    if (lo_idx < 0) lo_idx = 0;
    if (hi_idx >= n) hi_idx = n - 1;
    double frac = idx - lo_idx;
    return sorted[lo_idx] + frac * (sorted[hi_idx] - sorted[lo_idx]);
}

static PyObject *
chroma_decode_bgr(PyObject *self, PyObject *args)
{
    Py_buffer view;
    int height, width;

    if (!PyArg_ParseTuple(args, "y*ii", &view, &height, &width))
        return NULL;

    _build_geometry();
    if (g_total_cells == 0) { PyBuffer_Release(&view); return PyErr_NoMemory(); }

    const uint8_t *bgr = (const uint8_t *)view.buf;

    int x0 = width  - SEAL_MARGIN - g_seal_diameter;
    int y0 = height - SEAL_MARGIN - g_seal_diameter;
    if (x0 < 0 || y0 < 0) { PyBuffer_Release(&view); Py_RETURN_NONE; }

    int n_cells = g_total_cells;
    float *luma    = (float *)malloc(n_cells * sizeof(float));
    float *scratch = (float *)malloc(n_cells * sizeof(float));
    if (!luma || !scratch) {
        free(luma); free(scratch);
        PyBuffer_Release(&view);
        return PyErr_NoMemory();
    }

    for (int c = 0; c < n_cells; c++) {
        double sr = 0, sg = 0, sb = 0;
        for (int s = 0; s < SAMPLES_PER_CELL; s++) {
            int row = y0 + g_samples[c][s].row;
            int col = x0 + g_samples[c][s].col;
            if (row < 0) row = 0; if (row >= height) row = height - 1;
            if (col < 0) col = 0; if (col >= width)  col = width  - 1;
            const uint8_t *p = bgr + (row * width + col) * 3;
            sb += p[0]; sg += p[1]; sr += p[2];
        }
        double n = (double)SAMPLES_PER_CELL;
        double mr = sr / n, mg = sg / n, mb = sb / n;
        luma[c] = (float)(LUMA_WEIGHTS[0] * mr + LUMA_WEIGHTS[1] * mg + LUMA_WEIGHTS[2] * mb);
    }

    memcpy(scratch, luma, n_cells * sizeof(float));
    qsort(scratch, n_cells, sizeof(float), _cmp_float);
    double lo = _percentile(scratch, n_cells, 2.0);
    double hi = _percentile(scratch, n_cells, 98.0);
    free(scratch);

    double target_lo = PALETTE_LUMA[0];
    double target_hi = PALETTE_LUMA[7];

    /* Bits → bytes.  Bit order matches chromawave.py: cell-major, then
     * (c, m, y) within a cell — i.e. flat bit index = cell*3 + channel,
     * where value = c*4 + m*2 + y. */
    int n_bits  = n_cells * 3;
    int n_bytes = n_bits / 8;
    uint8_t *raw = (uint8_t *)calloc(n_bytes > 0 ? n_bytes : 1, 1);
    if (!raw) {
        free(luma);
        PyBuffer_Release(&view);
        return PyErr_NoMemory();
    }

    for (int c = 0; c < n_cells; c++) {
        int value;
        if (hi <= lo) {
            value = 0;
        } else {
            double calibrated = (luma[c] - lo) * ((target_hi - target_lo) / (hi - lo)) + target_lo;
            value = (int)lround((calibrated - target_lo) / LUMA_STEP);
            if (value < 0) value = 0;
            if (value > 7) value = 7;
        }
        int bit_base = c * 3;
        int bits3[3] = { (value >> 2) & 1, (value >> 1) & 1, value & 1 };
        for (int b = 0; b < 3; b++) {
            int i = bit_base + b;
            if (i >= n_bytes * 8) continue;
            if (bits3[b])
                raw[i / 8] |= (uint8_t)(1u << (7 - (i % 8)));
        }
    }
    free(luma);
    PyBuffer_Release(&view);

    /* Length header + CRC check */
    if (n_bytes < 6) { free(raw); Py_RETURN_NONE; }

    uint16_t plen = ((uint16_t)raw[0] << 8) | raw[1];
    int end = 2 + (int)plen;
    if (n_bytes < end + 4) { free(raw); Py_RETURN_NONE; }

    uint32_t stored = ((uint32_t)raw[end]   << 24) |
                      ((uint32_t)raw[end+1] << 16) |
                      ((uint32_t)raw[end+2] <<  8) |
                       (uint32_t)raw[end+3];
    uint32_t computed = (uint32_t)crc32(0L, raw + 2, plen);

    if (stored != computed) { free(raw); Py_RETURN_NONE; }

    PyObject *result = PyBytes_FromStringAndSize((char *)(raw + 2), plen);
    free(raw);
    return result;
}

static PyMethodDef chroma_methods[] = {
    {"decode_bgr", chroma_decode_bgr, METH_VARARGS,
     "decode_bgr(bgr_bytes, height, width) -> bytes | None\n"
     "Decode chromawave seal from BGR frame bytes."},
    {NULL, NULL, 0, NULL}
};

static struct PyModuleDef chroma_module = {
    PyModuleDef_HEAD_INIT, "_chroma_c", NULL, -1, chroma_methods
};

PyMODINIT_FUNC
PyInit__chroma_c(void) {
    return PyModule_Create(&chroma_module);
}
