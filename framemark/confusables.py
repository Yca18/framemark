"""Unicode lookalike detection for creator names (UTS #39), docs §6 "Lookalikes".

The registry warns when a name looks like another registered creator's (``similar_creators``)
by comparing *skeletons*.  This module implements the UTS #39 skeleton (NFD, map each code point
through ``confusables.txt``, NFD again) and the mixed-script / whole-script checks, from Unicode
data vendored in ``framemark/data/unicode/`` (never fetched at runtime: verifiers run offline
and must all reach the same answer from the same data).  Punycode (``xn--``) labels are decoded
first, so a lookalike can't hide behind its ASCII form.
"""
from __future__ import annotations

import bisect
import unicodedata
from functools import cache, lru_cache
from importlib import resources

_DATA = resources.files("framemark") / "data" / "unicode"

# UTS #39 §5.1: scripts used together in one writing system count as a single script.
_AUGMENT = {"Hani": {"Hanb", "Jpan", "Kore"}, "Hira": {"Jpan"}, "Kana": {"Jpan"},
            "Hang": {"Kore"}, "Bopo": {"Hanb"}}
_SCRIPT_CODES = {  # long names in Scripts.txt -> ISO 15924, for the scripts _AUGMENT touches
    "Han": "Hani", "Hiragana": "Hira", "Katakana": "Kana", "Hangul": "Hang", "Bopomofo": "Bopo",
    "Common": "Zyyy", "Inherited": "Zinh", "Latin": "Latn",
}


@cache
def _table() -> dict[str, str]:
    table: dict[str, str] = {}
    for line in (_DATA / "confusables.txt").read_text(encoding="utf-8-sig").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        src, dst, *_ = (f.strip() for f in line.split(";"))
        table[chr(int(src, 16))] = "".join(chr(int(c, 16)) for c in dst.split())
    return table


@cache
def _scripts() -> tuple[list[int], list[int], list[str]]:
    rows = []
    for line in (_DATA / "Scripts.txt").read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        rng, name = (f.strip() for f in line.split(";"))
        lo, _, hi = rng.partition("..")
        rows.append((int(lo, 16), int(hi or lo, 16), _SCRIPT_CODES.get(name, name)))
    rows.sort()
    return [r[0] for r in rows], [r[1] for r in rows], [r[2] for r in rows]


def script_of(ch: str) -> str:
    """The character's script (``Latn``, ``Cyrillic``, ``Zyyy`` for Common, ...); ``Zzzz`` if none."""
    starts, ends, names = _scripts()
    cp = ord(ch)
    i = bisect.bisect_right(starts, cp) - 1
    return names[i] if i >= 0 and cp <= ends[i] else "Zzzz"


def skeleton(text: str) -> str:
    """UTS #39 ``skeleton(X)``: NFD, map confusables to their prototype, NFD."""
    table = _table()
    s = unicodedata.normalize("NFD", text)
    return unicodedata.normalize("NFD", "".join(table.get(c, c) for c in s))


def decode_punycode(name: str) -> str:
    """``name`` with each ``xn--`` label decoded; a label that doesn't decode is kept as is."""
    labels = []
    for label in name.split("."):
        if label[:4].lower() == "xn--":
            try:
                label = label[4:].encode("ascii").decode("punycode")
            except (UnicodeError, ValueError):
                pass
        labels.append(label)
    return ".".join(labels)


def resolved_scripts(text: str) -> set[str] | None:
    """UTS #39 resolved script set (augmented); ``None`` means "any script" (only Common/
    Inherited characters).  An empty set means the text mixes scripts."""
    result: set[str] | None = None
    for ch in unicodedata.normalize("NFD", text):
        sc = script_of(ch)
        if sc in ("Zyyy", "Zinh"):
            continue
        aug = {sc} | _AUGMENT.get(sc, set())
        result = aug if result is None else result & aug
    return result


def is_mixed_script(label: str) -> bool:
    """True when ``label`` mixes scripts that are not used together (Cyrillic ``а`` in Latin)."""
    return resolved_scripts(label) == set()


def is_whole_script_confusable(label: str) -> bool:
    """True when a single non-Latin script spells something that looks all-Latin (Cyrillic
    ``асе`` vs ``ace``).  Registered names are ASCII, so Latin is the target that matters."""
    scripts = resolved_scripts(label)
    if not scripts or "Latn" in scripts:
        return False
    sk = skeleton(label)
    return sk.isascii() and any(c.isalpha() for c in sk)


def lookalike_reasons(name: str) -> list[str]:
    """Why ``name`` (a domain, possibly with punycode labels) looks deceptive: any of
    ``mixed_script``, ``whole_script_confusable``.  Empty for plain names."""
    reasons: list[str] = []
    for label in decode_punycode(name).split("."):
        if is_mixed_script(label) and "mixed_script" not in reasons:
            reasons.append("mixed_script")
        elif is_whole_script_confusable(label) and "whole_script_confusable" not in reasons:
            reasons.append("whole_script_confusable")
    return reasons


@lru_cache(maxsize=65536)
def name_skeleton(name: str) -> str:
    """Skeleton of a domain-style name for lookalike comparison: punycode decoded, case
    folded, UTS #39 mapped, and lower-cased again (the prototypes include capitals, ``0 → O``)."""
    return skeleton(decode_punycode(name).casefold()).casefold()
