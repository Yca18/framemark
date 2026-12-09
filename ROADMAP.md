# Roadmap

What's planned for framemark, what's still being decided, and what's done. The code and docs
refer to items here as "roadmap #N" or "roadmap PN", and the numbers never change. Numbers
are missing where an item is only about running the hosted registry at
<https://registry.framemark.io>.

Status: **planned** means decided and waiting for work; **proposed** means it needs a yes or
no first. Design background is in [docs/trust-registry.md](docs/trust-registry.md) and
[docs/threat-model-adoption.md](docs/threat-model-adoption.md). Ideas and objections are
welcome as issues.

## Now

### 12. First release on PyPI *(planned)*

`framemark` isn't on PyPI yet, so install it from GitHub:
`pipx install git+https://github.com/Yca18/framemark.git`. The release workflow is ready
([docs/releasing.md](docs/releasing.md)); the first tag is `v0.1.0`. After that,
`pipx install framemark` works and the docs switch to it.

### 17. Test the trust paths that no test runs *(planned)*

A coverage audit listed code that decides trust but runs in no test. In this package:

- the domain proof checker's real network path: the redirect refusal (an SSRF and
  proof-spoofing guard), an unknown method, and malformed `.well-known` JSON;
- `registry._apply_resolution` validation (a bad dispute id, action or revoke list), which
  decides who owns a contested identity;
- `CreatorState.settled`, where a time-locked takeover meets keys already revoked or retired;
- `RegistryResolver` fallbacks: wherever a registry error is swallowed, the result must be
  untrusted, never a stale pass;
- stream-verifier alignment and `extract_from_mp4` error branches in `segments.py`;
- the refusal paths in `mirror.py` and `witness.py` (rollback and fork handling).

Each gets an abuse-case test that fails if the guard is removed. The registry server's own
paths are tested in its repository.

### 18. Report partial (overlay) matches in the SDK *(planned)*

