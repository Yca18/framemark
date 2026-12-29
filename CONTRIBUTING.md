# Contributing to framemark

This package is what creators install with pipx and what third parties embed as the SDK. It runs
on laptops, offline, for years after a video was signed. The trust registry server at
<https://registry.framemark.io> is kept separately and depends on this package, never the other
way round. Design background: [docs/trust-registry.md](docs/trust-registry.md).

For a security problem, don't open a public issue: report it privately through
[security advisories](https://github.com/Yca18/framemark/security/advisories/new).

## Priorities, in order

1. **Security.** A forged, altered or re-used video must never verify as genuine. Fail closed:
   an unreadable marker, a bad signature or an unchecked key is a failure or "unverified",
   never a pass. Use only vetted primitives (`cryptography` Ed25519, SHA-256): no home-made
   crypto, and no shortcut that skips a check to go faster.
2. **Speed of signing and verifying.** Creators sign long videos and players verify live, so
   per-frame cost matters. Vectorize with numpy/OpenCV, avoid per-pixel Python loops and
   repeated decodes, and don't add work to the per-frame path without measuring it.
3. **Accuracy under real-world degradation.** Markers must still verify after reasonable
   re-encodes (`-crf 28`), downscales (480p, 360p) and platform transcodes, without passing
   tampered or unrelated footage. False passes are security bugs; false failures are accuracy
   bugs.

A change that affects 2 or 3 (a marker, hash, threshold or the frame loop) re-runs
`scripts/bench_markers.py` (or `bench_hashes.py`) and puts before/after numbers (ms per frame,
survival per rendition, PSNR/SSIM) in the PR. Update `docs/bench/` and
`docs/verification-markers.md` when the results change. Never trade 1 for 2 or 3.

## Workflow: test first

1. **Write the failing test first.** Run it and see it fail *for the reason you expect* (an
   assertion about the missing behavior, not an import error). For a bug, the test reproduces
   the bug.
2. **Write the code** that makes it pass. Keep it to what the test needs.
3. **Run it again and see it pass**, then run the full suite.

In the PR's **Tests** section, name the tests you wrote first and say they failed before the
change. Doc-only changes are exempt.

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/pytest -q -ra
```

The signing, re-encode and segment tests need `ffmpeg`/`ffprobe` on `PATH`; without them they
skip, and CI still runs them. CI (`.github/workflows/tests.yml`) runs Python 3.11–3.13; code
must run on 3.11. Tests never wait on fixed sleeps: inject a clock, or wait on a condition with
a timeout.

## No web dependencies

- Never import FastAPI, Starlette, pydantic, uvicorn, psycopg, httpx or the registry server's
  package (`framemark_api`), not even lazily inside a function. `tests/test_boundary.py` checks
  both the source and what `import framemark.cli` loads.
- HTTP goes through `urllib` behind an injectable callable (`http_get=`, `txt_lookup=`,
  `registry.default_http_get`), so tests run with fakes and no network.
- If the server needs new trust or record logic, it goes here and the server calls it. The
  server and every client must reach the same answer from the same code.
- `tkinter` stays confined to the GUI entry points (`viewer.py`, `monitor.py`): a server image
  may lack it. Shared logic goes in modules without it (`segment_playback.py`, `hud.py`).

## Formats are forever

Anything signed, hashed, pinned or written next to a video must keep verifying in every later
release. Videos and bundles already exist in the wild.

- Never change the bytes that get signed or hashed: the frame payload (version byte `0x01`)
  and `VideoSeal` (`0x02`) in `frame.py`, `registry.SIG_CONTEXT` and `canonical_json`,
  `ENTRY_VERSION`, `segments.ANCHOR_DOMAIN`, `translog` leaf/node hashing (RFC 6962),
  `frametag.TAG_VERSION`.
- Changing a format means a **new version alongside the old**, with the reader accepting both:
  `segments.FORMAT_V1` (64-bit pHash) is still read next to `FORMAT` v2; a proof bundle without
  `format` is a legacy receipt and still verifies; `BUNDLE_FORMAT` and `MIRROR_FORMAT` carry
  `/1`. Add a test that verifies an artifact in the old format.
- New fields go in additively; readers ignore fields they don't know. Don't rename or drop a
  JSON field that a manifest, seal, receipt, bundle or registry record has ever written.
- Domain-separate new hash pre-images (a distinct prefix like `ANCHOR_DOMAIN`) so they can't
  collide with an existing one.
- Registry record types and their state machine (`apply_entry`) are protocol: the server and
  every client replay the same log with this code. A rule change that would give an old log a
  different result is a protocol change; open an issue to discuss it first.
- **The registry log key never changes.** Every client pins it (`defaults.py`); a new key is a
  new log.
- The registry's web pages sign records in JavaScript. If record signing or canonicalization
  changes, say so in the PR: the server has to change in step.
- Only Ed25519 signatures today. Post-quantum signatures (ML-DSA next to Ed25519) are planned
  as a new format version alongside, never a replacement.

## Markers

- Styles: `qr`, `pixelcode`, `chromawave` (**deprecated**: fails after any re-encode; keep it
  verifying old videos, build nothing new on it), and the segment styles `edgestrip` (**the
  default**), `dctmark` and `phash` (`segments.py`, `segment_playback.py`).
- A marker or hash change needs a real-codec test, not just a numpy round trip: encode with
  ffmpeg `libx264` (at least `-crf 18`; `-crf 28` and a downscale for the segment styles),
  decode, and verify. See `tests/test_pixelcode_compression.py` and
  `tests/test_low_payload_markers.py`. Gate them with
  `skipif(shutil.which("ffmpeg") is None, ...)`.
- Thresholds (`segments.THRESHOLDS`) come from measurement (`scripts/bench_hashes.py`).
  Changing one needs the new numbers in `docs/verification-markers.md` and the PR.
- The player and viewer share `segment_playback.py`; keep verification state out of Tk
  (`viewer.ViewerSession`) so it stays testable headless.

## Trust statuses and colors

`registry.evaluate_key` is the one source of a key's status. Everything that shows a verdict
(CLI, SDK `VerifyResult.key_status`, HUD, viewer, the registry's `/v1/verify`, the browser
extension) maps the same statuses to the same level:

| Level | Statuses | Shown | CLI exit |
|---|---|---|---|
| trusted | `active`, `retired`, `anchored`, `delegated` | green | 0 |
| noted | `NOTED_STATUSES`: `anchored_identity_stale`, `anchored_offline` | amber, with the note; never plain green | 0 |
| warning | `WARNING_STATUSES`: `retired_unanchored`; also overlaid v3 frames (reason `partial_frames`) and cropped v4 frames (`cropped_frames`) | amber, "PARTLY UNVERIFIED" / "CROPPED" | 3 |
| untrusted | anything else (`revoked`, `expired`, `unregistered_creator`, …) | red | 1 |

- A new status goes into the right tuple in `registry.py` (`TRUSTED_STATUSES`,
  `NOTED_STATUSES`, `WARNING_STATUSES`) and every display: `cli_registry.registry_verdict`,
  `sdk` (`WARNING_STATUS_REASONS`), `hud._COLORS` and the viewer. Unknown means untrusted.
- Never say "authentic" or "verified" in output. Say who signed it and at what assurance level.
- Freshness windows and cut-overs live in `TrustPolicy`; `DEFAULT_POLICY` is what the CLI and
  SDK use. The registry server's policy defaults must equal it, so a change here is a change
  there too: say so in the PR.
- Time is a parameter: `now=` on `evaluate_key` and friends, `clock=` on long-lived objects.
  Default to `datetime.now(timezone.utc)`; always timezone-aware UTC, ISO-8601 in JSON.

## Errors and output

- Raise the module's exception type, not a bare `Exception`: `FramemarkError` subclasses
  (`exceptions.py`) for signing and video checks, `RegistryError` (a `ValueError`) for bad
  records and proofs, `RegistryUnavailable` (can't reach it) vs. `RegistryVerificationError`
  (it answered and the answer doesn't verify; never fall back to trusting it).
- Verification failures are results, not exceptions: `VerifyResult` with `FrameFailure`
  reasons. Exceptions are for bad input or a broken environment.
- The CLI (`cli.py`, `cli_registry.py`, `cli_longevity.py`, click) turns errors into
  `click.ClickException` with a one-line message saying what to do next, prints verdicts with
  `click.secho` in the colors above, and uses the exit codes above. A command that refuses
  (`witness run` seeing a fork, `mirror sync` seeing a rollback) exits 2.

## Code style

- Python 3.11+ syntax: `X | None`, `list[str]`, `from __future__ import annotations` in new
  modules. Type hints on public functions; no type checker runs, so keep them honest.
- Dataclasses for records and results; Enums with string values for statuses
  (`KeyStatus(str, Enum)`), and the string itself in JSON.
- Module docstrings explain *why* and point to the design doc section (`docs §4.6`). Comments
  say why, not what. Lines stay under ~110 characters.
- Inject side effects: `now=`/`clock=` for time, `http_get=`/`txt_lookup=` for network, `env=`
  mappings for configuration. Tests depend on it.
- No new dependencies without saying why in the PR; the list is deliberately small.
- American English everywhere: docs, pages, UI text, messages and comments ("color", "authorize",
  "center", "gray", "canceled"). `tests/test_american_english.py` checks it. Names that are part of
  a format or an API keep their spelling (`cancelled_key_ids`, `authoriser_revoked`, the `"grey"`
  verdict level): they can't change.

## Commits and pull requests

- Commit subject: imperative, sentence case, no prefix, no trailing period, and specific. The
  body says why. Area prefixes are fine for non-code changes (`README: …`, `CI: …`).
- PR description: what changed and why, in short bullets with backticked paths; a **Tests**
  section with what you ran and the counts; and anything left for the maintainer to decide.
- Planned work is in `ROADMAP.md`, cited elsewhere as "roadmap #N"; numbers never change.
  Move an item to Done when it ships.
- Design decisions go in `docs/trust-registry.md` (numbered sections; mark proposals as pending
  until adopted). Update `README.md`, `docs/getting-started.md` (the steps) and
  `docs/cli-reference.md` (options and results) if user-facing behavior changes.
- Releases: `docs/releasing.md`. Only the maintainer tags releases.
