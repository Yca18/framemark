// Python's json module and value semantics, for replaying registry records exactly.
//
// Registry records are signed over registry.canonical_json(record) (json.dumps, sort_keys,
// compact, ensure_ascii=False), and apply_entry branches on Python types: 5 is an int, 5.0 a
// float, True == 1. JS's JSON.parse loses all of that, so log entries are parsed here instead:
//
//   int    -> number when it is a safe integer, else BigInt
//   float  -> PyFloat (also NaN and ±Infinity, which json.loads accepts)
//   object -> null-prototype object (a "__proto__" key is just a key)
//
// dumps() writes canonical_json's text for any such value, float repr included.

export class PyFloat {
  constructor(value) { this.value = value; }
}

export class PyJsonError extends Error {}

const MAX_INT_DIGITS = 4300;     // sys.int_info.default_max_str_digits: longer ints are refused

export const isDict = (v) => v !== null && typeof v === "object" && !Array.isArray(v)
  && !(v instanceof PyFloat);
export const isList = Array.isArray;
export const isStr = (v) => typeof v === "string";
/** Python int (bool excluded, as the registry's isinstance(x, int) and not bool checks do). */
export const isInt = (v) => (typeof v === "number" && Number.isInteger(v)) || typeof v === "bigint";

export function dict(entries = []) {
  const o = Object.create(null);
  for (const [k, v] of entries) o[k] = v;
  return o;
}

/** dict.get */
export function get(d, key, dflt = null) {
  if (!isDict(d)) throw new TypeError("not a dict");
  return Object.prototype.hasOwnProperty.call(d, key) ? d[key] : dflt;
}

/** A dict lookup by a key from a record: unhashable keys raise, others simply miss. */
export function mapGet(map, key) {
  if (isList(key) || isDict(key)) throw new TypeError("unhashable key");
  return typeof key === "string" ? map.get(key) ?? null : null;
}

/** Python truthiness */
export function truthy(v) {
  if (v === null || v === false || v === 0 || v === "" || v === 0n) return false;
  if (v instanceof PyFloat) return v.value !== 0;
  if (isList(v)) return v.length > 0;
  if (isDict(v)) return Object.keys(v).length > 0;
  return true;
}

/** `a or b` */
export const or = (a, b) => (truthy(a) ? a : b);

function numeric(v) {
  if (v === true) return 1n;
  if (v === false) return 0n;
  if (typeof v === "number" && Number.isInteger(v)) return BigInt(v);
  if (typeof v === "bigint") return v;
  if (v instanceof PyFloat) return v;
  return undefined;
}

/** Python == for JSON values (True == 1 == 1.0, deep for lists and dicts). */
export function pyEq(a, b) {
  const na = numeric(a), nb = numeric(b);
  if (na !== undefined || nb !== undefined) {
    if (na === undefined || nb === undefined) return false;
    if (na instanceof PyFloat || nb instanceof PyFloat) {
      const fa = na instanceof PyFloat ? na.value : null, fb = nb instanceof PyFloat ? nb.value : null;
      if (fa !== null && fb !== null) return fa === fb;
      const f = fa ?? fb, i = fa === null ? na : nb;
      return Number.isInteger(f) && BigInt(f) === i;
    }
    return na === nb;
  }
  if (a === null || b === null) return a === b;
  if (typeof a === "string" || typeof b === "string") return a === b;
  if (isList(a) && isList(b)) return a.length === b.length && a.every((x, i) => pyEq(x, b[i]));
  if (isDict(a) && isDict(b)) {
    const ka = Object.keys(a), kb = Object.keys(b);
    return ka.length === kb.length && ka.every((k) => k in b && pyEq(a[k], b[k]));
  }
  return false;
}

/** `x in (tuple of strings)` */
export const inTuple = (x, tuple) => typeof x === "string" && tuple.includes(x);

// str.isspace(): Unicode White_Space-ish set Python uses (bidi WS/B/S or category Zs).
const PY_SPACE = new Set([0x09, 0x0a, 0x0b, 0x0c, 0x0d, 0x1c, 0x1d, 0x1e, 0x1f, 0x20, 0x85, 0xa0,
  0x1680, 0x2000, 0x2001, 0x2002, 0x2003, 0x2004, 0x2005, 0x2006, 0x2007, 0x2008, 0x2009, 0x200a,
  0x2028, 0x2029, 0x202f, 0x205f, 0x3000]);

