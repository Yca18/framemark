# framemark

**Prove a video really comes from the person it claims to, and that nobody has cut, spliced or
re-shuffled it since.**

[![tests](https://github.com/Yca18/framemark/actions/workflows/tests.yml/badge.svg)](https://github.com/Yca18/framemark/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/Yca18/framemark/blob/main/LICENSE)

| | |
|---|---|
| **Trust registry** | <https://registry.framemark.io> |
| **Claim your identity** (in the browser) | <https://registry.framemark.io/claim> |
| **Getting started** (step by step) | <https://registry.framemark.io/getting-started> |
| **White paper** (what it can and can't do) | <https://registry.framemark.io/whitepaper> |

Anyone can make a convincing fake video of a real person. framemark is an open-source way for people
and organizations to **sign their videos frame by frame**, so viewers can see **who a video really
came from, while they watch it**. A signed video gets a badge as it plays: **"Signed by
example.com"**, or what changed since it was signed.

The check is meant for anywhere a video can be played. Today that's a
[browser extension](https://chromewebstore.google.com/detail/framemark/oidcgmdcclcmgnbkncjkbbdoanmliieg)
for Chrome and a desktop player; phones are next.

Creators sign with a key tied to an identity they proved (a domain they control). The signature
survives a re-upload to a video platform, a re-encode or a resize, and any copy can also be checked with
the CLI, the bundled players or the SDK.

> **Status: a proof of concept, and a request for comments.** framemark proposes an open standard for
> verifying who a video's picture and sound came from. The signing format and the public registry are
> live and in use, but expect rough edges, and read the [Trust model](#trust-model) before relying on a
> result. Comments on the design are welcome as [issues](https://github.com/Yca18/framemark/issues).

## Contents

- [Why](#why)
- [How it works](#how-it-works)
- [Examples on YouTube](#examples-on-youtube)
- [Install](#install)
- [Quickstart for creators](#quickstart-for-creators)
- [Quickstart for viewers and platforms](#quickstart-for-viewers-and-platforms)
- [Marker styles](#marker-styles)
- [The trust registry](#the-trust-registry)
- [Trust model](#trust-model)
- [Try it locally](#try-it-locally)
- [Documentation](#documentation)
- [Development](#development)

## Why

Deepfakes make it easy to spread misinformation, and there's no easy way to check who a video
really came from. Real footage is misused too: re-uploaded under someone else's name, trimmed so that a
sentence ends early, spliced with footage from somewhere else, or attributed to a news outlet that
never published it. A "verified" tick on one platform doesn't travel with the file. And fakes often
spread widely before anyone can debunk them, so the answer needs to be there while people are
watching.

framemark ties every frame to a signature from the creator's key and keeps that link alive
through the things platforms do to video. A fake can't carry the real person's signature: that
takes their private key. For any signed video, framemark answers two questions:

1. **Who signed it?** The key is registered in a public, append-only trust registry against an
   identity its owner proved. Viewers see "Signed by example.com", not a name the uploader typed.
2. **Is it still what they signed?** Every frame is checked against what was signed: frames
   that were changed, inserted, removed, reordered or trimmed off the end show up as failures.

It works the other way too. "That's a deepfake" has become an easy way to dismiss a real video, but
someone who signed a video can't credibly deny it came from them.

It does **not** detect deepfakes. A fake that nobody signed simply gets no badge, so signing
protects a creator most once viewers expect their videos to be signed. Nor does it prove a video is
true, or that the signer filmed it. A signature says "this came from example.com"; whether to
believe example.com is up to the viewer.

## How it works

```
 CREATOR                                    REGISTRY                         VIEWER
 ───────                                    ────────                         ──────
 framemark register example.com  ──────►  identity + key logged
   (prove the domain by DNS or HTTPS)      in an append-only log

 framemark sign talk.mp4                                                  framemark verify copy.mp4
   1. hash every frame (perceptual hash)                                  framemark-player copy.mp4
   2. sign the hashes in segments (Ed25519)                               SDK: VideoVerifier
   3. write a small tag into the picture   ──►  manifest published,        1. read the tag from the picture
      (a thin strip by default)                 seal anchored in the log   2. fetch the manifest by tag
   4. embed the signed manifest in the MP4                                 3. check signatures + key in the log
                                                                           4. compare every frame's hash
                                                                           5. "Signed by example.com" / red / grey
```

- **Identity.** `framemark register` (or the [/claim](https://registry.framemark.io/claim)
  page) binds your Ed25519 public key to a domain you prove you control, with a DNS TXT record
  or a file at `https://<domain>/.well-known/framemark.json`. The registry re-checks the
  proof regularly. Keys can be rotated and revoked; videos anchored before a rotation or
  revocation keep verifying.
- **Signing.** `framemark sign` computes a perceptual hash of every frame and of the sound that
  goes with it, signs the hashes in
  short segments with your key, and seals the whole sequence: its length, order and last
  frame. It works like a signed software download, but in small pieces: each second or so of
  video is its own signed packet, chained to the one before, so a check can say which part
  changed. The signed **segment manifest** is embedded in the MP4 and, because platforms strip
  metadata on upload, also published to the registry. A small **tag** in the picture itself
  (a thin strip along the bottom edge with the default `edgestrip` style, a visible texture over
  the whole picture with `dctmark`) lets a verifier find that manifest from any copy, even a
  re-encoded one with no metadata left.
- **Anchoring.** With a registered identity, `sign` also logs the manifest's seal in the
  registry and writes a **proof bundle** (`signed.anchor.json`), so the video keeps
  verifying, even offline, after the key is rotated, revoked or expires.
- **Verifying.** The verifier reads the tag, fetches the manifest by it, checks every
  signature and the key's status in the registry's log (against a log key built into the
  client, so nobody between you and the registry can change its answers), then compares each frame's perceptual hash with
  the signed one, and the sound's with the sound's. Perceptual hashes survive re-encoding and
  resizing; edits don't.
- **What you trust the registry for.** It acts as a certificate authority does for websites: it
  checks that a creator controls their domain, then vouches for their key in a public log. It
  can't sign as a creator, change what they signed, or quietly rewrite the log. You do rely on
  it to check domains honestly: a dishonest or hacked registry could log a false key for a
  domain. The public log makes that possible to spot, not impossible to do. Outside witnesses
  that check domains too are proposed
  ([roadmap #29](https://github.com/Yca18/framemark/blob/main/ROADMAP.md)).

The details are in the [protocol design](https://github.com/Yca18/framemark/blob/main/docs/trust-registry.md)
and the [marker comparison](https://github.com/Yca18/framemark/blob/main/docs/verification-markers.md).

## Examples on YouTube

**Picture and sound:** a [signed Kennedy speech](https://youtu.be/RyGY83j5dG4) and [the same video
with two clauses swapped in the sound](https://youtu.be/J52qhi79UlQ). With the sound on, the first
settles on "Picture and sound signed by identity.framemark.io" and the second turns to "Sound
changed since signing". These two and 22 more are on the
[demo videos page](https://registry.framemark.io/demo-videos).

**Picture only:** ten silent videos, signed on 2026-12-08 and uploaded to YouTube, which re-encodes everything.
Each clip is signed in two [marker styles](#marker-styles):

| Video | edgestrip | dctmark |
|---|---|---|
| Earth A | [youtu.be/cUksHkKDNTU](https://youtu.be/cUksHkKDNTU) | [youtu.be/dF-NYPY5GVs](https://youtu.be/dF-NYPY5GVs) |
| Earth B | [youtu.be/AQSH4AuhYAg](https://youtu.be/AQSH4AuhYAg) | [youtu.be/oDKiTH0qAnU](https://youtu.be/oDKiTH0qAnU) |
| Earth C | [youtu.be/47AN7KxQIhQ](https://youtu.be/47AN7KxQIhQ) | [youtu.be/E2FTcwzaFrM](https://youtu.be/E2FTcwzaFrM) |
| Apollo 11 | [youtu.be/bfQvTIR8hkA](https://youtu.be/bfQvTIR8hkA) | [youtu.be/t248wAkYvJg](https://youtu.be/t248wAkYvJg) |

Two tampered copies of Earth A, which should fail:

- 2 seconds cut out: [youtu.be/pQWY48R2A5E](https://youtu.be/pQWY48R2A5E)
- A region blacked out: [youtu.be/iqCrR0xvx84](https://youtu.be/iqCrR0xvx84)

Each one carries its framemark tag through YouTube's re-encode, so a verifier can find the
signed manifest in the registry and check the frames: the eight signed videos should read
"Picture signed by identity.framemark.io", and the two tampered copies "Changed since signing".
These clips were signed before framemark 0.3.0 signed the sound, so they cover the picture only.
The [framemark Chrome extension](https://chromewebstore.google.com/detail/framemark/oidcgmdcclcmgnbkncjkbbdoanmliieg) checks videos like these as they play. Its
code is in [`extension/`](extension/) ([how it works](docs/extension.md)).

## Install

You need Python 3.11+, [pipx](https://pipx.pypa.io/), and `ffmpeg`/`ffprobe` on your `PATH`.
ffmpeg isn't a Python package, so install it with your system's package manager:

| OS | ffmpeg | pipx |
|---|---|---|
| macOS | `brew install ffmpeg` | `brew install pipx` |
| Debian / Ubuntu | `sudo apt install ffmpeg` | `sudo apt install pipx` |
| Windows | `winget install Gyan.FFmpeg` | `py -m pip install --user pipx` |

Then install the CLI and players from [PyPI](https://pypi.org/project/framemark/):

```bash
pipx install framemark
framemark --help
```

`pipx upgrade framemark` updates it. To use framemark as a library, `pip install framemark`
into your project's virtualenv. For the latest unreleased code:
`pipx install git+https://github.com/Yca18/framemark.git`.

This installs `framemark` (the CLI), `framemark-player`, `framemark-viewer` and
`framemark-debugger`. With the `c2pa` extra (`pipx install "framemark[c2pa]"`),
signed videos also carry a C2PA Content Credentials record.

## Quickstart for creators

The full walkthrough, with real output, is [Getting started](https://registry.framemark.io/getting-started).

**1. Register your identity** (once). This makes a key if you don't have one and tells you
what to publish to prove the domain:

```bash
framemark register example.com --key my-key.pem
#   DNS   TXT  _framemark.example.com  "framemark-v1 key=2f66…"
#   HTTPS publish example.com.framemark.json at https://example.com/.well-known/framemark.json
# Published? Submit registration now [Y/n]
```

Publish one of the two, press Enter, and the registry checks it and logs your key. Prefer the
browser? Use <https://registry.framemark.io/claim>: the key is made in your browser and never
uploaded. The key file is encrypted with a passphrase you choose, and `sign` asks for it. Keep the
file and the passphrase backed up in a password manager.
([Adding a password to a key you already have, and automated
signing](https://registry.framemark.io/getting-started#3-make-a-key-and-keep-it-safe).)

**2. Sign each video:**

```bash
framemark sign talk.mp4 --key my-key.pem --creator-id example.com --output talk.signed.mp4
```

This writes:

| File | What it is |
|---|---|
| `talk.signed.mp4` | The video, with a tag in every frame (a thin strip along the bottom edge by default) and the signed manifest in its metadata |
| `talk.signed.segments.json` | The same manifest as a file (also published to the registry) |
| `talk.signed.anchor.json` | The proof bundle: the anchor and its log proofs, for offline checks |

Upload `talk.signed.mp4` anywhere. Useful options: `--style dctmark` for a texture over
the picture instead of the strip ([styles](#marker-styles)); `--preset veryfast` or, on a Mac,
`--encoder videotoolbox` to encode faster; `--no-publish` / `--no-anchor` to keep the
registry out of it. If anchoring fails, the signed files are kept and `sign` prints the
commands to retry (`framemark anchor`, then `framemark publish`).

**3. Look after your key:**

```bash
framemark lookup example.com                       # your identity and keys, as verifiers see them
framemark rotate example.com --key my-key.pem   # replace the key; anchored videos keep verifying
framemark revoke example.com --key old.pem --reason compromised   # if a key leaks
```

Key passphrases are the default since framemark 0.3.1. On an older version, run
`pipx upgrade framemark` first.

## Quickstart for viewers and platforms

**Check a file:**

```bash
framemark verify copy.mp4
```

framemark reads the tag from the picture, fetches the manifest from the registry if the copy
has none of its own, and checks every frame. The result:

| Color | `verify` says (exit code) | Means |
|---|---|---|
| **Green** | `PASS` + `TRUSTED` (0) | Intact, and the registry ties the key to the creator it names |
| **Amber** | `UNVERIFIED` (3) or a note | Intact, but the signer wasn't checked, the identity has lapsed since signing, something is drawn over the picture, or the name looks like another creator's |
| **Red** | `FAIL` / `UNTRUSTED` (1) | Frames changed, missing, reordered or trimmed; or the key is revoked or not the creator's |
| **Gray** | `FAIL` (1) | No framemark signature: never signed, or the tag was destroyed |

Add `-v` for per-frame results. `--key creator.pub.pem` checks against a key you already
trust instead of the registry. `--offline --log-key KEY` checks from the proof bundle alone
(revocations after the bundle's date can only be seen online).

**Watch it with live verification:**

```bash
framemark-viewer copy.mp4       # end-user player: "Signed by …" badge, warning on failure
framemark-player copy.mp4       # fast OpenCV player; --debug for an overlay
framemark-debugger --video copy.mp4   # per-frame status panel
```

**Integrate in Python:**

```python
from framemark.sdk import KeyStore, VideoVerifier

verifier = VideoVerifier(KeyStore.from_dict({"example.com": "<base64-public-key>"}))
result = verifier.verify_segment_video("copy.mp4")   # dctmark / edgestrip / phash videos
print(result.status, result.message)
if not result.valid:
    print(result.failures)
```

`verify_segment_video` uses the `.segments.json` next to the video, else the copy embedded in
the MP4. Keys are looked up by the creator ID in the manifest; implement the `KeyResolver`
protocol (`resolve(creator_id) -> CreatorPublicKey | None`) to plug in your own key source. A
creator with no key comes back `UNVERIFIED`, never `VALID`. Frames that match only outside an
overlay (captions, a logo) come back `UNVERIFIED` with reason `partial_frames`, never a plain
pass, and a vertical or square crop of a video signed with crop hashes (format 4, the default
from 720p) comes back `UNVERIFIED` with reason `cropped_frames`. `verify_video` and `stream_verifier()` handle the older per-frame styles.

## Marker styles

Choose with `framemark sign --style`. Verifiers detect the style on their own, and videos
signed in any of the six still verify. **For new videos, use `edgestrip` or `dctmark`**: they
are the two that survive platform re-encodes *and* carry a tag that leads a verifier (or the
browser extension) from a stripped re-upload back to the signed manifest.

| `--style` | Recommended | In the picture | Survives a platform re-encode / resize? | Use when |
|---|:---:|---|---|---|
| `edgestrip` (default) | ✅ | A thin strip along the bottom edge (about 1% of the frame); the rest is untouched | Yes, in every condition benchmarked, and the tag still reads at CRF 40 | Most videos |
| `dctmark` | ✅ | A visible texture over the whole picture, strongest on smooth or dark areas | Yes, in every condition benchmarked | You don't want a strip on the picture |
| `phash` | | No change at all | Yes, but there's no tag to find the manifest by | You can't modify the pixels at all |
| `qr` | | A QR code in a corner | Up to about CRF 35 | You need a full signature inside every frame |
| `pixelcode` | | A fine grain over the whole picture | **No**: only the exact file `sign` wrote | Kept for compatibility |
| `chromawave` | | A colored ring seal in a corner | **No** | **Deprecated** for signing |

`dctmark`, `edgestrip` and `phash` keep their signatures in the segment manifest. `qr`,
`pixelcode` and `chromawave` carry a full Ed25519 signature in every frame, chained to the
previous frame, plus a signed seal frame at the start that fixes the length, so the file
proves itself with no manifest at all; [Per-frame styles](#per-frame-styles) has the format.
Screenshots of all six and the benchmark numbers behind this table are in
[docs/verification-markers.md](https://github.com/Yca18/framemark/blob/main/docs/verification-markers.md#what-each-method-looks-like).

## The trust registry

The public registry at **<https://registry.framemark.io>** is what turns "signed by some key"
into "signed by example.com". It:

- binds keys to identities proved by DNS or HTTPS, and re-checks them regularly;
- keeps an **append-only, signed log** of every registration, rotation, revocation and anchor,
  so its history can't be rewritten quietly. Clients check every answer against a log key
  pinned in [`framemark/defaults.py`](https://github.com/Yca18/framemark/blob/main/framemark/defaults.py),
  and independent **witnesses** (`framemark witness`) can cosign its checkpoints (none do yet);
- serves **manifests by tag**, so a stripped re-upload can still be checked;
- can be **mirrored** as static files (`framemark mirror`), so verification doesn't depend on
  one server staying up.

The CLI uses it by default; nothing to configure. `--registry URL` or
`FRAMEMARK_REGISTRY_URL` (with that registry's `FRAMEMARK_LOG_PUBLIC_KEY`) points at another
one, and `FRAMEMARK_REGISTRY_URL=off` uses none. The protocol is specified in
[docs/trust-registry.md](https://github.com/Yca18/framemark/blob/main/docs/trust-registry.md).
The registry server is run by the framemark project and isn't part of this repository;
everything a client needs to check its answers is.

## Trust model

**A green result means:** the frames you watched are the ones the key signed, in the signed
order, with none inserted, removed or trimmed off the end, and (for videos signed with 0.3.0 or
later) the sound is the one signed with them; and the registry's log ties that key
to the creator named, whose identity was proved and current when the video was anchored.

**It does not mean:**

- **That the video is true.** A registered creator can sign a misleading or synthetic video,
  and framemark will correctly say who signed it. What it adds is accountability: the signer
  can't later deny it.
- **When or where it was filmed.** Timestamps in the signatures are positions in the video,
  not recording times. framemark shows a clip is complete and unaltered, not that it's being
  shown in its original context.
- **More than the identity proof.** A domain identity is as strong as the domain's DNS and
  HTTPS, and as the registry's check of them, which clients can't repeat. From version 0.4.0, the
  Chrome extension says so when you click a badge, next to what your own computer checked.
  Look-alike names are flagged in amber, not blocked.
- **That a failure means a fake.** Heavy re-encoding, crops or overlays can make frames
  unreadable or partial. Those show as amber or red, never as a false pass.

**Known limits:**

- **The sound, coarsely.** Since 0.3.0 framemark signs the sound with the picture, and a
  replaced, dubbed or spliced soundtrack fails. It looks at about 200 ms at a time, so a word
  turned up or down passes. Videos signed before 0.3.0 cover the picture only.
- **Re-signing.** Anyone can sign a copy of someone else's video under their own name. The
  signature then correctly names the re-signer. "First signed by X on <date>" (in amber) flags
  footage anchored earlier by someone else, including a clip cut from a longer video, but a
  cropped re-sign still defeats that match.
  An honest re-publisher signs with `--derived-from` instead, and viewers see "Clip of X's
  video" next to their name.
- **Unverified signers.** Without the registry or a `--key`, a video can only be checked
  against the key it carries, which proves nothing about identity: the result is
  `UNVERIFIED`, never `PASS`.
- **Hosted signing** (`framemark delegate`) trusts the operator to sign only what you submit,
  for the life of the delegation. Videos say "signed via <operator>"; signing locally avoids it.

The full analysis is in the [white paper](https://registry.framemark.io/whitepaper) and the
[threat model](https://github.com/Yca18/framemark/blob/main/docs/threat-model-adoption.md).

### Per-frame styles

`qr`, `pixelcode` and `chromawave` put a signed payload in every frame and a seal frame first:

- **Content frame** (version `0x01`): an Ed25519 signature over `(creator_id, video_id,
  frame_number, timestamp, perceptual_hash, prev_hash)`, where `prev_hash` is the first 16
  bytes of SHA-256 of the previous frame's signature (16 zero bytes for frame 0).
- **Seal** (version `0x02`, always a QR code): a signature over `(creator_id, video_id,
  total_frames, final_chain_hash)` and the signer's public key. Without it, frames could be cut
  off the end with every remaining signature still valid.

These verifiers don't compare the picture with the signed hash, because the marker drawn after
signing shifts it: valid markers copied onto other footage would pass the signature checks.
The segment styles do compare every frame, which is one reason they're the default.

## Try it locally

A 20-second public-domain NASA Apollo 11 clip
([samples/README.md](https://github.com/Yca18/framemark/blob/main/samples/README.md)) is
included, so a fresh clone has something to sign. To try it without writing anything to the
public registry:

```bash
export FRAMEMARK_REGISTRY_URL=off
framemark keygen --no-password --output /tmp/practice.pem
framemark sign samples/apollo11_one_small_step.mp4 -k /tmp/practice.pem \
  --creator-id example.test -o /tmp/practice.signed.mp4
framemark verify /tmp/practice.signed.mp4 -k /tmp/practice.pub.pem
```

Or use the scripts: `scripts/setup_local_testing.sh` sets up `local_testing/` with a key and the
sample, `scripts/sign_local_test.sh` signs and verifies it, and `scripts/play_local_test.sh`
opens it in the player.

**Tamper demo:** `scripts/make_invalid_test_videos.sh` signs the sample, writes four broken
copies (first, middle or last frames dropped; re-signed with another key) and verifies each:

| Copy | What's wrong | How verification fails |
|---|---|---|
| `*.invalid_missing_start.mp4` | First frames dropped | Discontinuity: the first frame isn't frame 0 |
| `*.invalid_missing_middle.mp4` | Frames dropped from the middle | Discontinuity where the gap is |
| `*.invalid_missing_end.mp4` | Last frames dropped | Last signed frame never reached ("trimmed?") |
| `*.invalid_wrong_key.mp4` | Re-signed with an unrelated key | Every segment signature invalid against the real key |

## Documentation

| Document | What's in it |
|---|---|
| [Getting started](https://github.com/Yca18/framemark/blob/main/docs/getting-started.md) | Install, register, sign, verify, rotate and revoke, step by step |
| [Command-line reference](https://github.com/Yca18/framemark/blob/main/docs/cli-reference.md) | More options, what each result and exit code means, and fixes for common errors |
| [White paper](https://github.com/Yca18/framemark/blob/main/docs/whitepaper.md) | What framemark can and can't do today, with measurements |
| [Trust registry](https://github.com/Yca18/framemark/blob/main/docs/trust-registry.md) | The protocol: identities, the log, anchoring, witnesses, mirrors |
| [Verification markers](https://github.com/Yca18/framemark/blob/main/docs/verification-markers.md) | The six marker styles compared, with screenshots and benchmarks |
| [Threat model](https://github.com/Yca18/framemark/blob/main/docs/threat-model-adoption.md) | Re-signing, lookalike names, abuse by valid registrants, platform crops |
| [Roadmap](ROADMAP.md) | What's planned, proposed and done; the "roadmap #N" numbers in the code and docs |

## Development

```bash
git clone https://github.com/Yca18/framemark.git
cd framemark
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/pytest
```

The tests need ffmpeg. GitHub Actions runs them on every pull request and push to `main`, on
Python 3.11, 3.12 and 3.13. The optional C decoder for old chromawave videos builds with
`python setup_ext.py build_ext --inplace` (a pure-numpy fallback is used otherwise).

Issues and pull requests are welcome; [CONTRIBUTING.md](CONTRIBUTING.md) has the rules that
keep old videos verifying and verdicts consistent. For a security problem, please don't open a public
issue: report it privately through GitHub's
[security advisories](https://github.com/Yca18/framemark/security/advisories/new).

## License

[MIT](https://github.com/Yca18/framemark/blob/main/LICENSE).
