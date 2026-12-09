# framemark

**Prove a video really comes from the person it claims to, and that nobody has cut or reshuffled it since.**

New here? [Getting started](https://github.com/Yca18/framemark/blob/main/docs/getting-started.md) walks you through making a key,
registering your domain, signing a video and verifying one.

## The problem

Video is easy to fake and easier to take out of context. A clip can be
re-uploaded under someone else's name, trimmed so that a sentence ends early,
spliced with footage from somewhere else, or pinned to a news outlet that
never published it. Viewers have no reliable way to tell. A watermark or a
"verified" tick on one platform doesn't travel with the file.

framemark puts the proof **inside the video itself**. Every frame carries an
Ed25519 signature from the publisher's key, chained to the frame before it,
and the video carries a signed seal that commits to its full length. Anyone
holding the publisher's public key can check the file on its own, with no
companion file and no trust in whoever is hosting it.

## Who it's for

| | What they do | How they use framemark |
|---|---|---|
| **Publishers** (newsrooms, studios, creators, agencies) | Sign their footage before it leaves their hands, so it's provably theirs | Generate a key pair once, publish the public key (for example at `https://<your-domain>/.well-known/framemark.json`), then run `framemark sign` on each video. |
| **Viewers and platforms** (players, social apps, fact-checkers, archives) | Check, while it plays, that a video is intact and comes from the creator it names | Play it in `framemark-player` / `framemark-viewer`, run `framemark verify`, or call `VideoVerifier` / `StreamVerifier` from the SDK. A broken chain, a missing seal, or a key that doesn't match the publisher's domain shows up as a failure. |

framemark tells you **which key signed a video and whether the frames are still
the ones that key signed, in order and complete**. It does not, on its own,
tell you who owns that key in the real world. Read the
[Trust model](#trust-model) before relying on it.

## Install

You need Python 3.11+, [pipx](https://pipx.pypa.io/), and `ffmpeg`/`ffprobe` on
your `PATH`. ffmpeg isn't a Python package, so install it with your system's
package manager:

| OS | ffmpeg | pipx |
|---|---|---|
| macOS | `brew install ffmpeg` | `brew install pipx` |
| Debian / Ubuntu | `sudo apt install ffmpeg` | `sudo apt install pipx` |
| Windows | `winget install Gyan.FFmpeg` | `py -m pip install --user pipx` |

Then install the CLI and players:

```bash
pipx install framemark
framemark --help
```

`pipx upgrade framemark` updates it later. To use framemark as a library in your
own project, run `pip install framemark` in that project's virtualenv.

### From source

```bash
pip install -e .            # library, CLI, players
pip install -e ".[dev]"     # + test dependencies
```

Optional: build the C extension that speeds up decoding of (deprecated)
chromawave videos in the player (pure-numpy fallback is used otherwise):

```bash
python setup_ext.py build_ext --inplace
```

## Quickstart for publishers

**0. Install framemark** (once): install ffmpeg, then run `pipx install framemark`
(see [Install](#install)).

**1. Create a key pair** (once):

```bash
framemark keygen --output my-key.pem
# Writes my-key.pem (private, keep secret) and my-key.pub.pem (public)
# Prints the public key in base64 for sharing
```

Add `--password` to encrypt the private key with a passphrase (then pass
`--password` to `sign` as well).

**2. Publish your public key** so viewers can tie it to you. If your
`--creator-id` is a domain you control, generate the well-known file and host
it at `https://<domain>/.well-known/framemark.json`:

```bash
framemark well-known example.com --key my-key.pub.pem
# Writes ./framemark.json
```

The bundled players fetch that file over TLS and show the publisher as
verified only if the key matches.

If you registered in a trust registry (for example on its `/claim` page, which
also shows the exact command for step 3), use the key file it gave you.

**3. Sign each video:**

```bash
framemark sign input.mp4 \
  --key my-key.pem \
  --creator-id example.com \
  --style dctmark \
  --registry https://registry.framemark.io \
  --output signed.mp4
```

This writes `signed.mp4`, with an invisible frame tag in every frame and the
signed segment manifest in its MP4 metadata, plus the same manifest as
`signed.segments.json`. Platforms usually strip MP4 metadata on re-upload, so
with a registry configured `sign` also **publishes** the manifest there
(`--no-publish` skips it; `framemark publish signed.segments.json` does it later).
`framemark verify --registry URL`, the player and the viewer then fetch it by the
tag decoded from the picture when a copy has no manifest of its own, and verify it
like any other: the registry is only a mirror.

With the `framemark[c2pa]` extra installed, `sign` also embeds a C2PA (Content
Credentials) record in the MP4, signed with your key. C2PA tools show it with an
untrusted signer, because the certificate is not from the C2PA trust list; framemark's
own checks decide trust. `--no-c2pa` skips it.
Without `--output` the video defaults to `input_signed.mp4`. `--no-overlay`
writes only the manifest. `dctmark` is the default `--style`, so the flag is
optional. Frames are marked on all CPU cores (up to 8); `--workers N` (or
`FRAMEMARK_SIGN_WORKERS`) changes that, and the signed video is the same whatever the number.
`--preset veryfast` encodes the signed video faster (default `medium`), and on a Mac
`--encoder videotoolbox` uses the hardware encoder (larger files). Both keep the mark as well
as the default does ([Encoders](https://github.com/Yca18/framemark/blob/main/docs/verification-markers.md#encoders)).

The CLI uses the framemark registry by default, with its log key built in (override with
`--registry` / `FRAMEMARK_REGISTRY_URL`; `FRAMEMARK_REGISTRY_URL=off` for none). If your
identity is registered there, `sign` also **anchors** the video: it logs the manifest's hash in
the registry and writes a **proof bundle** to `signed.anchor.json` (the receipt
plus the log proofs, so verifiers can check the anchor offline; publish it
alongside the video). An anchored video
keeps verifying after you rotate, revoke or lose the key, or after a
short-lived key expires ([trust-registry.md §4.6](https://github.com/Yca18/framemark/blob/main/docs/trust-registry.md)).
Pass `--no-anchor` to skip it. If anchoring fails (registry unreachable, key
not registered yet), the signed files are kept, `sign` exits 1, and the error
prints the command to retry, `framemark anchor signed.segments.json --key
my-key.pem --registry URL`. Retry while the key is still active.

Anchoring a segment-style video also adds a sample of its frame hashes to the registry's
**first-signed index**. When `verify --registry`, the SDK, the player or the viewer see a
video whose footage matches one anchored *earlier by a different creator*, they show
"First signed by X on <date>" in amber. That is evidence of an earlier signature, not of who
made the footage: someone may have anchored copied footage first. Lookups send only short
prefixes of a few frame hashes ([trust-registry.md §4.15](https://github.com/Yca18/framemark/blob/main/docs/trust-registry.md)).
`framemark bundle signed.mp4` creates or refreshes the proof bundle of a video
that is already anchored.

The per-frame styles (`qr`, `pixelcode`) instead embed a full signature in every
frame plus a seal frame, so the file proves itself with no manifest, and write a
companion `--manifest` JSON for fast checks.

Choose the marker with `--style` (see [Signature markers](#signature-markers)):

| `--style` | Looks like | Survives a platform re-encode / resize? | Use when |
|---|---|---|---|
| `qr` | QR code in the bottom-right corner | Up to about CRF 35; fails at CRF 40 and 360p | You need a full signature in every frame |
| `chromawave` | 176 px coloured ring seal, bottom-right | **No.** Only the exact file `framemark sign` wrote | **Deprecated** for signing; existing videos still verify |
| `pixelcode` | Nothing visible | **No.** Only the exact file `framemark sign` wrote | Kept for compatibility |
| `dctmark` (CLI default) | Nothing visible | Yes, in every condition benchmarked | Recommended for new videos |
| `edgestrip` | Thin strip along the bottom edge | Yes, including CRF 40 | You want viewers to see the video is signed |
| `phash` | No change to the picture | Yes, but relies on the published manifest | You can't modify the pixels at all |

`dctmark`, `edgestrip` and `phash` keep their signatures in a segment manifest
(`<output>.segments.json` and the MP4 metadata) instead of in every frame.
Screenshots of all six are in
[docs/verification-markers.md](https://github.com/Yca18/framemark/blob/main/docs/verification-markers.md#what-each-method-looks-like),
and the benchmark numbers behind this table are there too.

## Quickstart for viewers and platforms

**Check a file from the command line:**

```bash
framemark verify signed.mp4 --key my-key.pub.pem
# Exit 0 = PASS, 1 = FAIL (tampered or not signed), 3 = UNVERIFIED (intact, signer not checked).
# Add -v for per-frame results.
```

Pass the public key you got from the publisher (or from their
`.well-known/framemark.json`), or check the key against the trust registry with
`--registry URL`. If you give neither, framemark checks the file against the key
embedded in the video itself. That proves only that the file is internally
consistent, **not** that it comes from anyone in particular, so the result is
`UNVERIFIED` (exit 3), never `PASS`; see the [Trust model](#trust-model).

Fast path, if you also have the companion manifest (checks the manifest only;
it does not read the video's pixels):

```bash
framemark verify signed.mp4 --key my-key.pub.pem --manifest signed.manifest.json
```

**Verify offline from the proof bundle** (`signed.anchor.json` next to the video is found
automatically; the log key must be pinned):

```bash
framemark verify signed.mp4 --offline --log-key "$FRAMEMARK_LOG_PUBLIC_KEY"
```

This reports `TRUSTED (checked offline: revocations after <date> not checked)` in yellow:
the anchor and the creator's key history are proven as of the bundle's tree head, but a
revocation logged later can only be seen online. With `--registry` and the registry
reachable, the bundle is used instead of looking the video up (so the registry doesn't
learn which video you check) and the key's current status is still checked live.

**Watch it with live verification:**

```bash
framemark-player signed.mp4 --key my-key.pub.pem      # fast OpenCV player; add --debug for an overlay
framemark-viewer signed.mp4 --key my-key.pub.pem      # end-user player: publisher badge + warning on failure
framemark-debugger --video signed.mp4 --key my-key.pub.pem # per-frame status panel for debugging
framemark-debugger --video signed.mp4 --key my-key.pub.pem --registry https://registry.example  # + trust-registry status
```

All three verify each frame as it plays. If the creator ID looks like a
domain, they fetch its `.well-known/framemark.json` and flag mismatched or
deceptive-looking (homograph, punycode, digit-substitution) domains. `--key`
is optional for all three; without it they fall back to the key in the seal.

**Integrate in Python:**

```python
from framemark.sdk import KeyStore, VideoVerifier

store = KeyStore.from_dict({
    "example.com": "<base64-public-key>",
})
verifier = VideoVerifier(store)

result = verifier.verify_video("signed.mp4")
if not result.valid:
    print(result.status, result.message, result.failures)

print(result.seal_valid)   # True if a valid seal frame was found
print(result.frame_count)  # content frames (excludes the seal frame)
```

`verify_video()` uses a `signed.manifest.json` sitting next to the video if
one exists. Pass `manifest_path=` to choose one explicitly, or call
`verifier.verify_manifest(path)` directly. Keys are looked up by the creator
ID found in the video. Plug in your own registry by implementing the
`KeyResolver` protocol (any object with `resolve(creator_id) -> CreatorPublicKey | None`).
A creator with no key in your store comes back as `VerifyStatus.UNVERIFIED`,
not `INVALID`.

Frame-by-frame, for a player you already have:

```python
sv = verifier.stream_verifier()
for pil_frame in frames:                 # PIL.Image frames from your decoder
    fr = sv.verify_frame(pil_frame)
    if not fr.valid:
        show_warning(fr.reason)          # e.g. "broken_chain", "unreadable", "creator_mismatch"
```

`StreamVerifier` checks signatures and chain links as frames arrive. If it
reaches the seal frame (the first frame) it reports it as `reason="unreadable"`
and moves on, so ignore a failure on that first frame. Call
`sv.apply_seal(seal)` yourself if you decode the seal separately, or run
`verify_video()` afterwards for the full seal check.

## Local testing

A 20-second public-domain NASA Apollo 11 clip
(`samples/apollo11_one_small_step.mp4`, see [`samples/README.md`](https://github.com/Yca18/framemark/blob/main/samples/README.md))
is checked in so a fresh clone has something to sign straight away:

```bash
scripts/setup_local_testing.sh   # creates local_testing/{input,keys,output}, a key pair, seeds input/ with the sample
scripts/sign_local_test.sh       # signs with --style dctmark, verifies, writes local_testing/output/<name>.signed.mp4
scripts/play_local_test.sh       # sets up + signs if needed, then opens framemark-player
```

`play_local_test.sh` forwards extra flags to the player
(`scripts/play_local_test.sh --debug`) and takes an optional filename from
`local_testing/input/` (`scripts/play_local_test.sh myvideo.mp4 --debug`).
To use your own footage, drop it into `local_testing/input/` and pass its
filename when more than one file is there.

**Tamper detection demo:**

```bash
scripts/make_invalid_test_videos.sh
```

This signs the sample (if needed), writes four deliberately broken copies to
`local_testing/output/` and verifies each one:

| Variant | What's wrong | How verification fails |
|---|---|---|
| `<name>.invalid_missing_start.mp4` | First frames dropped | Discontinuity: the first frame's index isn't 0 |
| `<name>.invalid_missing_middle.mp4` | Frames dropped from the middle | Discontinuity where the gap is |
| `<name>.invalid_missing_end.mp4` | Last frames dropped | Last signed frame never reached ("trimmed?") |
| `<name>.invalid_wrong_key.mp4` | Re-signed with an unrelated key | Every segment signature invalid against the real key |

The demo rewrites the variants with OpenCV, which strips the MP4 metadata, so
the trimmed copies are checked against the baseline's
`<name>.signed.segments.json`, as a verifier fetching the manifest from the
creator would.

`local_testing/` is gitignored; only `samples/` is tracked.

## Trust model

### What a PASS means

When `framemark verify` (or the SDK) passes a video against a public key **you
chose to trust**, it guarantees:

- every frame marker that was read was signed by the matching private key;
- the frames are in the order they were signed, with none inserted, removed
  or reordered (each signature commits to the hash of the previous one);
- the video has exactly as many content frames as the signed seal says, and
  ends on the frame the seal commits to, so it wasn't trimmed;
- the creator ID and video ID in every frame are the ones that were signed.

### What it does not mean

- **It doesn't tell you who owns the key.** A valid signature proves *which
  key* signed the video. `--creator-id` is a free-text label chosen by
  whoever signs. Anyone can generate a key and sign a video as
  `nytimes.com`.
- **The key embedded in the seal proves nothing about identity.** Each seal
  carries the signer's own public key so a video can be checked without
  receiving a key separately. `framemark verify` without `--key` or
  `--registry` reports such a video as `UNVERIFIED` (exit 3), and the players
  show it amber ("? Signer not checked") until the registry or the domain check
  below confirms the key. Identity comes only from a key you got through a
  channel you trust, the registry, or the domain check.
- **The domain check is only as strong as DNS, TLS and the domain itself.**
  `.well-known/framemark.json` binds a key to a domain the way HTTPS binds a
  site to a domain. It only applies when the creator ID is a domain name. Only
  the players run it; `framemark verify` and the SDK do not. Look-alike domains
  are flagged with simple heuristics, not blocked.
- **It doesn't check that the pixels match the signature.** Each signature
  covers a perceptual hash (pHash) of the original frame, but the overlay is
  drawn after signing and shifts that hash, so the verifiers don't compare it
  (`check_content=False`). Someone could copy valid markers onto different
  footage and the signature checks would still pass.
- **The manifest path checks the manifest, not the video.** `--manifest`, and
  `VideoVerifier.verify_video()` when it finds a sibling `.manifest.json`, never
  look at the video file. Use the visual path when the video is what you
  received.
- **A failure or "unreadable" doesn't mean fake.** Platforms that re-encode,
  resize or crop can make markers unreadable (always for `pixelcode`). This
  shows up as failures, never as a false pass.
- **No time or place.** The timestamp in each signature is the frame's
  position in the video, not when it was recorded or signed, and nothing
  records where. framemark can show that a clip is complete and unaltered.
  It can't show that it's being shown in its original context.
- **No revocation.** If a private key leaks, there's no way to mark it, or
  anything signed with it, as untrusted.

### Open problems

These are known gaps, not bugs. Work on the key registry and identity is
underway.

1. **Key distribution.** Verifiers need a trustworthy way to get a
   publisher's key. The trust registry (`framemark register`, `/claim`) binds
   keys to a proven domain or platform account in a public log, and
   `--registry` checks against it. Without a registry you pass a PEM by hand or
   fill a `KeyStore` yourself. The old `/v1/keys` endpoint took any key for any
   creator ID with no proof; it no longer accepts keys (`410 Gone`) and
   `/v1/verify` ignores what it stored.
2. **Identity binding.** `.well-known/framemark.json` covers publishers with
   a domain. There is nothing yet for individuals without one (social
   handles, verified accounts), for organisations that publish under several
   names, or for an auditable record of which key a creator used when (for
   example a transparency log).
3. **Key rotation and revocation.** No way to retire a key, publish a
   successor, or say "videos signed after date X with this key are not mine".
4. **Binding signatures to content.** Getting a content check that survives
   the overlay and platform re-encoding, so lifted markers are caught.
5. **Surviving distribution.** `pixelcode` and `chromawave` break under any
   re-encode or resize. `dctmark` is invisible and survived every re-encode in
   the benchmark, but it depends on a segment manifest that has to reach the
   verifier, either inside the MP4 or from the creator's site or registry.
6. **Trusting the hosted signer.** `POST /v1/jobs` no longer takes a private
   key (uploads get `410 Gone`); it signs with a short-lived delegate key you
   authorise with a public `delegate` record. The operator holds that delegate
   key unencrypted, so for the life of the delegation you trust the operator to
   sign only what you submit. Videos show "signed via <operator>", and signing
   locally with `framemark sign` avoids it.

## How it works

### Signed video layout

```
┌────────────────────────────────────────────────────────────────┐
│  Seal       Frame 0     Frame 1     Frame 2    …    Frame N-1  │
│  [QR v2]   [marker]    [marker]    [marker]         [marker]   │
└────────────────────────────────────────────────────────────────┘
```

The output is a standard MP4: H.264 with audio copied through from the CLI,
MPEG-4 Part 2 with no audio from the API. The **seal
frame comes first**: a dark frame labelled `FRAMEMARK SEAL · <creator> · <N>
frames` with a QR code in the chosen corner. It is followed by the N original
frames, each carrying its signature in the chosen marker style.

**Content frame payload** (version byte `0x01`):

- Ed25519 signature over `(creator_id, video_id, frame_number, timestamp, perceptual_hash, prev_hash)`
- `perceptual_hash`: 64-bit pHash of the frame *before* any overlay
- `prev_hash`: first 16 bytes of SHA-256 of the previous frame's signature, forming a hash chain
- Frame 0 uses a fixed genesis `prev_hash` of 16 zero bytes

**Seal payload** (version byte `0x02`, always a QR code whatever the `--style`):

- Ed25519 signature over `(creator_id, video_id, total_frames, final_chain_hash)`
- `total_frames`: exact number of content frames
- `final_chain_hash`: chain hash of the last content frame
- `public_key`: the signer's 32-byte Ed25519 public key (not covered by the
  signature; it's what the signature is checked against)

Without the seal, someone could cut frames off the end and every remaining
signature would still be valid. The seal is the one signed statement of how
long the video is and what its last frame is.

### Attack coverage

Assuming the verifier uses the publisher's real public key:

| Attack | Detected by |
|---|---|
| Re-attribute to another creator (re-sign with own key) | Every signature fails against the real key; with the domain check, key mismatch |
| Insert frames | Needs the private key to sign them; otherwise invalid signature |
| Reorder frames | `prev_hash` chain mismatch |
| Remove frames from the middle | Chain break, and the seal's `total_frames` / `final_chain_hash` don't match |
| Trim from the start | Seal is lost (missing seal), and chain break at the first remaining frame |
| Trim from the end | Seal `total_frames` / `final_chain_hash` mismatch |
| Forge or replace the seal | Ed25519 signature failure |
| Mix frames from two videos by the same creator | `video_id` differs, so the chain breaks |
| Splice in a different creator's frames mid-video | `creator_mismatch` in the stream verifier, and chain break |
| Copy valid markers onto different footage | **Not detected cryptographically** (see Trust model) |

### Why self-authenticating matters

The manifest (`*.manifest.json`) holds every frame signature and the seal as
JSON, so checking it is fast and needs no video decoding. But it's a separate
file, and whoever hosts the video controls it: a malicious host could serve a
trimmed video next to an untouched manifest. Because the seal and signatures
are embedded in the video, a client that only receives the video file can
still detect trimming, reordering and splicing on its own.

### Signature markers

All three styles carry the same `FrameSignature` bytes. Chromawave and
pixelcode add a length prefix and a CRC-32, so a damaged marker reads as
"unreadable" rather than as a wrong signature. Verifiers try QR, then
chromawave, then pixelcode on every frame, so you never have to say which
style a video uses.

- **QR** (`framemark/qr.py`): a QR code with a white quiet zone in one
  corner (`--position`, `--box-size`). Easy to decode, the most visible.
- **Chromawave** (`framemark/chromawave.py`, **deprecated for signing**:
  `framemark sign --style chromawave` warns, and it will be removed in a future
  release; verifying existing videos stays supported): concentric rings of coloured
  wedge cells in the bottom-right corner, 3 bits per cell, with a decorative
  rotating sweep in the gaps. Each frame decodes on its own. A C decoder
  (`framemark/src/chroma_decode.c`) makes it cheap enough for real-time
  playback.
- **Pixelcode** (`framemark/pixelcode.py`): an invisible luma watermark that
  nudges pairs of neighbouring pixels in opposite directions, scattered across
  the whole frame. It survives framemark's own encode (libx264 CRF 18) but
  fails against any later re-encode or resize. See the module docstring and
  `scripts/validate_pixelcode.py` for measurements.

## Components

| Component | Entry point | What it does |
|---|---|---|
| Core library | `framemark` | Keys (`CreatorKey`, `CreatorPublicKey`), `FrameSigner`/`FrameVerifier`, `VideoSeal`, `VideoManifest`, QR / chromawave / pixelcode encoders, domain identity (`verify_domain_key`, `domain_suspicion`) |
| CLI | `framemark` | `keygen`, `sign`, `verify`, `well-known` |
| SDK | `framemark.sdk` | `VideoVerifier`, `StreamVerifier`, `KeyStore`, `KeyResolver` for platforms. `VideoVerifier.verify_segment_video` checks a segment-signed video's frames; `VerifyResult.partial_frames` / `tile_share` (and `partial`) mark an overlaid v3 match, which is UNVERIFIED, never VALID |
| Player | `framemark-player` | Fast OpenCV player with live verification (`--debug` overlay) |
| Viewer | `framemark-viewer` | Minimal end-user player: publisher badge, warning on failure |
| Debugger | `framemark-debugger` | Tkinter monitor with detailed per-frame status |

## Trust registry

The CLI uses the public trust registry at <https://registry.framemark.io> by default: it holds
creators' verified identities and keys, and an append-only log that clients check against a
pinned key (`framemark/defaults.py`), so they don't have to trust the server. Set
`FRAMEMARK_REGISTRY_URL` (or `--registry`) to use another one, or `off` to use none. The
protocol is in [docs/trust-registry.md](docs/trust-registry.md). The registry server itself
is not in this repository.

## Development

```bash
pip install -e ".[dev]"
pytest
```

Tests cover keys, frame signing, the seal and manifest, the markers, QR, chromawave and
pixelcode encoding (including compression), the SDK and the CLI. GitHub Actions runs them on
every pull request and every push to `main`, on Python 3.11, 3.12 and 3.13 with ffmpeg
installed (`.github/workflows/tests.yml`).