/** str.strip() with no arguments */
export function strip(s) {
  const cps = [...s];
  let a = 0, b = cps.length;
  while (a < b && PY_SPACE.has(cps[a].codePointAt(0))) a++;
  while (b > a && PY_SPACE.has(cps[b - 1].codePointAt(0))) b--;
  return cps.slice(a, b).join("");
}

/** len(str): code points */
export const pyLen = (s) => [...s].length;

// str.isprintable(): false for categories Cc Cf Cs Co Cn Zl Zp and Zs other than space.
const NON_PRINTABLE = /[\p{Cc}\p{Cf}\p{Cs}\p{Co}\p{Cn}\p{Zl}\p{Zp}\p{Zs}]/u;
export const isPrintable = (s) => ![...s].some((c) => c !== " " && NON_PRINTABLE.test(c));

// ---- parsing (json.loads) -------------------------------------------------------------------

export function loads(text) {
  let i = 0;
  const n = text.length;
  const fail = (msg) => { throw new PyJsonError(`${msg} at ${i}`); };
  const ws = () => { while (i < n && " \t\n\r".includes(text[i])) i++; };

  function value() {
    ws();
    if (i >= n) fail("unexpected end");
    const c = text[i];
    if (c === "{") return object();
    if (c === "[") return array();
    if (c === '"') return string();
    if (text.startsWith("null", i)) { i += 4; return null; }
    if (text.startsWith("true", i)) { i += 4; return true; }
    if (text.startsWith("false", i)) { i += 5; return false; }
    if (text.startsWith("NaN", i)) { i += 3; return new PyFloat(NaN); }
    if (text.startsWith("Infinity", i)) { i += 8; return new PyFloat(Infinity); }
    if (text.startsWith("-Infinity", i)) { i += 9; return new PyFloat(-Infinity); }
    return number();
  }

  function number() {
    const m = /^(-?(?:0|[1-9]\d*))(\.\d+)?([eE][-+]?\d+)?/.exec(text.slice(i));
    if (!m) fail("expecting value");
    i += m[0].length;
    if (m[2] === undefined && m[3] === undefined) {
      if (m[1].replace("-", "").length > MAX_INT_DIGITS) fail("integer too long");
      const big = BigInt(m[1]);
      return big >= BigInt(Number.MIN_SAFE_INTEGER) && big <= BigInt(Number.MAX_SAFE_INTEGER) ? Number(big) : big;
    }
    return new PyFloat(Number(m[0]));       // correctly rounded, as Python's float()
  }

  function string() {
    i++;
    let out = "";
    for (;;) {
      if (i >= n) fail("unterminated string");
      const c = text[i];
      if (c === '"') { i++; return out; }
      if (c.charCodeAt(0) < 0x20) fail("invalid control character");
      if (c !== "\\") { out += c; i++; continue; }
      const e = text[i + 1];
      i += 2;
      const simple = { '"': '"', "\\": "\\", "/": "/", b: "\b", f: "\f", n: "\n", r: "\r", t: "\t" }[e];
      if (simple !== undefined) { out += simple; continue; }
      if (e !== "u") fail("invalid escape");
      const hex4 = (at) => {
        const h = text.slice(at, at + 4);
        if (!/^[0-9a-fA-F]{4}$/.test(h)) fail("invalid \\u escape");
        return parseInt(h, 16);
      };
      let cp = hex4(i);
      i += 4;
      // A high surrogate followed by an escaped low one is one character, as in Python.
      if (cp >= 0xd800 && cp <= 0xdbff && text[i] === "\\" && text[i + 1] === "u") {
        const lo = hex4(i + 2);
        if (lo >= 0xdc00 && lo <= 0xdfff) {
          cp = 0x10000 + ((cp - 0xd800) << 10) + (lo - 0xdc00);
          i += 6;
        }
      }
      out += String.fromCodePoint(cp);
    }
  }

  function array() {
    i++;
    const out = [];
    ws();
    if (text[i] === "]") { i++; return out; }
    for (;;) {
      out.push(value());
      ws();
      if (text[i] === ",") { i++; continue; }
      if (text[i] === "]") { i++; return out; }
      fail("expecting , or ]");
    }
  }

  function object() {
    i++;
    const out = Object.create(null);
    ws();
    if (text[i] === "}") { i++; return out; }
    for (;;) {
      ws();
      if (text[i] !== '"') fail("expecting property name");
      const k = string();
      ws();
      if (text[i] !== ":") fail("expecting :");
      i++;
      out[k] = value();
      ws();
      if (text[i] === ",") { i++; continue; }
      if (text[i] === "}") { i++; return out; }
      fail("expecting , or }");
    }
  }

  const v = value();
  ws();
  if (i !== n) fail("extra data");
  return v;
}

