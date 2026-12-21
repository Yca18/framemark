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

### 12. First release on PyPI *(done: 0.1.0, 2026-12-12)*

`pipx install framemark` installs it from [PyPI](https://pypi.org/project/framemark/).
Releases are tagged `v*` and published by the release workflow with trusted publishing
([docs/releasing.md](docs/releasing.md)).

## Next

### 14. Outside witnesses and mirrors *(planned)*

The code is built and the commitments are adopted (§4.13), but no outside party runs a witness
or mirror yet. The goal is three independent witness organizations on different hosting
providers, two mirrors synced at least hourly, and a quarterly archive snapshot. After all
three witnesses have cosigned for 30 days, the CLI and SDK default to `min_witnesses=2` with
the witness keys pinned. If you'd like to run a witness or a mirror, open an issue.

### 20. Browser extension: Chrome Web Store listing *(done: in the store since 2026-12-13)*

The extension checks framemark videos as people watch them, on any site the user turns it on
for: a badge on the player's edge, kept up to date while the video plays, and the verdict in
its toolbar popup. It's [in the Chrome Web Store](https://chromewebstore.google.com/detail/framemark/oidcgmdcclcmgnbkncjkbbdoanmliieg) since 2026-12-13, and its code is
in `extension/`. It can't verify DRM-protected video, and phones need P9.

### 23. Flag unsigned uploads from creators who always sign *(proposed)*

An impersonation or deepfake is simply not signed, and an unsigned video shows neutral gray.
Proposed: a signed `signing_policy` record ("every video I publish on these accounts from this
date is signed"). A verifier that knows which channel hosts a video then shows "This channel
signs its uploads; this one isn't signed", or "Re-upload: signed by X, posted by Y". Open: how
to prove the channel link, and wording that doesn't accuse a creator over their own late
uploads.

### 25. Key custody: hardware-backed keys and recovery *(proposed)*

A creator's key is a `.pem` file: one stolen file signs as them, one lost file locks them out.
Proposed: `framemark keygen` stores keys in the OS keychain (Secure Enclave, Windows CNG,
libsecret) by default; a recovery key registered at sign-up and kept offline; and per-device
keys under one identity. Signing from a keychain key must stay byte-compatible.

### 26. Registry availability and lookup privacy *(done)*

- **Lookup privacy** *(done)*: manifest, "first signed by" and frame index lookups send only as
  many digits of a bucket as the store size allows (everything while the registry is small),
  sized from the verifier's own verified copy of the log, and filter locally. The CLI, SDK and
  players check keys against that copy, so verifying a video doesn't name its creator
  (trust-registry §4.18). Proof bundles were already embedded by default.
- **Availability** *(done, 0.2.0)*: the CLI, SDK and browser extension fall back to a
  static mirror of the registry, published hourly to GitHub Pages at `mirror.framemark.io`,
  when the registry doesn't answer (trust-registry §4.18). Verifying keeps working through an
  outage; writes still need the registry. An uptime check watches the registry and the
  mirror's freshness. More than one registry server is still to come.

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

### 32. Catch small local edits: lip-sync and changed details *(proposed)*

Frame hashes have to tolerate re-encoding, so they also tolerate some small edits confined to
one part of the picture: a re-synced mouth, a changed number or caption. That's the heart of a
deepfake of a real, signed video, especially with new audio (#30). Proposed: finer checks where
edits matter most (faces and text, located at signing), and, once #30 signs audio, checking
mouth movement against the sound. Each must still pass a YouTube re-encode without false
alarms, measured on the example videos first. Open: the cost in manifest size and per-frame
CPU, which the browser extension has a tight budget for.

### 33. Identity beyond DNS: more identity authorities *(proposed)*

A proved domain says "controls bbc-news-live.com", not "is the BBC". Viewers read names, not
proofs, so lookalike domains can fool them, as with web certificates that only prove a domain.
Lookalike and confusable names are already flagged. Proposed: identity authorities beyond DNS,
each named in the verdict: organization verification (the legal entity, shown so people read
it), press and government credentials, platform accounts, and attested capture devices (P8).
Several independent authorities, each logged and witnessed (#29, #14), so no single operator
decides who is who. Open: the record format for an authority's attestation, and a verdict
line that shows which authority vouched, readable at a glance.

### 35. Say "doesn't match what X signed" *(proposed)*

A real tag copied onto another video finds the real manifest; the frames don't match, and the
verdict reads "Changed since signing" next to the real creator's name. That can read as "X
published an altered video". Proposed: every surface (CLI, players, extension) says the frames
don't match what X signed, and never implies X published this copy.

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

### 30. Audio: sign and check the soundtrack too *(proposed, later)*

framemark signs the picture only. A signed video whose soundtrack was replaced, with a cloned
voice dubbed over a real speech, a line cut out or words spliced in, still verifies: every
frame matches. "Real footage, fake voice" is a common and cheap manipulation, so this gap
matters more as framemark is used for speeches and news.

- **What to sign:** a perceptual audio fingerprint per segment (for example spectral-peak or
  band-energy hashes over short windows), alongside the frame hashes in the same manifest,
  so one seal covers both. It must survive what platforms do to audio: AAC or Opus
  re-encoding, resampling, loudness normalization, mono downmix.
- **What to check:** that the audio matches what was signed, and stays in sync with the
  frames (a shifted or swapped track is a change too). A mismatch would be its own verdict
  ("the picture matches; the sound was changed"), not folded into the picture's.
- **Where:** the CLI and SDK first (whole files); then the extension, reading the playing
  audio through Web Audio, which has its own limits (cross-origin media, muted tabs).
- **Open:** how robust audio fingerprints are against deliberate edits that keep them
  matching; music and background noise under speech; videos whose audio is legitimately
  replaced (translations, dubbing), which may want a derived record like #24; and the
  signing cost on long recordings.
- **Until then:** the verdict covers the picture, not the sound. The docs should say so
  wherever they list what framemark checks.
- **Design and first measurements:** `docs/design-30-audio.md`. A 33-bit hash per video frame
  (about 124 bytes a second) passed every honest re-encode and caught all 49 test edits with one
  threshold. Those include a 150 ms splice and Kennedy's "ask not" line with its two
  clauses swapped, which inverts its meaning in his own voice. It was measured on seven clips, two of them real recordings.
  YouTube's own audio streams of the signed Kennedy clip matched at 0.014 or less.

### 34. Excerpts and mixed signers *(proposed, later)*

A news excerpt or compilation holds stretches signed by different creators, or a fair excerpt
of one, and today it can read "changed" or "can't check". If fair excerpts read as tampering,
viewers learn to ignore warnings. Signed "derived from" (#24) is built: the clip's maker signs
it and names the source ranges. Left: one verdict for a video with several signers, and wording
that makes a fair excerpt read as one.

## Open objections

The objections a skeptical reviewer raises, and where we stand. None breaks the design: the
signatures and the trust model hold. Most are about what a signature means to a viewer and how
it reaches them, and they ease with adoption or better techniques. More are welcome as issues.

- **C2PA already exists, with the industry behind it.** framemark is meant to complement it:
  C2PA's Content Credentials are stripped when video is uploaded, and framemark's in-picture
  binding survives that (#27, P8).
- **Most people watch video in phone apps.** Checks run in desktop Chrome today. Showing them
  in the apps follows adoption, as HTTPS did in browsers; meanwhile P9, and signing by default
  in the tools that make video.
- **A forger just doesn't sign.** An unsigned video means little until people expect
  signatures from the sources they trust, like HTTP before HTTPS. Meanwhile #23 flags an
  unsigned upload from a creator who always signs.
- **Small local edits and new audio make the classic deepfake.** The verdict covers the picture
  today, not the sound (#30), and very small edits are the hardest to catch (#32).
- **Fair excerpts can read as tampering.** Signed "derived from" (#24) is built; one verdict for
  mixed signers is #34.
- **A domain is weak identity for viewers.** Lookalike domains fool people. Identity beyond DNS
  is #33.
- **One registry operator.** Every answer is checked on the client, so the operator can withhold
  but not forge. Independent witnesses and mirrors (#14) and more identity authorities (#33)
  spread the rest over time.
- **Smaller:** a stolen key signs fakes until it's revoked (#25); re-filming a screen loses the
  signature, which leaves the copy unsigned, never falsely signed; a copied tag needs the
  wording in #35.

## Proposed from the threat-model review

From [docs/threat-model-adoption.md](docs/threat-model-adoption.md). None is decided.

- **P4. Abuse policy** *(policy decision)*: attester-signed, expiring `flag` records with
  notice, a response window and appeal; a probation label for new identities; registration
  rate limits. Open: whether framemark flags at all, and who may.
- **P5. Provenance claim** *(format decision)*: an optional signed `source` field (IPTC
  `digitalSourceType`: captured, edited, generated), shown as "creator's claim" unless the
  device attests it.
- **P7, what's left after phase 2**: fingerprints for overlaid and mirrored copies, and crops far
  off center or zoomed. Phase 2, the position-free frame index, is done.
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
- **#17** Every trust path the coverage audit found untested has an abuse-case test: the domain
  proof checker's network path, dispute rulings and takeovers, resolver fallbacks, stream
  alignment, and the mirror and witness refusal paths (plus the registry server's own paths,
  tested in its repository).
- **#18** Partial (overlay) matches are reported everywhere: `VideoVerifier.verify_segment_video`
  and the registry's `/v1/verify/manifest` return `UNVERIFIED` with reason `partial_frames`, the
  number of partial frames and the median share of tiles matched, never a plain pass.
- **#19** `framemark mirror sync` copies the manifest store, so lookups by tag survive the
  registry, and videos from hosted signing publish their manifests.
- **#21** Faster signing: matrix DCT, frame-parallel signing (`--workers`), a leaner embed,
  and `--preset` / `--encoder`. 1080p30 signs in about real time on an M3 Max. Still open:
  faster pHash and tile hashes, as exact reimplementations.
- **#24** Vertical crops and derivative works. `framemark sign` writes manifest format 4 by
  default for landscape and square sources from 720p, which signs a center crop window per
  frame; a 9:16 or 1:1 crop verifies as "CROPPED" in amber, in the CLI, SDK, players and browser
  extension, and its manifest is found from its pixels through the registry's frame index when
  no tag survives (docs/verification-markers.md, "Vertical and square crops"). `framemark sign
  --derived-from SOURCE` signs a `framemark-derived/1` record, and verifiers show "Clip of X's
  video" as a neutral note, or amber when the frames don't match the claim (trust-registry
  §4.17). Still open: declaring a portrait crop of a landscape source as derived.
- **P7 phase 2** A position-free frame index (§4.15) finds trimmed copies, clips of longer
  videos re-signed by someone else, and centered crops.
- **P1** "Signed by X", never "Verified". **P2** Lookalike-name warnings. **P3** Foreign
  framemark marks are reported. **P6** Letterbox and pillarbox bars are removed before
  verifying. **P7 phase 1** The "first signed by" index (§4.15). **P8b** Manifests served by
  video tag (§4.14) and signed tile hashes (format 3). **P8c** A C2PA record is written when
  signing.
- Proof bundles for offline verification (§4.6), registry longevity: witnesses, mirrors and
  their commitments (§4.13), and seal anchoring for long-term validity.
