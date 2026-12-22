"""The Chrome Web Store description (docs/chrome-web-store.md): pasted into the dashboard as is."""
from pathlib import Path

DOCS = Path(__file__).resolve().parents[1] / "docs"


def _box() -> str:
    md = (DOCS / "chrome-web-store.md").read_text()
    start = md.index("```text\n", md.index("**Description:**")) + len("```text\n")
    return md[start:md.index("\n```\n", start)]


def test_the_description_box_and_its_copy_file_match():
    assert (DOCS / "chrome-web-store-description.txt").read_text() == _box() + "\n"


def test_the_description_pastes_as_plain_text():
    """The store keeps every line break and shows markdown as typed: one line per paragraph or
    bullet, no emphasis or code marks, and within the store's 16,000 characters."""
    text = _box()
    for line in text.splitlines():
        if line and not line.lstrip().startswith(("•", "–")) and line[0] == " ":
            assert line.strip().startswith("Unsigned videos"), line        # the only indented sentence
    assert not any(mark in text for mark in ("**", "`", "](", "\n#"))
    assert max(len(p) for p in text.split("\n\n")) > 200                   # paragraphs aren't hard-wrapped
    assert all(len(l) > 95 or not l.endswith(("the", "a", "and", "to", ",")) for l in text.splitlines())
    assert len(text) < 16000
