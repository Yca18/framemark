// Python's datetime, as far as the registry uses it: datetime.fromisoformat (3.11+ grammar,
// ASCII digits as the C implementation requires), isoformat(), + timedelta, comparisons and
// differences, aware vs naive. apply_entry stores isoformat() strings (effective_at,
// expires_at) and compares times, so these have to behave exactly like CPython's.
//
// A PyDateTime holds its local wall time in microseconds since 0001-01-01 (BigInt) and its UTC
// offset in microseconds (BigInt), or null for a naive time.

export class PyTimeError extends Error {}      // ValueError / OverflowError
export class PyTypeError extends Error {}      // TypeError: aware vs naive, or not a str

const US = 1_000_000n;
const DAY_US = 86_400n * US;
const DAYS_IN_MONTH = [0, 31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
const isLeap = (y) => y % 4 === 0 && (y % 100 !== 0 || y % 400 === 0);
const dim = (y, m) => (m === 2 && isLeap(y) ? 29 : DAYS_IN_MONTH[m]);

function daysBeforeYear(y) {
  const y1 = y - 1;
  return y1 * 365 + Math.floor(y1 / 4) - Math.floor(y1 / 100) + Math.floor(y1 / 400);
}
function daysBeforeMonth(y, m) {
  let d = 0;
  for (let i = 1; i < m; i++) d += dim(y, i);
  return d;
}
/** _ymd2ord: 0001-01-01 is day 1 */
const ymd2ord = (y, m, d) => daysBeforeYear(y) + daysBeforeMonth(y, m) + d;

function ord2ymd(n) {
  let y = Math.max(1, Math.floor((n - 1) / 365.2425) - 1);
  while (ymd2ord(y + 1, 1, 1) <= n) y++;
  while (ymd2ord(y, 1, 1) > n) y--;
  let rem = n - ymd2ord(y, 1, 1) + 1, m = 1;
  while (rem > dim(y, m)) { rem -= dim(y, m); m++; }
  return [y, m, rem];
}

const MIN_US = 0n;
const MAX_US = BigInt(ymd2ord(9999, 12, 31)) * DAY_US - 1n;   // last microsecond of 9999-12-31

export class PyDateTime {
  constructor(localUs, offsetUs) {
    this.local = localUs;        // BigInt: µs since 0001-01-01T00:00 local wall time
    this.offset = offsetUs;      // BigInt µs, or null (naive)
  }

  static fromParts(y, mo, d, h, mi, s, us, offsetUs) {
    if (!(y >= 1 && y <= 9999)) throw new PyTimeError("year out of range");
    if (!(mo >= 1 && mo <= 12)) throw new PyTimeError("month must be in 1..12");
    if (!(d >= 1 && d <= dim(y, mo))) throw new PyTimeError("day is out of range for month");
    if (!(h >= 0 && h <= 23) || !(mi >= 0 && mi <= 59) || !(s >= 0 && s <= 59)) {
      throw new PyTimeError("time component out of range");
    }
    const days = BigInt(ymd2ord(y, mo, d) - 1);
    const local = days * DAY_US + BigInt(h) * 3600n * US + BigInt(mi) * 60n * US + BigInt(s) * US + BigInt(us);
    return new PyDateTime(local, offsetUs);
  }

  /** datetime.fromtimestamp(seconds, tz=timezone.utc) */
  static fromTimestamp(seconds) {
    return new PyDateTime(BigInt(ymd2ord(1970, 1, 1) - 1) * DAY_US + BigInt(Math.round(seconds * 1e6)), 0n);
  }

  /** datetime.now(timezone.utc), or a fixed epoch-ms clock value */
  static nowUtc(ms = Date.now()) {
    return new PyDateTime(BigInt(ymd2ord(1970, 1, 1) - 1) * DAY_US + BigInt(Math.floor(ms)) * 1000n, 0n);
  }

  get aware() { return this.offset !== null; }

  /** UTC instant in µs (aware only) */
  utc() { return this.local - this.offset; }

  _instant(other) {
    if (this.aware !== other.aware) throw new PyTypeError("can't compare offset-naive and offset-aware datetimes");
    return this.aware ? [this.utc(), other.utc()] : [this.local, other.local];
  }

  cmp(other) {
    const [a, b] = this._instant(other);
    return a < b ? -1 : a > b ? 1 : 0;
  }
  lt(o) { return this.cmp(o) < 0; }
  le(o) { return this.cmp(o) <= 0; }
  gt(o) { return this.cmp(o) > 0; }
  ge(o) { return this.cmp(o) >= 0; }

  /** self - other, in µs (BigInt) */
  minus(other) {
    const [a, b] = this._instant(other);
    return a - b;
  }

  /** self + timedelta(µs) */
  plus(us) {
    const local = this.local + us;
    if (local < MIN_US || local > MAX_US) throw new PyTimeError("date value out of range");
    return new PyDateTime(local, this.offset);
  }

  /** Seconds since the epoch, as datetime.timestamp() for an aware time. */
  timestamp() {
    // Python divides the exact microsecond count by 10**6 with correct rounding; going
    // through a decimal string does the same (Number() of a decimal is correctly rounded).
    const us = this.utc() - BigInt(ymd2ord(1970, 1, 1) - 1) * DAY_US;
    const neg = us < 0n, a = neg ? -us : us;
    return Number(`${neg ? "-" : ""}${a / US}.${String(a % US).padStart(6, "0")}`);
  }

  isoformat() {
    const days = Number(this.local / DAY_US);
    let rem = this.local % DAY_US;
    const [y, m, d] = ord2ymd(days + 1);
    const h = rem / (3600n * US); rem %= 3600n * US;
    const mi = rem / (60n * US); rem %= 60n * US;
    const s = rem / US, us = rem % US;
    const p2 = (v) => String(v).padStart(2, "0");
    let out = `${String(y).padStart(4, "0")}-${p2(m)}-${p2(d)}T${p2(h)}:${p2(mi)}:${p2(s)}`;
    if (us) out += "." + String(us).padStart(6, "0");
    if (this.offset !== null) {
      let off = this.offset, sign = "+";
      if (off < 0n) { sign = "-"; off = -off; }
      const oh = off / (3600n * US); off %= 3600n * US;
      const om = off / (60n * US); off %= 60n * US;
      const os = off / US, ous = off % US;
      out += `${sign}${p2(oh)}:${p2(om)}`;
      if (os || ous) {
        out += ":" + p2(os);
        if (ous) out += "." + String(ous).padStart(6, "0");
      }
    }
    return out;
  }
}

export const HOURS = (n) => BigInt(n) * 3600n * US;
export const DAYS = (n) => BigInt(n) * DAY_US;

// datetime.fromisoformat, ported line for line from CPython 3.12's C implementation
// (Modules/_datetimemodule.c), which the server runs. It works on the UTF-8 bytes of the string
// with a NUL after them, and its quirks are kept: digit runs may read past a component's end,
// one stray character after HH:MM is ignored when a zone follows, and the zone starts at the
// first of Z, + or -. tests/test_extension_trust.py fuzzes this against CPython.

const ZERO = 48;
const isDigitByte = (b) => b - ZERO >= 0 && b - ZERO <= 9;

/** parse_digits: [value, next position] or null */
function parseDigits(buf, p, value, n) {
  for (let i = 0; i < n; i++) {
    const t = buf[p++] - ZERO;
    if (!(t >= 0 && t <= 9)) return null;
    value = value * 10 + t;
  }
  return [value, p];
}

const CH = (c) => c.charCodeAt(0);

function findSeparator(b, len) {
  if (len === 7) return 7;
  if (b[4] === CH("-")) {
    if (b[5] === CH("W")) {
      if (len < 8) return -1;
      if (len > 8 && b[8] === CH("-")) {
        if (len === 9) return -1;
        if (len > 10 && isDigitByte(b[10])) return 8;
        return 10;
      }
      return 8;
    }
    return 10;
  }
  if (b[4] === CH("W")) {
    let idx = 7;
    for (; idx < len; idx++) if (!isDigitByte(b[idx])) break;
    if (idx < 9) return idx;
    return idx % 2 === 0 ? 7 : 8;
  }
  return 8;
}

function isoToYmd(year, week, day) {
  if (year < 1 || year > 9999) return null;
  if (week <= 0 || week >= 53) {
    let out = true;
    if (week === 53) {
      const first = (ymd2ord(year, 1, 1) + 6) % 7;
      if (first === 3 || (first === 2 && isLeap(year))) out = false;
    }
    if (out) return null;
  }
  if (day <= 0 || day >= 8) return null;
  const firstDay = ymd2ord(year, 1, 1);
  const firstWeekday = (firstDay + 6) % 7;
  let week1monday = firstDay - firstWeekday;
  if (firstWeekday > 3) week1monday += 7;
  return ord2ymd(week1monday + (week - 1) * 7 + (day - 1));
}

/** parse_isoformat_date: [y, m, d] or null. `len` may be -1 (the C size_t wraps: huge). */
function parseDate(b, len) {
  const ulen = len < 0 ? Infinity : len;
  let r = parseDigits(b, 0, 0, 4);
  if (!r) return null;
  let [year, p] = r;
  const usesSep = b[p] === CH("-");
  if (usesSep) p++;
  if (b[p] === CH("W")) {
    p++;
    r = parseDigits(b, p, 0, 2);
    if (!r) return null;
    let week, day;
    [week, p] = r;
    if (p < ulen) {
      if (usesSep && b[p++] !== CH("-")) return null;
      r = parseDigits(b, p, 0, 1);
      if (!r) return null;
      [day, p] = r;
    } else {
      day = 1;
    }
    return isoToYmd(year, week, day);
  }
  r = parseDigits(b, p, 0, 2);
  if (!r) return null;
  let month;
  [month, p] = r;
  if (usesSep && b[p++] !== CH("-")) return null;
  r = parseDigits(b, p, 0, 2);
  if (!r) return null;
  return [year, month, r[0]];
}

const CORRECTION = [100000, 10000, 1000, 100, 10];

/** parse_hh_mm_ss_ff over b[start, end): {rv, vals: [h, m, s, us]}; rv < 0 is an error. */
function parseHmsff(b, start, end) {
  const vals = [0, 0, 0, 0];
  let p = start, hasSep = true;
  for (let i = 0; i < 3; i++) {
    const r = parseDigits(b, p, 0, 2);
    if (!r) return { rv: -3 };
    [vals[i], p] = r;
    const c = b[p++];
    if (i === 0) hasSep = c === CH(":");
    if (p >= end) return { rv: c !== 0 ? 1 : 0, vals };
    if (hasSep && c === CH(":")) continue;
    if (c === CH(".") || c === CH(",")) break;
    if (!hasSep) p--;
    else return { rv: -4 };
  }
  const remains = end - p;
  const toParse = remains >= 6 ? 6 : remains;
  const r = parseDigits(b, p, 0, toParse);
  if (!r) return { rv: -3 };
  [vals[3], p] = r;
  if (toParse < 6 && toParse > 0) vals[3] *= CORRECTION[toParse - 1];
  while (isDigitByte(b[p])) p++;
  return { rv: b[p] !== 0 ? 1 : 0, vals };
}

/** parse_isoformat_time: {rv, vals, offsetUs} */
function parseTime(b, start, len) {
  const end = start + len;
  let tz = start;
  do {
    if (b[tz] === CH("Z") || b[tz] === CH("+") || b[tz] === CH("-")) break;
  } while (++tz < end);
  const t = parseHmsff(b, start, tz);
  if (t.rv < 0) return { rv: t.rv };
  if (tz === end) return t.rv === 1 ? { rv: -5 } : { rv: 0, vals: t.vals, offsetUs: null };
  if (b[tz] === CH("Z")) return b[tz + 1] !== 0 ? { rv: -5 } : { rv: 1, vals: t.vals, offsetUs: 0n };
  const sign = b[tz] === CH("-") ? -1n : 1n;
  const z = parseHmsff(b, tz + 1, end);
  if (z.rv !== 0) return { rv: -5 };
  const [th, tm, ts, tus] = z.vals;
  const offsetUs = sign * ((BigInt(th) * 3600n + BigInt(tm) * 60n + BigInt(ts)) * US + BigInt(tus));
  // CPython 3.12's tzinfo_from_isoformat_results: a zero offset in whole seconds returns UTC,
  // dropping any microseconds (3.13.14+ keeps them; the server runs 3.12).
  const wholeSeconds = BigInt(th) * 3600n + BigInt(tm) * 60n + BigInt(ts);
  return { rv: 1, vals: t.vals, offsetUs: wholeSeconds === 0n ? 0n : offsetUs };
}

const isSurrogate = (cu) => cu >= 0xd800 && cu <= 0xdfff;

/** datetime.fromisoformat */
export function fromIsoformat(value) {
  if (typeof value !== "string") throw new PyTypeError("fromisoformat: argument must be str");
  const cps = [...value];
  if (cps.length < 7) throw new PyTimeError("Invalid isoformat string");
  // _sanitize_isoformat_str: the separator (at 7, 8 or 10) may be any character; the first
  // non-ASCII one there becomes "T" so the byte offsets below line up.
  for (const pos of [7, 8, 10]) {
    if (pos > cps.length) break;
    if (pos < cps.length && cps[pos].codePointAt(0) > 127) {
      cps[pos] = "T";
      break;
    }
  }
  if (cps.some((c) => c.length === 1 && isSurrogate(c.charCodeAt(0)))) throw new PyTimeError("Invalid isoformat string");
  const utf8 = new TextEncoder().encode(cps.join(""));
  const b = new Uint8Array(utf8.length + 8);       // NUL-terminated, with slack for over-reads
  b.set(utf8);
  const len = utf8.length;
  const sep = findSeparator(b, len);
  const date = parseDate(b, sep);
  if (date === null) throw new PyTimeError("Invalid isoformat string");
  let vals = [0, 0, 0, 0], offset = null;
  if (len > sep) {
    const t = parseTime(b, sep + 1, len - sep - 1);
    if (t.rv < 0) throw new PyTimeError("Invalid isoformat string");
    vals = t.vals;
    offset = t.offsetUs;
  }
  if (offset !== null && (offset <= -DAY_US || offset >= DAY_US)) throw new PyTimeError("offset must be under 24 hours");
  const [h, mi, sec, us] = vals;
  if (!(us >= 0 && us <= 999999)) throw new PyTimeError("microsecond must be in 0..999999");
  return PyDateTime.fromParts(...date, h, mi, sec, us, offset);
}

/** registry._parse_time: aware datetime (naive taken as UTC), or null if missing/invalid. */
export function parseTimeLoose(value) {
  if (!value) return null;
  let dt;
  try {
    dt = fromIsoformat(value);
  } catch (e) {
    if (e instanceof PyTimeError || e instanceof PyTypeError) return null;
    throw e;
  }
  return dt.aware ? dt : new PyDateTime(dt.local, 0n);
}
