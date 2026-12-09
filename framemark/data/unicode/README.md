# Vendored Unicode data

Used by `framemark/confusables.py` for lookalike-name warnings (`docs/trust-registry.md` §6).
Read from the package at runtime; never fetched.

| File | Source | Version |
|---|---|---|
| `confusables.txt` | https://www.unicode.org/Public/security/latest/confusables.txt (UTS #39) | 18.0.0 (2026-08-06) |
| `Scripts.txt` | https://www.unicode.org/Public/UCD/latest/ucd/Scripts.txt (UAX #24) | 18.0.0 (2026-06-29) |

Licence: Unicode License v3 / Unicode Terms of Use, https://www.unicode.org/terms_of_use.html
(copyright and terms are in each file's header, kept unmodified).

Refresh with `python scripts/update_unicode_data.py`, then run the confusables tests. A new
version can change which names collide, so say so in the PR.
