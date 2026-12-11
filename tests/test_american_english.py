"""Docs, pages, UI text and comments use American English ("color", "authorize", "center",
"gray", "canceled"). Whole words only: names joined with underscores that are part of a format
or an API (``cancelled_key_ids``, ``authoriser_revoked``) never match, and
neither does code inside Markdown backticks. In code files "grey" is allowed, because the
extension's verdict level value is spelled that way."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

BRITISH = re.compile(
    r"\b(colou?rs?\b(?<!colors)(?<!color)|colour\w*|behaviours?|honour\w*|neighbour\w*|rumours?|favour\w*|"
    r"centres?|centred|centring|licences?|defence|offence|labelled|labelling|relabelled|cancelled|cancelling|"
    r"modelled|modelling|travelled|practised|anticlockwise|whilst|amongst|learnt|judgement|artefacts?|"
    r"\w*(authoris|organis|serialis|canonicalis|normalis|summaris|parametris|amortis|vectoris|quantis|"
    r"memois|recognis|optimis|synchronis|centralis|realis|prioritis|minimis|maximis|initialis|analys)"
    r"(e|ed|es|ing|ation|ations|er|ers))\b", re.I)
GREY = re.compile(r"\bgrey(s|ed|ish)?\b", re.I)
PROSE = {".md", ".html", ".txt"}
CODE = {".py", ".mjs", ".js", ".ts", ".sh", ".yml", ".yaml", ".toml", ".css"}
SKIP = re.compile(r"(^|/)(LICENSE|node_modules/)|\.json$|^extension/wasm/|^extension/(content|watch)\.js$")
ALLOWED_LINES = [
    re.compile(r'"cancelled" in summary'),          # GitHub's own spelling of a job result
    re.compile(r"failure\|cancelled\)"),            # the same, in the CI workflow
]


def _files():
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    for name in out.split():
        if SKIP.search(name) or name == Path(__file__).relative_to(ROOT).as_posix():
            continue
        path = ROOT / name
        if path.suffix in PROSE | CODE and path.is_file():
            yield name, path


def _hits(text: str, suffix: str):
    if suffix == ".md":
        text = re.sub(r"```.*?```|`[^`\n]*`", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S)
    for n, line in enumerate(text.split("\n"), 1):
        if any(a.search(line) for a in ALLOWED_LINES):
            continue
        words = [m.group(0) for m in BRITISH.finditer(line)]
        if suffix in PROSE:
            words += [m.group(0) for m in GREY.finditer(line)]
        for w in words:
            yield n, w


def test_docs_and_code_use_american_spelling():
    found = [f"{name}:{n}: {w}" for name, path in _files()
             for n, w in _hits(path.read_text(encoding="utf-8", errors="replace"), path.suffix)]
    assert not found, "British spelling (use the American form):\n" + "\n".join(found[:50])