/** json.loads(bytes.decode("utf-8")) */
export function loadsUtf8(bytes) {
  let text;
  try {
    text = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes);
  } catch {
    throw new PyJsonError("not UTF-8");
  }
  return loads(text);
}

// ---- dumping (canonical_json) ---------------------------------------------------------------

/** float.__repr__ (shortest round-trip, Python's choice of fixed or exponent notation). */
export function floatRepr(f) {
  if (Number.isNaN(f)) return "NaN";
  if (f === Infinity) return "Infinity";
  if (f === -Infinity) return "-Infinity";
  if (f === 0) return Object.is(f, -0) ? "-0.0" : "0.0";
  const sign = f < 0 ? "-" : "";
  const [mant, exp] = Math.abs(f).toExponential().split("e");   // shortest digits
  const digits = mant.replace(".", "");
  const decpt = Number(exp) + 1;              // value = 0.DIGITS x 10^decpt
  if (decpt > -4 && decpt <= 16) {
    if (decpt <= 0) return `${sign}0.${"0".repeat(-decpt)}${digits}`;
    if (decpt >= digits.length) return `${sign}${digits}${"0".repeat(decpt - digits.length)}.0`;
    return `${sign}${digits.slice(0, decpt)}.${digits.slice(decpt)}`;
  }
  const e = decpt - 1;
  const m = digits.length > 1 ? `${digits[0]}.${digits.slice(1)}` : digits;
  return `${sign}${m}e${e < 0 ? "-" : "+"}${String(Math.abs(e)).padStart(2, "0")}`;
}

// Python sorts dict keys by code point; JS's sort compares UTF-16 units.
export function byCodePoint(a, b) {
  const ia = a[Symbol.iterator](), ib = b[Symbol.iterator]();
  for (;;) {
    const x = ia.next(), y = ib.next();
    if (x.done || y.done) return x.done === y.done ? 0 : x.done ? -1 : 1;
    const d = x.value.codePointAt(0) - y.value.codePointAt(0);
    if (d) return d;
  }
}

const LONE_SURROGATE = /\p{Surrogate}/u;

/** canonical_json(v) as text. Lone surrogates raise, as .encode("utf-8") does in Python. */
export function dumps(v) {
  if (v === null || v === undefined) return "null";
  if (v === true) return "true";
  if (v === false) return "false";
  if (typeof v === "number") {
    if (!Number.isInteger(v)) throw new PyJsonError("non-integer number outside PyFloat");
    return String(v);
  }
  if (typeof v === "bigint") return v.toString();
  if (v instanceof PyFloat) return floatRepr(v.value);
  if (typeof v === "string") {
    if (LONE_SURROGATE.test(v)) throw new PyJsonError("lone surrogate");
    return JSON.stringify(v);
  }
  if (isList(v)) return "[" + v.map(dumps).join(",") + "]";
  if (typeof v === "object") {
    return "{" + Object.keys(v).sort(byCodePoint).map((k) => {
      if (LONE_SURROGATE.test(k)) throw new PyJsonError("lone surrogate");
      return JSON.stringify(k) + ":" + dumps(v[k]);
    }).join(",") + "}";
  }
  throw new PyJsonError(`can't serialize ${typeof v}`);
}

export const dumpsUtf8 = (v) => new TextEncoder().encode(dumps(v));