The CLI, player and viewer show amber `PARTIAL` ("matches except where something is drawn over
it"), but `sdk.VideoVerifier` only returns frame counts, so an integration can't tell a partly
hidden match from a full one. `VerifyResult` gets a partial-frame count and share, and a video
with partial frames is never reported as a plain pass. The registry's `/v1/verify` follows.

### 19. Manifests survive the registry *(planned)*

- `framemark mirror sync` copies the manifest store (`v1/manifests/<tag>`), and mirror clients
  verify those manifests like any other. Today, looking up a stripped re-upload by its tag
  needs the registry itself, which undercuts the longevity commitments
  ([trust-registry.md](docs/trust-registry.md) §4.13).
- Videos signed by the registry's hosted signing publish their manifests too, so a re-encoded
  copy can be looked up.

## Next

### 14. Outside witnesses and mirrors *(planned)*

The code is built and the commitments are adopted (§4.13), but no outside party runs a witness
or mirror yet. The goal is three independent witness organisations on different hosting
providers, two mirrors synced at least hourly, and a quarterly archive snapshot. After all
three witnesses have cosigned for 30 days, the CLI and SDK default to `min_witnesses=2` with
the witness keys pinned. If you'd like to run a witness or a mirror, open an issue.

### 20. Browser extension: Chrome Web Store listing *(planned)*

An extension that verifies framemark videos on YouTube, TikTok and Instagram as people watch
them is built and works unpacked. Next is the Chrome Web Store listing. It can't verify
DRM-protected video, and phones need P9.

### 23. Flag unsigned uploads from creators who always sign *(proposed)*

An impersonation or deepfake is simply not signed, and an unsigned video shows neutral grey.
Proposed: a signed `signing_policy` record ("every video I publish on these accounts from this
date is signed"). A verifier that knows which channel hosts a video then shows "This channel
signs its uploads; this one isn't signed", or "Re-upload: signed by X, posted by Y". Open: how
to prove the channel link, and wording that doesn't accuse a creator over their own late
uploads.

### 24. Derivative works and vertical crops *(proposed)*

A centre-cropped 9:16 copy of a landscape video fails every frame today, and that's how most
landscape video is re-posted. Proposed:

- **Standard crops at signing time:** also sign hashes of the centre 9:16 and 1:1 crops (a
  format addition), reported as "vertical crop of <creator>'s video" in amber. Measure the cost
  and the false-match rate first.
- **Signed "derived from":** a re-publisher signs their edit with a reference to the source's
  tag and seal, and verifiers show "Clip of X's video, published by Y".

### 25. Key custody: hardware-backed keys and recovery *(proposed)*

A creator's key is a `.pem` file: one stolen file signs as them, one lost file locks them out.
Proposed: `framemark keygen` stores keys in the OS keychain (Secure Enclave, Windows CNG,
libsecret) by default; a recovery key registered at sign-up and kept offline; and per-device
keys under one identity. Signing from a keychain key must stay byte-compatible.

### 26. Registry availability and lookup privacy *(proposed)*

One registry serves every lookup. Proposed: serve manifests and checkpoints through static
mirrors or a CDN, so reads don't depend on the app server; k-anonymous manifest lookups (send
a tag prefix, filter locally), as the fingerprint index already does; and embed proof bundles
by default, so most checks need no lookup at all.

### 27. framemark as C2PA's durable binding *(proposed)*

C2PA Content Credentials are stripped at upload; framemark's marks survive. Proposed: register
framemark's in-picture tag and pHash as a C2PA soft-binding algorithm, so a C2PA validator can
recover the original Content Credentials from a stripped copy, and store the C2PA manifest next
to the framemark one.

### 29. Witnesses re-check identity proofs *(proposed)*

The log records the evidence for each domain proof, but only the registry checked it, and DNS
changes. DNS proofs already need two independent perspectives to agree, and new domains are
re-checked after a day. Proposed: witnesses run their own domain check for each new `register`
entry before cosigning, so a verifier that requires witnesses trusts a new identity only once
an independent party has seen the proof.

## Later

### 28. Post-quantum signatures: ML-DSA next to Ed25519 *(planned for 2027)*

Every framemark signature is Ed25519, which NIST IR 8547 deprecates after 2030 and disallows
after 2035. The plan: verifiers read hybrid signatures by mid-2027, and signing uses them by
default by the end of 2027.

- **Hybrid:** Ed25519 *and* ML-DSA-65 (FIPS 204) over the same bytes, both required. New
  format versions alongside the old ones (manifest, seal, registry record, checkpoint), per
  "formats are forever"; readers keep accepting Ed25519-only artifacts.
- **Keys:** an ML-DSA key added to an existing identity and signed by its Ed25519 key, so
  creators migrate without re-proving their identity.
- **The log:** the log key never changes, so the post-quantum log is either a new key that
  cosigns or a new log starting from a checkpoint of the old one. That's decided first.
- **Old videos:** the SHA-256 Merkle log isn't broken the way Ed25519 is. Re-witnessing the
  tree head with hybrid signatures before any cut-over keeps anchored videos provably older.
- **Open:** `cryptography` and WebCrypto support for ML-DSA; signature size (about 3.3 KB
  each, so larger segments or one hybrid signature over the chain); SLH-DSA for long-lived keys.

## Proposed from the threat-model review

From [docs/threat-model-adoption.md](docs/threat-model-adoption.md). None is decided.

- **P4. Abuse policy** *(policy decision)*: attester-signed, expiring `flag` records with
  notice, a response window and appeal; a probation label for new identities; registration
  rate limits. Open: whether framemark flags at all, and who may.
- **P5. Provenance claim** *(format decision)*: an optional signed `source` field (IPTC
  `digitalSourceType`: captured, edited, generated), shown as "creator's claim" unless the
  device attests it.
- **P7 phase 2. Crop-tolerant fingerprint**: "first signed by" lookups that survive crops,
  trims, overlays and mirroring (phase 1 is done).
- **P8 (a) and (b). Device provenance**: read C2PA records from capture devices ("Captured on
  <device>"), and a `device:` identity whose key is proved by Android Key Attestation or Apple
  App Attest ("captured on an attested device, publisher anonymous").
- **P9. Mobile verification**: a share-sheet app on iOS and Android that verifies a link or
  file on the device, reusing the browser extension's verifier core.

## Done

- **#1** `framemark sign` anchors by default when a registry is configured (`--no-anchor` opts
  out), and the default style is `dctmark`.
- **#2, #3** Hosted signing and the segment-manifest styles (`dctmark`, `edgestrip`, `phash`)
  are anchored too.
- **#4** A stale identity doesn't override a valid anchor: the video stays trusted as
  `anchored_identity_stale`. An anchor logged after the identity went stale doesn't count.
- **#5** A retired key is fully trusted only for seals anchored before it was retired;
  otherwise the result is a warning, `retired_unanchored`.
- **#8** `framemark-viewer` reads segment manifests.
- **#16** Face-sized central edits fail on format-3 manifests (interior tile hashes).
- **#21** Faster signing: matrix DCT, frame-parallel signing (`--workers`), a leaner embed,
  and `--preset` / `--encoder`. 1080p30 signs in about real time on an M3 Max. Still open:
  faster pHash and tile hashes, as exact reimplementations.
- **P1** "Signed by X", never "Verified". **P2** Lookalike-name warnings. **P3** Foreign
  framemark marks are reported. **P6** Letterbox and pillarbox bars are removed before
  verifying. **P7 phase 1** The "first signed by" index (§4.15). **P8b** Manifests served by
  video tag (§4.14) and signed tile hashes (format 3). **P8c** A C2PA record is written when
  signing.
- Proof bundles for offline verification (§4.6), registry longevity: witnesses, mirrors and
  their commitments (§4.13), and seal anchoring for long-term validity.
