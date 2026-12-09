"""Refresh the vendored Unicode data in ``framemark/data/unicode/`` (UTS #39 confusables and
UAX #24 scripts).  Run by hand; framemark never fetches these at runtime (docs §6)."""
from __future__ import annotations

import re
import sys
import urllib.request
from pathlib import Path

DEST = Path(__file__).resolve().parent.parent / "framemark" / "data" / "unicode"
FILES = {
    "confusables.txt": "https://www.unicode.org/Public/security/latest/confusables.txt",
    "Scripts.txt": "https://www.unicode.org/Public/UCD/latest/ucd/Scripts.txt",
}


def main() -> int:
    for name, url in FILES.items():
        with urllib.request.urlopen(url, timeout=60) as resp:
            body = resp.read()
        text = body.decode("utf-8")
        if "Unicode" not in text[:600]:
            print(f"{name}: unexpected content from {url}", file=sys.stderr)
            return 1
        (DEST / name).write_bytes(body)
        version = re.search(r"(?:Version: |-)(\d+\.\d+\.\d+)", text[:600])
        print(f"{name}: {version.group(1) if version else 'unknown version'}; update README.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
