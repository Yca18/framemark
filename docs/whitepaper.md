# framemark: video provenance that survives distribution

<!-- repo-only -->
> This file is the source of the white paper, published at https://registry.framemark.io/whitepaper (rendered from this file; the note you're reading isn't shown there). When a figure in `docs/verification-markers.md` or a status in roadmap changes, update this file in the same PR. Export a PDF to send it elsewhere.
<!-- /repo-only -->

White paper · November 2026, updated December 2026 · Sources checked 2026-11-29/30 and 2026-12-08. framemark's own figures come from its [repository](https://github.com/Yca18/framemark); each one names the doc or script it comes from.

> **Status: a proof of concept, and a request for comments.** framemark works today, but its purpose is to start a discussion. Read this paper as you would an RFC: it proposes an open standard for verifying who a video's picture and sound came from. It hasn't been submitted to a standards body. The open problems are in section 5, and comments, objections and better ideas are welcome as [GitHub issues](https://github.com/Yca18/framemark/issues). If the community builds something better, or a standards body takes it further, that is a good outcome. Whatever changes here, videos already signed are meant to keep verifying.

## 1. Summary

People can no longer tell from the pixels whether a video is what it claims to be. The industry's answers so far are metadata that records where a file came from (C2PA Content Credentials [R1]) and labels that platforms apply on their own servers [R9, R10, R11]. Both break in the same place: social platforms re-encode, resize and crop uploads, which strips metadata and changes the pixels.

framemark signs video frame by frame, picture and sound, in a form that survives this. A public registry ties each signing key to a website the signer controls. Anyone can then check a downloaded or re-encoded copy on their own device, without trusting the platform that served it.

- **Signing works like a signed software download.** The signer uses a private key only they hold, and anyone checks the result with the matching public key. Every frame gets its own fingerprint, one signature covers about a second of video, and each of these segments is chained to the one before. So a check can say which part changed. Nothing is encrypted: a signed video plays like any other.
- **Identity works like a website certificate.** The registry checks that a signer controls their domain, then records their key in a public log. The model is Let's Encrypt: free, automated, with the same kind of proof [R23] and every entry public. DKIM for email needs no registry, because a mail server reads the key from the sender's DNS on arrival. A video is checked for years, after keys are replaced and domains sold, often from a copy with no metadata left, so it needs a history of keys and a way to find the signature. The price is a registry that has to be trusted to check domains honestly (section 5).

**A result says "Signed by X", never "true".** It shows who signed a video and whether it still matches, not that what it shows is real.

**What runs today.** Signing, the registry, its log and the Chrome extension. The extension checks signed videos as they play, on YouTube and on any other site a viewer turns it on for. Only websites can claim an identity for now: platform sign-in is built but not switched on. Checking on phones is proposed, not built.

The signing tool, verifier, SDK and extension are open source (MIT), and the registry's records are public data. The registry's server code isn't public yet, because it holds abuse defenses, such as rate limits and lookalike-name detection, that are easier to get around once published. We would like to publish it once those are split out. Either way, every client checks the server's answers against the public log.

## 2. The problem

**Convincing fakes are cheap, and people know it.** In the Reuters Institute's 2025 survey, 58% of respondents worried about telling true from false news online [R13]. Article 50 of the EU AI Act, which applies from 2 August 2026, requires AI generators to mark their output and people who deploy deepfakes to say so [R14]. Rules like these don't stop someone who sets out to deceive.

**Detection is not a reliable defense.** Published research shows that AI watermarks can be washed out, removed, or added to real images so that those look synthetic [R15]. Meta says it can't yet detect AI-generated video and audio at the scale it can for images [R10].

**Metadata doesn't survive sharing.** C2PA ties its record to a file's exact bytes [R1], and any re-encode changes those. The Content Authenticity Initiative says metadata can be removed deliberately or by accident [R2]. In framemark's own simulation, every platform-style copy lost it (`docs/threat-model-adoption.md` §4).

**Platform labels ask viewers to trust the platform.** They are computed on the platform's servers, on its terms, and disappear when a clip is shared somewhere else. YouTube notes that a missing "Captured with a camera" label doesn't mean a video was modified [R9].

## 3. What exists today

| Approach | What it gives | Where it stops |
|---|---|---|
| **C2PA / Content Credentials** [R1, R4, R5] | An open standard backed by Adobe, Google, Meta, Microsoft, OpenAI, Sony, TikTok and others. A signed record of a file's origin and edits | The link to the file breaks on re-encode. Recovering a stripped record relies on services still being deployed [R2, R3] |
| **Platform labels** (YouTube, Meta, TikTok) [R9, R10, R11] | "Captured with a camera", "AI info" | Depend on metadata surviving upload and on each platform's policy, and don't travel with a copy |
| **AI watermarks**, such as SynthID [R12] | Marks in AI-generated media that are designed to survive cropping and compression | Only cover participating generators, so they say nothing about the rest. Can be removed or spoofed [R15] |
| **Signing in the camera** [R6, R7, R8] | Pixel 10 photos, Sony stills and MP4 video on licensed pro cameras, and an opt-in mode on Apple's iPhone 18 Pro | Limited to those devices and modes, and relies on metadata surviving. Apple's isn't C2PA [R8] |

These answer "where did this file come from?" while the file is intact. framemark answers "who signed these frames?" after a platform has re-encoded them, and lets the viewer check the answer.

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

1. **Signing.** `framemark sign` takes a perceptual hash of every frame: 256 bits for the whole frame and 64 bits for each tile of a 4×4 grid. Each frame's sound gets a 33-bit hash (`docs/design-30-audio.md`). The hashes go into a manifest signed with the creator's Ed25519 key, which travels in the MP4, in a file next to it, and in the registry.
2. **A tag in the picture.** When a platform strips the metadata, a tag in the picture lets a verifier find the manifest again. Three styles are meant for sharing:

    - `edgestrip`, the default, paints a thin coded strip along the bottom edge, 1/90 of the frame's height, and leaves the rest of the picture alone. It carries the tag and the exact frame number.
    - `dctmark` spreads a pattern over the whole picture. There is no strip, but it shows as a visible texture, strongest on smooth and dark areas.
    - `phash` adds nothing, so a copy that has lost its metadata can't be looked up by a tag.

    Cropping off the bottom edge breaks either tag, and covering the strip breaks `edgestrip`'s. Such a copy shows no badge rather than a false one. Three older styles (`qr`, `chromawave`, `pixelcode`) are kept for compatibility and fail most platform re-encodes.

3. **The registry.** Creators tie keys to identities by proving a domain, with a DNS record or a file on the site. Each event is a signed record in an append-only Merkle log. The registry also handles re-checks, revocation, disputes, lookalike names, and a 72-hour wait on identity takeovers (`docs/trust-registry.md` §4).
4. **Anchoring.** Signing also records the video in the log, much like a timestamp, so it keeps verifying after its key expires or is replaced. A video that wasn't anchored turns amber once its key is replaced, and fails once the key is revoked or expires. A proof bundle, kept in the MP4 and next to it, lets it be checked offline.
5. **Checking on the viewer's device.** A platform can withhold or alter a file, but it can't forge a signature, and alterations show up as failures. Results read "Signed by example.org", amber for part of a video or for something drawn over it, "Changed since signing" for edits, "Sound changed since signing" when only the sound doesn't match, and a gray "No signature" for unsigned video. Unsigned video is never called fake.

## 5. What a check tells you, and what it can't

"Signed by example.org" rests on several checks, made by different parties. The Chrome extension shows each one when a viewer clicks the badge, from version 0.4.0:

| Claim | Who checks it | What the viewer is told |
|---|---|---|
| **Content.** The picture and sound are the ones that were signed | The viewer's own computer | Whether each matches, and how much has been compared so far |
| **Identity.** The signer controls example.org | framemark's registry, at registration and at each re-check. The viewer relies on framemark for this | How and when framemark checked it, and that the extension doesn't repeat the check |
| **Public record.** The key, and normally the video, are in the registry's log | The viewer's own computer, on its own copy of the log. It refuses an update that changes earlier entries | That its copy was checked, and when the video was added |
| **Independent witnesses.** Someone outside framemark confirms the log | Nobody yet | "Not available yet" |

A check that didn't happen is listed as "Not checked" or "Couldn't check", with the reason. A web page controls everything drawn inside it, so a dishonest page could draw its own badge and panel. It can't draw the extension's popup or toolbar icon, and the panel says so.

### What it can do today

- Show which registered identity signed a video, and that its frames and sound are the ones signed, after the re-encoding, resizing, letterboxing and captions that social platforms apply (section 7).
- Let anyone check that on their own device, against a public log.
- Show when sound was replaced, dubbed, shifted against the picture, or added to a video that was signed silent.
- Keep a video verifiable after its key expires, is replaced or is revoked, if it was anchored while the key was valid.

### What it can't do yet

Work that would address these is noted by its number on the [roadmap](https://github.com/Yca18/framemark/blob/main/ROADMAP.md). Except where noted, it is proposed and not built.

1. **An unsigned video proves nothing.** A deepfake of someone is simply not signed, and shows as neutral. The protection works only when viewers expect that person's videos to be signed and notice when one isn't. Unsigned video will be the normal case for years. Proposed: letting a channel declare that it signs all its uploads (#23).
2. **A valid signer can still mislead, or sign someone else's video.** A signature shows who signed. It doesn't show that they made the video, that they were first, or that it's true; C2PA takes the same position [R1]. What it adds is accountability: the signer can't credibly deny it later. Anyone can also strip the marks from a video and sign the copy under their own name, and the result then names them. Built today against that:

    - Lookalike names are flagged, such as `a1ice.test` for `alice.test`.
    - A second framemark mark found in the picture is reported.
    - "First signed by" flags a re-signed copy or clip of a video someone else anchored earlier. Cropping, mirroring or heavy overlays still defeat it.
    - An honest re-publisher can sign a "derived from" record that names the source (#24). It shows amber if the frames don't match that source.

    Still open: an abuse policy with public flags (P4), and signed statements of whether a video was captured, edited or generated (P5).

3. **Edited copies verify only in part.** Trims, overlays, and vertical or square center crops are handled. A crop of a video signed at 720p or more shows amber "cropped" and can be found with no tag left (#24). Crops well off center or zoomed, mirrored copies, split screens and picture-in-picture still fail. Reactions and compilations verify as their re-publisher's work. Below 240 rows, a frame gets only the whole-frame check, which can miss a small swap.
4. **It isn't where most people watch.** Most social video is watched in phone apps, which a third party can't inspect. The extension covers desktop browsers, but not DRM-protected players. Until a platform or operating system does the checking, it is something a viewer has to choose (P9). Signing is also still a job for someone with a website and a command line. That leaves out most people who film something important on a phone, and anyone who can't safely give their name. Hosted signing is built, platform sign-in is built but not switched on, and pseudonymous identities are proposed (P8).
5. **It doesn't show who filmed it.** Signing happens after editing, on the creator's computer, and nothing ties the pixels to a camera or a moment. Proposed: reading C2PA records from cameras, and keys that a device vouches for (P8).
6. **An identity is only as strong as its proof and its key.** A domain proof shows control of a domain, not who a person or organization is.

    - **The registry** alone checks the proof, and nobody can repeat it afterwards. A dishonest or compromised registry could log a false key for a domain, and clients would accept it. The public log makes that possible to find, but someone has to be looking. Proposed: outside witnesses that check the domain themselves (#29).
    - **A domain takeover** is made harder: DNS proofs are compared across several servers, new identities are labeled "new" for about a day, and subdomains are labeled as separate identities.
    - **The key** is a file. Someone who steals it, and its passphrase if it has one, can sign as its owner until it is revoked. Proposed: keys kept in the operating system or hardware, and a recovery key (#25).

7. **The sound check is new and coarse.** It looks at about 200 ms at a time. Replaced, cut or dubbed words fail, but turning one word up or down passes, and how well it resists edits designed to fool it hasn't been studied. The CLI doesn't check the sound of cropped or overlaid copies yet. Videos signed before framemark 0.3.0 carry no sound hashes, so their sound could have been replaced. Proposed: finer checks where edits matter most, such as mouth movement against the sound (#32).
8. **One operator runs the registry.** The log can't be rewritten without a client that has already seen it noticing, but showing different people different logs isn't ruled out yet. Outside witnesses would catch that (#14: planned, and the software is built, but none run yet). They would not catch a false identity in a log that was never rewritten. A static mirror keeps checks working when the service is down, but the same project runs both, and registering or anchoring still needs the service. That isn't yet the availability a standard needs.

The operator can't sign as a creator or change what they signed. A lookup sends only part of a video's tag and gets back every match, so the operator doesn't learn which video is being checked.

## 6. Cryptography

framemark uses only standard, widely reviewed methods, through the Python `cryptography` library (OpenSSL) and WebCrypto in the browser. Verifiers fail closed: a bad signature or a log proof that can't be verified is never reported as a pass.

| What it protects | Method | Security level |
|---|---|---|
| Video: each segment of 30 frames, and a seal over the frame count and the last segment | Ed25519 [R16] | About 128-bit, comparable to 3072-bit RSA [R18] |
| Registry records: keys, revocations, delegations, disputes | Ed25519 over canonical JSON, with a context prefix | About 128-bit |
| The public log | SHA-256 Merkle tree, as in RFC 6962 [R17], with its head signed by an Ed25519 key that every client pins | 128-bit |
| Order of segments | Each segment signs part of the hash of the previous signature, so segments can't be dropped, reordered or spliced in | 128-bit |
| Anchors and key IDs | SHA-256, with a different prefix for each kind of input | 128-bit |
| Creator private keys | PKCS#8 files, encrypted with a passphrase by default (PBKDF2-HMAC-SHA256 with 600,000 rounds, AES-256-CBC). The server never receives them | Rests on the creator's device and passphrase |

**Two parts are not cryptographic, by design,** because nothing that survives re-encoding can be an exact hash:

- **The tag in the picture is a hint, not proof.** It isn't signed, and anyone can copy it. It only tells a verifier which manifest to compare with. Unrelated videos can share its 16-bit video tag, so the frame hashes decide the match.
- **Matching a frame is a similarity test.** The signed hash is as strong as Ed25519, but a shown frame matches it within a distance: 12 of 256 bits for the whole frame. That is what lets a re-encoded copy pass. Someone able to craft images could in principle make a different picture with a matching hash. The tile hashes and the signed frame order narrow what such a picture can be (section 7).

**The life of a key.** A creator makes a key on their own computer and registers only its public half. To replace it, the old and new keys both sign the change. A stolen key is revoked, with the time it was taken if that is known: videos anchored before that time keep verifying (before the revocation, if no time is given), and everything else it signed stops. If a key is lost, a fresh domain proof replaces it after a 72-hour wait, during which a current key can block the change. A domain that hasn't been re-checked within 30 days isn't trusted.

**Hosted signing** is the exception: the server makes and keeps a key for each creator who authorizes it. Results then read "`<operator>` for `<creator>`". Anyone who can read the server's database could sign as that creator until the permission expires, reaches its video limit or is revoked (`docs/trust-registry.md` §4.2).

**If Ed25519 is broken.** Nothing known today lets anyone forge an Ed25519 signature, but a large quantum computer could. In March 2026 Google estimated that one with fewer than 500,000 physical qubits would be enough, about 20 times fewer than earlier estimates; no such machine exists [R20]. NIST deprecates this kind of signature after 2030 and disallows it after 2035 [R21]. From the day it is broken, signatures could be forged, including on videos and registry records that already exist. The log's SHA-256 hashes aren't threatened in the same way, so a video anchored earlier could still be shown to be older than the break, provided outside witnesses had confirmed the log by then (none run yet). Every signed format carries a version, so a post-quantum signature, ML-DSA [R19], can be added next to Ed25519 without making existing videos unverifiable. That is planned for 2027 and not built yet (#28). A November 2026 finding about the mathematics ML-DSA rests on "falls far short of compromising the current NIST standards", according to its reviewers [R22].

## 7. Measured robustness

**Share of frames that verify,** from the repository's benchmarks. Results are the same for `edgestrip` and `dctmark` except where noted.

| What was done to the video | Result | Source |
|---|---|---|
| H.264 re-encode of a 720p video, down to very low quality (CRF 28, 35, 40) | 100% | `docs/verification-markers.md` |
| Downscaled to 480p and 360p; YouTube-like 720p and 360p | 100% | same |
| Instagram-like, 1080 wide at 2 Mbit/s | 100% | `docs/threat-model-adoption.md` §4 |
| Screen recording, cropped to the video and scaled to 360p | 100% | same |
| TikTok-like 9:16 with bars | 100% (the verifier removes the bars) | same |
| Portrait phone clip, TikTok-like and down to 240×426 | 100% (`dctmark`'s tag was read on 14–100% of frames, the rest matched by hash) | same |
| Center crop to 9:16 | 100% as amber "cropped", up to 3% off center, when signed at 720p or more | `docs/bench/crops.md` |

Most rows use one public-domain Apollo 11 clip, and the platform copies are simulated.

**Overlays and edits** (`docs/verification-markers.md`):

- Captions, button columns and top bars show as amber on 99.7–100% of frames.
- Swapping a face-sized area in the center (20% of the width and height) passes on 0–1% of frames, down from 84–89% before the center tiles were required to match. On copies cropped to vertical it passes on about 5%. One failing frame is enough to fail the video.
- 34.3% of frames in the benchmark clip match another frame more than 2 seconds away. That is why frame order comes from the tag and from continuity, not from the hash alone.

**Sound** (`docs/design-30-audio.md`): all 70 honest copies of seven clips match, across AAC, HE-AAC, Opus and MP3 down to 32 kbit/s and loudness changes, and so do YouTube's own three streams of a signed clip. Every edit tested is caught except turning one word up or down: words swapped, replaced, inserted or removed, a dubbed voice, sound shifted against the picture, and a 400 ms mute (shown as amber "muted").

**Picture quality.** `edgestrip` covers 1.1% of the picture along the bottom edge and leaves the rest to the video encoder. `dctmark` changes all of it (37.4 dB PSNR, SSIM 0.946). That is why `edgestrip` is the default.

**Speed.** On a 2023 laptop (Apple M3 Max), signing 1080p at 30 frames a second takes about as long as the video plays, and 4K about three times as long. Checking takes 2.6 ms per frame for `edgestrip` and 7 ms for `dctmark` (`docs/verification-markers.md`, `docs/bench/sign-300f-2026-12.md`).

## 8. Working with C2PA

framemark complements C2PA. It doesn't compete with it.

- **Built:** with the `framemark[c2pa]` extra, signing also embeds a C2PA record, signed with the creator's key. C2PA tools show the signer as untrusted until a certificate from the C2PA trust list is used [R4].
- **The same idea as C2PA's soft bindings:** a watermark or fingerprint that points back to a stored record [R2, R3]. framemark's tag and manifest store are a working instance of that. Offering framemark as one is proposed (#27).
- **Proposed:** reading Content Credentials from cameras and showing them next to framemark's result (P8).

## 9. Who it's for

- **Governments and public agencies.** The first users we expect, because when official video can't be trusted, people stop believing true information along with false. An agency signs briefings and emergency instructions under its own domain. A clip that circulates on a video platform can then be checked against that signature, and the archive stays verifiable across key changes and administrations. Two limits apply: a signature shows the agency signed the video, not that what it says is true, and a deepfake of an official is simply unsigned, so the agency has to sign all of its official video and say so.
- **Newsrooms and creators.** Clips and re-uploads can still be traced to whoever signed them first, within the limits in section 5.
- **Video platforms.** Check videos on upload and show a label, while viewers keep the means to check it themselves.
- **Courts and fact-checkers.** A proof bundle holds the signature, the identity record and the time the video was logged. It can be checked offline, without contacting framemark.

## 10. What's next

In order: people and organizations that already have a website and a reputation to protect, then checking on phones, then signing at capture. Alongside that, outside witnesses and mirrors, so that no single operator has to be trusted to keep the log honest. The [roadmap](https://github.com/Yca18/framemark/blob/main/ROADMAP.md) lists what is built, planned and still undecided.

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
- [R23] R. Barnes, J. Hoffman-Andrews, D. McCarney, J. Kasten, *Automatic Certificate Management Environment (ACME)*, RFC 8555, March 2019. https://www.rfc-editor.org/rfc/rfc8555
- framemark repository: `docs/trust-registry.md`, `docs/threat-model-adoption.md`, `docs/verification-markers.md`, and the scripts each figure names.