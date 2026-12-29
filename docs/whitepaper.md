# framemark: video provenance that survives distribution

<!-- repo-only -->
> This file is the source of the white paper, published at https://registry.framemark.io/whitepaper (rendered from this file; the note you're reading isn't shown there). When a figure in `docs/verification-markers.md` or a status in roadmap changes, update this file in the same PR. Export a PDF to send it elsewhere.
<!-- /repo-only -->

White paper · November 2026, updated December 2026 · Sources checked 2026-11-29/30 and 2026-12-08. framemark's own figures come from its repository (`Yca18/framemark`); each one names the doc or script it comes from.

> **Disclosure: recent cryptography news and framemark's signatures (December 2026).** framemark signs with Ed25519, a 256-bit elliptic-curve signature that is rated at about 128-bit security today (section 6). Three developments this year bear on it:
>
> - **Quantum computers need fewer qubits than thought.** Google Quantum AI estimated in March 2026 that a 256-bit elliptic-curve key, the same size as Ed25519's, could be broken in a few minutes by a superconducting quantum computer with fewer than 500,000 physical qubits, about 20 times fewer than earlier estimates [R20]. That is a resource estimate: no machine of that size exists, and no elliptic-curve or RSA key in use has been broken.
> - **NIST has set an end date.** NIST IR 8547 (final, October 2026) deprecates quantum-vulnerable signatures, EdDSA (which includes Ed25519) as well as ECDSA and RSA, after 2030, and disallows them after 2035. The replacements are ML-DSA (FIPS 204) and SLH-DSA (FIPS 205) [R21, R19].
> - **AI-assisted cryptanalysis is producing results, and rumors.** The Cryptography Incident Review Group reported on 30 November 2026 that a new quantum algorithm reported by Anthropic, the AI company, attacks certain module-lattice problems. It "falls far short of compromising the current NIST standards", found no classical improvement, and does not concern RSA or elliptic curves [R22]. Separately, there are unpublished, unconfirmed reports of a classical algorithm that would weaken elliptic-curve keys; one widely shared version would cut a 256-bit key from about 128 to about 85 bits of security [R23]. Nothing has been published that we can evaluate, and nothing has changed for RSA.
>
> **What this means for framemark.** Nothing known today lets anyone forge an Ed25519 signature. If a large quantum computer is built, or a classical attack on elliptic curves is confirmed, Ed25519 signatures, including those on already-published videos and on registry records, could be forged from that point on. The hash-based parts (the SHA-256 Merkle log and anchors) are not threatened in the same way, so a manifest anchored and witnessed earlier would still show that it existed before then. framemark's signed formats carry version numbers, so a post-quantum signature can be added next to Ed25519 without making existing videos unverifiable. That work is planned for 2027, well ahead of NIST's 2030 deprecation date (section 11, roadmap #28). It is not built yet, and we will update this note as it progresses or if any of the reports above is confirmed.

## 1. Executive summary

People can no longer tell from the pixels whether a video is what it claims to be. In the Reuters Institute's 2025 Digital News Report, 58% of respondents said they worry about telling true from false news online [R13]. The industry's answer so far has two parts. One is metadata that records where a file came from: C2PA Content Credentials [R1]. The other is labels that platforms apply on their own servers [R9, R10, R11]. Both break in the same place. Social platforms re-encode, resize and crop every upload, which strips metadata and moves every pixel. The Content Authenticity Initiative itself says metadata can be removed deliberately or by accident [R2].

framemark signs video frame by frame with Ed25519. It stores the evidence in two forms that survive distribution: marks embedded in the picture, and signed perceptual hashes of each frame (the whole frame plus a 4×4 grid of tiles) and of the sound that goes with it. A public trust registry binds signing keys to domains and platform accounts. The registry is an append-only Merkle transparency log, like Certificate Transparency. Any viewer can check a downloaded or re-encoded copy on their own device, without trusting the platform that served it.

**Signing works like a signed software download.** A publisher signs with a private key that only they hold, and anyone checks the signature with the matching public key; the check fails if the content was changed. framemark does this in small pieces, and in a form that survives re-encoding. Every frame gets its own fingerprint, one signature covers the fingerprints of about a second of video, and each of these segments is chained to the one before, like a run of signed packets. So a check can say which part changed, not only that something did. Nothing is encrypted: a signed video plays like any other.

**Identity works like a website certificate.** The registry checks that a creator controls their domain, then records their key in a public log, as a certificate authority does with Certificate Transparency [R17]. Viewers check the log, not the domain. This differs from DKIM for email, where a mail server reads the key from the sender's own DNS with nobody in between. That is enough for a message checked once, on arrival. A video is checked for years, after keys have been rotated or revoked and domains sold, and often from a copy with no metadata left, so it needs a history of keys and a way to find the signature. The price is a registry that has to be trusted for one thing: checking domains honestly (limits 5 and 7 below).

framemark is open source (MIT) and open from the start. The signing tool, the verifier, the SDK and the browser extension are public code; the registry's records and log are public data, mirrored on separate hosting, and every client checks the registry's answers against that log itself. The operator can't sign as a creator or change what they signed.

The registry aims to be for media what Let's Encrypt is for the web: free, automated issuance, with every binding in a public log. Claiming a domain uses the same kind of proof as Let's Encrypt's ACME protocol [R24]: a DNS record or a file on the site. Today it is a starting point, one hosted service plus a static mirror, both run by the project, not yet the high availability a standard needs. Its server code is not public yet, because it holds abuse defenses, such as rate limits and lookalike-name detection, that are easier to get around once published; we would like to publish it once those are split out. Whatever code the server runs, every client checks its answers against the public log.

framemark is meant as a fully working starting point for an open standard for signed, verifiable video, picture and sound, to move the conversation forward. It is not meant to be the last word: if the community builds something better, or a standards body takes the format further, that is a good outcome.

In the repository's experiments, both recommended marks (`edgestrip`, the default, and `dctmark`) verify 100% of frames after H.264 re-encodes down to CRF 40, rescales to 480p and 360p, and YouTube-like renditions (`docs/verification-markers.md`). Letterboxed 9:16 copies also verify, because the verifier removes the bars first.

framemark is honest about its limits. A result says "Signed by X", never "true". It proves who published a video, not that the video is real. Re-signing and bad actors with valid identities are addressed with visible signals and due process, not with claims that cryptography cannot keep.

Status: the signing core, the registry, anchoring, proof bundles, the manifest store and a C2PA writer are built and running at registry.framemark.io. The Chrome extension checks the picture and sound of signed videos as they play, on YouTube and on any other site a viewer turns it on for. Platform sign-in is built but not switched on yet, so today only websites can claim an identity. Mobile verification apps, reading C2PA from capture devices, and device-attested capture keys are proposed (section 11).

## 2. The problem

**Synthetic and doctored video is cheap and convincing.** Regulators now treat it as a disclosure problem. Article 50 of the EU AI Act requires providers of systems that generate synthetic audio, images or video to mark the output in a machine-readable form. It also requires anyone who deploys a deepfake to disclose that the content was artificially generated or manipulated. The article applies from 2 August 2026 [R14].

**Detection is not a reliable defense.** Published research on AI-image detectors finds a fundamental trade-off: low-perturbation watermarks can be washed out by diffusion purification, stronger ones can be removed with a model-substitution attack, and watermarks can be spoofed onto real images so that those images are flagged as synthetic [R15]. Meta likewise says people can strip invisible markers, and that it cannot yet detect AI-generated video and audio at the same scale as images [R10].

**Provenance metadata does not survive distribution.** C2PA binds a manifest to a file with cryptographic hashes of the asset (a "hard binding") [R1]. Any re-encode changes those bytes. The Content Authenticity Initiative acknowledges that metadata can be removed, and that rebroadcasting, such as taking a screenshot, effectively removes it [R2]. framemark's own simulation of platform renditions found that every rendition dropped the MP4 metadata, so a verifier never had the embedded manifest to work from (`docs/threat-model-adoption.md` §4).

**Platform labels ask viewers to trust the platform.** YouTube shows "Captured with a camera" only when a creator opts in with C2PA 2.1+ capture tools and makes no edits. It notes that a missing label does not mean the content was modified [R9]. Labels are computed on the platform's servers, on the platform's terms, and they disappear when a clip is re-shared somewhere else.

## 3. What exists today

| Approach | What it gives | Where it stops |
|---|---|---|
| **C2PA / Content Credentials** [R1, R4, R5] | An open standard backed by a steering committee that includes Adobe, Google, Meta, Microsoft, OpenAI, Sony and TikTok. Signed manifests record origin, actions, ingredients and `digitalSourceType`. A conformance program defines two assurance levels and a trust list of certificate authorities | Hard bindings break on re-encode. The spec explicitly avoids value judgments about whether content is good or true [R1]. Recovery after stripping depends on soft bindings and manifest repositories that are still being deployed [R2, R3] |
| **Platform labels** (YouTube, Meta, TikTok) [R9, R10, R11] | Labels such as "Captured with a camera" and "AI info". TikTok reads Content Credentials to label AI content from other platforms [R11] | Computed server-side. They depend on metadata surviving upload and on each platform's policy, and they don't travel with a re-shared copy |
| **AI watermarking, e.g. SynthID** [R12] | Invisible watermarks in AI-generated images, video, audio and text, designed to survive cropping, filters, frame-rate changes and lossy compression. Detection covers Google and partner models [R12] | Marks only participating generators' output, so it says nothing about the rest. Research shows watermarks can be removed or spoofed [R15] |
| **Device capture attestation** [R6, R7, R8] | Pixel 10 adds Content Credentials to every Pixel Camera photo, at C2PA Assurance Level 2 [R6]. Sony signs stills and MP4 video in-camera on licensed pro bodies, with 3D depth data [R7]. Apple's iPhone 18 Pro adds an opt-in Reference mode in which the sensor signs pixels [R8] | Pixel's announcement covers photos. Sony's covers paid-license pro cameras, and excludes 8K and bitrates above 222 Mbps [R7]. Apple's mode is not C2PA [R8]. All of them still rely on metadata surviving distribution |

These approaches answer "where did this file come from?" while the file is intact. framemark answers "who published these frames?" after the platform has re-encoded them, and it lets the viewer check the answer.

## 4. How framemark works

<!-- repo-only -->
```mermaid
flowchart LR
  A[Creator signs video<br/>Ed25519 key] --> B[Marks in the picture<br/>+ signed frame hashes]
  A --> C[Seal anchored in the<br/>transparency log]
  A --> M[Manifest published<br/>by in-picture tag]
  B --> P[Platform re-encodes,<br/>resizes, letterboxes]
  P --> V[Viewer's own device]
  M --> V
  C --> V
  R[Trust registry:<br/>keys bound to domains<br/>and accounts] --> V
  V --> S["Signed by X" /<br/>Changed since signing /<br/>No signature]
```
<!-- /repo-only -->

1. **Signing.** `framemark sign` hashes every frame and signs a segment manifest with the creator's Ed25519 key. Each frame gets a 256-bit perceptual hash and, from manifest format 3, a 4×4 grid of 64-bit tile hashes. From format 5 (framemark 0.3.0), each frame's sound gets a 33-bit perceptual hash too: 32 bits, each saying whether the energy difference between two neighboring bands of the speech range (300–3400 Hz) grows or shrinks from one 128 ms window to the next, plus one bit for whether the frame is quiet (`docs/design-30-audio.md`). The manifest travels in the MP4, in a sidecar file, and in the registry's manifest store.
2. **Marks that survive re-encodes.** The default style, `edgestrip`, paints a thin coded strip along the bottom edge, 1/90 of the frame height (8 px at 720p, 21 px on a 1920-tall phone video), carrying a short video tag and the exact frame number. `dctmark` spreads a low-frequency pattern over the picture (PSNR about 37 dB), which shows as a visible texture and carries the video tag and the segment position. `phash` adds nothing to the picture and relies on the signed hashes alone. A verifier reads the tag, fetches the manifest by tag from the registry or a mirror, and compares each frame's hashes with the signed ones (`docs/verification-markers.md`). The choice is a trade between the picture and the mark (§7): `edgestrip` leaves the picture alone apart from a visible strip, which a player can hide once it has read it, `dctmark` leaves the frame clear of any graphic but adds a visible texture to all of it, and a `phash` copy carries no tag, so once a platform strips its metadata it can't be looked up. Cropping the bottom edge off breaks either tag, and covering the strip removes `edgestrip`'s; such a copy can't be looked up by its tag, so it shows no badge rather than a false one.
3. **The trust registry.** Creators bind keys to identities by proving a domain (DNS or `.well-known`) or by signing in to a platform account. Each event is a signed record in an append-only Merkle log with signed tree heads, inclusion and consistency proofs, mirrors, and support for outside witnesses (none run yet, section 5). The registry handles freshness checks, revocation, disputes, lookalike-name detection based on Unicode TR39 confusables, and a 72-hour time-lock on identity takeovers (`docs/trust-registry.md` §4).
4. **Anchoring.** When a registry is configured, signing anchors the video's seal hash in the log, much as RFC 3161 timestamping does. An anchored video keeps verifying after its key expires or is rotated. Signing also writes a proof bundle, kept next to the video and inside the MP4, so verification works offline (§4.6).
5. **Verifying on the viewer's device.** The CLI, the SDK, the desktop player and the viewer all verify locally. The platform can withhold or alter a file, but it cannot forge a signature, and alterations show up as failures. Results read "Signed by example.org", an amber "except where something is drawn over it" for overlays, "Changed since signing" for edits, "Sound changed since signing" when the picture matches but the soundtrack doesn't, and a gray "No signature" for unsigned footage. Unsigned footage is never labeled fake.

## 5. Security model and honest limits

**It proves authorship, not truth.** framemark guarantees that the registered identity X published these exact frames. It does not guarantee that X made them, that X published them first, or that they are true. The registry design lists judging truth as a non-goal (`docs/trust-registry.md` §2). C2PA takes the same position [R1].

**Re-signing.** Anyone can strip or overwrite marks and sign a copy under their own name. The repository tested this for every marker style (`docs/threat-model-adoption.md`, and `tests/test_foreign_marks.py` in memory). Mitigations that are built today:

- The wording is "Signed by X", never "Verified", so a re-signed copy honestly names its re-signer.
- The verifier warns about lookalike names at verify time (for example, `a1ice.test` against `alice.test`), using UTS #39 confusables.
- The verifier reports a second, foreign framemark mark in the picture, and each signer's badge follows a key-dependent path, so two badges never sit on top of each other.
- A "First signed by" index of anchored manifests flags a re-encoded re-sign of an earlier video. It is queried with k-anonymous prefixes for privacy. A position-free frame index also catches a clip cut from a longer video and re-signed (P7 phase 2).
- An honest re-publisher can sign a "derived from" record instead, naming the source video; viewers then see "Clip of X's video" next to the re-publisher's name, or amber if the frames don't match the claim (#24).

The open limit: a cropped, mirrored or heavily overlaid re-sign still defeats the "first signed by" match. A 24-pixel crop moved the median hash distance from 2 bits to 52, against a threshold of 12.

**Bad actors with valid identities.** A registered creator can sign a deepfake, and framemark will correctly report who signed it. What cryptography adds is accountability: the signer cannot later deny it. Proposed, not yet built: signed provenance claims (captured, edited or generated, using IPTC terms that map to C2PA), public `flag` records with due process, rate limits, and a 30-day probation label for new identities (roadmap P4, P5). These are policy decisions still open to the owner.

**Edits inside the frame.** Format-3 manifests require the central tiles to match even when the whole-frame hash passes. That catches face-sized swaps (section 7). Below 240 rows, frames get the whole-frame check only.

**Adoption by ordinary people.** The person filming a protest on a phone is the least likely to register a domain and run a CLI. framemark's answers are a hosted signing service (built), platform sign-in identities (built, not switched on yet), and, planned, pseudonymous and device-attested `device:` identities plus reading C2PA from capture devices (roadmap P8). Unsigned video will be the normal case for years, so the interface treats it as neutral.

### What a viewer is told about each claim

"Signed by example.org" rests on several checks, made by different parties. A viewer should be able to tell which ones their own computer made and which ones they take on trust, much as a browser's certificate view says who vouches for a website. From version 0.4.0 of the Chrome extension, a click on the badge opens a panel with one row for each claim, and the extension's own popup has the same rows in more detail:

| Claim | Who checks it | What the viewer is told |
|---|---|---|
| **Content.** The picture and the sound are the ones that were signed | The viewer's own computer, against the signed fingerprints | Whether each matches, and how much of the video has been compared so far |
| **Identity.** The signer controls example.org, or the platform account | framemark's registry, once at registration and again at each re-check. The viewer relies on framemark for this | That framemark checked it, how (a DNS record, a file on the website or a platform sign-in) and when, and that the extension doesn't repeat the check |
| **Public record.** The signer's key, and normally the video, are entries in the registry's append-only log | The viewer's own computer, on its own copy of the log. It accepts only a copy that matches the head signed with the log's pinned key, and refuses an update that changes earlier entries | That its copy was checked, and when the video was added |
| **Independent witnesses.** Someone outside framemark confirms the log | Nobody yet | "Not available yet", as a neutral fact, not a warning |

A check that didn't happen is listed as "Not checked" or "Couldn't check", with the reason, never left out.

**What a witness would prove, and what it wouldn't.** A basic witness, the kind that is built and planned first (#14), signs the head of the log after checking that the log only grew. Once verifiers require enough of their signatures, framemark couldn't rewrite its history, or show different people different logs, without being caught. It would not show that framemark's identity check was right: a false entry for a domain can sit in a log that was never rewritten. That takes witnesses that repeat the domain check themselves (#29, proposed).

**The panel can be faked, the popup can't.** A web page controls everything drawn inside it, so a dishonest page could draw its own badge and panel. It can't draw the extension's popup or its toolbar icon. The panel says so, and its button opens the popup.

### What framemark can and cannot do today

**It can:**

- Show which registered identity published a video, and that its frames are the ones signed, after the re-encoding, resizing, letterboxing and caption overlays social platforms apply (section 7).
- Let anyone check that on their own device, against a public append-only log with a pinned key, without trusting the platform that served the video.
- Keep a video verifiable after its signing key expires, is rotated or is revoked, when the video was anchored while the key was valid.
- Show that the sound is the one signed with the picture, after AAC or Opus re-encoding: a replaced, dubbed or spliced soundtrack fails, as does one shifted against the picture, or sound added to a video signed silent (from framemark 0.3.0; section 7).
- Report honestly: "Signed by X", amber for partial matches, red for edits, never "authentic".

**It cannot, yet.** These are known gaps in the current design, not edge cases. Each names the work that addresses it, all proposed and none built (on the project [roadmap](https://github.com/Yca18/framemark/blob/main/ROADMAP.md)).

1. **An unsigned video proves nothing.** An impersonation or deepfake of a creator is simply not signed, and an unsigned video is shown as neutral. framemark protects a creator only when viewers expect that creator's videos to be signed and notice when one isn't. Proposed: a signed "this channel signs all its uploads" policy, so a verifier can flag an unsigned upload on that channel, or a copy signed by someone other than the channel's owner (#23).
2. **Edited video verifies only in part.** Trims, overlays and vertical or square center crops (the usual way landscape video is re-posted to TikTok or Reels) are handled: a crop of a video signed at 720p or more shows amber "cropped", and can be found from its pixels with no tag left (#24). Crops well off center or zoomed, mirrored copies, split screens and picture-in-picture still fail. Clips, reactions and compilations verify as their re-publisher's own work, and name their source only if the re-publisher signs a "derived from" record.
3. **Verification doesn't happen where most people watch.** Most social video is watched in phone apps, which a third party can't inspect. The browser extension covers desktop browsers, and not DRM-protected players. Until a platform or operating system verifies, checking is something a viewer has to choose to do (P9, #20).
4. **It shows who published, not who captured.** Signing happens after editing, on the creator's computer. Nothing ties the pixels to a camera or a moment of capture. Proposed: reading C2PA records from capture devices, and device-attested keys (P8).
5. **An identity is only as strong as its proof and its key.** A domain proof shows control of the domain's DNS, not who a person or organization is. The registry makes a brief or partial takeover harder to use: a DNS proof counts only when the domain's own nameservers and public resolvers agree, a new identity is labeled "new" until the registry re-checks it about a day later, and a subdomain of a registered domain is labeled as a separate identity and reported to that domain's owner. Still, the proof is checked by the registry alone, and nobody else can repeat it afterwards: a dishonest or compromised registry could log a false key for a domain, and clients would accept it. From version 0.4.0, the Chrome extension tells viewers that they rely on framemark for this. The public log makes that possible to find, but someone has to be looking. Proposed: outside witnesses that check the domain themselves (#29). A creator's signing key is a file. Someone who steals it, and its passphrase if it has one, can sign as them until it is revoked. A creator who loses it can't sign until a fresh domain proof puts a new key in its place, after a 72-hour wait (section 6). Proposed: keys held in the operating system's keychain or hardware, a recovery key, and a key per device (#25).
6. **The sound check is new and coarse.** It looks at about 200 ms at a time: replaced, cut or dubbed words fail, but turning one word up or down passes, and how well the hash resists edits designed to keep it matching hasn't been studied yet. The CLI doesn't check the sound of cropped or overlaid copies yet, and videos signed before framemark 0.3.0 carry no sound hashes, so their soundtrack could have been replaced. Proposed: finer checks where edits matter most, such as mouth movement against the sound (#32).
7. **The registry is one operator for now.** A single service holds the log. A static mirror on separate hosting keeps checks working when it is down, but the same project runs both, and registering or anchoring still needs the service. A lookup sends only part of a video's tag and gets back every match, so the operator doesn't learn which video is being checked (#26). Planned: outside witnesses and mirrors (#14).

## 6. Cryptography and security level

framemark uses only standard, widely reviewed primitives, through the Python `cryptography` library (OpenSSL) and, in the browser, WebCrypto. It has no home-made cryptography. Verifiers fail closed: an unreadable mark, a bad signature, an unverifiable log proof or an unchecked key is reported as a failure or as unverified, never as a pass.

| What it protects | Method | Security level |
|---|---|---|
| Video signatures: each segment of 30 frames, and a seal over the frame count and the last segment | Ed25519 (RFC 8032) [R16] | About 128-bit, comparable to 3072-bit RSA [R18] |
| Registry records: key bindings, revocations, delegations, disputes | Ed25519 over canonical JSON, prefixed with the context string `framemark-registry-record-v1` | About 128-bit |
| The transparency log | SHA-256 Merkle tree with RFC 6962 leaf and node prefixes [R17]; tree heads signed with the log's Ed25519 key, which every client pins; witness cosignatures in Ed25519 | 128-bit collision resistance; about 128-bit signatures |
| Order of segments in a video | Each segment signs the first 16 bytes of SHA-256 of the previous segment's signature, so segments can't be dropped, reordered or spliced from another video | 128-bit second-preimage resistance, inside signed data |
| Anchors and key IDs | SHA-256, with a distinct domain prefix for each kind of input so that two kinds can never hash the same bytes | 128-bit collision resistance |
| Creator private keys | PKCS#8 PEM files, encrypted with a passphrase by default (PBKDF2-HMAC-SHA256 with 600,000 rounds, AES-256-CBC). The `/claim` page creates keys in the browser with WebCrypto, so the server never receives them | Rests on the creator's device and passphrase |

**What is not cryptographic, by design.** Two parts of the system have to survive re-encoding, and nothing that survives re-encoding can be an exact hash:

- **The tag in the picture is a hint, not proof.** It holds 64 bits: a version, a 16-bit video tag (the first 2 bytes of SHA-256 of the creator and video IDs), a 24-bit frame number and a CRC-16. It isn't signed, and anyone can copy or forge it. It only tells the verifier which signed manifest entry to compare the frame with. 16 bits means unrelated videos share tags, so the frame hashes decide the match.
- **Frame hashes are perceptual.** Each frame's 256-bit pHash and its 4×4 grid of 64-bit tile hashes are signed with Ed25519, but they match within a distance (12 bits for the whole frame) so that a re-encoded frame still matches. So the signature is as strong as Ed25519, but the link between the signed hash and the pixels shown is a similarity test. It shows the frames look like the signed ones, which is what a re-encode leaves intact. An attacker able to craft images could in principle make a different picture with a matching hash. The tile hashes, the central-tile check and the signed frame order narrow what such a picture can be (section 7, `docs/verification-markers.md`).

**The life of a signing key.** A creator makes a key on their own computer, protected by a passphrase, and registers its public half by proving their domain. Only the public half is sent to the registry. To replace a key, the old and new keys both sign the change, and videos anchored under the old key keep verifying. A stolen key is revoked, with the time it was taken if that is known: videos anchored before that time (or before the revocation, if no time is given) keep verifying, and everything else it signed stops. If a key is lost, a fresh domain proof replaces it after a 72-hour wait, during which a current key can block the change (`docs/trust-registry.md` §4).

**Keys held by the service.** For hosted signing, the server makes one Ed25519 key per delegation and keeps it in its database. The creator authorizes that key with a signed `delegate` record, and verifiers show the result as "`<operator>` for `<creator>`". Anyone who can read that database can sign as that delegation until it expires, reaches its video limit or is revoked (`docs/trust-registry.md` §4.2). The registry's log key never changes: every client pins it, and a new key would mean a new log.

**Trust in the registry is checked, not assumed.** A client verifies inclusion and consistency proofs against the pinned log key, so the operator can't rewrite history a client has already seen without the proofs failing. Showing different clients different logs is what outside witnesses would catch; the software for them is built, but none run yet (section 5). Identity proofs must be fresh: a domain binding that hasn't been re-checked within 30 days isn't trusted. A revoked key stops verifying new videos, while videos anchored before the revocation, or before the theft if the revocation gives its time, keep verifying. Taking over an identity waits 72 hours, so its owner can contest it.

**Quantum computers.** Ed25519, like all elliptic-curve signatures in wide use today, would not resist a large quantum computer. Every signed format carries a version, so a post-quantum signature such as ML-DSA (FIPS 204) [R19] can be added next to Ed25519 without making existing videos unverifiable. NIST deprecates EdDSA after 2030 and disallows it after 2035 [R21]. Adding ML-DSA alongside Ed25519 is planned for 2027 (section 11); the disclosure at the top of this paper summarizes the current news.

## 7. Measured robustness

All figures come from the repository's benchmarks on the public-domain Apollo 11 sample. Each row names its source.

| Condition | dctmark | edgestrip | phash | Source |
|---|---|---|---|---|
| H.264 CRF 28 / 35 / 40 re-encode of a 720p master | 100% / 100% / 100% | 100% / 100% / 100% | 100% / 100% / 100% | `scripts/bench_markers.py`, `docs/verification-markers.md` |
| Downscale to 480p / 360p | 100% / 100% | 100% / 100% | 100% / 100% | same |
| YouTube-like 720p / 360p renditions | 100% / 100% | 100% / 100% | 100% / 100% | same |
| Instagram-like 1080-wide, 2 Mbit/s | 150/150 frames | 150/150 | 150/150 | `scripts/experiment_social_reencode.sh`, `docs/threat-model-adoption.md` §4 |
| Screen recording cropped to the video, scaled to 360p | 150/150 | 150/150 | 150/150 | same |
| TikTok-like 9:16 letterbox | 0/150 before bar removal; 150/150 with bars removed. Bar removal is now built into the verifier | same | same | same; `framemark/bars.py` |
| Center-crop "fill" to 9:16 | 0/150 with format 3. Format 4 (the default from 720p) signs the crop window: 100% of frames at 1080×1920, 720×1280 and 360×640 verify as "cropped" (amber), and 100% at up to 3% off center | same | same | `scripts/bench_crops.py`, `docs/bench/crops.md` (4 clips × 300 frames) |
| Portrait 1080×1920 phone clip: TikTok-like 2 Mbit/s, HEVC CRF 28, 360×640 and 240×426 | 300/300 in each (tag read on 14–100% of frames; the rest aligned by pHash) | 300/300, tag on every frame | not run | `scripts/experiment_portrait.sh`, `docs/threat-model-adoption.md` §4 |

**Sound** (`scripts/bench_audio.py`, `docs/design-30-audio.md` §3 and §5): on seven clips (two public-domain recordings, synthetic voices, speech over noise, a sung voice), all 70 honest copies match: AAC, HE-AAC, Opus and MP3 down to 32 kbit/s, a 6 dB gain change, loudness normalization and AAC → Opus → AAC (the worst scores 0.21 against a threshold of 0.29). YouTube's own three audio streams of a signed Kennedy clip match at 0.000–0.014. Every edit tested is caught, except a one-word level change: words swapped, replaced, inserted or removed, a dubbed voice, sound shifted against the picture, and a 400 ms mute (amber "muted").

The frame-embedded styles (`qr`, `chromawave`, `pixelcode`) fail most platform renditions, so social video uses the segment styles, with `edgestrip` as the default.

**Overlays and edits** (`scripts/bench_tile_hashes.py`, `scripts/bench_interior_tiles.py`):

- With app buttons and a caption drawn over about 15% of the picture, the whole-frame hash moves a median of 54 bits and fails. 62–75% of tile hashes still match, and format 3 reports these frames as amber PARTIAL instead of red.
- Captions, button columns and top bars pass as PARTIAL on 99.7–100% of frames. Central 30% and 20% swaps pass on 0%.
- Interior-tile check (built 2026-11-30): face-sized 20% central swaps went from 84–89% of frames passing to 0–1%. Honest renditions were unchanged on both macOS and Linux x86 encoders.
- Hash collisions: 34.3% of frames from the same video more than 2 seconds apart fall within the 256-bit threshold, against 99.7% with the older 64-bit hash. That is why frame order comes from the in-picture tag and continuity, not from the hash alone.

Cost: verification takes 15 ms per frame for `dctmark` and 1.3–2.6 ms for `phash` and `edgestrip`, on the benchmark machine (`docs/verification-markers.md`).

**Picture quality.** Each style changes the picture differently. On the Apollo benchmark, `dctmark`'s mark measures 37.4 dB PSNR (SSIM 0.946). It shows as a visible texture, strongest on smooth and dark areas and weakest where the picture has fine detail. `edgestrip` covers 1.1% of the frame along the bottom edge and leaves the rest untouched. `phash` changes nothing (`docs/verification-markers.md`, Results). On a 720p60 example clip (NASA SVS 5570, Earth), the signed file measured against the unsigned one gave about 36 dB for `dctmark` and about 40 dB above the strip for `edgestrip`, where the only change is one H.264 encode. That is why `edgestrip` is the default; `dctmark` is for creators who don't want a strip on the picture. The browser extension reads both tags.

**Signing speed.** How long it takes to sign one second of video with `dctmark`, the slower of the two recommended styles (`framemark sign --style dctmark`, x264 `medium`, 8 parallel workers), end to end: decode, mark, hash, encode, manifest. Measured with `scripts/bench_sign.py` on 300 frames of the Apollo sample, scaled to each height, best of 3 runs (`docs/bench/sign-300f-2026-12.md`). Machine: a 2023 laptop with an Apple M3 Max (16-core CPU) and 64 GB of RAM, running macOS and Python 3.13. Other work was running during the benchmark, so these are conservative.

| Resolution | Per frame | 1 s at 30 fps | 1 s at 60 fps | Speed at 30 fps |
|---|---|---|---|---|
| 480p | 9.6 ms | 0.29 s | 0.58 s | 3.5× real time |
| 720p | 16.2 ms | 0.49 s | 0.97 s | 2.1× real time |
| 1080p | 28.7 ms | 0.86 s | 1.72 s | 1.2× real time |
| 4K (2160p) | 106.3 ms | 3.19 s | 6.38 s | 0.31× real time |

Every signed output verified on all frames and was byte-identical across runs. The 60 fps column is derived from the per-frame cost (twice the frames per second), not measured separately. A one-minute 1080p30 video signs in under a minute on this machine. A one-minute 4K video takes about three minutes. `edgestrip`, the default, signs faster because its mark costs about 0.5 ms per frame against 45 ms for `dctmark`'s, at 1080p. Measured back to back on the same machine, it signed 1.5–2.6× faster than `dctmark` and reached 3× real time at 480p and 720p (`docs/verification-markers.md`, "By style"). Signing runs on the creator's own computer, so slower machines take proportionally longer. Hosted signing moves that cost to the server.

## 8. Interoperability with C2PA

framemark complements C2PA. It does not compete with it.

- **Built:** with the `framemark[c2pa]` extra, `framemark sign` also embeds a C2PA manifest. The manifest names the creator as author, records `c2pa.opened` and `c2pa.edited`, and adds an `org.framemark.manifest` assertion that carries the seal hash, video tag and registry. It is signed with the creator's key, and `verify` reports it. C2PA tools show the signer as untrusted until a certificate from the C2PA trust list is used [R4].
- **Same idea as soft bindings:** C2PA's answer to stripped metadata is a watermark or fingerprint that points back to a stored manifest, retrieved through the Soft Binding Resolution API [R2, R3]. framemark's in-picture tag plus its manifest store is a working instance of that pattern. Registering `dctmark` as a soft-binding algorithm, and serving the Soft Binding API, are natural next steps (not yet on the roadmap).
- **Planned:** reading C2PA Content Credentials from capture devices such as Pixel and Sony, and showing them alongside framemark signatures (roadmap P8a).

## 9. Use cases

- **Governments and public agencies.** The first users we expect, because when official video can't be trusted, people stop believing true information along with false. An agency signs briefings, emergency instructions and public statements under its own domain (a `.gov` address, say). A clip of an official that circulates on TikTok or X can then be checked against the agency's signature, and an altered copy fails. Anchoring keeps the archive verifiable across key rotations and changes of administration. Two limits apply here as everywhere (section 5): a signature shows the agency published the video, not that what it says is true, and a deepfake of an official is simply unsigned, so the protection depends on the agency signing all of its official video and saying so.
- **Newsrooms.** Sign every published clip under the organization's domain. A clip that circulates on TikTok or X can still be checked against the newsroom's manifest, and an altered copy fails. Anchoring keeps the archive verifiable after key rotations.
- **Creators.** Sign under a domain today, or a platform account once sign-in is switched on, so that re-uploads under another name are flagged by the "First signed by" index and by lookalike-name warnings.
- **Platforms.** Verify on ingest, show a label, and keep the client-side check available, so viewers do not have to take the label on trust. The C2PA record lets existing Content Credentials pipelines read framemark-signed video.
- **Courts and fact-checkers.** Proof bundles give an offline, self-contained chain: signature, identity record, log inclusion proof and anchor time. That evidence of who published what, and when, can be checked without contacting framemark.

## 10. Adoption path

1. **Publishers first.** Newsrooms and professional creators have domains, reputations and a reason to be verifiable. The CLI, SDK and hosted signing serve them today.
2. **Verification where people watch.** The Chrome extension checks videos on desktop today (#20). Next is a share-sheet "verify this video" app for phones (planned, roadmap P9). Both verify locally.
3. **Capture by default.** Read device Content Credentials, and add device-attested keys for anonymous capture (planned, P8).
4. **An independent registry.** Recruit outside witnesses and mirrors so that no single operator can rewrite history (roadmap #14; the software is built).

## 11. Roadmap: built vs. planned

Numbers refer to the [roadmap](https://github.com/Yca18/framemark/blob/main/ROADMAP.md), which has the detail and current status of each item.

### Built

In the repository, and running at registry.framemark.io:

- **Signing.** Frame-by-frame Ed25519 signing with six marker styles, `edgestrip` by default. Manifest format 3 adds tile hashes for the interior-tile check (#16). Format 4 signs a center crop window per frame, so vertical and square copies verify as "cropped" (#24). Format 5 signs the sound with the picture, a perceptual hash per frame (#30). Signing can also write signed "derived from" records (#24) and a C2PA record. 1080p30 signs in about real time (#21).
- **Verification.** Overlays read as PARTIAL, never a plain pass, in the CLI, SDK and `/v1/verify` (#18). Letterbox and pillarbox bars are removed before checking. A position-free frame index finds trimmed copies and centered crops (P7). Foreign framemark marks are reported, lookalike names are flagged (UTS #39), and results say "Signed by", never "Verified".
- **Trust registry.** A Merkle log with signed tree heads, a mirror, and witness software (no outside witness runs yet, #14). Identities from domain proofs, and from platform sign-in once it is switched on, with freshness reminders, revocation, disputes and a 72-hour takeover time-lock. Anchoring by default, and offline proof bundles in the MP4. A manifest store by video tag and a "first signed by" index. Clients fall back to a public mirror when the registry is down (#26). Every audited trust path has an abuse-case test (#17, #19).
- **Clients.** The `framemark` CLI and Python SDK on PyPI (#12). The Chrome extension, in the Chrome Web Store with a reproducible build, checks signed videos' picture and sound as they play, on any site the viewer turns it on for, and marks trimmed copies as excerpts (#20, #30).

### Planned or open

Planned:

- Outside witnesses and mirrors: three independent witness organizations and two mirrors (#14).
- Post-quantum ML-DSA signatures alongside Ed25519, planned for 2027, before NIST deprecates EdDSA after 2030 (#28).

Proposed, not yet decided:

- Mobile verification: a share-sheet app for iOS and Android that reuses the extension's verifier (P9).
- Catching small local edits, such as lip-sync and changed details (#32).
- Identity beyond DNS: more identity authorities (#33), and witnesses that re-check identity proofs (#29).
- Hardware-backed keys and key recovery (#25).
- framemark as C2PA's durable binding (#27); reading C2PA from capture devices and device-attested keys (P8).
- Flagging unsigned uploads from creators who always sign (#23).
- Excerpts and compilations with several signers (#34), and saying "doesn't match what X signed" (#35).
- Fingerprints that survive mirroring, zoom and off-center crops (P7, research).
- Policy and format decisions: an abuse policy (P4) and a signed provenance claim of captured, edited or generated (P5).

## References

- [R1] C2PA, *Content Credentials: C2PA Technical Specification 2.2*, §1.2 scope and glossary (hard and soft bindings). https://spec.c2pa.org/specifications/specifications/2.2/specs/C2PA_Specification.html
- [R2] A. Parsons, Content Authenticity Initiative, "Durable Content Credentials", 8 April 2024. https://contentauthenticity.org/blog/durable-content-credentials
- [R3] C2PA, *Soft Binding Resolution API* (spec 2.4). https://spec.c2pa.org/specifications/specifications/2.4/softbinding/Decoupled.html
- [R4] C2PA Conformance Program (assurance levels, trust list). https://opensource.contentauthenticity.org/docs/conformance/
- [R5] C2PA home page and steering committee. https://c2pa.org/
- [R6] Google, "How Pixel and Android are bringing a new level of trust to your images with C2PA Content Credentials", 10 September 2025. https://blog.google/security/pixel-android-trusted-images-c2pa-content-credentials/
- [R7] Sony, Camera Authenticity Solution. https://authenticity.sony.net/camera/en-us/
- [R8] Apple Newsroom, "Apple debuts iPhone 18 Pro and iPhone 18 Pro Max", 9 September 2026. https://www.apple.com/newsroom/2026/09/apple-debuts-iphone-18-pro-and-iphone-18-pro-max/
- [R9] YouTube Help, "Captured with a camera" disclosure. https://support.google.com/youtube/answer/15446725
- [R10] Meta, "Labeling AI-Generated Images on Facebook, Instagram and Threads", 6 February 2024, updated 1 April 2025. https://about.fb.com/news/2024/02/labeling-ai-generated-images-on-facebook-instagram-and-threads/
- [R11] TikTok Newsroom, "Partnering with our industry to advance AI transparency and literacy", 9 May 2024. https://newsroom.tiktok.com/advancing-ai-transparency-and-literacy
- [R12] Google DeepMind, SynthID. https://deepmind.google/technologies/synthid/
- [R13] N. Newman, Reuters Institute, "Overview and key findings of the 2025 Digital News Report", 17 June 2025. https://reutersinstitute.politics.ox.ac.uk/digital-news-report/2025/overview-and-key-findings-2025-digital-news-report
- [R14] EU AI Act (Regulation 2024/1689), Article 50, Official Journal text as mirrored at https://artificialintelligenceact.eu/article/50/
- [R15] M. Saberi et al., "Robustness of AI-Image Detectors: Fundamental Limits and Practical Attacks", arXiv:2310.00076. https://arxiv.org/abs/2310.00076
- [R16] S. Josefsson, I. Liusvaara, *Edwards-Curve Digital Signature Algorithm (EdDSA)*, RFC 8032, January 2017. https://www.rfc-editor.org/rfc/rfc8032
- [R17] B. Laurie, A. Langley, E. Kasper, *Certificate Transparency*, RFC 6962, June 2013. https://www.rfc-editor.org/rfc/rfc6962
- [R18] NIST, *Recommendation for Key Management: Part 1 – General*, SP 800-57 Part 1 Rev. 5, Table 2 (comparable strengths). https://csrc.nist.gov/pubs/sp/800/57/pt1/r5/final
- [R19] NIST, *Module-Lattice-Based Digital Signature Standard*, FIPS 204, August 2024. https://csrc.nist.gov/pubs/fips/204/final
- [R20] R. Babbush, H. Neven, Google Quantum AI, "Safeguarding cryptocurrency by disclosing quantum vulnerabilities responsibly", 31 March 2026; paper arXiv:2603.28846. https://research.google/blog/safeguarding-cryptocurrency-by-disclosing-quantum-vulnerabilities-responsibly/
- [R21] D. Moody et al., NIST, *Transition to Post-Quantum Cryptography Standards*, NIST IR 8547 (final), October 2026, Table 2. https://csrc.nist.gov/pubs/ir/8547/final
- [R22] Cryptography Incident Review Group, "Initial Assessment of Anthropic's Findings on Lattice Cryptography", 30 November 2026. https://cirg.org/statements/1/
- [R23] J. D. Cook, "Cryptography rumors are getting more specific", 5 December 2026 (reports the rumor; not a published result). https://www.johndcook.com/blog/2026/12/05/dlp-attack/
- [R24] R. Barnes, J. Hoffman-Andrews, D. McCarney, J. Kasten, *Automatic Certificate Management Environment (ACME)*, RFC 8555, March 2019. https://www.rfc-editor.org/rfc/rfc8555
- framemark repository: `docs/trust-registry.md`, `docs/threat-model-adoption.md`, `docs/verification-markers.md`, and the scripts each figure names.