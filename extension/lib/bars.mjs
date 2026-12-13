// bars.BarCropper: streaming letterbox/pillarbox removal before hashing (docs/TODO.md P6).
// Detection itself is in the WASM core (fm_detect_bars, fm_is_flat); this is the state
// machine that decides when to trust it. Keep in step with framemark/bars.py.

export const SAMPLE = 8;
export const MAX_LOOK = 90;
export const STABLE_PX = 2;

const SIDES = ["top", "bottom", "left", "right"];

function close(a, b) {
  if (a === null || b === null) return a === b;
  return a.h === b.h && a.w === b.w && SIDES.every((s) => Math.abs(a[s] - b[s]) <= STABLE_PX);
}

/** The picture inside `crop`, as a frame view; frames of another size pass through. */
export function applyCrop(crop, frame) {
  if (!crop || frame.width !== crop.w || frame.height !== crop.h) return frame;
  return {
    ...frame,
    x: (frame.x ?? 0) + crop.left,
    y: (frame.y ?? 0) + crop.top,
    width: frame.width - crop.left - crop.right,
    height: frame.height - crop.top - crop.bottom,
    stride: frame.stride ?? frame.width * (frame.channels ?? 4),
  };
}

export function describeCrop(c) {
  if (!c) return "";
  const parts = SIDES.filter((s) => c[s]).map((s) => `${s} ${c[s]}`);
  return `cropped ${c.top + c.bottom + c.left + c.right} px bars (${parts.join(", ")})`;
}

export class BarCropper {
  constructor(verifier, sample = SAMPLE, maxLook = MAX_LOOK) {
    this.v = verifier;
    this.sample = sample;
    this.maxLook = maxLook;
    this.crop = null;
    this.locked = false;
    this.seen = [];
    this.frames = 0;
  }

  _detect(frame) {
    const c = this.v.detectBars(frame);
    return c ? { ...c, h: frame.height, w: frame.width } : null;
  }

  _observe(frame) {
    this.frames += 1;
    let cand;
    if (this.v.isFlat(frame)) {
      cand = this.seen.length > 0 && this.seen.every((s) => close(this.seen[0], s)) ? this.seen[0] : null;
    } else {
      const c = this._detect(frame);
      this.seen.push(c);
      const consistent = this.seen.every((s) => close(c, s));
      cand = consistent ? c : null;
      if (!consistent) {
        this.locked = true;
        this.crop = null;
        return null;
      }
      if (this.seen.length >= this.sample) {
        this.locked = true;
        this.crop = c === null ? null : {
          top: Math.min(...this.seen.map((s) => s.top)),
          bottom: Math.min(...this.seen.map((s) => s.bottom)),
          left: Math.min(...this.seen.map((s) => s.left)),
          right: Math.min(...this.seen.map((s) => s.right)),
          h: c.h, w: c.w,
        };
        return this.crop;
      }
    }
    if (this.frames >= this.maxLook) {
      this.locked = true;
      this.crop = null;
    }
    return cand;
  }

  apply(frame) {
    const crop = this.locked ? this.crop : this._observe(frame);
    return applyCrop(crop, frame);
  }

  describe() { return describeCrop(this.crop); }
}
