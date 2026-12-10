# Threat model and adoption: re-signing, bad actors, capture signing, mobile verification

framemark's main use is video on social media (TikTok, Instagram, YouTube, X). Those
platforms re-encode, resize and often crop every upload, and the goal is that a viewer can
check a video **on their own device**, without having to trust the platform. This document
answers four questions about that setting. Where a question could be tested, it was tested
with the real CLI, and the commands are below.

1. [Crop and re-sign](#1-crop-and-re-sign): what does a viewer see if someone removes the
   marker and signs the video with their own key?
2. [Bad actors with valid registrations](#2-bad-actors-with-valid-registrations): a real,
   registered creator signs a deepfake.
3. [Adoption by ordinary people filming events](#3-adoption-by-ordinary-people-filming-events)
4. [Verifying social-media video on a phone](#4-verifying-social-media-video-on-a-phone)

Design background: [trust-registry.md](trust-registry.md) (identities, the log, anchoring)
and [verification-markers.md](verification-markers.md) (the six marker styles). Proposed
follow-ups are tracked on the project's [roadmap](../ROADMAP.md). They are
**proposals**: none is decided, and the policy questions (especially penalties in §2) are
the owner's call.

*Update 2026-11-29: P1 ("Signed by", not "Verified") and P2 (lookalike warnings at verify
time) are implemented; the "current behaviour" below describes the code before them.*

## Summary

| # | Risk | Current behaviour (tested) | Recommended change | Effort |
|---|---|---|---|---|
| 1a | Someone strips the marker and re-signs a creator's video under their own registered name | Fully works. The copy shows `PASS` / `TRUSTED — signed by a1ice.test` in the CLI and a green **✓ Verified** in the player and viewer, with no hint of the original signer. Works for every style; the fragile per-frame ones (QR, pixelcode) sometimes need a retry | Say "Signed by X" and never "Verified" or "authentic". Make the signer's name and assurance level the headline | S |
| 1b | Re-signing under a lookalike name (`a1ice.test` for `alice.test`) | The registry knows they look alike (`framemark lookup` warns), but `framemark verify`, the player and the viewer **never show the warning** | Show `similar_creators` at verify time, with both names spelled out | S |
| 1c | A re-signed copy of a known signed video | Not flagged. A re-encoded re-sign still matches the original manifest's pHashes on 100 % of frames, so a "derived from" check is possible. Any crop (even 24 px) or rescale breaks the match (median 52–112 bits apart, threshold 12) | Phase 1 (done): an opt-in registry index of manifest fingerprints, used to show "first signed by X on <date>". Phase 2 (done): a position-free frame index that also catches a clip of a longer video. A cropped re-sign still isn't flagged. Honest re-publishers sign a "derived from" record (#24, done) | M (phase 1), L (phase 2) |
| 1d | The previous signer's in-picture marks after a re-sign | dctmark, edgestrip and QR are **overwritten** by the second signature: 0 frames still carry A's tag. Signing no longer draws a visible creator badge (it was removed in December 2026; it was never verified) | Detect a second, foreign tag and warn | S–M |
| 2 | A registered creator signs a deepfake | Can't be prevented. Nothing in the UI says the content is *true*, but "✓ Verified" invites that reading. There is no abuse flag, rate limit or probation | Policy (§2): wording, assurance levels shown first, provenance claims (captured / edited / generated), a public `flag` record with due process, rate limits, 30-day probation for new identities | S (wording) to L (flags) |
| 3 | Ordinary people filming events won't register | Signing needs a registered identity, a CLI or the hosted service, and ffmpeg. Unsigned video shows "No framemark signature" in grey, which is neutral | Read C2PA Content Credentials from capture devices (Pixel 10 photos, Sony cameras incl. video, Leica) as a second source of "captured on a device". Add anonymous device-attested keys (`device:` identities). Never label unsigned footage as fake | M (C2PA read), L (capture app) |
| 4a | Platform letterboxing or "fill" cropping | 1080-wide re-encodes pass 100 % (dctmark, edgestrip, phash). **Letterboxing into 9:16 fails 100 %** (the bars change every pHash). Removing the bars makes it pass 100 % again, and verifiers now do that themselves (P6, done). Centre-cropping to 9:16 failed 100 %; with manifest format 4 (the default from 720p) it verifies as "cropped" (amber) | ~~Detect and remove letterbox and pillarbox bars before verifying~~ (done, `framemark/bars.py`). ~~Sign the centre crop window~~ (done, #24, `docs/bench/crops.md`) | S / M–L |
| 4b | Verifying what's on a phone screen | A full-screen recording fails. Cropped back to the video rectangle it passes 150/150, even scaled to 360p. **With app UI drawn over the picture it fails 150/150** (the full-frame pHash moves 54 bits); 62–75 % of 4×4 tile hashes still match | Lead with a **share-sheet "verify this link"** app (needs manifests served by `video_tag`) and a browser extension. A screen-recording verifier is possible on Android (MediaProjection) and only as a user-started broadcast on iOS. Treat it as a later experiment | M (share sheet), L (screen) |

Effort: S = days, M = 1–3 weeks, L = more than a month or depends on others.

---

## 1. Crop and re-sign

### The attack

1. Alice (`alice.test`, registered) signs a video.
2. Mallory downloads it, crops or re-encodes the marker away, and signs it with her own
   key under her own registered identity. To make it worse, she registered a lookalike
   name, `a1ice.test`.
3. A viewer checks Mallory's copy.

The user's theory was that the viewer sees "signed by Mallory". That is right, and the
experiment shows how cleanly it works.

### Experiment

The experiment ran the whole attack for every style against a local development registry,
which accepts domain proofs without DNS (the registry server isn't in this repository).
[`scripts/probe_provenance.py`](../scripts/probe_provenance.py)
then looks for traces of Alice in Mallory's copy: tags carrying the `video_tag` of either
manifest, per-frame payloads, and how close each frame's 256-bit pHash is to the nearest
signed frame of each manifest.

Each step is plain CLI. For one style and attack:

```bash
framemark register alice.test -y --key keys/alice.test.pem
framemark register a1ice.test -y --key keys/a1ice.test.pem
framemark sign clip.mp4 -k keys/alice.test.pem --creator-id alice.test --style dctmark -o A.mp4 --no-anchor
# attacks; -map_metadata -1 drops the embedded manifest, as a platform re-upload does
ffmpeg -i A.mp4 -vf null                -map_metadata -1 -c:v libx264 -crf 23 -an attacked.mp4  # reenc
ffmpeg -i A.mp4 -vf crop=iw:ih-24:0:0   -map_metadata -1 -c:v libx264 -crf 23 -an attacked.mp4  # cropstrip
ffmpeg -i A.mp4 -vf "crop=682:384:0:0,scale=854:480" -map_metadata -1 -c:v libx264 -crf 23 -an attacked.mp4  # crop80
framemark sign attacked.mp4 -k keys/a1ice.test.pem --creator-id a1ice.test --style dctmark -o B.mp4 --no-anchor
framemark verify B.mp4                                    # no registry
framemark verify B.mp4 --registry $FRAMEMARK_REGISTRY_URL # registry
framemark verify B.mp4 -s A.segments.json                 # Mallory's copy against Alice's manifest
python scripts/probe_provenance.py B.mp4 -m A=A.segments.json -m B=B.segments.json
```

Clip: the first 150 frames of `samples/apollo11_one_small_step.mp4` (854×480, 30 fps).

### Results

Raw output: one row per style and attack. "A's manifest" means `framemark verify X -s
A.segments.json`. "Traces" come from `probe_provenance.py`. A = `alice.test`, B = `a1ice.test`.

| Style | Attack | Alice's original | Attacked copy vs Alice's manifest | Mallory's copy, no registry | Mallory's copy, registry | Mallory's copy vs **Alice's** manifest | Traces of Alice in Mallory's copy |
|---|---|---|---|---|---|---|---|
| dctmark | reenc | PASS, TRUSTED alice.test | PASS | PASS | **PASS, TRUSTED a1ice.test** | **PASS** | tags: B 150/150, A 0. pHash vs A: 100 % within threshold (median 2 bits) |
| dctmark | cropstrip | PASS, TRUSTED | FAIL | PASS | **PASS, TRUSTED a1ice.test** | FAIL | tags: B 150/150, A 0. pHash vs A: 0 % (median 52) |
| dctmark | crop80 | PASS, TRUSTED | FAIL | PASS | **PASS, TRUSTED a1ice.test** | FAIL | tags: B 150/150, A 0. pHash vs A: 0 % (median 110) |
| edgestrip | reenc | PASS, TRUSTED | PASS | PASS | **PASS, TRUSTED a1ice.test** | FAIL (`foreign_tag`: B's strip) | strip: B 150/150, A 0. pHash vs A: 100 % (median 2) |
| edgestrip | cropstrip | PASS, TRUSTED | FAIL | PASS | **PASS, TRUSTED a1ice.test** | FAIL | strip: B 150/150. pHash vs A: 0 % (median 52) |
| edgestrip | crop80 | PASS, TRUSTED | FAIL | PASS | **PASS, TRUSTED a1ice.test** | FAIL | strip: B 150/150. pHash vs A: 0 % (median 112) |
| phash | reenc | PASS, TRUSTED | PASS | PASS | **PASS, TRUSTED a1ice.test** | **PASS** | pHash vs A: 100 % (median 2) |
| phash | cropstrip | PASS, TRUSTED | FAIL | PASS | **PASS, TRUSTED a1ice.test** | FAIL | pHash vs A: 0 % (median 52) |
| phash | crop80 | PASS, TRUSTED | FAIL | PASS | **PASS, TRUSTED a1ice.test** | FAIL | pHash vs A: 0 % (median 110) |
| qr | reenc | PASS, TRUSTED | PASS (QR survives CRF 23) | PASS | **PASS, TRUSTED a1ice.test** | n/a | QR payloads: a1ice.test on all 152 frames; Alice's QR overwritten |
| qr | cropstrip | PASS, TRUSTED | FAIL (seal) | FAIL (1 of B's own QRs unreadable, chain break) | FAIL (same) | n/a | QR: a1ice.test 151, unreadable 1. No trace of Alice |
| qr | crop80 | PASS, TRUSTED | FAIL (seal) | PASS | **PASS, TRUSTED a1ice.test** | n/a | QR: a1ice.test on all 152 |
| pixelcode | reenc | PASS, TRUSTED | FAIL (re-encode breaks pixelcode) | FAIL (B's own pixelcode: 40 frames unreadable) | FAIL | n/a | payloads: a1ice.test 111, **alice.test 1**, none 40 |
| pixelcode | cropstrip | PASS, TRUSTED | FAIL | FAIL (1 unreadable) | FAIL | n/a | payloads: a1ice.test 151, none 1 |
| pixelcode | crop80 | PASS, TRUSTED | FAIL | PASS | **PASS, TRUSTED a1ice.test** | n/a | payloads: a1ice.test on all 152 |

Per-frame styles have 151/152 frames because they append a seal frame, and Mallory's
re-sign keeps Alice's seal frame as an ordinary frame. The few FAILs in Mallory's own
copies (qr cropstrip, pixelcode reenc and cropstrip) are robustness failures of *her own*
marks, not detection of Alice: one QR frame didn't read; pixelcode is fragile, as
`verification-markers.md` found. A careful attacker would retry or pick a robust style.
The only machine-readable trace of Alice in any copy was a single frame of the pixelcode
re-encode whose payload still decoded as `alice.test`.

What the table shows:

* **Every style can be re-signed, and the result verifies as Mallory's.** (QR and pixelcode sometimes failed on Mallory's *own* marks; see the note under the table.)
  Without a registry the CLI says `PASS` and "Key taken from manifest: a1ice.test". With the
  registry it says `TRUSTED — signed by a1ice.test; identity verified …`. The player and
  viewer show a green `✓ Verified` with `a1ice.test`. Nothing mentions Alice.
* **The lookalike name isn't flagged where it matters.** `framemark lookup a1ice.test`
  prints `! Similar-looking creators: alice.test`, but `framemark verify --registry` never
  asks for or shows `similar_creators`, and neither do the SDK, player or viewer.
* **Two signatures don't coexist in the picture.** Re-signing with the same style
  **overwrites** the first one:
  * edgestrip draws its strip in the same place.
  * dctmark uses a fixed chip layout (`_SEED` in `dctmark.py`) with full interference
    cancellation (`LAMBDA = 1`), so embedding B's tag erases A's projection exactly.
    The probe found Mallory's tag on 150/150 frames and Alice's on 0.
  * QR draws in the same corner.
  * Re-signing in a *different* style can leave the first mark in place. The verifier would
    not report it: `SegmentStreamVerifier` silently drops dctmark tags whose `video_tag`
    belongs to another video (`segments.py`, "segment tags are hints").
* **Mallory's re-encoded copy matches Alice's manifest.** `framemark verify B.mp4 -s
  A.segments.json` **passes** for dctmark and phash: every frame of B is within the pHash
  threshold of Alice's signed frame, a median of 2 bits apart. So given both manifests, a
  verifier *can* tell that B's pixels are Alice's video. edgestrip fails that check only
  because B's strip carries B's `video_tag` (`foreign_tag`); the pHashes still match
  (probe: 100 % within threshold).
* **Any crop breaks that link.** Removing just the bottom 24 px (5 %) moves the median
  nearest pHash distance to 52 bits. Cropping to 80 % and rescaling moves it to 110. The
  threshold is 12. The full-frame pHash isn't crop-tolerant, and nobody designed it to be.
* **There is no human-visible trace.** Earlier versions drew a moving creator-name badge
  into every frame; after a re-sign the two names sometimes showed. It was never verified,
  so it was removed (December 2026). A re-signed copy is caught by the foreign-tag check
  and the manifest fingerprint index instead, not by eye.

### What the system guarantees, and what the viewer sees

framemark guarantees **"the registered identity X published these exact frames"**. It
does not guarantee that X *made* them, that X was the first to publish them, or that they
are true. Re-signing is the same situation as a person re-uploading someone else's photo
with their own name on it. The signature is honest about who re-uploaded it.

Today the UI words it more strongly than that:

| Surface | What it shows for Mallory's copy |
|---|---|
| `framemark verify` | `PASS — all frames match the signed manifest.` then `TRUSTED — signed by a1ice.test; identity verified …` |
| `framemark-player` / `framemark-viewer` HUD (`hud.py`, `identity.describe_identity`) | `✓ Verified · a1ice.test · <registry verdict>`, in green. The old `domain_suspicion()` heuristic ("lookalike domain!" for digits mixed into a label) only runs on the legacy `.well-known` path, so registry mode doesn't show it |

"Verified" with a green tick reads as "this video is genuine". The facts are only "signed
by a1ice.test, who controls the domain a1ice.test".

### Mitigations

In order of value per effort:

1. **Wording: "Signed by X", never "Verified".** Change `hud.Status.text()` to
   `✓ Signed by <name> · <assurance level>`, and make the name the headline, with the
   assurance level spelled out ("domain a1ice.test" vs "Alice Smith · verified person").
   *Effort S.* This is the same recommendation as §2.
2. **Show lookalike warnings at verify time.** `RegistryResolver` already receives
   `similar_creators` with each lookup. Pass it into the verdict and HUD: `! a1ice.test
   looks like alice.test`. *Effort S.*
3. **Flag foreign marks instead of ignoring them.** If any frame carries a dctmark or
   edgestrip tag, or a decodable QR payload, that belongs to a *different* video, report
   it as `also carries another framemark signature` (amber), instead of dropping it as a
   hint. Make the badge path depend on the signer's key id, so a second badge never sits
   exactly on the first, and a viewer sees two names. Neither stops a careful attacker,
   who strips or overwrites everything, but both catch the lazy re-sign. *Effort S–M.*
4. **"First signed by" through a fingerprint index (proposed, opt-in).** When a manifest is
   anchored (§4.6 of the registry doc), the registry also stores a small fingerprint: a
   few dozen of the manifest's 256-bit pHashes, sampled from keyframes, plus the creator id
   and anchor time. A verifier can then ask "is any *earlier* anchored manifest a close
   match for these frames?" and show *"First signed by alice.test on 2026-11-02; this copy
   signed by a1ice.test"*. The experiment shows this works for re-encodes (100 % within
   threshold) and fails for any crop.
   * Privacy cost: the query reveals what is being watched. Use k-anonymous prefix queries,
     or a downloadable index for mirrors.
   * Abuse cost: anyone can anchor stolen footage first. "First signed" is evidence, not
     proof, which is why this stays a *notice* and disputes decide ownership.
   * *Effort M.* Phase 2 needs a **crop- and scale-tolerant video fingerprint**: pHash over
     a grid of overlapping tiles, keypoint descriptors, or Meta's
     [TMK+PDQF](https://github.com/facebook/ThreatExchange/tree/main/tmk). *Effort L,
     research.*
5. **Lean on C2PA ingredients for honest re-publishers.** A news desk that re-publishes
   Alice's clip can say so: C2PA's `ingredient` assertions name the source manifest
   (§3). That is for honest actors only. It doesn't stop Mallory.

---

## 2. Bad actors with valid registrations

**The limit.** A signature proves *who published* a video, never that it is true. A
registrant who controls `example.com` can sign a deepfake, and framemark will correctly
report "signed by example.com". Cryptography can't stop this. What can change is what the
signer risks, and how strongly the UI claims anything. The registry design already lists
"judging whether content is *true*" as a non-goal (`trust-registry.md` §2). The UI should
say the same thing.

| Lever | Stops a deepfake? | What it does |
|---|---|---|
| Signature + registry (today) | No | Makes the publisher accountable: they can't later deny it, and can't hide behind someone else's name |
| Assurance levels (`organization`, `person`, built) | No | Raises the cost of throwaway identities, and gives viewers a name with something to lose |
| Provenance claims: captured / edited / generated | No, the signer asserts them | Lets honest creators label AI output. A false "captured" claim becomes a signed, attributable lie, which is evidence |
| Device capture attestation (§3) | Partly | A key in a phone's secure hardware signed the pixels at capture. That doesn't stop someone filming a screen, but it raises the bar for "captured" |
| Public flags and revocation, with due process | No, after the fact | Lets the registry act on proven abuse, visibly and on the record |
| Rate limits and new-identity probation | No | Slows mass registration of throwaway identities and gives reviewers time |
| UI wording | No | Stops the product overclaiming. The cheapest lever, and the most important |

### How C2PA handles it

C2PA takes the same position. Content Credentials say who signed a claim and what the
signer asserts happened. They don't say the content is true. Its tools:

* **Actions** (`c2pa.created`, `c2pa.edited`, `c2pa.opened`, …) record what was done to
  the asset.
* **`digitalSourceType`** uses IPTC's vocabulary (`digitalCapture`,
  `trainedAlgorithmicMedia`, `compositeSynthetic`, `humanEdits`, …) to say whether
  pixels came from a camera or from a model.
* **Ingredients** record what an asset was made from.
* **The trust list** is how a validator decides which signing certificates to accept.
  Certificates carry one of two assurance levels from the conformance program [C2].

The spec says validators "SHOULD NOT provide value judgments" about provenance data:
validation checks binding and tamper-evidence only [C1].

framemark has none of these claims today. A manifest says only who signed and which frames.

### Recommended policy (proposed: the owner decides)

1. **Wording (do now).** The headline is **"Signed by <name>"**, followed by the assurance
   level, e.g. "Signed by Example News Ltd · verified organisation" or "Signed by
   @dallas on Twitch · account verified". Never "Verified", "Authentic", "Real" or
   "Genuine". A broken signature says "Changed since signing" or "Not signed by
   <name>", not "Fake". The player's "✗ Tampered / not from creator" is acceptable, though
   "Changed since signing" is more precise. The green "✓ Verified" is the one that must change. This is §1 mitigation 1 as well.
2. **Provenance claim in the manifest (small format change).** Add an optional, signed
   `source` field to `SegmentManifest` and `VideoSeal`:
   `captured` (camera original, possibly trimmed), `edited` (edited or composited),
   `generated` (AI-generated or heavily AI-edited), using the IPTC terms so a C2PA export
   maps one to one. The UI shows it next to the name: "Signed by X · says: AI-generated".
   It is a claim, and the UI says so. A `captured` claim that the creator's device
   attested (§3) is shown as such ("captured on an attested device"). Others are labelled
   "creator's claim".
3. **Assurance first.** Show `organization` / `person` attestations prominently and make
   `domain` / `account` visibly weaker ("controls a1ice.test"). Players with a trust policy
   (`trust-registry.md` §4.9) can choose to show a green tick only for attested identities.
4. **A `flag` record with due process (new record type).** An attester can append a
   public, signed `flag` against an identity: `{"type": "flag", "creator_id", "reason":
   "deceptive_synthetic_media" | "impersonation" | "coordinated_abuse", "evidence_url",
   "expires_at"}`. Verifiers that trust that attester show an amber notice: "Flagged by
   framemark on <date>: deceptive synthetic media (details)". Due process reuses the
   dispute machinery (`/admin/disputes`):
   * The identity is notified (alert contacts) and gets a response window, say 7 days,
     before a flag is published, except for an emergency, which needs two reviewers.
   * The creator can appeal, and the result is a public `unflag` record or a confirmed flag.
   * Flags expire unless renewed. Repeat confirmed flags escalate to `revoke` of the
     identity's keys with `reason: "abuse"`. Revocation stays rare and is always on the
     record.
   * Flags never alter old signatures. Anchored videos keep verifying as "signed by X",
     with the flag shown next to it.
   * Because the log is public, a careless attester is visible, and players can drop it
     from their trust policy (`trust-registry.md` §4.9).
5. **Rate limits and probation.** Per-IP and per-proof-method limits on `register`
   (e.g. 5 identities per IP per day, 1 per OAuth account). A **30-day probation** label
   for new identities: verifiers show "registered 3 days ago". It costs little, and it is
   exactly the signal a viewer needs when a brand-new account posts breaking news.
   Probation needs no new record, only `register`'s log time.
6. **What not to do.** Don't scan content for deepfakes at the registry. Detectors are
   unreliable, and it would make framemark a content moderator, which is a non-goal. Flags
   respond to reports and evidence, not to automated classification.

**What the registry needs:** a `flag` / `unflag` record type and state in `CreatorState`
(like attestations: attester-signed, expiring); the reviewer workflow (reuse disputes); an
optional `source` field in the manifest formats (version bump); `registered_at` exposed
to verifiers for probation; and rate limiting in the API (none exists today).


---

## 3. Adoption by ordinary people filming events

**The problem.** The person filming a protest or a flood on their phone is the source
that matters most, and the least likely to register a domain, install a CLI and run
ffmpeg. Capture-time signing only becomes normal if it happens **by default, in the
camera**, without anyone deciding to "use framemark".

### What exists already (industry)

| Who | What it signs | Notes |
|---|---|---|
| **Google Pixel 10** (2025) | Every Pixel Camera **photo** gets C2PA Content Credentials | C2PA conformance Assurance Level 2: Android Key Attestation proves a genuine device and app, keys in StrongBox on Titan M2, one certificate per image, CAs don't log IPs [G1]. **Photos only**; the announcement doesn't mention video |
| **Samsung Galaxy S25** (2025) | C2PA only on images **edited with Samsung's AI tools** | Unedited captures carry none [G2] (secondary source) |
| **Qualcomm + Truepic** | Snapdragon 8 Gen 3 (2023) can sign captures and AI images in the TEE | A platform capability; phone makers must turn it on [G3] (secondary source) |
| **Leica** M11-P (2023) | First camera with built-in Content Credentials | [G4] |
| **Sony** Camera Authenticity Solution | C2PA, **including MP4 video** since late 2025 (α1 II, α9 III, α7 IV/V, FX3, …), with 3D depth data against "photo of a screen" fakes | Paid licence, pro cameras; excludes 8K and high-bitrate modes [G5] |
| **Nikon** Z6III | C2PA, **suspended** in Sept 2025: an exploit let it sign a composite, and Nikon revoked every certificate. Many validators don't check revocation | A warning about trusting device keys without revocation checks [G6] (secondary source) |
| **Apple** | **No C2PA.** Its own "Apple Reference Image" (iPhone 18 Pro, announced 2026-09-09): an opt-in mode where the sensor signs pixels and Private Cloud Compute develops a reference image; viewing APIs in iOS 27 | Photos; not in China, and capture not in the EU at launch [G7] |

Platforms: YouTube shows "Captured with a camera" for unedited C2PA 2.1+ captures [P1];
TikTok reads Content Credentials to label AI content and is testing its own invisible
watermarks [P2]; Meta labels AI images from C2PA/IPTC signals and says markers can be
stripped [P3]; LinkedIn shows the CR icon on images and video [P4]. Whether each platform
keeps the manifest in the files it serves isn't documented; reports suggest most strip it.
C2PA's answer is **soft bindings**: a watermark or fingerprint that points back to a
stored manifest, retrievable through the Soft Binding Resolution API [C3, C4]. That is
the same idea as framemark's in-frame tag plus a registry, and a reason to interoperate.

### Options for framemark

| Option | What the viewer sees | Friction | Trust it carries | Depends on |
|---|---|---|---|---|
| **A. Read C2PA from capture devices** | "Captured on Sony α7 IV · Content Credentials" | None for the filmer | Device maker's certificate: this device's camera app produced these pixels | Phones and cameras that already ship it, and the file surviving with its manifest (it usually doesn't survive a platform upload, see §4) |
| **B. framemark capture app, device-attested key** | "Captured on an attested Android/iOS device · publisher anonymous" | Install one app | Key generated in secure hardware, app integrity attested (Android Key Attestation, Apple App Attest); no identity | framemark only. Needs a registry `device:` identity type |
| **C. Pseudonymous, low-friction registration** | "Signed by @river-otter-42 · new, unverified account" | Sign in once (passkey or email) | Only continuity: the same pseudonym signed earlier videos | framemark only. Already close: platform OAuth identities |
| **D. Upgrade later** | A device- or pseudonym-signed video can later be claimed: the filmer links the key to a domain or account, and old videos then show the name | Optional | Retroactive attribution, through the log | framemark only (`add_key` exists) |

Recommendations:

1. **Now: verify C2PA too (option A).** framemark's verifier should read a C2PA manifest
   when one is present, using the open-source `c2pa` libraries, and show it next to (or
   instead of) a framemark signature. Exporting framemark signatures as C2PA is already on
   the roadmap (`trust-registry.md` §4.8). Reading is the cheaper half, and it is what
   makes Pixel photos and Sony camera video count today.
2. **Next: a capture app with device-attested keys (option B).** Each install creates a key
   in the Secure Enclave / StrongBox, gets a hardware attestation (App Attest [A6], Android
   Key Attestation [D5]), and registers a
   `device:<key_id>` identity. The registry checks the attestation chain instead of a
   domain. Videos are signed at capture, segment by segment, as they are recorded, with
   `source: captured` (§2) and the attestation behind it.
   * **Privacy:** attestation certificates can identify the device model, and some include
     unique ids (Android exposes the app's package and signing digest; Play Integrity can
     re-identify a device across resets [D5, D6]). Strip them to what's needed (verified boot state, security level, app id)
     and use one key per install, or per video for maximum anonymity, at the cost of
     continuity.
   * **What it doesn't prove:** someone filming a screen showing a deepfake gets a valid
     "captured" signature. Device signing proves *a camera recorded this*, not *what it
     recorded*.
3. **Make pseudonyms first-class (option C).** A `pseudonym:` identity proved only by a
   passkey and a rate limit is enough for "the same person posted these 40 videos from the
   flood". Show "new, unverified" during probation (§2).
4. **Unsigned is neutral, always.** Almost all footage will be unsigned for years. The UI
   says "No signature" in grey, never "unverified" in red and never "fake". The player
   already does this (`hud.py`: `unsigned` → "No framemark signature", grey). Keep it, and
   put it in the design rules. A missing signature is the normal case, not evidence.

**Now vs later.** framemark alone can do: C2PA reading, the capture app, `device:` and
`pseudonym:` identities, neutral wording. It depends on the industry for: signing being
on by default in the stock camera (Google did this for Pixel 10 photos; Apple went its
own way with Apple Reference Image; nobody signs phone *video* by default yet), platforms keeping or reading Content
Credentials on upload, and C2PA video manifests surviving re-encoding (C2PA's answer is
soft bindings: watermarks and fingerprints that point back to a stored manifest).


---

## 4. Verifying social-media video on a phone

**The question.** Does verifying social-media video need a phone app that watches the
screen in the background and verifies whatever is playing? Short answer: **on iOS that
isn't possible as a background feature. On Android it is possible, but with a
consent prompt and a permanent indicator.** In both cases a share-sheet "verify this
video" flow does more, sooner, and with fewer permissions.

### What the operating systems allow

**iOS.** Apps are sandboxed and can't read other apps' screens. The one sanctioned path
is ReplayKit:

* A **Broadcast Upload Extension** (`RPBroadcastSampleHandler`) receives the screen's
  video frames as `CMSampleBuffer`s [A1].
* Only the **user** starts it: from Control Center's screen-recording button, or from an
  in-app `RPSystemBroadcastPickerView` button that opens the system picker [A2, A3].
* iOS shows a recording indicator for as long as it runs, and the user stops it there [A3].
* The extension is a separate process with a tight memory limit. Developers report about
  50 MB, though Apple doesn't document the figure [A4]. That rules out holding full-resolution
  frames. The experiment's 360p analysis path fits.
* FairPlay-protected video is blacked out in captures [A5]. Social feeds generally aren't
  DRM-protected (not checked app by app), but streaming apps are.
* There is no way to run this in the background without the user starting it, and none to
  start it automatically when a video plays.

**Android.** `MediaProjection` captures the screen [D1]:

* The user consents through a system dialog **for each session**. Since Android 14 a consent
  can't be reused, and the app needs a foreground service of type `mediaProjection` [D1, D2].
* Since Android 14 QPR2 the user can share a **single app** instead of the whole screen,
  which suits "verify what TikTok is showing" [D3].
* Since Android 15 QPR1 a prominent status-bar chip shows while projecting. Tapping it
  stops the projection, and so does locking the screen [D1].
* Windows with `FLAG_SECURE` (or views marked content-sensitive) are excluded [D4]. Apps
  can now detect they are being recorded (`addScreenRecordingCallback`) [D3], so a platform
  *could* react to a verifier.

So a "verify what's on screen" app is feasible on Android with consent and a visible
chip, and on iOS only as a user-started broadcast session. Neither is a silent background
service. Both need the video rectangle found on screen, and both have to cope with app UI
drawn over the picture.

### How platform processing affects each marker style

[`scripts/experiment_social_reencode.sh`](../scripts/experiment_social_reencode.sh) signs
a 720p clip (the Apollo sample's first 150 frames, scaled to 1280×720) with each style
through the real CLI, derives what a viewer's phone would hold, and runs `framemark
verify` on each. Segment styles are verified against the creator's sidecar manifest,
because every platform rendition drops the MP4 metadata (`-map_metadata -1`):

```bash
PYTHON=.venv/bin/python scripts/experiment_social_reencode.sh /tmp/social
# per rendition, e.g. TikTok-like letterbox:
ffmpeg -i as_signed.mp4 -vf "scale=1080:-2,pad=1080:1920:0:(oh-ih)/2:black" \
  -b:v 2500k -maxrate 2500k -bufsize 5000k -map_metadata -1 -an -c:v libx264 -preset fast -g 60 -bf 2 tiktok_letterbox.mp4
framemark verify tiktok_letterbox.mp4 -s as_signed.segments.json
```

| Rendition | What it simulates |
|---|---|
| `tiktok_letterbox` | Landscape video letterboxed into 1080×1920, 2.5 Mbit/s H.264 |
| `tiktok_unpad` | The same file with the black bars cropped off again, as a bar-aware verifier would do |
| `ig_landscape` | 1080 px wide, 2 Mbit/s |
| `reels_fill` | Centre-cropped to 9:16 ("fill screen") and scaled to 1080×1920 |
| `screencap` | The TikTok frame shown on a 1170×2532 phone screen with app chrome in the bars, screen-recorded at 6 Mbit/s |
| `screencap_overlay` | The same, with like/share buttons and a caption drawn **over the picture** |
| `screencap_crop` | `screencap` with the video rectangle cropped out (the verifier knows where the video is) |
| `screencap_overlay_crop` | `screencap_overlay` cropped the same way: UI still covers part of the picture |
| `screencap_small` | `screencap_crop` scaled to 360 px high, as a memory-limited capture extension would analyse it |

The bitrates are approximations. TikTok and Instagram don't publish their encoder
settings; Meta describes its Reels pipeline (a fast AVC encode on upload, better AVC, VP9 or AV1
encodes for popular videos) but not its bitrates [P5].

Frames that verify (out of 150), per style and rendition. Segment styles use the sidecar
manifest; QR uses its in-frame signatures (it has 151 frames, including the seal frame).

| Style | as signed | tiktok_letterbox | tiktok_unpad | ig_landscape | reels_fill | screencap | screencap_overlay | screencap_crop | screencap_overlay_crop | screencap_small |
|---|---|---|---|---|---|---|---|---|---|---|
| dctmark | **150** | 0 (no_match) | **150** | **150** | 0 (no_match) | 0 (no_match) | 0 (no_match) | **150** | 0 (no_match) | **150** |
| edgestrip | **150** | 0 (no_match) | **150** | **150** | 0 (no_match) | 0 (no_match) | 0 (no_match) | **150** | 0 (content_mismatch; tag read on 150) | **150** |
| phash | **150** | 0 (no_match) | **150** | **150** | 0 (no_match) | 0 (no_match) | 0 (no_match) | **150** | 0 (no_match) | **150** |
| qr | **150** | 0 (QR unreadable) | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |

What it shows:

* **Re-encoding and resizing are not the problem** for the segment styles. dctmark,
  edgestrip and phash verify 150/150 frames after every re-encode and downscale here,
  including the screen-recording path down to 360p. dctmark and edgestrip still read their
  in-frame tags (dctmark by segment tag on 144–150 frames, edgestrip by tag on all 150), so
  the exact frame order is still checked.
* **Geometry is the problem.** The manifest signs a pHash of the *whole* frame, so anything
  that adds or removes picture area changes every hash:
  * Letterboxing failed on 100 % of frames. Verifiers now detect and crop uniform bars
    first (P6, `framemark/bars.py`), as `tiktok_unpad` did by hand.
  * Centre-crop "fill" fails 100 % with these formats. Manifest format 4, now the default
    for landscape sources from 720p, also signs the centre crop window, and such a crop
    verifies as "cropped" in amber (#24; `scripts/bench_crops.py`). Exporting in 9:16 before
    signing still gives a full green result.
  * A screen recording fails as a whole, and passes once cropped to the video rectangle.
    So a screen verifier must first **find the video on screen**: the largest moving
    rectangle, which is a solvable but real computer-vision step.
* **Overlays on the picture:** they break the content check. With like/share buttons
  and a caption covering about 15 % of the picture (`screencap_overlay_crop`), every
  frame fails for every style: `no_match` for dctmark and phash, and `content_mismatch` for
  edgestrip, whose tag still read on 150/150 frames, so the verifier knew exactly which
  frame it was looking at. [`scripts/probe_tile_hash.py`](../scripts/probe_tile_hash.py)
  compares the full-frame hash with a 4×4 grid of 64-bit tile hashes on the same frames:

  | Rendition | Full pHash-256, median distance (threshold 12) | 4×4 tiles within 10 bits (median / worst frame) |
  |---|---|---|
  | `screencap_crop` | 2 | 100 % / 94 % |
  | `tiktok_unpad` | 0 | 100 % / 94 % |
  | `screencap_overlay_crop` | **54** | **75 % / 62 %** |

  So signing **tile hashes** in addition to the full-frame hash (e.g. "≥ 50 % of tiles
  match, and the in-frame tag says which frame") would let a verifier report "matches the
  signed video except where something is drawn over it". That is the honest result for
  an overlaid screen. The same tiles give partial tolerance to crops (§1). Not measured
  here: how often unrelated frames match that many tiles. That has to be benchmarked like
  `bench_hashes.py` before choosing a threshold.
* **QR and the other per-frame styles fail every platform rendition** (0 frames
  readable). They are tied to the signed file's pixel grid, as `verification-markers.md`
  already found. For social media, only the segment styles are viable, and dctmark (the
  default) is the right choice.
* **The manifest is the real dependency.** Every rendition loses the embedded manifest, so
  a phone verifier must get it from somewhere: a sidecar next to the video (rarely
  possible on social platforms), the creator's site, or a **registry lookup by the
  in-frame `video_tag`**. The registry doesn't serve manifests today: anchors store only
  the seal hash. Hosting signed manifests (or their fingerprints, §1 mitigation 4) is a
  prerequisite for any phone verifier. The 16-bit `video_tag` only narrows the search; the
  pHashes confirm the match.

### Portrait (9:16) phone video

The experiment above starts from landscape footage. Most phone video is shot and posted
upright, so [`scripts/experiment_portrait.sh`](../scripts/experiment_portrait.sh) signs a
**1080×1920, 30 fps, 10 s** clip (300 frames) with dctmark and edgestrip and puts it through
phone and platform renditions. The clip is a 540×960 window of NASA's public-domain Earth
footage scaled 2×, once clean and once with temporal grain added (`noise=alls=8:allf=t`) to
stand in for a phone sensor. Full table: [`bench/portrait-1080x1920-300f.md`](bench/portrait-1080x1920-300f.md).

Frames that verify (out of 300), and how each was matched to its manifest entry: by the
in-frame tag, or by pHash alone when the tag didn't read. Clean clip, then grainy clip.

| Rendition | dctmark: ok (tag / pHash) | edgestrip: ok (tag) |
|---|---|---|
| As signed | 300 (300 / 0); grain 300 (300 / 0) | 300 (300); grain 300 (300) |
| TikTok-like 1080×1920, 2 Mbit/s | 300 (288 / 12); grain 300 (251 / 49) | 300 (300); grain 300 (300) |
| Reels-like 1080×1920, 3 Mbit/s | 300 (300 / 0); grain 300 (275 / 25) | 300 (300); grain 300 (300) |
| 1080×1920 starved to 1 Mbit/s | 300 (107 / 193); grain 300 (31 / 269) | 300 (300); grain 300 (300) |
| HEVC (libx265) CRF 28 | 300 (300 / 0); grain 300 (300 / 0) | 300 (300); grain 300 (300) |
| 720×1280, 1.2 Mbit/s | 300 (273 / 27); grain 300 (230 / 70) | 300 (300); grain 300 (300) |
| 480×854, 700 kbit/s | 300 (248 / 52); grain 300 (160 / 140) | 300 (300); grain 300 (300) |
| 360×640, 400 kbit/s | 300 (87 / 213); grain 300 (43 / 257) | 300 (300); grain 300 (300) |
| 240×426, 250 kbit/s | 300 (42 / 258); grain 300 (51 / 249) | 300 (300); grain 300 (300) |
| Pillarboxed into a 1920×1080 player | 300 (300 / 0); grain 300 (300 / 0) | 300 (300); grain 300 (300) |

Picture cost, signed against unsigned before any re-encode: dctmark 39.3 dB PSNR (clean) and
36.7 dB (grain); edgestrip 44.4 dB and 38.7 dB above the strip, which is 21 px tall at 1920.
dctmark's tag counts move by up to about 20 frames between runs of the script (x264 makes
slightly different decisions run to run); the "ok" counts and edgestrip's don't move.

What it shows:

* **Portrait shape and small sizes are not a problem.** Every frame verified in every
  rendition, down to 240×426 at 250 kbit/s and through HEVC. Neither marker depends on the
  frame's shape: dctmark resamples to its fixed 512×288 grid (so a portrait frame is
  squeezed, and still reads), and edgestrip's strip scales with the frame height.
* **edgestrip is the reliable tag on phone video.** It read on all 300 frames everywhere,
  including the 21 px strip after scaling to 240p.
* **dctmark's tag fades at phone bitrates, and grain makes it worse.** The frames still
  verify, because the verifier falls back to aligning each frame by its pHash, which must
  still match the signed one. But that fallback is weaker at pinning exact frame order on
  slow footage, where neighbouring frames have near-identical pHashes. Creators who expect
  heavy platform compression and want the frame order checked should prefer `edgestrip`.
* **Not measured here:** real phone footage (the clip is an upscale with synthetic grain),
  HDR, variable frame rate, rotation metadata, and the platforms' real encoder settings,
  which they don't publish. Verdicts were exit 1 only because the throwaway signing key is
  unregistered; the frame checks all passed.

### Options for phones, and their trust trade-offs

| Option | How it works | Where verification happens | Trust trade-off | Verdict |
|---|---|---|---|---|
| **Share sheet / "verify this link"** | User taps Share → framemark in TikTok/Instagram, or pastes a link. The app gets the file (some apps share the file, otherwise it downloads it from the public URL) and verifies it | On the device | The download comes from the platform, but the check is local and the platform can't fake a signature, only withhold or alter the file (which shows as a failure) | **Do first.** Works on both OSes, no special permissions, full-quality frames |
| **Browser extension** | Reads the `<video>` element's frames on tiktok.com, instagram.com, youtube.com (canvas capture; blocked for DRM streams) | In the browser | Same as above, plus it can label every video in the feed automatically | Do second. Desktop first; mobile browsers mostly don't run extensions (Safari on iOS does) |
| **Screen-recording verifier** | Android: MediaProjection with a consent prompt and a status-bar indicator, plus finding the video rectangle on screen. iOS: only a broadcast upload extension the user starts from Control Center, inside a tight memory limit | On the device | The most independent of the platform (it checks exactly what is shown), but it needs heavy permissions, continuous capture, battery, and video-rectangle detection; on iOS it can't run in the background or start itself | **Experiment later.** Android prototype first |
| **Platform-side labels (C2PA)** | The platform verifies on upload and shows a label ("captured with a camera", "AI info") | On the platform's servers | The viewer must trust the platform, which is exactly what this project wants to avoid. It reaches every viewer, though | Encourage and interoperate: export C2PA so platforms *can* label framemark videos, but keep a client-side check available |
| **Player / SDK in publishers' own apps** | News apps embed `framemark.sdk` | On the device | Trust the publisher's app, which is the signer anyway | Already possible (SDK) |

**Recommendation:** a share-sheet app plus a browser extension, both verifying locally.
Both need the same two building blocks on the roadmap: letterbox removal (P6) and manifests served by
`video_tag` from the registry or mirrors (P8b). A background screen verifier isn't needed to
prove the concept, and on iOS it isn't possible as a background feature.


---

## Sources

Checked 2026-11-29. Items marked *(secondary)* aren't confirmed by a primary source.

**Apple**
- [A1] RPBroadcastSampleHandler — https://developer.apple.com/documentation/replaykit/rpbroadcastsamplehandler
- [A2] RPSystemBroadcastPickerView — https://developer.apple.com/documentation/replaykit/rpsystembroadcastpickerview
- [A3] Record the screen on your iPhone (Control Center, recording indicator) — https://support.apple.com/en-us/102653
- [A4] Broadcast extension memory limit, ~50 MB *(secondary: developer forum)* — https://developer.apple.com/forums/thread/651367
- [A5] FairPlay content blacked out in captures *(secondary: Apple DTS forum answer)* — https://developer.apple.com/forums/thread/63725
- [A6] App Attest / DeviceCheck — https://developer.apple.com/documentation/devicecheck/establishing-your-app-s-integrity

**Android**
- [D1] Media projection (per-session consent, status bar chip) — https://developer.android.com/media/grow/media-projection
- [D2] Android 14 behaviour changes (mediaProjection foreground service, no consent reuse) — https://developer.android.com/about/versions/14/behavior-changes-14
- [D3] Android 15 features (app screen sharing, screen recording detection) — https://developer.android.com/about/versions/15/features
- [D4] FLAG_SECURE — https://developer.android.com/reference/android/view/WindowManager.LayoutParams#FLAG_SECURE
- [D5] Key attestation — https://developer.android.com/privacy-and-security/security-key-attestation ; privacy fields — https://source.android.com/docs/security/features/keystore/attestation
- [D6] Play Integrity API — https://developer.android.com/google/play/integrity/overview

**C2PA**
- [C1] C2PA specification 2.2 (actions, `digitalSourceType`, ingredients, soft bindings; §1.2 no value judgements) — https://spec.c2pa.org/specifications/specifications/2.2/specs/C2PA_Specification.html (current version 2.5: https://spec.c2pa.org/specifications/specifications/2.5/index.html)
- [C2] Conformance program and trust list — https://opensource.contentauthenticity.org/docs/conformance/
- [C3] Soft Binding Resolution API — https://spec.c2pa.org/specifications/specifications/2.4/softbinding/Decoupled.html
- [C4] Durable Content Credentials — https://contentauthenticity.org/blog/durable-content-credentials

**Devices**
- [G1] Pixel 10 Content Credentials — https://blog.google/security/pixel-android-trusted-images-c2pa-content-credentials/
- [G2] Galaxy S25 *(secondary)* — https://techcrunch.com/2025/01/22/samsung-unpacked-samsungs-galaxy-s25-will-support-content-credentials-to-identify-ai-generated-images
- [G3] Truepic + Snapdragon *(vendor)* — https://www.truepic.com/blog/truepic-unveils-watershed-gen-ai-transparency-directly-on-devices-powered-by-snapdragon-mobile-platform
- [G4] Leica M11-P — https://contentauthenticity.org/blog/leica-launches-worlds-first-camera-with-content-credentials
- [G5] Sony Camera Authenticity Solution — https://authenticity.sony.net/camera/en-us/
- [G6] Nikon Z6III suspension *(secondary)* — https://petapixel.com/2025/09/05/nikon-suspends-c2pa-functionality-on-the-z6-iii-due-to-authentication-issue
- [G7] Apple iPhone 18 Pro / Apple Reference Image — https://www.apple.com/newsroom/2026/09/apple-debuts-iphone-18-pro-and-iphone-18-pro-max/

**Platforms**
- [P1] YouTube "Captured with a camera" — https://support.google.com/youtube/answer/15446725
- [P2] TikTok and Content Credentials — https://newsroom.tiktok.com/advancing-ai-transparency-and-literacy ; invisible watermarks — https://newsroom.tiktok.com/more-ways-to-spot-shape-and-understand-ai-generated-content?lang=en-GB
- [P3] Meta AI labels — https://about.fb.com/news/2024/02/labeling-ai-generated-images-on-facebook-instagram-and-threads/
- [P4] LinkedIn Content Credentials — https://www.linkedin.com/help/linkedin/answer/a6282984
- [P5] Meta Reels encoding pipeline (AVC first pass, AV1 later) — https://engineering.fb.com/2023/02/21/video-engineering/av1-codec-facebook-instagram-reels/
