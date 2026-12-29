# framemark trust registry

Status: design + phase 1 implemented (`framemark/translog.py`, `framemark/registry.py`,
`framemark/registry_client.py`, `framemark/api/registry_log.py`,
`framemark/api/routes/registry.py`, `framemark/cli_registry.py`).

A framemark signature proves *which key* signed a video. It says nothing about *who*
holds that key. This document designs the layer that ties keys to real creators,
in a way that is easy for creators, cheap for verifiers, and that nobody — including
the framemark operator — can quietly falsify.

## 0. Purpose: an identity provider for media

framemark does two things:

1. **Give media creators a trusted way to authenticate their work to consumers.**
   A viewer should be able to see "this came from *example.com* / *@alice* /
   *Reuters*" and trust that claim without trusting the platform that delivered it.
2. **Provide the service layer that makes that trust work in practice:** identity
   checks, the public registry, key lifecycle, timestamping, verification for
   platforms and players, and hosted signing for those who want it.

Signing works like a signed software download. A creator signs with a private key that never
leaves their machine, and anyone checks the signature with the matching public key; the check
fails if the content changed. The difference is that a video is signed in small pieces. Every
frame gets its own perceptual hash, one signature covers the hashes of about a second of video
(30 frames), and each of these segments is chained to the one before, like a run of signed
packets. So a check can say which part changed, and a missing or reordered part shows. Nothing
is encrypted: a signed video plays like any other.

Identity works like a website certificate. The closest analogy is TLS's trust model (not its encryption). A
certificate authority checks who you are and binds your key to your name; Certificate
Transparency makes every binding publicly auditable; your server then does its own
cryptography without asking the CA. framemark plays the CA and transparency-log role for
media. Creators (or their pipelines) sign content themselves; framemark vouches for *who
the key belongs to*, never for whether a video is true. It is also a directory (it finds a
video's manifest from the tag in the picture) and a notary (it logs when a video was
anchored).

**Why not DKIM's model?** DKIM, for email, also ties a key to a domain, and the DNS proof here
looks much like a DKIM record. But a mail server fetches the key from the sender's DNS itself,
with nobody in between. Here the registry checks the domain and logs the result, and viewers
check the log. Publishing keys in DNS alone would need no registry to trust, but it only shows
the present: it has no history once a key is rotated or revoked or a domain is sold, it can't
find the manifest of a copy whose metadata was stripped, it tells the domain's owner about each
check, and it fails offline (option B in §3).

**What the registry is trusted for.** Clients check that a binding is in the log and that the
log is consistent with what they saw before. They can't check that the domain proof behind it
really happened: a dishonest or compromised registry could log a false key for a domain, and
clients would accept it. It can't sign with a creator's key or change what they signed. The public log makes
a false entry possible to find, if someone is looking, and outside witnesses that repeat the
domain check are proposed (`ROADMAP.md` #14, #29); none run yet.

The model for running it is Let's Encrypt: free, automated issuance, proved with the same
kinds of evidence as ACME (a DNS record or a `.well-known` file), with every binding in a
public log. Today the registry is a starting point, one hosted service plus a static mirror
on separate hosting, both run by the project, and the high availability a standard needs is work still to do. Its server code is
not public yet because it holds abuse defenses (rate limits, lookalike-name detection) that
are easier to get around once published; the intent is to publish it once those are split
out. Clients check every answer against the log, whatever code the server runs.

framemark is meant as a fully working starting point for an open standard for signed,
verifiable media, to move the conversation forward. If the community builds something
better, or a standards body takes the format further, that is a good outcome.

| TLS | framemark |
|---|---|
| CA validates domain / organization, issues a certificate | Registry checks identity proofs, logs a key binding and assurance statements |
| Certificate Transparency logs | The append-only registry log (§4.5) |
| Server does its own TLS handshake | Creator signs frames locally (`framemark sign`, SDK) |
| Browser checks the cert chain against trusted roots | Player/SDK resolves the key through the registry and the verifier's trusted attesters |
| DV / OV / EV certificates | Assurance levels (§4.3) |
| Many CAs; browsers choose which to trust | Multiple attesters; verifiers choose whom to trust (§4.9) |

Two consequences shape the rest of this document:

- **The registry is media-agnostic.** It binds keys to identities and knows nothing about
  frames. Per-frame video signatures, the seal, chromawave and pixelcode are one *signing
  format* on top; images, audio and documents can get their own formats against the same
  registry.
- **Trust comes from openness, not lock-in.** A single provider that alone decides who is
  who is a single root of trust (the problem this design removes, T6). framemark is open
  from the start: the signing and verification code is open source, the registry's records
  and log are public, anyone can mirror the log, and every client checks the registry's
  answers itself.

---

## 1. Audit: how identity works today

### 1.1 How a creator registers

1. `framemark keygen -o me.pem` writes an Ed25519 private key (encrypted with
   a passphrase unless `--no-password`) and `me.pub.pem`.
2. The creator calls `POST /v1/keys {creator_id, public_key_b64}`
   (`framemark/api/routes/keys.py`). The server checks only that the base64 decodes
   to an Ed25519 key and runs `INSERT OR REPLACE` into `creator_keys`
   (`framemark/api/store.py`).
3. Optionally, `framemark well-known DOMAIN --key me.pub.pem` writes a
   `framemark.json` for the creator to host at `https://DOMAIN/.well-known/framemark.json`.
   Nothing on the server checks it.
4. To sign through the API (`POST /v1/jobs`) the creator **uploads the private key**;
   the server checks it matches the registered public key.

### 1.2 How a verifier learns the key

There are three unrelated paths:

| Path | Where | Trust basis |
|---|---|---|
| Registry DB | `POST /v1/verify/manifest` loads every row of `creator_keys` into a `KeyStore` | Whatever is in the operator's SQLite file |
| Embedded key | `VideoSeal.public_key_b64`; `StreamVerifier.apply_seal()` and `framemark verify` (no `--key`) used to trust it (T3, now fixed: integrity only, reported as unverified) | **Self-asserted by the video** |
| Domain check | `identity.verify_domain_key()` used by `viewer`, `monitor`, `player` — live HTTPS fetch of `/.well-known/framemark.json` at view time | The domain's TLS certificate, at the moment of viewing |

### 1.3 Where trust breaks

| # | Problem | Impact |
|---|---|---|
| T1 | `POST /v1/keys` is unauthenticated and uses `INSERT OR REPLACE`. No proof of possession, no proof of identity. | **Anyone can overwrite any creator's key** and every later verification trusts the attacker. Critical. **Fixed:** `POST /v1/keys` returns `410 Gone` and `/v1/verify` trusts only the registry log (§6). |
| T2 | `creator_id` is free text: no normalization, no namespace, first-come-first-served. | `nytimes`, `nytimes.com`, `nyt1mes.com`, `nytímes.com` are all separate, unverified creators. `identity.domain_suspicion()` is a display heuristic only. |
| T3 | The seal embeds the signer's public key and `apply_seal()` replaces the resolver with it. | The signature is "valid" for any key, so a forged video claiming `creator_id="nytimes.com"` verifies unless the UI also runs the domain check. **Fixed (fail closed):** `framemark verify` without `--key` or `--registry` reports an intact video as `UNVERIFIED` (exit 3), never `PASS`; the player and viewer stay amber ("? Signer not checked") until `--key`, the registry or a passing domain check confirms the key (`identity.headline_severity`); `apply_seal()` never swaps a key the resolver already knows for the embedded one. |
| T4 | The domain check runs live at view time and supports one key. | Leaks every view to the publisher's server; fails offline; any key change makes every old video show `MISMATCH`; if the domain lapses and is re-registered, the new owner "becomes" the author of all past videos; `urllib` follows redirects to other hosts. No DNS option. |
| T5 | No rotation or revocation. Re-registering overwrites the only row. | A leaked key can't be revoked; a rotation erases history, so old videos stop verifying or silently verify against the wrong key. |
| T6 | The operator is the single, invisible root of trust. The DB is mutable, there is no audit trail, and the admin page is unauthenticated. | An operator (or attacker with DB access) can swap a key for one targeted verifier or for a short window and nobody can prove it happened. |
| T7 | API signing requires uploading the private key. | The service sees creators' private keys — the opposite of what a trust service should ask for. **Fixed (phase 2):** `/v1/jobs` signs with an operator-held key the creator authorizes with a public `delegate` record (§4.2); key uploads get `410 Gone`. |
| T8 | Private keys are plain PEM files in the working directory by default. | Easy to leak (git, backups); no device keystore, no passkeys. |

---

## 2. Goals and non-goals

**Goals**

- *Creators*: one command (or one click) to create a key and register it. Prove identity
  using things they already control (a domain; later, platform accounts). Recover from a
  lost or leaked key without support tickets.
- *Verifiers*: resolve `creator_id → key status` offline-friendly, fast, with a
  cryptographic proof that the answer is the same one everybody else sees.
- *Trust*: no single party — framemark included — can add, swap or hide a key binding
  without leaving signed, publicly checkable evidence.
- Old videos remain verifiable after normal rotation.
- *The ecosystem*: open formats so other attesters, mirrors and C2PA tools can take part.

**Non-goals**: content moderation, judging whether content is *true* (framemark proves
who published it, not what it shows), DRM. Legal-name and organization verification are
goals, but for phase 2 (§4.3 assurance levels), not phase 1.

What these limits mean in practice is analyzed in
[threat-model-adoption.md](threat-model-adoption.md): a valid registrant signing a deepfake,
a re-signed copy of someone else's video, and verifying social-media video on a phone.

---

## 3. Options considered

| Option | Summary | Verdict |
|---|---|---|
| A. Keep a central DB, add auth | Accounts + passwords on the registry, admin approves | Still T6: operator is an invisible root of trust. Rejected. |
| B. Pure domain self-publication | Verifiers fetch `/.well-known` live (today's `identity.py`) | No history, no revocation semantics, privacy leak, fails offline, domain resale rewrites history (T4). Useful as an *input*, not the system. |
| C. X.509 PKI / C2PA-style certificates | Creators get certs from CAs on a trust list | Heavy onboarding, CA cost, revocation via CRL/OCSP; doesn't fit "one command". Good interop target later. |
| D. **Transparency-log registry** (recommended) | Domain-verified registration; every binding/rotation/revocation is an entry in an append-only Merkle log with signed checkpoints, independently mirrored and witnessed | Low friction, verifiable, history-preserving. |
| E. Blockchain anchoring | Write bindings to a public chain | Fees, wallet UX, latency; a witnessed Merkle log gives the same split-view protection for far less. |

**Recommendation: D**, with B as the first identity-proof mechanism and C as an interop
path (framemark issuing C2PA-compatible certificates backed by the registry, §4.8).

---

## 4. Design

### 4.1 Identifiers

**Decided: typed identities.** framemark has to serve established organizations (CNN,
Fox, the BBC) *and* individual creators who don't own a domain (Twitch streamers, TikTok
creators). The ID appears in every signed frame and every log record, so the format is
fixed now:

| Form | Example | Proven by | Who it's for |
|---|---|---|---|
| bare domain | `cnn.com` | DNS TXT or `.well-known` file | News organizations, studios, brands, anyone with a site |
| platform account | `twitch:44322889`, `tiktok:-000OBoS_Ab`, `youtube:UC…` | Signing in with that platform (OAuth) | Streamers and social creators |

- Platform IDs use the platform's **stable account id**, never the handle. Handles can be
  renamed and then claimed by someone else; ids can't. The current handle and display name
  are recorded with the proof and shown to viewers ("@dallas on Twitch").
- Supported platforms are an allow-list (`PLATFORMS` in `registry.py`); adding one is an
  OAuth adapter in `framemark/api/identity.py`.
- framemark-issued handles (`alice.creators.framemark.id`) remain possible later; they are
  subdomains, so the domain mechanism already covers them.

Rules for the domain form (implemented in phase 1):

- `creator_id` is a **normalized domain name**: lowercase ASCII, no trailing dot, valid
  label syntax, ≤253 chars. Phase 1 rejects punycode (`xn--`) labels outright; IDN support
  arrives later with confusable-skeleton checks.
- Subdomains are separate identities (`news.example.com` ≠ `example.com`). This lets a
  platform delegate (`alice.creators.example.net`) without a new mechanism.
- Lookalikes: the registry computes a *skeleton* and returns `similar_creators` for any
  lookup whose skeleton collides with another registered creator. The skeleton
  (`registry.skeleton`, `framemark/confusables.py`) decodes punycode (`xn--`) labels, case-folds,
  applies the Unicode UTS #39 skeleton (NFD, `confusables.txt` mapping, NFD; so Cyrillic `а`,
  Greek `ο` and full-width `ａ` fold to `a`, `o`), and then the older fixed table (`0→o`, `1→l`,
  `i→l`, `rn→m`, `vv→w`, hyphens removed…). `confusables.lookalike_reasons` also flags
  mixed-script labels (Cyrillic `а` inside a Latin name) and whole-script confusables (an
  all-Cyrillic `асе` that reads as `ace`); registration names these reasons when it rejects an
  `xn--` label. The Unicode data (v18.0.0, `confusables.txt` and `Scripts.txt`) is vendored in
  `framemark/data/unicode/` under the Unicode license, refreshed with
  `scripts/update_unicode_data.py`, never fetched at runtime, and skeletons are computed on
  each lookup rather than stored, so a data refresh needs no migration. Verifier UIs show the
  exact domain and a warning
  (`framemark verify --registry`, the SDK's `VerifyResult.similar_creators`, and an amber
  "! looks like …" in the player and viewer); the registry does not block (blocking lets
  squatters lock out legitimate owners).
- `key_id` = lowercase hex SHA-256 of the raw 32-byte Ed25519 public key.

### 4.2 Onboarding with little friction

**One command:**

```bash
framemark register example.com
```

1. Creates a key if none exists, stored at `~/.framemark/keys/example.com.pem` with mode
   `0600` (phase 2: OS keychain / Secure Enclave / TPM via the platform keystore).
2. Asks the registry for a challenge and prints both options:
   - DNS: `_framemark.example.com TXT "framemark-v1 key=<key_id>"`
   - HTTPS: writes `framemark.json` to publish at
     `https://example.com/.well-known/framemark.json` (same format as today's
     `framemark well-known`, extended with a `keys` list).
3. Waits for the creator to publish, then submits a `register` record signed with the new
   key (proof of possession). The registry checks the domain proof, logs the entry, and
   returns the log index, an inclusion proof and a signed checkpoint.

**One click: the `/claim` web page (implemented).** Served by the API, plain HTML and
JavaScript with no build step and a strict Content-Security-Policy.

1. *Who are you?* "A website or organization" or "A creator account".
2. *Your signing key.* Generated in the browser with WebCrypto Ed25519 and downloaded
   immediately as a PKCS#8 PEM that `framemark sign` accepts. Or the creator loads an existing
   key file from `framemark keygen`, which is read locally and never uploaded.
3. *Proof.* Domain: the page shows the exact TXT record and `framemark.json`, and a
   **Check** button runs a dry-run (`POST /v1/identity/proofs/check`) so creators know it
   worked before claiming. Platform: "Continue with Twitch / TikTok / YouTube". During the
   redirect the key is kept in `sessionStorage` for that tab only, and removed after claiming.
4. *Claim.* The page signs the `register` record in the browser and submits it. If the
   platform identity is already registered to the loaded key, it signs a `reverify` with the
   fresh sign-in ticket instead, which renews the identity for another
   `FRAMEMARK_PLATFORM_MAX_AGE_DAYS` (this is how platform creators "sign in again"; the
   reminder emails below link here). After a first claim it shows
   how to install the CLI (`pipx install framemark`, plus ffmpeg), the exact `framemark sign`
   command (the downloaded key file, the creator id, `--style edgestrip` and `--registry` set to
   the page's own origin, so every video is anchored), and what viewers will see.
5. *Optional verified badge.* A request form, signed with the creator's key (§4.3).
6. *Alerts.* An email form for takeover alerts and, for platform identities, sign-in
   reminders before the identity goes stale (§4.3, "Email alerts").

A lookup panel shows any creator's verified name, level and key history. Later:
DNS-provider automation (Cloudflare/Route53 tokens publish the TXT record for you), and
keeping a non-extractable copy in IndexedDB for rotate/revoke from the browser.

**Passkeys (phase 3):** WebAuthn signatures are over `authenticatorData ‖ clientDataHash`,
not arbitrary bytes, and most authenticators use P-256 rather than Ed25519. Two workable
paths:

1. *Passkey as an authorizer, device key as signer*: the passkey (P-256) is registered in
   the log as a creator "admin" credential that can sign `add_key`/`revoke` records (the
   registry and clients verify WebAuthn assertions). The everyday signing key is a device
   key. Losing a laptop = sign in with your phone's passkey, revoke, add a new device key.
2. *PRF-derived key*: WebAuthn's PRF extension yields a stable secret per passkey; derive
   the Ed25519 seed from it so the key is reproducible on any device that syncs the
   passkey. Simpler UX, but ties the signing key to the passkey provider's sync security.

We recommend (1): it keeps the signing format unchanged and gives a real recovery story.

**Signing models.** Both are first-class; neither requires a creator to hand over their
own key.

- *Self-signing* (default): the creator, their camera app or their encoding pipeline signs
  locally with `framemark sign` or the SDK. framemark is not in the path at all, just as a
  CA is not in a TLS handshake. This is also the most trustworthy option: no third party
  could have signed on the creator's behalf.
- *Hosted signing* (implemented): "upload a video, get a signed video back". framemark signs
  with a **delegate key** that it generates and holds, and that the creator authorizes
  through a `delegate` record with an expiry and scope, e.g. "framemark hosted signing may
  sign for example.com until 2026-12-03, at most 50 videos". Verifiers see "signed via
  framemark hosted signing for example.com"; the delegation is in the public log; the
  creator can end it early with one `revoke` record. The creator's own key never leaves
  their machine. This replaced the old `/v1/jobs` path where creators uploaded their
  private key (T7); that path now returns `410 Gone` with instructions.

  Flow:
  1. `POST /v1/delegations/keys {creator_id}`: the server generates an Ed25519 key pair for
     this creator (or reuses one it issued that was never authorized) and returns the
     public key, its operator label and the creator's current log head.
  2. The creator signs a `delegate` record for that key **locally**: `framemark delegate
     example.com --days 7 [--max-videos N] [--operator LABEL]`, or the "Let this service
     sign for you" card on `/claim` (in-browser WebCrypto Ed25519 over the same canonical
     JSON).
  3. `POST /v1/delegations {record, signatures}`: the server checks that the record names a
     key it issued for that creator and its own operator label, adds the delegate key's
     signature, and logs it. The response carries a **job token** (shown once, stored
     hashed) bound to that delegation.
  4. `POST /v1/jobs` with `Authorization: Bearer <job token>`, the video and `creator_id`.
     The server signs only if the registry currently reports the key as `delegated`
     (unexpired, unrevoked, identity fresh) and `scope.max_videos` isn't used up.
  5. Before the job is marked `completed`, the processor (`framemark/api/processor.py`)
     **anchors** the seal: it builds an `anchor` record signed by the same delegate key and
     appends it straight to the server's own log (`RegistryLog.anchor`, inside
     `write_lock()`, no HTTP round trip). The receipt (`seal_hash`, `index`, `logged_at`,
     batch fields, the same shape as `anchor_seals` returns) is stored with the job, returned
     as `anchor` in `GET /v1/jobs/{job_id}`, and downloadable from
     `GET /v1/jobs/{job_id}/anchor`. If the log refuses the anchor (the delegation ended
     while the job was queued) or the registry errors, the job ends `failed` with the reason,
     and its signed video and manifest are deleted: hosted signing never hands back an
     un-anchored video.

  **Trust model of operator-held delegate keys.** The creator trusts the operator, not
  framemark-the-registry, and only within visible bounds:
  - *What the operator can do*: sign any video as "<operator> for <creator>" until the
    delegation expires (at most 30 days) or is revoked. Anyone holding the job token can ask
    it to. Anyone who steals the operator's database can do the same without asking.
  - *What it can't do*: authorize registry records (`add_key`, `rotate`, `revoke` of other
    keys, `veto`, `reverify`, `delegate`), co-sign a re-registration past its time-lock, or
    outlive the delegation. The `delegated` status is not `active`, so every
    "must be an active key" check in the state machine fails closed for delegates.
  - *What viewers see*: the label, not a bare "example.com". The video was made through a
    third party, and a viewer may weigh that differently from a self-signed video.
  - *Containment*: expiry is enforced by every verifier, not by the operator. Revocation is
    one owner-signed record. If the owner key that authorized a delegation is revoked as
    compromised, lost or transferred, its delegates are revoked with it
    (`authoriser_revoked`), because whoever held that key could have minted them.
    `max_videos` is a promise the *operator* enforces: verifiers can't count videos.
  - *After the delegation ends*: every hosted-signed video was anchored while the
    delegation was live (step 5), so it keeps verifying as `anchored`, still labeled
    "signed via <operator> for <creator>", after the delegation expires or is revoked
    without `compromised_since`. A delegate revoked as compromised keeps only the videos
    anchored before `compromised_since` (§4.6). Videos from jobs that completed before
    hosted signing anchored seals have no anchor and fail once their delegation ends.

  **`add_key` with `expires_at` stays, but it is not delegation.** It is kept as a
  *short-lived owner key* (e.g. a borrowed laptop), and existing log entries replay
  unchanged. Until it expires it has full owner authority: it can add permanent keys and
  revoke others. So its expiry contains nothing if a third party holds it. Never hand one
  to an operator. Use `delegate`, which can sign videos but nothing else.

### 4.3 Identity binding

**Domains (phase 1).** The registry verifies, at registration time, one of:

- **DNS TXT** at `_framemark.<domain>` containing `framemark-v1 key=<key_id>`.
  Survives site migrations, works for domains without a web server. The registry asks the
  domain's own nameservers (like a certificate authority), not a caching public resolver, so a
  record that was just changed counts as soon as one nameserver serves it; answers from all of
  them are united. Nameservers on private or internal addresses are never queried, and when none
  answers (or `_framemark` is a CNAME) it falls back to a recursive lookup
  (`framemark/dns_lookup.py`). A record naming a different key fails with both key ids in the
  error.
- **HTTPS well-known** at `https://<domain>/.well-known/framemark.json`, either the
  legacy `{"public_key_b64": ...}` or `{"creator_id": ..., "keys": [{"public_key_b64": ...}]}`.
  The fetch follows a redirect only to HTTPS on the same port, and only to the same host or
  from the bare domain to its `www.` host (`example.com` → `www.example.com`), which hosts
  such as Squarespace and Wix apply to every request. Redirects anywhere else (another domain,
  another subdomain, plain HTTP) are refused, so a site can't hand the proof to a third party
  (`registry._redirect_allowed`). The whole fetch, redirects included, gets 8 seconds and
  64 KiB: a server that answers a byte at a time can't hold the registry past that.

The proof is bound to the key, not to a nonce: the record is also signed by that key, so a
copied TXT record is useless without the private key, and the per-creator hash chain
(§4.5) prevents replaying the record. The registry stores *evidence* in the log entry
(method, record name, value or the SHA-256 of the fetched body, time checked). Witnesses
cannot re-run a DNS lookup in the past, so evidence is an auditable claim by the log;
independent monitors can spot-check live domains and alert on mismatches.

**Domain changes hands.** The domain owner is the root authority for its `creator_id`.
A new owner proves the domain and registers a new key with `supersedes: [{key_id, reason}]`.
Because nobody holding the existing keys co-signs it, this goes through the **time-lock**
below and takes effect after 72 hours. The previous owner's keys then become `revoked`
(reason `transferred`): the previous owner still holds them, and because a signature carries
no trusted time they could keep signing "old" videos as this domain. Videos signed by those
keys stop verifying unless their seals were anchored before the transfer took effect (§4.6
"Seal anchoring"). Because history is in the log,
the new owner cannot rewrite who signed past videos either. A seller can skip the wait by
co-signing the new owner's registration with their current key.

**Time-locked re-registration (implemented).** Proving control of a domain or platform
account is enough to *claim* an unclaimed identity. It is not enough to *take over* one
that someone already holds keys for, because that is exactly what a stolen login, a
hijacked DNS account or an expired domain bought by someone else looks like.

- A `register` for an identity that has active keys, and that none of those keys co-signs,
  is logged with key status `pending`. It takes effect `RECOVERY_DELAY` (72 hours) after its
  `logged_at`. The effective time is derived from the log's timestamp, so clients compute it
  themselves and a log cannot shorten it.
- Until then the pending key cannot sign anything: content signed with it verifies as
  `INVALID` with `key_status: "pending"`, it cannot add keys or revoke, and hosted signing
  refuses it. The existing keys keep working.
- Any active key can cancel it with a `veto` record. The pending key becomes `revoked`
  (reason `vetoed`) and can never be registered again, unless a dispute ruling reinstates
  it (§4.6 "Dispute review").
- Only one pending re-registration per identity at a time.
- If the registration is co-signed by an active key, or the identity has no active keys
  left (all revoked or retired), it takes effect immediately.
- Lookups, `framemark lookup` and the `/claim` lookup panel show pending changes prominently
  with the exact `framemark veto` command.
- **Email alerts (implemented).** Owners register alert addresses for their identity, and
  the registry emails every confirmed address when a pending re-registration is logged and
  again about 24 hours before it takes effect (see "Email alerts" below).

What this does and doesn't cover:

- *Stolen login, owner still has their key:* the owner vetoes; the attacker never gets a
  working key.
- *Genuinely lost keys:* the owner waits 72 hours. That is the price of the protection.
- *Stolen login and the owner also lost their key:* nobody can veto, and the takeover
  completes. Keys alone can't undo this; the owner recovers the account with the platform
  (or the domain with the registrar) and opens a dispute, and a human reviewer can hand the
  identity back with a public `resolve_dispute` ruling (§4.6 "Dispute review").
- *A thief holding a copy of the owner's key vetoes the owner's recovery:* same remedy. The
  ruling forces the vetoed re-registration through and revokes the stolen key.
- *A stolen private key* is a different attack: the thief signs with the real key and the
  log never sees it. Revocation plus seal anchoring (§4.6) handles that: videos anchored
  before `compromised_since` keep verifying, everything else the key signed fails.
- The 72 hours only help an owner who hears about the change. Email alerts cover owners who
  subscribed; owners who didn't still have to watch the log. Webhook alerts (for
  organizations' own monitoring) are future work.

**Email alerts.** Implemented in `framemark/api/alerts.py` and `routes/alerts.py`, with a form
on `/claim` and `/alerts/confirm` / `/alerts/unsubscribe` pages for the links in emails. They
cover two things: pending re-registrations (below) and platform sign-in reminders.

- *Subscribing.* `POST /v1/alerts/subscribe` takes `{"request": {"type": "alert_subscribe",
  "creator_id", "email", "issued_at"}, "signatures"}` signed by one of the identity's
  **active** keys (a pending key can't add or remove addresses). `issued_at` must be within
  10 minutes of the server clock, and the `alert_*` types are not registry record types, so a
  signature can't be replayed as a record or as the opposite action. Instead of `email`, the
  request can set `use_verification_email: true` to reuse the contact address from an approved
  verification request; that address still has to be confirmed. At most 5 addresses per
  identity.
- *Confirmation.* The address gets one email with a confirmation link and nothing else until
  it is clicked (links expire after 48 hours; re-subscribing invalidates older links). The
  token sits in the URL fragment and the page POSTs it after a click, so it isn't logged and
  mail scanners that prefetch links don't confirm addresses.
- *Removing.* A signed `alert_unsubscribe` request, or the unsubscribe link in every alert.
- *What an alert says.* The identity, the new key id, the log index, when it takes effect,
  the exact `framemark veto <id> --pending-index N` command, a link to `/claim#lookup`, and
  "if this was you, ignore this email".
- *When it's sent.* Right after the registry appends a pending `register` (a background task
  that runs after the response, so the submitter can't tell whether anyone was alerted), and
  from a background sweep every `FRAMEMARK_ALERT_INTERVAL` seconds (default 600) over
  identities with confirmed addresses. The sweep sends the reminder once a change is within
  24 hours of taking effect, and also any first alert that was missed (a failed send, a
  restart, or an address confirmed after the change was logged). Each (address, change,
  alert/reminder) is recorded before sending, so nothing is sent twice. Vetoed or settled
  changes get no reminder.
- *Platform sign-in reminders.* A YouTube, Twitch or TikTok identity goes stale
  `FRAMEMARK_PLATFORM_MAX_AGE_DAYS` (default 90) after its `verified_at` unless the owner
  signs in again on `/claim` (§4.11). The same sweep emails every confirmed address once at
  each threshold in `FRAMEMARK_PLATFORM_REMINDER_DAYS` (default `14,3` days before; `off`
  disables them; a malformed value stops the server at startup). The email says when the
  identity goes stale, links to `/claim`, and says what happens otherwise: the creator's
  badge and un-anchored videos show as unverified. Each (address, threshold, `verified_at`)
  is recorded before sending (in `alert_notices`, with `pending_index = -1`), so each
  threshold sends once per verification cycle even with several workers; signing in again
  moves `verified_at` and starts a new cycle. An address confirmed late gets only the most
  urgent threshold that is due. Nothing is sent once the identity is already stale, and
  domain identities get none (the registry re-checks them itself).
- *Sending.* Plain-text mail through the stdlib `smtplib`, configured by
  `FRAMEMARK_SMTP_HOST`, `FRAMEMARK_SMTP_PORT` (default 587, STARTTLS; 465 = implicit TLS),
  `FRAMEMARK_SMTP_USER`, `FRAMEMARK_SMTP_PASSWORD` and `FRAMEMARK_SMTP_FROM`. Without a host
  and from address, alerts are disabled with a logged warning and subscribing returns 503.
  The sender is an interface (`send(to, subject, body)`), so another transport can be swapped in.
- *Privacy.* Addresses are stored only in the registry server's database
  (`alert_contacts`), never in the transparency log, never returned by any endpoint (responses
  show `o***@example.com`), and never written to server logs. Link tokens are HMACs under a
  server secret (`alert_secret.key` in the data directory, or `FRAMEMARK_ALERT_SECRET`), so the
  links carry no address. Contacts belong to the identity, not to a key, so they survive key
  rotation.

**Assurance levels.** "Controls example.com" is weak evidence of who someone is.
Like DV / OV / EV certificates, the registry distinguishes:

| Level | Meaning | How |
|---|---|---|
| `key` | A key signed this; nothing known about who | No registry entry (today's self-asserted seal) |
| `domain` / `account` | The key holder controls this domain or platform account | Automated proof (phase 1 for domains) |
| `organization` | An attester checked this is a real, named organization | Manual or document-based review |
| `person` | An attester checked a named individual's identity | ID verification, for journalists and similar |

Levels above `account` are recorded as **attestation** entries, separate from the key
records: `{"type": "attest", "creator_id": ..., "claim": {"level": "organization",
"name": "Example News Ltd", "country": "GB"}, "expires_at": ...}` signed by an attester's
key. The attester's key is itself known in the registry. Verifier UIs show a reviewed level
("Example News Ltd · verified organization"), not just the ID. Attestations expire and
can be revoked like keys.

For `domain` and `account`, the CLI prints "domain verified" or "account verified". The Chrome
extension stopped in 0.4.0, because the label doesn't say who verified it: its titles read
"signed by example.org" or "signed by @handle on Twitch", and a click on the badge says that
framemark checked it, how and when (docs/extension.md, "Details").

**Platform accounts (implemented): OAuth sign-in.**
`GET /v1/identity/oauth/{platform}/start` redirects to the platform's consent screen with a
one-time `state` bound to the creator's public key. The callback exchanges the code, reads
the account's stable id, handle and display name once (the access token is not stored), and
issues a 10-minute proof ticket bound to `(platform:id, key_id)`. The `register` record
carries the ticket; the log records the evidence (provider, subject, handle, time).
Adapters exist for Twitch (Helix users), TikTok (Login Kit v2 user info) and YouTube
(`channels?mine=true`). Each needs an OAuth app registered with the platform
(`FRAMEMARK_{TWITCH,TIKTOK,YOUTUBE}_CLIENT_ID/_SECRET`, `FRAMEMARK_PUBLIC_URL` for redirect URIs).

*Why OAuth and not "put this code in your bio":* the platform itself vouches for the
account, it works the same on every platform, and it needs no scraping. Profile pages on
TikTok and Twitch are rendered by JavaScript, block automated fetches, and their terms
restrict scraping. Bio codes remain an option for platforms without an OAuth API.

*How reliable is it?* As reliable as the platform account: if a creator's Twitch account is
taken over, the attacker can claim it too. Mitigations: the log makes every claim public and
the creator's monitor alerts on new keys; a creator who regains their account re-registers
with `supersedes` (reason `compromised`); and a re-registration that no existing key
co-signs is time-locked for 72 hours, during which the real owner can veto it (§4.3
"Time-locked re-registration"). An attacker with a stolen login can start a takeover
but can't complete it while the owner is watching.

**Established organizations vs. smaller creators.**

| | Large news org (CNN, Fox) | Independent journalist | Twitch / TikTok creator |
|---|---|---|---|
| Identity | `cnn.com` (domain) | own domain, or platform account | `twitch:<id>` / `tiktok:<id>` |
| Self-serve proof | DNS TXT by their IT team | DNS or OAuth | OAuth sign-in |
| Badge viewers see | "CNN · Verified organization" after review | "Verified person" after review, else the domain or account alone | "@handle on Twitch" |
| Main risk | Lookalike domains (`cnn-news.co`) | Impersonation | Account takeover; lookalike handles |
| Defense | Lookalike warnings; only reviewed orgs get the org badge | Review | Stable ids, public log, monitor alerts |

The self-serve tiers make onboarding free and instant for everyone. The reviewed tiers are
what make a CNN video look different from a lookalike's.

**Verification review (implemented).** Creators submit a request signed by an active key
(`POST /v1/identity/verification-requests`). Reviewers use `/admin/verifications`, behind
`FRAMEMARK_ADMIN_TOKEN`, to approve with a display name and expiry (default 1 year).
Approval writes an `attest` record signed by framemark's attester key; clients show the
badge only if that attester is in their trust policy (`RegistryClient(trusted_attesters=…)`).

**Linking accounts (phase 2).** An organization links its platform accounts (CNN's TikTok)
to its domain identity with a `link` record, so "@cnn on TikTok" inherits "CNN · Verified
organization". Linking is done by posting a short
signed statement (`framemark-v1 link creator=example.com key=<key_id> sig=<...>`) in a
profile bio, pinned post, or a platform's verified-link field, then submitting a `link`
record with the URL. The registry fetches and checks it at submission; verifier UIs show
"example.com · also @example on YouTube". Platforms that adopt framemark can instead act
as *delegating issuers*: they sign `link` records for their own users under their domain
(`alice.videos.example.net`), which reuses the domain mechanism.

### 4.4 Records

Every state change is a creator-signed record wrapped in a log entry:

```json
{
  "v": 1,
  "record": {"type": "register", "creator_id": "example.com",
             "public_key_b64": "...", "prev": null,
             "supersedes": [], "issued_at": "2026-11-25T12:00:00+00:00"},
  "signatures": [{"key_id": "<hex>", "sig": "<b64>"}],
  "proof": {"method": "dns", "name": "_framemark.example.com",
            "value": "framemark-v1 key=<hex>", "checked_at": "..."},
  "logged_at": "2026-11-25T12:00:03+00:00"
}
```

Signatures are Ed25519 over `b"framemark-registry-record-v1\0" ‖ canonical_json(record)`
(sorted keys, no whitespace, UTF-8).

| Type | Signed by | Effect |
|---|---|---|
| `register` | the new key (proof of possession) + domain or platform proof; optionally existing active keys as co-signers | Adds an `active` key and may `supersede` existing keys. If the identity has active keys and none co-signs, the key is `pending` for 72h first. |
| `add_key` | an existing active key **and** the new key | Adds another active key (second device, studio member). Optional `expires_at` makes it a short-lived *owner* key that becomes `expired` (full authority until then; not for third parties, see §4.2). |
| `rotate` | the old active key **and** the new key | New key `active`, old key `retired`. |
| `veto` | an active key | Cancels a pending re-registration; its key becomes `revoked` (`vetoed`). |
| `revoke` | the key itself or any active key of the creator | `reason` `compromised`, `lost` or `transferred` → `revoked` (optionally with `compromised_since`); `retired` / `superseded` → `retired`. |
| `reverify` | the named active key (owner refresh, with a fresh proof) **or** unsigned, logged by the registry's scheduled re-check | `result: ok` refreshes the identity's `verified_at`; `result: failed` (registry only, with evidence) makes it `identity_failed`. |
| `link` (phase 2) | an active key | Adds a social/platform account binding. |
| `delegate` | an active (owner) key **and** the delegate key | Adds a `delegated` key: `delegate_public_key_b64`, `operator` label (1–64 printable chars), `scope` `{"purpose": "hosted-signing", "max_videos"?}` and a **required** `expires_at`, at most 30 days after it is logged (and no later than a short-lived authorizing key's own expiry). Verifiers trust it and show "signed via <operator> for <creator>". It becomes `expired` at `expires_at`, ends with `revoke` (by an owner key or itself), and is `revoked` with its authorizer if that key is revoked as compromised, lost or transferred. It can never authorize any record, including another `delegate`. |
| `anchor` | the key that signed the seals, which must be `active` or `delegated` and unexpired when logged | Logs the Merkle root of a batch of seal hashes, `SHA-256(VideoSeal)` or of a segment manifest (a single seal is a batch of one). The entry's `logged_at` becomes those videos' trusted signing time. Carries no `prev` and changes no key state (§4.6 "Seal anchoring"). |
| `attest` (phase 2) | a registered attester key | Assurance claim about a creator (organization, person); expires; revocable. |
| `resolve_dispute` | an attester key the log accepts, plus fresh domain/platform proof for the key it activates | Human-reviewed ruling on a contested identity: `force_pending` (put a pending or vetoed re-registration into effect now) or `replace_keys` (activate a pending, vetoed or new key); revokes the keys it names and cancels other pending re-registrations. Carries a reason code and a public summary only. Clients honor it only if they trust the attester (§4.6). |

Rules enforced identically by the server and by every client replaying the log:
a key belongs to at most one creator; a revoked key can never be re-added (the one
exception: a `resolve_dispute` ruling may reinstate a key that was revoked only because it
was vetoed); `prev` must equal the leaf hash of the creator's previous entry (null for the
first). `anchor` is the one record type outside that chain: it has no `prev`, and the
creator's `head` doesn't move.

**Timestamps (2026-12-03).** Every time the state machine reads (`logged_at`, `expires_at`,
`compromised_since`, and the times it derives from them) must be
`YYYY-MM-DDTHH:MM:SS[.ffffff]` followed by `Z` or `±HH:MM`. That is exactly what every producer
writes: `datetime.isoformat()` of an aware time, and `nowIso()` in `claim.html` and
`dispute.html`. `registry.parse_timestamp` checks the format and builds the `datetime` from its
parts instead of calling `datetime.fromisoformat`. The reason is that `fromisoformat`'s answer
depends on the Python version. CPython changed its C parser in a 3.13 patch release (v3.13.13
to v3.13.18):
- `00:00:00.+00:00`, a decimal mark with no digits, is now rejected;
- `+00:00:00.000001`, a zero offset with microseconds, is no longer folded into UTC.

The server runs 3.12, so a client on a newer Python could have disagreed with it about a
logged entry and replayed a different state.

What the rule refuses:
- an entry whose `logged_at` or `expires_at` isn't in this format. A naive `logged_at` used to
  be accepted and then made `evaluate_key` raise `TypeError`, and an `attest` record's
  `expires_at` was never required to carry an offset.
- nothing for `compromised_since`. A `revoke` with an unreadable `compromised_since` still
  revokes, since refusing it would leave the key active, but anchors can't vouch for seals
  under it (`anchor_cutoff` is `None`, so it fails closed).

When this was adopted, the production log (2 entries, root checked against a checkpoint signed
by the pinned log key) held only this format, so no existing entry replays differently.

### 4.5 The transparency log

- **Merkle tree:** RFC 6962/9162 — leaf hash `SHA-256(0x00 ‖ entry)`, node hash
  `SHA-256(0x01 ‖ left ‖ right)`, standard inclusion and consistency proofs. This is the
  same structure as Certificate Transparency and Sigstore Rekor, so existing tooling and
  auditing know-how carry over.
- **Signed checkpoints:** a C2SP-style checkpoint body
  `origin\ntree_size\nbase64(root)\ntimestamp\n` signed by the log's Ed25519 key. The log
  key is *pinned* in clients (shipped with the SDK / configured), never trusted on first
  use in production.
- **Per-creator hash chain:** each record's `prev` is the leaf hash of that creator's
  previous entry. A lookup returns the creator's whole chain with inclusion proofs; the
  client replays it. The server cannot drop or reorder a *middle* record without breaking
  the chain; it can only withhold the newest records (a stale answer). Withholding is
  caught by (a) the creator's own monitor, which audits the full log, (b) mirrors, and in
  phase 3 (c) a verifiable map (sparse Merkle tree keyed by `creator_id`, as in CONIKS /
  Key Transparency) that proves "this is the latest record" directly.
- **Anti-rollback / split view:** clients persist the last verified checkpoint and demand
  a consistency proof for every newer one; a smaller tree or a same-size/different-root
  checkpoint is a hard error. Witnesses (below) make split views detectable across
  clients, not only within one.
- **Mirrors and witnesses:** `GET /v1/registry/entries` streams raw entries so anyone can
  run a mirror that rebuilds the tree, re-verifies every record, and serves lookups.
  Witnesses (independent orgs — newsrooms, universities, platforms) fetch each checkpoint,
  check consistency with the last one they cosigned, and add their own signature. Clients
  can require `k` of `n` known witness cosignatures (`RegistryClient(witness_keys=...,
  min_witnesses=k)`). Witnesses submit them to `POST /v1/registry/cosign`, and `framemark
  mirror sync` builds static mirrors that clients verify from (§4.13).
  This follows the C2SP witness protocol used by Sigstore and Go's checksum DB.
- **Operator role:** the operator *checks domain proofs and sequences entries*. It cannot
  forge creator signatures, cannot rewrite history, and any equivocation is a signed,
  provable artifact. It can still refuse service (censorship) — mitigated by running
  several independent logs that clients accept (phase 3).

### 4.6 Rotation, revocation and old videos

Key states: `active` → `retired` (normal rotation or retirement) or `revoked` (compromised,
lost, transferred, or removed by a dispute ruling); short-lived keys also become `expired`.
See §4.11 for the full trust rules.

- **Retired keys verify what was anchored before the retirement** (roadmap #5, decided
  2026-11-28). A seal anchored before the key was retired verifies as `retired`, a trusted
  status: "signed before the key was retired". Normal rotation therefore never breaks
  anchored videos. An un-anchored video from a retired key (or one anchored after the
  retirement) gets the **warning** `retired_unanchored`, shown amber as "partly unverified":
  not a pass, since the signing time can't be proven and a retired key that leaks later
  could sign new videos, and not a failure, since the key was genuinely the creator's.
  *Cut-over:* keys retired before `TrustPolicy.retired_cutover` (default
  2026-11-28T00:00Z, the day anchoring became the default; server env
  `FRAMEMARK_RETIRED_CUTOVER`) keep the old unbounded pass as `retired`, so no existing video
  changes verdict.
- **Revoked keys fail, unless the video was anchored.** A video signature carries no
  trusted time, so a thief can backdate. **Seal anchoring (implemented)** fixes this: right
  after signing, the creator's tool logs the hash of the `VideoSeal` (segment styles: of the
  `SegmentManifest`) in an `anchor` entry (or a
  batch Merkle root of many seals). A video whose seal was logged *before*
  `compromised_since` (or before the revocation, or before `expires_at`) stays valid after
  revocation or expiry. Un-anchored videos signed by a revoked or expired key fail.
- **A lapsed identity doesn't override an anchor** (roadmap #4, decided 2026-11-28). An anchor
  also shows the creator's identity was fresh when the video was signed: the log proves it,
  since `verified_at` (and any failed re-check) at the anchor's index is in the creator's
  chain, and `check_anchor` refuses anchors logged while the identity was already stale or
  failed. So an anchored video stays trusted after the identity goes stale or fails
  re-verification: `anchored_identity_stale`, shown amber as "identity verified at signing,
  not currently verified", never green and never red. Freshness still gates new signing,
  un-anchored videos (`identity_stale` / `identity_failed`) and the creator's current badge.
  A domain that changes hands is already safe: the new owner gets a new chain.
  `framemark sign` anchors by default whenever a registry is configured (`--no-anchor` opts
  out). See "Seal anchoring" below.
- **Recovery** when every key is lost: re-prove the domain and `register` a new key with
  `supersedes`; it takes effect after the 72-hour time-lock (§4.3). When a key is stolen and
  the thief rotates first, the domain owner does the same with `reason: compromised`. The
  thief now holds an active key and could veto that recovery, so contested cases go to human
  dispute review (below). Phase 3 adds an optional recovery key / passkey whose signature
  overrides a veto, and extends the time-lock to rotations for high-value creators.

**Dispute review (implemented).** The time-lock (§4.3) settles most contests with keys
alone. Two cases it can't settle:

- **(a) stolen login, lost key.** The attacker's proof-only re-registration completes
  because the owner had no key left to veto with.
- **(b) a thief with the owner's private key** vetoes every recovery re-registration the
  owner submits.

*Process.* The claimant uses `/dispute` (linked from `/claim` as "I lost access / my
identity was taken"):

1. Picks the identity and loads or creates the key they want activated. This can be the key
   from their vetoed or still-pending recovery, or a new key.
2. Proves control of the identity **now**, bound to that key: a DNS TXT / `.well-known`
   proof for domains, or a fresh platform sign-in ticket from the OAuth broker for platform
   accounts. A thief who still controls the domain or account can't pass this step.
3. Gives a contact email, an explanation and evidence, and signs the request
   (`{"type": "dispute_open", ...}`) with that key, proving possession of it.

`POST /v1/identity/disputes` checks the signature and the proof, and refuses keys that are
already active, revoked for a reason other than a veto, or registered to another identity.
It stores the case in the server's `identity_disputes` table. **Nothing is written to the
log** when a dispute is opened. The email, explanation, evidence and signed request never
leave that table.

Reviewers work in `/admin/disputes`, behind `FRAMEMARK_ADMIN_TOKEN` (`GET /v1/admin/disputes`,
`POST …/{id}/approve`, `POST …/{id}/reject`). For each case the page shows the private case
file, the fresh proof, every key with its status and timestamps, and the identity's full
decoded log history: registrations, supersedes, pending entries, vetoes and who signed them,
proofs, and earlier rulings. It also shows the ruling the server proposes:

- `force_pending` if the claimant's key has a pending or vetoed re-registration. That
  registration takes effect now, including the keys it supersedes.
- `replace_keys` otherwise. The claimant's key becomes active.

By default every other active key is revoked as `compromised`. The reviewer can untick
keys, pick `retired` / `lost`, and set `compromised_since`. Any other pending
re-registration is canceled (`revoked`, reason `dispute`).

*What reviewers must check before approving:*

- the proof is for the claimant's key, and is current. Domain proofs are re-checked when the
  ruling is written. Platform sign-ins can't be re-checked later, so approval refuses one
  older than 14 days;
- the log history fits the story. When did the competing key appear, who vetoed, and was the
  "takeover" really a sale, a staff change or a domain transfer?
- out-of-band contact with the claimant and, where possible, the current key holder, through
  channels on the official site or profile rather than only the email given;
- platform or registrar confirmation where available (account-recovery ticket, transfer
  records);
- the public summary is one factual sentence. The server rejects summaries that contain
  an email address or quote the claimant's explanation or evidence, but the reviewer is
  responsible for the rest. The log is permanent.

Approval appends a `resolve_dispute` record signed by framemark's attester key:

```json
{"type": "resolve_dispute", "creator_id": "twitch:44322889",
 "attester_public_key_b64": "...", "dispute_id": "<random case id>",
 "action": "replace_keys", "register_index": null, "public_key_b64": "<claimant key>",
 "revoke": [{"key_id": "<thief key>", "reason": "compromised"}],
 "reason": "account_takeover", "summary": "Account was taken over; owner re-proved control.",
 "prev": "...", "issued_at": "..."}
```

The log entry's `proof` holds the fresh proof evidence, as for `register`. `reason` is one of
`account_takeover`, `key_compromise`, `veto_abuse` or `other`. `dispute_id` is a random id
that links the public ruling to the private case file without revealing anything. Rejection
writes nothing to the log.

*Who may rule.* Only keys in `RegistryLog.attesters` (framemark's attester key by default,
`app.state.attester_key`) can submit `resolve_dispute`. Others get 409. The state machine
also requires the attester's signature, a valid proof for the activated key, and a
consistent ruling (for example, the activated key can't also be revoked).

*Who listens, and the trust trade-off.* A dispute ruling is the one place where framemark
overrides an identity's own keys. That makes framemark an arbiter, a centralized power
of the kind the rest of the design avoids. Three things limit it:

1. **Rulings are public and permanent.** Every ruling is a signed log entry with a reason,
   a summary and the proof it relied on. Monitors and the losing party see it at once. An
   arbiter that rules carelessly or dishonestly leaves signed evidence against itself
   (§4.9).
2. **Rulings need fresh proof.** The state machine refuses a ruling without proof that the
   claimant controls the domain or account for the key being activated. The arbiter can
   break a tie between key holders who both control the identity's root. It can't give an
   identity to someone who doesn't control the root.
3. **Clients choose whether to listen.** Every replica applies a ruling, so states stay in
   sync and later records still chain. Whether a *verifier* honors it is its trust policy:
   `RegistryClient(trusted_attesters=...)`, the same setting that decides verified badges.
   - A client that trusts the attester sees the outcome: the claimant's key is `active`,
     the revoked keys are `revoked`.
   - A client that does **not** trust it fails closed (`CreatorState.under_policy`).
     Every key the ruling activated, ended or canceled, and every key added to the
     identity after it, is reported as `disputed` (keys the ruling revoked stay `revoked`).
     `VideoVerifier` rejects `disputed` keys like `pending` ones, `identity()` reports
     `contested: true`, and `resolve()` returns no key. The client accepts neither side
     of a ruling it can't vouch for. Content signed earlier by keys the ruling didn't
     touch still verifies.

   The SDK's default `trusted_attesters` is empty, so an integrator who wants framemark's
   rulings (and badges) must opt in.

Phase 3's recovery keys reduce how often anyone needs the arbiter: a creator who registered
a recovery key can override a thief's veto without asking anyone.

**Seal anchoring (implemented).** `framemark/registry.py` (`anchor` record, `seal_hash`,
`make_anchor`, `check_anchor`, `evaluate_key(..., anchor=)`), `framemark/api/registry_log.py`
(anchor index), `GET /v1/registry/anchors/{seal_hash}`, `RegistryClient.find_anchor`,
`RegistryResolver.anchor_status`, `framemark.sdk.anchor_seal`, `framemark sign` and
`framemark anchor`. Hosted signing anchors every job's seal itself, in-process
(`RegistryLog.anchor`, §4.2 "Hosted signing", step 5).

*Anchoring by default.* `framemark sign` anchors whenever a registry is configured, with
`--registry URL` or `FRAMEMARK_REGISTRY_URL`, for every `--style`. `--anchor` is still
accepted (it now only insists that a registry is set), and `--no-anchor` opts out. With no
registry configured, `sign` signs without anchoring, as before. The `/claim` page's command
includes `--registry`, so creators who register there anchor from their first video.

- A proof bundle (the receipt, meaning log index, `logged_at`, batch root and proof, registry
  URL and creator id, plus the log proofs) is written next to the manifest:
  `clip.segments.json` or `clip.manifest.json` gets `clip.anchor.json`. `framemark anchor`
  writes the same file for each manifest. Verifiers use it instead of looking the anchor up by
  seal hash, and on its own when offline. See "Proof bundles" below.
- If anchoring fails (registry unreachable, key not registered yet or no longer active), the
  signed video and manifest are kept, since they're valid, just not anchored. `sign` exits 1
  so scripts notice, and the error says where the receipt would have gone and prints the
  retry commands: `framemark anchor <manifest> --key KEY.pem --registry URL`, then, for the
  tagged styles, `framemark publish <manifest> --registry URL` (anchoring alone doesn't publish
  the manifest, §4.14). Retry soon: the registry refuses anchors from keys that are already
  revoked or expired.

*Signing.* After `framemark sign --registry URL` (any `--style`, including the segment
styles), or `framemark anchor A.manifest.json B.segments.json --key KEY.pem` for a batch, or
`framemark.sdk.anchor_seal(url, creator_id, key, *seals)`, the tool submits:

```json
{"record": {"type": "anchor", "creator_id": "example.com", "key_id": "<signing key>",
            "root": "<hex batch root>", "size": 3, "issued_at": "..."},
 "signatures": [{"key_id": "<signing key>", "sig": "..."}],
 "seal_hashes": ["<hex SHA-256 of seal 1>", "...", "..."]}
```

- Per-frame styles (`qr`, `pixelcode`, `chromawave`): `seal_hash = SHA-256(VideoSeal.to_bytes())`.
  That encoding covers the creator, video id, frame count, final chain hash, embedded public
  key and the seal signature, so the hash pins the whole signed video.
- Segment styles (`dctmark`, `edgestrip`, `phash`) have no `VideoSeal`: their signatures
  live in a `SegmentManifest`. Its hash is `SHA-256(SegmentManifest.anchor_bytes())`, where
  `anchor_bytes` is the domain tag `framemark-segment-manifest-anchor/1\0`, the hash size,
  segment count and public key, then each segment's signed payload and signature and the
  final seal's payload and signature, every part length-prefixed. That covers everything
  the signatures cover (ids, positions, every frame's pHash, the segment chain, the frame
  count) plus the signatures. Unsigned metadata (`fps`, `segment_frames`) is left out, so the
  sidecar JSON and the MP4-metadata copy hash the same. A `VideoSeal` encoding starts with
  its version byte `0x02`, which no manifest pre-image can, so the two kinds of hash can
  never be confused. One batch may mix both.
- The batch is an RFC 6962 Merkle tree (`translog.MerkleTree`) over leaves
  `SHA-256(0x00 ‖ seal_hash)`. One seal is a batch of one, so there is a single code path.
  Batches hold up to 65,536 seals, so a busy creator submits one entry per batch.
- The record must be signed by `key_id`, and that key must be `active` or `delegated` as of
  the entry's `logged_at`: not pending, retired, revoked, disputed or expired. The log
  refuses anchors from any other key (409), and every client replaying the log enforces the
  same rule.
- `seal_hashes` travels beside the signed record, not inside it. The registry checks that
  it rebuilds `root` and `size`, then indexes it so verifiers can look seals up. The log
  entry stores only the root. Without `seal_hashes` the anchor is still logged, but only the
  creator's own receipts can prove what it covers.
- The response, and each SDK receipt, gives the log index, `logged_at` and the seal's batch
  inclusion proof.

*Verifying.* Anchors are only consulted when they matter: when, without one, the seal's key
would be `revoked`, `expired` or `retired_unanchored`, or the identity `identity_stale` /
`identity_failed` (`registry.ANCHOR_LOOKUP_STATUSES`).
`RegistryResolver.anchor_status(creator_id, key, seal)`, where `seal` is the
`VideoSeal` or the `SegmentManifest`:

1. `GET /v1/registry/anchors/{seal_hash}?creator_id=…` returns each anchor entry of that
   seal by that creator, with its log inclusion proof and batch proof. It also returns the
   creator's chain with inclusion proofs, all against one signed tree head.
2. The client checks the tree head (pinned key, consistency with what it has seen) and every
   inclusion proof. It then replays the creator's entries logged *before* the anchor and
   runs the anchor through `apply_entry`. That re-derives, in log order, that the key was
   active and unexpired when the anchor was logged. The client also checks:
   - the batch proof from `seal_hash` to `root`;
   - that the anchoring key is the key in the seal (an anchor by another of the creator's
     keys doesn't count);
   - that `logged_at` is no earlier than the creator's previous entry, no later than its
     next one, and no later than the tree head;
   - that the creator's identity was **fresh when the anchor was logged**, under the
     verifier's `TrustPolicy` windows: the replayed state's `verified_at` within the window
     at `logged_at`, and no failed re-check since. Otherwise `check_anchor` raises
     `AnchorIdentityNotFresh`; the anchor is genuine, so clients skip it (the next anchor of
     the same seal may still count) rather than treat it as an attack.
   Any failed proof is a `RegistryVerificationError`. The key stays untrusted, and the
   error is kept in `resolver.last_error`.
3. `evaluate_key(state, key, anchor=…)` counts the anchor if its `logged_at` is strictly
   before the key's **cut-off**:
   - revoked, with `compromised_since`: that time;
   - revoked, without one: the revocation's `logged_at`. This applies to `lost`,
     `transferred` and dispute rulings too;
   - expired: `expires_at`;
   - retired: the retirement's `logged_at`;
   - still active or delegated: any anchor by the key counts.

   A counted anchor makes a revoked or expired key `anchored`, and a retired key `retired`
   (without one, `retired_unanchored`, unless it was retired before the cut-over). If the
   identity is no longer fresh, a counted anchor gives `anchored_identity_stale` (trusted,
   with a note); without one, `identity_stale` / `identity_failed` as before. An unreadable
   `compromised_since` fails closed. `log_stale` still applies on top (§4.11).

`VerifyResult` then has `status: VALID`, `key_status: "anchored"` (or `"retired"`,
`"anchored_identity_stale"`), `anchored_at` and `anchor` (`index`, `logged_at`, `key_event`:
"revoked", "expired", "retired" or null for a key that is still active, `root`, `size`,
`batch_index`). Its message ends "Signed before the key was revoked: seal anchored in the
registry at … (log index N)". For `anchored_identity_stale`, `notice` is
`"identity_not_current"` and the message adds "Identity verified at signing, not currently
verified". `retired_unanchored` gives `status: UNVERIFIED`, `reason:
"key_retired_unanchored"` once the signatures check out (a bad signature is still INVALID).
`POST /v1/verify/manifest` returns the same `anchored_at` / `anchor` / `notice` / `reason`,
and `framemark verify --registry` prints "TRUSTED — signed by … — signed before the key was
revoked, anchored at …" (exit 0), "TRUSTED (identity verified at signing, not currently
verified) — …" in yellow (exit 0), or "PARTLY UNVERIFIED (key_retired_unanchored) — …" in
yellow (exit 3). The server's own verifier (`ServerResolver`) uses the same `check_anchor`
against its own log, with the server's `TrustPolicy`.

Segment-style videos take the same path with the manifest in place of the seal:
`framemark verify VIDEO --registry URL` (dctmark / edgestrip / phash, manifest from the
sidecar or MP4 metadata), `VideoVerifier.verify_segments(manifest)` in the SDK (signatures,
chain and seal plus the key's status, like `verify_manifest`),
`VideoVerifier.verify_segment_video(video, manifest)` for the manifest plus every frame of the
video (the CLI's own loop, `segment_playback.check_segment_video`; overlaid v3 frames give the
`partial_frames` warning below), and
`SegmentStreamVerifier(manifest, resolver=…)` / `VideoVerifier.segment_stream_verifier(manifest)`
for frame-by-frame playback, which expose `key_status`, `anchor` and the trusted `public_key`
the way `StreamVerifier.apply_seal` does for a `VideoSeal`.

*Why anchors sit outside the creator's chain.* Every other record names the creator's
previous entry in `prev`, so they form one hash chain per creator. Anchors don't. They are
separate entries in the same log, with no `prev`, and they don't move `head`.

- *For it:*
  - A creator signing on several devices or in a render farm never races on `prev`. With a
    chain, every concurrent anchor after the first would get a 409 and have to retry.
  - Lookups and replay stay the size of the key history, not the video catalog.
  - Anchors change no key state, so nothing about the creator's state depends on their
    order. Their position in the log (index plus inclusion proof) is all that matters.
- *Against it:*
  - The chain's "can't drop a middle record" property doesn't cover anchors. A log can
    *withhold* an anchor from a lookup.
  - Withholding only makes a genuine video fail (fail closed, the safe direction). It can't
    make a forgery pass, and the append-only log can't delete the anchor.
  - The creator keeps their receipts. A full audit (`RegistryClient.audit()`) replays every
    anchor and validates it, as for any other entry.
  - The dispute reviewer's history view shows the creator's chain, so it doesn't list
    anchors.

*Trust model of anchor time.* `logged_at` is the log operator's clock, so an anchor proves
"this seal existed no later than `logged_at`, as attested by the log". What bounds it:

- The operator can't backdate an anchor past an entry it already logged, such as the
  revocation itself. Clients replay in log order and check `logged_at` against the creator's
  neighboring entries and the tree head.
- Every signed tree head and witness cosignature that includes the anchor is a public upper
  bound. Once a witness has cosigned a tree containing it, the anchor provably existed by
  then.
- A dishonest operator *could* log a thief's anchor with an early `logged_at`, before the
  revocation and before `compromised_since`. That is a signed, provable lie that monitors
  and witnesses can catch: `logged_at` would disagree with the tree heads around it. It is
  the same trust the registry already places in the operator's proof checks (§4.5).
- Without `compromised_since`, the cut-off is the revocation time. Anything the key's holder
  anchored before the owner noticed still verifies, including a thief's anchors made between
  the theft and the revocation. Owners who know when a key leaked should always give
  `compromised_since`. `framemark revoke --compromised-since` and the dispute reviewer
  both take it.

*Privacy.* Seal hashes are public: an anchor entry (its root, and with `seal_hashes` the
index the registry serves) shows that *some* video exists, when it was anchored and which
key signed it. It does not reveal the video's content, title or video id. A seal hash can't
be reversed, though anyone holding the video can confirm it was anchored.

- Batching doesn't hide volume: `size` is in the signed record. Leaving out `seal_hashes`
  keeps the individual hashes out of the registry's lookup index, at the cost of lookups:
  only the creator's receipts or a proof bundle can then prove a video is covered. Creators
  who don't want their output cadence public can anchor less often, in bigger batches, or
  not at all.
- Verifiers only look a seal up when its key is revoked, expired or retired (after the
  cut-over), or the identity has lapsed, so normal playback of a healthy creator's videos
  doesn't tell the registry which video is being watched. When they do look one up, the
  registry learns that someone is checking that video. Mirrors avoid telling framemark
  itself.
- Proof bundles (below) remove the seal lookup entirely: a verifier holding the video's
  bundle never sends its seal hash.

**Proof bundles (implemented).** `framemark/bundle.py`, `RegistryClient.verify_bundle`,
`RegistryResolver(client, bundles=...)`, `framemark bundle`, `framemark verify --bundle /
--offline`, `GET /v1/jobs/{id}/anchor`. A proof bundle lets a verifier check an anchor
without asking the registry about the video, and offline.

*Format.* A versioned JSON file next to the manifest, `clip.anchor.json`, where receipts
already went. It keeps every receipt field at the top level, so readers of the old receipt
still work, and adds the proofs:

```json
{"format": "framemark-proof-bundle/1", "registry": "https://...", "creator_id": "example.com",
 "seal_hash": "<hex>", "index": 7, "logged_at": "...", "batch_index": 0,
 "batch_root": "<hex>", "batch_size": 1, "batch_proof": ["<b64>", "..."],
 "checkpoint": {"origin": "...", "tree_size": 9, "root_hash": "...", "timestamp": 1764331200,
                "signatures": ["..."]},
 "anchor_entry": {"index": 7, "leaf_b64": "...", "inclusion_proof": ["..."]},
 "entries": [{"index": 0, "leaf_b64": "...", "inclusion_proof": ["..."]}, "..."],
 "bundled_at": "..."}
```

- `checkpoint` is a signed tree head, with any witness cosignatures.
- `anchor_entry` is the anchor leaf with its inclusion proof under that head; `batch_proof`
  proves the seal is in the anchored batch.
- `entries` is the creator's whole chain as of that head, each with its inclusion proof. It is
  the same data `GET /v1/registry/anchors/{seal_hash}` serves (`RegistryLog.anchor_proofs`).
- A file without `format` is a plain receipt from before bundles; `framemark bundle` upgrades
  it.

*Making one.* Bundles are made by the creator, who already told the registry about the seal
when anchoring it:

- `framemark sign` (when it anchors) and `framemark anchor` fetch the anchor's proofs right
  after anchoring and write the bundle. If that fetch fails they write the bare receipt and
  print `framemark bundle <path>`.
- `framemark bundle TARGET...` creates or refreshes the bundle of an anchored video. TARGET is
  the signed video, its manifest, or an existing `.anchor.json`. It verifies the bundle
  against the pinned log key before writing it. Refreshing moves the tree head forward, so
  offline checks also cover revocations logged since. Re-publish the refreshed file.
- The same bundle also goes into the signed MP4's `udta` metadata, under the tag
  `framemark_proof_bundle` (gzip+base64 of the compact JSON; distinct from
  `framemark_segments`). `sign` and `anchor` write it into the signed video next to the
  manifest (`clip.segments.json` → `clip.mp4`, `clip.manifest.json` → `clip_signed.mp4`);
  `bundle` rewrites it, by a stream-copy remux with no re-encode, keeping other tags. A remux
  keeps it; a platform re-encode drops it, as it drops the segment manifest. Hosted signing
  embeds it too, right after the job's anchor (best effort; `GET /v1/jobs/{id}/anchor` still
  serves it).
- *Other boxes.* ffmpeg does not carry top-level boxes it doesn't know (a C2PA manifest store
  in a `uuid` box, for one) through a remux. Before replacing the file, the embed compares
  those boxes, contents included, before and after; if any would be lost or changed, it keeps
  the original file and the bundle stays sidecar-only, with a warning. `sign` therefore
  writes the C2PA record last, after anchoring has embedded the bundle. A later `framemark
  bundle` refresh of a video with a C2PA record updates the sidecar only: re-signing the record
  needs the creator's key, which `bundle` doesn't take.
- *Size.* ffmpeg takes the value as one `-metadata` argument, and Linux caps a single argument
  at 128 KiB; an `udta` string atom (32-bit size) is not the limit. Compressed, a bundle is a
  few hundred bytes per chain entry, so a chain of hundreds of entries fits. Above 120,000
  characters (`bundle.MAX_EMBEDDED_CHARS`) the bundle stays sidecar-only, with a warning.
- *Reading.* `load_bundles` (verify, player, viewer) reads the metadata of the video it is
  given as well as the sidecars. The embedded copy is checked exactly like the sidecar
  (`verify_bundle`); a tampered one fails. If a sidecar covers the same seal, the sidecar wins
  (it is usually the fresher one), and `verify --verbose` says so when they differ.
- Hosted signing: `GET /v1/jobs/{id}/anchor` returns the job's bundle, built from the
  server's log with a fresh tree head on each request (`JobResponse.anchor` is still the
  receipt).

*Checking one.* `RegistryClient.verify_bundle(bundle, seal_hash, public_key_b64,
offline=...)` runs the same checks as a live anchor lookup. It shares
`_check_anchor_proofs` with `find_anchor`, and nothing about the trust rules is forked:

1. The tree head's signature against the pinned log key, plus the witness cosignatures if
   the client requires them (`min_witnesses`). Online, the head must also be consistent with
   the newest head the client trusts. That check asks for a consistency proof by tree size,
   which doesn't name the seal. Offline, a head for a tree size the client already trusts
   must have the same root.
2. Every inclusion proof, then a replay of the chain through `apply_entry`.
3. `check_anchor` on the anchor: the batch proof, that the anchoring key is the seal's key,
   that it was active and the identity fresh when the anchor was logged, and that `logged_at`
   fits its neighbors and the tree head.

A tampered bundle fails with `RegistryVerificationError`: a bad proof, an edited chain entry
or anchor leaf, a different log key, missing witnesses, or a receipt that doesn't match its
anchor entry. The key is then untrusted. A bundle for another seal is ignored, and one moved
onto another seal fails the batch proof.

`RegistryResolver(client, bundles=[...])` (or `add_bundle`) holds bundles by seal hash.
`anchor_status` then works like this:

- **Online.** The creator lookup is live as always, so freshness and revocation stay TLS-like.
  If the key's status needs an anchor (`ANCHOR_LOOKUP_STATUSES`), the bundle's anchor is
  checked *instead of* `GET /v1/registry/anchors/{seal_hash}` and judged by `evaluate_key`
  against the **live** state. A revocation for compromise logged after the bundle was made,
  with `compromised_since` before the anchor, therefore still gives `revoked`. The registry
  never learns which video is being checked. If the bundle's anchor doesn't count (another
  key, or identity not fresh then), the resolver falls back to the live lookup. If the bundle
  is tampered with, it doesn't fall back: the result is untrusted and the error is kept.
- **Offline** (the registry is unreachable, or `framemark verify --offline`). The bundle
  alone decides, using the same `evaluate_key` over the bundled chain, settled at the
  verifier's clock and under its attester policy. If a cached lookup is newer than the bundle,
  its state is used instead. A trusted outcome becomes the new status **`anchored_offline`**:
  trusted with a note (`NOTED_STATUSES`). The result is VALID with `notice: checked_offline`,
  and `anchor.checked_through` holds the bundle's tree head time. It is shown amber, never
  green: "checked offline: revocations after <checked_through> not checked". An untrusted
  outcome the bundle already shows, such as a compromise from before the anchor, stays
  untrusted (`revoked`). `log_stale` doesn't apply offline: an old tree head is the point,
  and its age is in the label.

Surfaces:

- `framemark verify` auto-detects `<name>.anchor.json` next to the video or manifest
  (including `clip.anchor.json` for `clip_signed.mp4`), or takes `--bundle PATH`.
  `--offline --log-key KEY` contacts nothing and prints "TRUSTED (checked offline:
  revocations after … not checked)" in yellow, exit 0. The segment path (`_verify_segments`,
  `SegmentStreamVerifier(manifest, resolver=...)`, `VideoVerifier.verify_segments`) gets the
  same answer from the same resolver.
- `framemark-player` / `framemark-viewer` take `--bundle` (default: auto-detected) with
  `--registry`. Offline they show the HUD state `noted` with the identity text "checked
  offline, revocations after …". Offline use needs a pinned `--log-key`, since the log key
  can't be fetched.

*What a bundle can't show, and the trade-off.* A bundle is a snapshot of the log at its tree
head, so offline verification is "trusted as of `checked_through`":

- Anything logged after the tree head is invisible offline, most importantly a later
  revocation for compromise whose `compromised_since` predates the anchor. The status name and
  label say so, and as soon as the verifier is online the live lookup catches it. Freshness
  and revocation stay online properties, like OCSP for TLS. Offline is the fallback, not a
  replacement.
- Whoever hands over the bundle chooses the snapshot. They can give an old bundle, or drop
  the newest entries of the chain. Dropping a middle entry breaks the `prev` chain, so only a
  suffix can be dropped, and without a verifiable map (phase 3) a plain log can't prove that a
  chain is complete. So `checked_through` is the newest time the bundle *could* cover. The
  firm guarantee is what `check_anchor` proves: the key was the creator's, active and
  unexpired, and the identity was fresh, when the anchor was logged. A thief who steals a
  key, anchors a forgery and makes a bundle before the owner revokes the key fools offline
  verifiers, though never online ones. Verifiers that can go online should.
- Offline verifiers need the log key pinned in advance, and witness keys if they require
  cosignatures. A bundle can't vouch for its own log.
- Online with a bundle, the registry still sees the creator lookup (by creator id, as for
  every video) and a consistency proof request by tree size. It never sees the seal hash.

### 4.7 Resolution and caching in verifiers and the SDK

```python
from framemark.registry_client import RegistryClient, RegistryResolver
from framemark.sdk import VideoVerifier

client = RegistryClient("https://registry.framemark.example",
                        log_public_key_b64=PINNED_LOG_KEY,
                        cache_path="~/.cache/framemark/registry.json")
# Proof bundles next to the video (§4.6) replace seal lookups, and work offline.
from framemark.bundle import load_bundles
verifier = VideoVerifier(RegistryResolver(client, bundles=load_bundles("clip.manifest.json")))
result = verifier.verify_manifest("clip.manifest.json")
result.key_status   # "active" | "retired" | "delegated" | "anchored" (trusted) |
                    # "anchored_identity_stale" | "anchored_offline" (trusted, with a notice) |
                    # "retired_unanchored" (warning) | "revoked" | "expired" |
                    # "pending" | "disputed" | "unregistered" | "identity_stale" |
                    # "identity_failed" | "log_stale"
result.reason       # e.g. "key_revoked", "identity_stale", "log_stale", "key_retired_unanchored"
                    # (None when trusted)
result.notice       # "identity_not_current" with "anchored_identity_stale": show amber
                    # "checked_offline" with "anchored_offline" (result.anchor["checked_through"])
result.anchored_at  # with an anchor: the seal's trusted signing time (§4.6)
```

`RegistryClient.lookup(creator_id)`:

1. Fetch `GET /v1/registry/creators/{id}` → checkpoint + the creator's entries with
   inclusion proofs.
2. Verify the checkpoint signature against the pinned log key (and witnesses, if
   configured); verify consistency with the cached checkpoint.
3. Verify every inclusion proof and replay the entries through the same state machine the
   server uses. Any failure is an error, never a silent fallback.
4. Cache the derived state with a TTL (default 1h) in memory and optionally on disk.
   When offline, a stale cached state is returned and flagged `stale=True`, but only until
   the signed tree head behind it is older than `TrustPolicy.max_log_age` (§4.11). A cached
   answer that would make a key untrusted for freshness reasons is re-fetched once first.

The `VideoVerifier` uses the key embedded in the seal/manifest **only** if the registry
says that key belongs to the claimed `creator_id`, is `active` or `retired` (or is revoked or
expired but this video's seal was anchored before that: `anchored`), and the identity and
log data are fresh (§4.11). Anything else is never `VALID`. This closes T3.

Privacy: verifiers talk to the registry or any mirror, not to the publisher's server
(fixes the T4 leak). Phase 2 lets players bundle a signed snapshot of popular creators,
and lets a signed video carry its own *proof bundle* (entries + inclusion proofs +
checkpoint) so verification needs no network at all — exactly how Sigstore bundles work.

### 4.8 How this compares

| | framemark registry | C2PA | Sigstore (Fulcio + Rekor) |
|---|---|---|---|
| Identity root | Domain control (DNS/HTTPS), later platform links | X.509 certs from CAs on the C2PA trust list | OIDC identity (Google, GitHub, …) → short-lived cert |
| Key lifetime | Long-lived device keys with logged rotation | Long-lived certs, CRL/OCSP | Ephemeral keys, minutes |
| Transparency | Append-only Merkle log of key bindings + witnesses | None for certs beyond CT for TLS; manifests aren't logged | Rekor log of signatures; CT log for Fulcio certs |
| Where provenance lives | Per-frame signatures in pixels + manifest | JUMBF manifest in file metadata (stripped by most re-encoders) | Detached bundle |
| Survives re-encoding | Yes (chromawave/QR overlays) | Generally no (soft-binding watermarks optional) | N/A (byte-exact artifacts) |
| Onboarding | One command, free | Buy/obtain a cert, tooling support | Log in with OIDC, free |

What we borrow: Sigstore's log design, bundles and witness model; CT's Merkle tree and
monitoring culture; C2PA's vocabulary so we can *export* framemark provenance as a C2PA
manifest (with a framemark assertion pointing at the log entry) for tools that read C2PA.
Unlike Sigstore we keep long-lived keys, because viewers need to recognize a creator
across years of videos rather than a single build, and per-frame signing happens offline.

**C2PA: interoperate, don't compete.** C2PA is the industry's "SSL for media", backed by
Adobe, Microsoft, Google and camera makers, with its own trust list of certificate
issuers. Being an identity provider for media means either fighting that ecosystem or
plugging into it. We plug in:

- framemark becomes a C2PA-compatible issuer: for a registered creator it issues an X.509
  signing certificate whose identity (and assurance level) is backed by the registry, and
  applies to join the C2PA trust list.
- Signed output carries both a C2PA manifest (read by existing tools, Content Credentials
  UIs, camera and editing software) and framemark's per-frame signatures.
- Our edge is what C2PA lacks: signatures that survive re-encoding and re-upload (C2PA
  metadata is usually stripped by platforms), a public transparency log of identity
  bindings, and low-friction onboarding. The framemark in-picture tag can serve as a C2PA
  "soft binding" that points back to the full provenance.

This moves C2PA interop from phase 3 to phase 2.

### 4.9 Multiple attesters and trust policy

If framemark alone decides who is who, the system has a single root of trust again.
So identity statements are open to more than one attester:

- An **attester** is a registered party with its own key whose `attest` records the log
  accepts: framemark itself, and later newsrooms' associations, platforms, universities,
  or identity-verification companies.
- Verifiers apply a **trust policy**: which attesters they accept for which levels.
  The SDK ships a default policy (framemark plus vetted partners); platforms and players
  can narrow or extend it, as browsers do with root CA stores.
- The log makes every attester's statements public, so a careless or dishonest attester
  is visible and can be dropped from policies.
- The same policy governs `resolve_dispute` rulings (§4.6). A verifier that drops an
  attester also stops honoring its rulings. Identities that attester ruled on show as
  `contested` instead of silently changing hands.

framemark remains the main attester and the easiest path; its credibility comes from
being one auditable participant, not the only one.

### 4.10 Services around the protocol

The open protocol (record formats, log, verification) is what makes the trust credible.
The services around the protocol are run to make it usable, free for everyone. The clients that use them (CLI, SDK, extension) are open
source and check every answer against the public log.

| Service | For | What it does |
|---|---|---|
| Registry and log operation, mirrors, witnesses | Everyone | Free to read; anyone can copy and check the log |
| Identity verification above `domain` (organization, person) | Creators, newsrooms, brands | Stronger assurance levels, like OV/EV certificates |
| Trusted timestamping (`anchor`) | Anyone who signs | Keeps a video verifying after its key is compromised, rotated or expired |
| Hosted and pipeline signing via delegated keys | Creators without their own tooling, encoders, CDNs | Signing without local tools; the creator keeps their root key |
| Verification SDK, API and player badges | Platforms, players, browsers | Checking a video anywhere it plays |
| Key management: teams, devices, rotation, monitoring and alerts, audit | Organizations | Keys for many people and machines |
| C2PA-compatible certificates | Anyone in the Content Credentials ecosystem | Interop with Content Credentials |

### 4.11 Recent validity, revocation and expiry (implemented)

Browsers don't trust a TLS certificate just because it was valid once: it has to be
unexpired, unrevoked and backed by recent revocation data (short lifetimes, OCSP). The
registry applies the same idea. A key is trusted only while all of these hold:

1. The key belongs to the creator and is `active`, `retired` or `delegated` (not `revoked`,
   `expired`, `pending` or `disputed`). A `revoked` or `expired` key is trusted for one video
   only if that video's seal was anchored before the key's cut-off: status `anchored` (§4.6).
   A `retired` key is fully trusted for one video only if its seal was anchored before the
   retirement, or the key was retired before `retired_cutover`; otherwise that video is the
   warning `retired_unanchored`.
2. The **identity proof was re-verified recently**: `verified_at` is within the identity
   window, and the registry's latest re-check didn't fail. **Except for anchored videos:** an
   anchor counted in rule 1 (or any anchor by a still-active key) was logged while the
   identity was fresh (`check_anchor` checks this), so the video stays trusted with the note
   `anchored_identity_stale`. Un-anchored videos, new signing (hosted jobs, `resolve`) and the
   creator's current badge still need a fresh identity.
3. The **registry data is recent**: the signed tree head behind the answer is newer than
   `max_log_age`. This applies to anchored videos too, except offline verification from a
   proof bundle, which reports `anchored_offline` with the tree head's time instead (§4.6).

| Key now | Seal anchored in time? | Identity now | Status | Verdict | Shown as |
|---|---|---|---|---|---|
| active / delegated | either | fresh | `active` / `delegated` | VALID | green "Verified" |
| active / delegated | yes | stale or failed | `anchored_identity_stale` | VALID, `notice: identity_not_current` | amber "identity verified at signing, not currently verified" |
| active / delegated | no | stale / failed | `identity_stale` / `identity_failed` | UNVERIFIED / INVALID | red |
| retired | yes, before the retirement | fresh | `retired` | VALID | green, "signed before the key was retired" |
| retired before `retired_cutover` | no | fresh | `retired` | VALID | green, "key since retired" |
| retired at or after `retired_cutover` | no (or after the retirement) | fresh | `retired_unanchored` | UNVERIFIED, `reason: key_retired_unanchored` | amber "partly unverified" |
| revoked / expired | yes, before the cut-off | fresh | `anchored` | VALID | green, "signed before the key was revoked / expired" |
| revoked / expired | no | any | `revoked` / `expired` | INVALID | red |
| retired / revoked / expired | yes (as above) | stale or failed | `anchored_identity_stale` | VALID, `notice: identity_not_current` | amber, as above |
| retired, no anchor | — | stale / failed | `identity_stale` / `identity_failed` | UNVERIFIED / INVALID | red |
| *offline*: any, from the proof bundle's chain | yes, per the bundle | per the bundle | `anchored_offline` | VALID, `notice: checked_offline` | amber "checked offline: revocations after … not checked" |

"In time" includes the identity: an anchor logged while the identity was already stale or
failed doesn't count for anything (§4.6, "Verifying").

**Policy** (`framemark.registry.TrustPolicy`; server env vars in brackets):

| What | Lifetime / window | Enforced by | How it's refreshed |
|---|---|---|---|
| Identity re-verification, domains | **30 days** (`FRAMEMARK_DOMAIN_MAX_AGE_DAYS`) | every verifier | The registry re-checks DNS / `.well-known` every **7 days** (`FRAMEMARK_REVERIFY_AFTER_DAYS`, sweep every `FRAMEMARK_REVERIFY_INTERVAL` s, on one worker at a time, §4.12). A failure is logged only after **72 h** of continuous failure (`FRAMEMARK_REVERIFY_GRACE_HOURS`). The owner can refresh any time with `framemark reverify`. |
| Identity re-verification, platform accounts | **90 days** (`FRAMEMARK_PLATFORM_MAX_AGE_DAYS`) | every verifier | Needs the owner to sign in again on `/claim` (the registry can't re-run OAuth alone), so the window is longer. Confirmed alert addresses are emailed **14 and 3 days** before (`FRAMEMARK_PLATFORM_REMINDER_DAYS`, §4.3 "Email alerts"). |
| Signed tree head / lookup | **24 hours** (`FRAMEMARK_MAX_LOG_AGE_HOURS`) | every verifier | The server re-signs its tree head at least hourly even with no new entries (whichever worker serves a stale head re-signs it under the write lock, §4.12). Clients re-fetch after the cache TTL (1 h). |
| Device keys (`register`, `rotate`, `add_key`) | **no hard expiry**; rotation nudged about **once a year** | — | `framemark rotate`. Old anchored videos stay valid (`retired`); un-anchored ones get the `retired_unanchored` warning. The yearly nudge is a phase 2 alert. |
| Retired-key cut-over | **2026-11-28T00:00Z** (`retired_cutover`, `FRAMEMARK_RETIRED_CUTOVER`, ISO-8601, UTC when no offset) | every verifier | Fixed: keys retired before it keep the old unbounded `retired` pass, so videos signed before anchoring became the default don't change verdict. Clients use the default; change it only together with the server. |
| Delegated / hosted signing keys (`delegate`) | **days to weeks** (creator's choice, default 7 days; **hard cap 30 days**, `DELEGATE_MAX_LIFETIME`) | every verifier (`expired`); the log rejects longer ones | `framemark delegate` or `/claim` again: a fresh operator key and record each time. |
| Short-lived owner keys (`add_key` with `expires_at`) | set by the creator | every verifier (`expired`) | Add a new key. |
| Attestations (verified organization / person) | **1 year** (reviewer default) | every verifier (badge disappears) | Re-review. |

**Reason codes.** The SDK (`VerifyResult.reason`), `POST /v1/verify/manifest` (`reason`),
`framemark verify --registry`, the player/viewer identity pill and the monitor's identity bar
(`framemark-debugger --registry`) all report the same codes (`framemark.sdk.UNTRUSTED_STATUSES`,
`WARNING_STATUS_REASONS` and `NOTED_STATUS_NOTICES`; `framemark.sdk.status_verdict` gives the
presentation of any status). The three GUIs share one mapping,
`framemark.identity.describe_identity`, and pass the video's seal or segment manifest to the
registry check so its anchor counts there too. A stale or untrusted key is red in all of them,
a warning or a note is amber, and only a plainly trusted key is green:

| Reason | Verdict | Meaning |
|---|---|---|
| `key_revoked` | INVALID | Compromised, lost, transferred with a domain, or removed by a dispute ruling, and this video's seal wasn't anchored before that |
| `key_expired` | INVALID | A delegate or short-lived key past its `expires_at`, and this video's seal wasn't anchored before that |
| `key_pending` | INVALID | Time-locked re-registration not yet in effect |
| `key_disputed` | INVALID | Touched by a dispute ruling from an attester the verifier doesn't trust |
| `key_unregistered` | INVALID | Not this creator's key (impersonation) |
| `identity_failed` | INVALID | The registry's latest re-check failed (domain lapsed, record removed) |
| `identity_stale` | UNVERIFIED | No successful re-verification within the window |
| `log_stale` | UNVERIFIED | The signed tree head behind the answer is older than `max_log_age` |
| `key_retired_unanchored` | UNVERIFIED (warning) | Retired at or after the cut-over, and this seal wasn't anchored before the retirement. The signatures are still checked: amber "partly unverified" if they hold, INVALID if not. `framemark verify --registry` exits 3 |
| `partial_frames` | UNVERIFIED (warning) | Segment format v3 video checked frame by frame (`VideoVerifier.verify_segment_video`, or `POST /v1/verify/manifest` with `video`): every frame matches, but some only except where something is drawn over their edges (captions, app UI), so the hidden parts weren't checked. `VerifyResult.partial_frames` / `tile_share` (median share of tiles matched) and the same fields in the API. Amber "PARTLY UNVERIFIED"; `framemark verify` exits 3. An untrusted key outranks it (red). Never a plain green pass |
| `cropped_frames` | UNVERIFIED (warning) | Segment format v4 video (crop hashes, the default from 720p) checked frame by frame: every frame matches, but as a vertical or square crop of the signed picture, so what was cut away wasn't checked (docs/verification-markers.md, "Vertical and square crops"). `VerifyResult.cropped_frames`. Amber "CROPPED" (HUD state `cropped`); `framemark verify` exits 3. Takes precedence over `partial_frames`; an untrusted key outranks it (red). Never a plain green pass |
| *(notice)* `identity_not_current` | VALID | `key_status: anchored_identity_stale`: anchored while the identity was verified, not verified now. `VerifyResult.notice` / `notice` in the API; amber "identity verified at signing" in the GUIs (HUD state `noted`), yellow "TRUSTED (identity verified at signing, not currently verified)" from the CLI (exit 0). Never a plain green pass |
| *(notice)* `checked_offline` | VALID | `key_status: anchored_offline`: checked offline from a proof bundle; `anchor.checked_through` is its tree head time, and revocations logged after it weren't checked. Amber in the GUIs (HUD state `noted`, identity "checked offline, revocations after …"), yellow "TRUSTED (checked offline: revocations after … not checked)" from the CLI (exit 0). Never a plain green pass |

Stale data is UNVERIFIED rather than INVALID because it can't be confirmed either way. Both
are shown as untrusted, and neither is ever VALID. Anchored videos from revoked or expired
keys verify (`key_status: "anchored"`, VALID, with `anchored_at`), as do retired keys' videos
anchored before the retirement and, under the cut-over, every video of a key retired before
it. An anchored video whose identity has since lapsed stays VALID with the
`identity_not_current` notice.

**Delegation is always visible.** When the signing key is a delegate key, `key_status` is
`delegated` and every surface says so: `VerifyResult.delegation` (operator, authorizing key,
expiry, scope) and `VerifyResult.signed_via`; `delegation` and `signed_via` in
`POST /v1/verify/manifest`; "TRUSTED — signed via <operator> for <creator> (delegated key,
expires …)" from `framemark verify --registry`; and "signed via <operator> for <creator>" in
the player and viewer identity pill (`identity.registry_check`). Untrusted results keep
`delegation` too, so "key_expired" can say whose delegation it was.

**Why transfers and lost keys now fail old videos.** A video signature carries no trusted
time. A key that may now be held by someone other than the owner (stolen, lost and found,
or kept by a domain's previous owner) could sign new videos that look old. So those keys
are `revoked`, not `retired`, and everything they signed stops verifying, **except videos
whose seals were anchored** before `compromised_since` (or before the revocation when no
`compromised_since` is given). Videos signed by an expired delegate key work the same way:
anchored before `expires_at` means they still verify. Un-anchored videos from such keys fail,
because nothing tells them apart from forgeries. See §4.6 "Seal anchoring".

### 4.12 Deployment (operator's notes, not in this repository)

How the registry server stores its data and scales across workers and hosts is operational
detail of the hosted service. Nothing in the protocol depends on it: clients check the log's
signatures and consistency against the pinned key whatever the server runs on.

### 4.13 Registry longevity: witnesses and mirrors (implemented; commitments adopted)

Seal anchoring promises that a video signed with a then-valid key stays trusted
indefinitely (`anchored`). That holds only while the log stays readable and honest. If the
operator disappears, nobody can fetch the anchors. If it forks the log (shows different
histories to different clients), no single client can tell. Witnesses address the fork and
mirrors address the disappearance.

**Witnesses** (`framemark/witness.py`, `framemark/api/routes/witnesses.py`):

- The operator registers each witness's Ed25519 public key with
  `POST /v1/admin/witnesses` (`Authorization: Bearer $FRAMEMARK_ADMIN_TOKEN`; or
  `framemark witness add`). Witnesses can't register themselves. `DELETE
  /v1/admin/witnesses/{key_id}` removes one: its cosignatures stop being accepted and served,
  but stay on record. `GET /v1/registry/witnesses` lists the active ones, for discovery only.
  Clients pin the witness keys they trust.
- A witness (`framemark witness run REGISTRY --key witness.pem --log-key PINNED`) keeps its
  own state: the last head it verified (size, root, timestamp). Each run fetches the latest
  head and checks the log's signature against the pinned key. A larger head must come with a
  valid consistency proof from the witnessed size. A head the same size must have the same
  root. A smaller head is refused, and so is one timestamped more than 5 minutes ahead. A
  refused head is never cosigned and the state is left alone, so later runs keep refusing that
  fork. The refused head, signed by the log key, is appended to `<state>.evidence.jsonl` as
  proof, and the command exits 2. If a head passes, the witness signs its body (the same bytes
  the log signs) and POSTs it to `POST /v1/registry/cosign`.
- The server accepts a cosignature only from an active witness (otherwise 403
  `unknown_witness`), over a head signed with its own log key whose root matches its own tree
  at that size (otherwise 409 `inconsistent_head`), and only if the signature verifies (otherwise
  422 `bad_cosignature`). Cosignatures are stored per exact head (`registry_cosigned_heads`,
  `registry_cosignatures`), because the hourly refresh re-signs a head with a new timestamp,
  which is a new body to sign.
- `GET /v1/registry/checkpoint` (and every response that embeds a head) appends the
  cosignatures collected for exactly that head to `signatures`, after the log's own. That is
  the shape `Checkpoint.verify(..., witness_keys, min_witnesses)` already checks. With no
  witnesses registered, nothing changes.
- New entries make a new head with no cosignatures until the witnesses' next run. A client
  that requires them (`RegistryClient(witness_keys=..., min_witnesses=k)`) therefore asks
  for `GET /v1/registry/checkpoint/witnessed?min=k&key_ids=...`, the newest head with `k`
  cosignatures from its pinned witnesses. It then reads `/creators/{id}?tree_size=N` and
  `/anchors/{hash}?...&tree_size=N`, which serve the log as of that head. Entries newer than the
  witnessed head stay invisible to that client until they are witnessed, which is the
  guarantee it asked for. A client without `min_witnesses` makes exactly the requests it
  made before.

**Mirrors** (`framemark/mirror.py`):

- `framemark mirror sync REGISTRY DIR --log-key PINNED` copies the full log into static
  files: `mirror.json`, `checkpoint.json` (latest head with its cosignatures),
  `witnessed.json` (newest witnessed head), and `entries/NNNNNNNN.json` pages of 256 entries.
  Anchor batches carry their per-seal lists (`seal_hashes`), so the mirror can serve
  lookups by seal hash. Those lists aren't part of the signed log, but every batch proof is
  checked against the signed batch root. `GET /v1/registry/entries` now includes them for
  that reason. Each sync checks the head signature, rebuilds the tree from every entry,
  replays every record, and checks that the new head is consistent with the one already
  mirrored. A fork or rollback is refused (exit 2) and nothing is written. Any static host
  can serve the directory: a bucket, GitHub Pages, a university web server.
- `RegistryClient.from_mirror(url_or_dir, PINNED, ...)` and `framemark verify
  --registry-mirror URL --log-key PINNED` read a mirror. `MirrorTransport` answers the
  registry API from the static files and builds inclusion and consistency proofs locally.
  The client verifies them exactly as it verifies the registry itself: the head against the
  pinned log key (and witnesses, if required), and every proof against that head. With a
  shared `cache_path` (the CLI shares `~/.framemark/registry-cache.json`), a mirror's head
  must also be consistent with heads the client saw from the registry or another mirror. A
  different root for a size it has seen is reported as a split view. A mirror that is behind
  the client's newest head can't prove consistency, so the client treats it as unavailable
  and falls back to its cache. A mirror can withhold or lag, but it can't forge anything. The
  log key must be pinned: a mirror's own copy of it proves nothing.

#### Longevity commitments: **adopted 2026-11-28**

This is the minimum the operator commits to, so that "anchored videos stay valid
indefinitely" is a promise someone other than the operator can keep. No witnesses or
mirrors are recruited yet, so nothing here is enforced yet. In particular, client defaults still have `min_witnesses=0`: production has no
witnesses, and requiring them would make every verification fail.

| Commitment | Minimum | Why |
|---|---|---|
| Independent witnesses | **3**, run by different organizations (e.g. a newsroom, a university, a platform), none controlled by the operator, on different hosting providers | A 2-of-3 quorum survives one witness being down or compromised. Fewer than 3 means one outage stops verification for witness-requiring clients |
| Cosign frequency | **every 10 minutes** per witness (cron or `--every 600`), and alerting on exit 2 | Heads are re-signed hourly and new entries make new heads. With a 10-minute cadence, witness-requiring clients see new records (revocations most of all) within about 10 minutes |
| Mirrors | **2**, on infrastructure independent of Railway and of each other: one run by the operator on a different provider, and one run by a third party. Each syncs **at least hourly** | One mirror run by someone else keeps the log readable if the operator vanishes. The operator's own off-Railway mirror covers a Railway account loss |
| Snapshots | A **quarterly** copy of a mirror into a long-term archive (e.g. an institutional repository or the Internet Archive) | Outlives any one mirror operator |
| Client default `min_witnesses` | **Keep 0 now. Switch to 2** (with the 3 witness keys pinned in the SDK and CLI) only after all 3 witnesses have cosigned continuously for **30 days** | Turning it on before witnesses are reliable would turn their outages into verification failures |
| Shutdown | If the operator stops, it publishes a final signed head, keeps mirrors up, and hands the log key to nobody. The final head is cosigned like any other | Clients keep verifying from mirrors against the last head. No new entries can appear |


### 4.14 Manifest store: segment manifests by `video_tag` (implemented)

**Problem.** Platform re-encodes strip MP4 metadata. A re-uploaded `dctmark` or `edgestrip`
copy keeps its in-picture tag, but the signed `SegmentManifest` is gone, so nothing could
verify it (docs/threat-model-adoption.md §4, roadmap P8b).

**Design.**

- `POST /v1/manifests` takes a `SegmentManifest` as JSON. The server parses it, checks every
  segment signature, the chain and the seal, and checks that the signing key is one the
  registry trusts for the manifest's `creator_id` (`ServerResolver.anchor_status`: trusted,
  noted or warning status, an anchor counting as for `/v1/verify`). It stores the
  re-serialized manifest keyed by (`video_tag`, `registry.seal_hash`). 201 when new, 200 when
  already there. Body capped by `FRAMEMARK_MAX_MANIFEST_BYTES` (middleware and handler);
  rate-limited per client IP and worker by `FRAMEMARK_MANIFEST_POSTS_PER_HOUR` (default 120).
- **Per-creator quota.** A creator may have at most `FRAMEMARK_MAX_MANIFESTS_PER_CREATOR`
  manifests stored (default 10000; 403 `creator_manifest_quota`) and store at most
  `FRAMEMARK_MANIFEST_POSTS_PER_CREATOR_PER_DAY` new ones per 24 hours (default 500; 429
  `creator_daily_quota`). Both are counted in `segment_manifests` inside one transaction
  under the lock `segment_manifests:<creator>`, so every worker and host shares the count and
  concurrent posts can't both slip under it. A repeat of a stored manifest isn't counted.
- **Hosted signing publishes.** `POST /v1/jobs` takes `style` = `qr` (default), `dctmark` or
  `edgestrip`. A segment-style job signs with the core's `segment_sign` (what `framemark sign`
  uses), anchors, then stores its manifest in-process through `manifests.publish_manifest`,
  the same trust check and quota as `POST /v1/manifests` (the delegate key passes as
  `delegated`, or `anchored` after the delegation ends). Every hosted job embeds a C2PA record
  last when the `framemark[c2pa]` extra is installed. Publishing and C2PA are best effort.
- **Mirrors.** `GET /v1/manifests` lists every tag with its manifest count
  (`framemark-manifest-tags/1`, at most 65536 tags). `framemark mirror sync` copies the tags
  whose count changed into `v1/manifests/<tag>` (one page, `next: null`) and records the counts
  in `manifests.json`, dropping any manifest whose signatures don't verify. Lookups read a
  mirror at the same path: `verify --registry-mirror`, `--manifest-mirror`, and
  `RegistryClient.from_mirror(...).manifest_candidates(tag)`. Mirrored manifests go through
  `select_manifest` like any others, so a tampered mirror can hide a manifest but never make
  one pass.
- `GET /v1/manifests/{tag}` (4 lowercase hex digits) returns
  `{"format": "framemark-manifest-list/1", "video_tag", "manifests": [...], "next"}`, at most
  8 manifests a page, `?after=<seal hash>` for the next. Stored rows are parsed again before
  they are served.
- **Collisions are normal.** `video_tag` is 16 bits (`frametag.py`), so unrelated videos share
  tags (about one in 65,536 pairs; with a million manifests, ~15 per tag). The server keeps
  every manifest and returns all of them. It never picks one.
- **The client picks** (`framemark.manifest_lookup.select_manifest`): a candidate must carry the
  decoded tag, verify (signatures, chain, seal), match at least 80 % of the first 90 frames'
  pHashes, and pass the verifier's key check (`--key`, or `registry_verdict` not
  "untrusted", or the player's identity check). The key check runs last, so a forger who
  copies the pHashes under their own key can't crowd out the real manifest. The chosen one
  then goes through the same full verification as a sidecar. With no key check available
  (no `--key`, no registry) nothing is fetched, so a lookup can never produce a weaker
  verdict than having no manifest.
- **The server is only a mirror.** The list format is a static file: any host or directory
  with `v1/manifests/<tag>` serves the same thing (`verify --manifest-mirror URL|DIR`,
  `FRAMEMARK_MANIFEST_MIRROR`). A hostile server or mirror can withhold manifests (the video
  is then unverifiable, exit 1) but can't make one pass. Fetched lists are cached under
  `$FRAMEMARK_HOME/cache/manifests/<tag>.json` and re-checked on every use.
- **Privacy.** A 16-bit tag hides a video only among the others that share it, and with a small
  store none do. So lookups ask for a whole bucket of tags (`/v1/manifest-buckets/<prefix>`,
  `all` while the store is small) and pick the tag locally; see §4.18. A sidecar or `udta`
  manifest avoids the lookup entirely, and a proof bundle avoids the anchor lookup; a mirror
  (or a local mirror directory) moves the lookup off the registry. The registry's own access
  log names route templates, never a tag (§4.18).

**Who can write, and what they can do.** Only a holder of a key the registry trusts for the
creator can add a manifest, and only under the tag of a manifest they signed. They can't
change or remove anyone's manifest. A creator could flood their own tags; the rate limit and
the size cap bound that. Not done: a per-creator quota, and expiry of manifests whose key was
later revoked without an anchor (clients reject them anyway).

---

### 4.15 "First signed by": a fingerprint index of anchored manifests (implemented, phases 1 and 2)

**Problem.** A re-encoded copy of a signed video, re-signed under another creator's key,
verifies as that creator's video: every signature is genuine. Its pHashes still match the
original's (threat-model-adoption §1: 100 % of frames after a re-encode), so the registry can
notice that the footage was anchored earlier by someone else.

**Index.** `POST /v1/fingerprints` takes an anchored segment manifest (`framemark sign` and
`framemark anchor` send it after anchoring). The server checks its signatures and that its
seal hash is anchored by its creator with its own key (`RegistryLog.anchor_info`), then stores
`fingerprint.sample` (16 evenly spaced pHashes) with the creator, key, and the *anchor's* log
index and time (`fingerprint_samples`), plus one row per 16-bit prefix (`fingerprint_buckets`).
No auth: a submission can only record a true fact, and its time comes from the log, not the
request. Hosted signing makes per-frame seals only, so it indexes nothing yet.

**Lookup: k-anonymous prefixes (chosen) over a downloadable index.** The client sends the top
16 bits of its own sample's pHashes (at most 32 prefixes) to `GET /v1/fingerprints`, receives
every fingerprint in those buckets, and compares full hashes locally within the manifest's
pHash threshold (≥ 4 and ≥ half of the 16 sampled frames). Why this and not a download:

- The registry never sees a full hash of the video being checked, and 16 bits of a 256-bit
  hash identify nothing on their own. A downloadable index would reveal even less, but it
  grows with every anchored video, must stay fresh to catch new copies, and publishes every
  creator's sample in bulk to anyone. Prefixes keep both the query and the answer small.
- What it still leaks: the registry learns the buckets, and when the video is (a copy of) an
  indexed one it can guess which, since it holds the same samples. A match is then checked
  with `find_anchor`, which tells the registry which candidate matched. Lookups run only on
  `verify --registry`, the SDK with a registry resolver, and the player/viewer with
  `--registry`; nothing is asked offline or without a registry.
- Every reported match is re-checked against the log (anchor inclusion proof, batch proof,
  the creator's chain), so a lying server can hide a notice but can't invent an anchor or a
  date. The sampled hashes themselves are server-attested (the server checked them against
  the manifest when indexing); a server that lied about them could at worst attach a notice
  to footage that matches its lie, naming a real earlier anchor. That's one reason the
  notice is evidence only.

**When it shows.** The earliest anchored manifest by a *different* creator that matches, and
only if it was anchored before this manifest's own anchor (when the registry returns it).
Same creator: nothing. It never changes a trust status or exit code: the CLI prints it amber
under the verdict (level "noted"), the SDK sets `VerifyResult.first_signed`, and the player and
viewer show the identity pill amber ("suspicious") with "First signed by X on <date>".

**Abuse: stolen footage anchored first.** Anyone can anchor footage they didn't make before its
author does, and then the label names them. So the label is *evidence of an earlier
signature, never of authorship*, and every display says so
(`fingerprint.CAVEAT`: "evidence of an earlier signature, not of who made it: someone may
have anchored copied footage first"). Disputes about authorship stay with people (§4.3).

**Limits of phase 1.** Samples sit at fixed shares of the video, and pHash is a full-frame
hash: re-encodes and downscales match; crops, trims, overlays and mirrored copies don't.

**Phase 2: the frame index (implemented for trims and centered crops; roadmap #24, P7).** For
every manifest published to the manifest store (§4.14), the server also keeps one row per 6th
frame: (kind, 16-bit bucket, seal hash, `video_tag`, frame), where kind is `full` (the frame's
signed pHash) or `crop` (its signed crop-window pHash, format 4; `framemark.frame_index.index_rows`).
`GET /v1/fingerprints/frames?kind=crop&prefix=abcd&…` (at most 32 buckets) returns the rows in
those buckets (`{"format": "framemark-frames/1", "rows": [...]}`), never hashes.

- **Finding a manifest without a tag** (`manifest_lookup.lookup_by_frames`; `framemark verify`
  and the player/viewer use it when no tag decodes). The client sends 10 frames spread over
  what it read: the full-frame pHash, or for a square or narrower frame the crop window at the
  center of its crop strip and 3 px either side. Any query frame may match any indexed frame,
  so trimmed copies work. Candidates need at least 4 query frames hitting them in a plausible
  order (`frame_index.rank`); the best few are fetched by tag from §4.14 and must verify,
  match the frames with full hashes (80 %, as for a tag lookup) and pass the key check. The
  registry can hide a manifest this way, never make one verify.
- **"First signed by" for trimmed re-signs.** When phase 1 finds nothing, the client queries the
  `full` rows with its own manifest's frames; a candidate by another creator is fetched, must
  verify and contain this manifest's sampled frames (`fingerprint.matches`), and its anchor
  goes through `find_anchor` as above.
- **Measured** (`scripts/bench_frame_index.py`, [bench/frame-index.md](bench/frame-index.md),
  4 clips): a centered crop's bucket matches the signed window's on 85-93 % of frames and the
  nearest indexed frame's on 71-85 %; a lookup hits 8-10 of its 10 query frames for centered and
  trimmed crops, and 5-10 at 0.5 % off center. A bucket survives about 2 px of shift, so from
  ~1 % off center a crop may not be found from its pixels (0 hits on Apollo, 6-10 on the others);
  it still verifies with a manifest found another way.
- **Leaks:** as for phase 1, 16-bit buckets, at most 32 per lookup. Together they point at the
  likeliest indexed video, as any content lookup must; fetching the candidates by tag then
  tells the registry which ones were close. Only manifests their creators published are
  indexed.

Mirrored copies and arbitrary crops or zooms remain open.

### 4.16 Browser extension: what a viewer's lookups reveal *(proposal, pending adoption)*

**Problem.** The Chrome extension (roadmap #20, docs/extension.md) verifies the videos
people watch. Every network request it makes on their behalf can tell someone what they are
watching. The CLI asks the registry about one creator at a time (`RegistryClient.lookup`), and
that request names the creator of the video on screen.

**Options.**

1. *Per-creator lookups*, as the CLI does: `GET /v1/registry/creators/{id}` when a video needs
   checking. Small and always fresh, but the registry (and anyone on its logs) learns which
   creators each viewer watches, with timestamps.
2. *Scheduled sync of the whole log* from the registry or a mirror (§4.13): fetch every entry
   and the signed head, check them against the pinned log key, replay them with
   `apply_entry`, and evaluate keys locally. The registry learns only that an extension is
   installed and how often it syncs.

**Proposal: option 2.** The extension syncs the log on install and then about once a day,
incrementally: it keeps the entries it has, fetches only `entries?start=<its size>`, and checks
a consistency proof from its last head to the new one before replaying anything (a rollback
or fork is refused, as `framemark mirror sync` refuses it). Key checks then need no request at
all. Why this is affordable: on 2026-12-02 the production log had 2 entries, about 870 bytes
each as served; at that size 10 000 entries are ~9 MB the first time (much less compressed),
and a daily delta is a few kB.

What still leaks, and how it's limited:

- **Manifest lookups by `video_tag`** (`GET /v1/manifests/{tag}`, §4.14) still go out, but only
  after a CRC-valid tag has been read on 3 or more frames (`FOREIGN_MIN_FRAMES`), so unsigned
  videos cause no traffic. The 16-bit tag is shared by every video with the same prefix
  (k-anonymous), and answers are cached per tag.
- **Freshness**: a key revoked after the last sync still shows as trusted until the next one.
  The verdict panel shows the sync age, and `TrustPolicy` freshness windows apply to the
  synced head exactly as to a fetched one (an old head turns "noted"/stale, never green
  forever). "Sync now" is one click.
- **Mirrors and "registry off"**: users can pick a mirror (same static format) or turn the
  registry off; then only manifests found locally (MP4 `udta`, a sidecar fetched with the
  video) verify, and key status is "unregistered".
- **No telemetry** of any kind.

**When to revisit.** If the log grows past ~50 000 entries the first sync becomes too large for
an extension install. Then switch to per-creator lookups through k-anonymous buckets (the
prefix approach of §4.15 applied to creator ids), or ship a signed snapshot with the
extension and sync deltas from it. Phase 1 of the extension implements the sync; until this
section is adopted it can be swapped for option 1 without changing anything else.

**As built in phase 1 (2026-12-02; still pending adoption).** `extension/lib/sync.mjs` keeps
the log in `chrome.storage.local`: the signed head is checked against the pinned key, entries
past the last sync are fetched, their leaf hashes are folded into a stored Merkle frontier, and
the update is refused unless the result equals the signed root (a rollback, a fork or an edited
entry is refused, and the last verified copy is kept). Syncs happen only when the user runs a
check and the copy is over an hour old; there is no background polling, because the extension
has no `alarms` permission. Statuses turn `log_stale` 24 hours after the last verified head, as
in the SDK. The only request that depends on the video is `GET /v1/manifests/<tag>`, made only
after a CRC-valid tag was read on 3 or more frames. Two gaps against §4.15 and the CLI: the
"first signed by someone else" fingerprint lookup is not made (it would send content-derived
prefixes), and `chrome.storage.local`'s 10 MB quota caps the copy at roughly 10 000 entries;
past that, move it to IndexedDB or adopt the "when to revisit" options above.

**Phase 2 (2026-12-03; still pending adoption).** The in-page badge keeps the same rule on sites
the user opts into: each `<video>` is scanned for its tag in the page, and the first request for
it, `GET /v1/manifests/<tag>`, comes only after one tag was read on 3 frames
(`extension/lib/watch.mjs`; the service worker checks the same gate again). So the registry
learns a 16-bit tag only for signed videos the user plays, and never anything for unsigned ones.
Key checks still use the local log copy.

### 4.17 "Derived from": signed clips of other videos (implemented; roadmap #24)

**Problem.** Y publishes a clip, crop, reaction or compilation of X's signed footage and signs
it with Y's own key. Y's signature is genuine, but viewers can't tell the footage is X's, and
"first signed by" (§4.15) makes an honest clip look like a re-signed copy.

**Record.** `framemark-derived/1` (`framemark/derived.py`), signed with the key of Y's manifest:

```json
{
  "format": "framemark-derived/1",
  "derived": {"creator_id": "Y", "video_id": "…", "seal_hash": "<Y's manifest seal hash>"},
  "sources": [{
    "creator_id": "X", "video_tag": "abcd", "seal_hash": "<X's manifest seal hash>",
    "ranges": [{"derived": [0, 299], "source": [1200, 1499]}]
  }],
  "kind": "clip",
  "signature": "<hex Ed25519 over 'framemark-derived/1\0' + canonical_json(record without signature)>"
}
```

- `kind` is one of `clip`, `crop`, `edit`, `compilation`, `reaction`: wording only.
- Ranges are inclusive frame numbers, the same length on both sides (the clip keeps the
  source's frame rate). At most 16 sources and 512 ranges a source.
- The signature covers every field of the dict as read, so fields a later writer adds are
  covered without this reader knowing them. The pre-image is domain-separated from manifests,
  seals and registry records.
- **Binding.** The record names Y's creator id, video id and seal hash, and only the key of
  Y's manifest verifies it, so it can't be moved to another video.
- **Where it travels.** Inside Y's segment manifest JSON, as the top-level field `derived`,
  outside everything the manifest signs: the seal hash, the anchor and what older readers
  parse don't change, and the record goes wherever the manifest goes (sidecar, MP4 metadata,
  the manifest store §4.14). It is not anchored separately: Y's manifest is, and the record is
  bound to it. The manifest store checks the record before storing a manifest that carries one.

**Producing it.** `framemark sign --derived-from SOURCE [--derived-kind clip]`, where SOURCE is
X's manifest, X's signed video, or `TAG:SEAL_HASH` fetched from the registry (SDK:
`sign_segment_video(derived_from=[manifest])`). The ranges are found by matching Y's signed
full-frame hashes to X's (`derived.find_ranges`: the frame after the last match first, else all
of X's; runs of at least 15 frames, gaps of up to 5 absorbed). Signing refuses a source that
doesn't verify or that none of Y's frames match.

**Verifying it** (`derived.check`; the SDK's `VerifyResult.derived`, `framemark verify`, the
player and viewer through the registry check, the registry's `/v1/verify`, the extension):

1. Y's video verifies as usual. The record must verify against Y's manifest; if it doesn't,
   it is `invalid`.
2. X's manifest is found by tag and seal hash: `--source-manifest` or the SDK's
   `source_manifests` first, then the manifest mirror and the registry (§4.14). It must have
   the named seal hash and creator, verify, and pass the same key check as any signer:
   trusted or noted in the registry, or a key the verifier holds (`--source-key`).
3. Y's signed hashes for each claimed range are compared with X's: at least 80 % of the
   frames must match by full-frame pHash (`match`), or at least by tiles (`edited`,
   something drawn over the edges); otherwise `mismatch`. Manifests, not pixels: step 1 already
   tied Y's hashes to the pixels.

| Status | Shown | Level |
|---|---|---|
| `match` | "Signed by Y" + "Clip of X's video" | neutral note (D9): never extra green |
| `edited` | "Signed by Y" + amber "Edited clip of X's video" | noted (amber) |
| `mismatch` | "Signed by Y" + amber "Claims to use X's video; the frames don't match it" | noted (amber), never red (D10) |
| `unchecked` | "Signed by Y" + "Says it uses X's video (not checked)" | neutral note |
| `invalid` | "Signed by Y" + amber "Carries a "derived from" record that doesn't verify" | noted (amber) |

None of them changes Y's trust status or the exit code: the CLI prints amber lines but exits as
it would without the record. A source the video checkably declares (`match` or `edited`) replaces
the "first signed by" notice naming that source's creator; an undeclared earlier signer still
gets it. X objecting goes through the dispute process (§4.3); X approving a clip would be a
separate, later record signed by X.

**Limits.** The comparison needs comparable hashes. A portrait crop of a landscape source can't
be declared yet: Y's manifest has no window hashes to compare with X's crop windows, so
`--derived-from` finds no matching frames and refuses. Clips at another frame rate can't
either.

### 4.18 Lookup privacy: buckets sized from the log, and a local log copy (implemented; roadmap #26)

**Problem.** Three lookups send something derived from the video being checked: manifests by
`video_tag` (§4.14), "first signed by" fingerprints (§4.15) and the frame index (§4.15 phase
2). Each sent 16-bit buckets, which hide a video only among the others in the same bucket. On
2026-12-09 production held 16 manifests under 16 different tags, so every one of these lookups
named the exact video. Separately, the CLI and SDK asked `/v1/registry/creators/<id>` for every
video they verified, which names its creator.

**Buckets sized from the store** (`framemark.buckets`). A lookup sends `lookup_chars(n)` hex
digits of each bucket, so a bucket is expected to hold about `BUCKET_TARGET` = 20 signed videos:
0 digits (everything) below 320, then one more digit per 16x. The answer is filtered locally.
`n` is the number of anchored seals in the client's *verified* copy of the log (the sum of
`anchor` records' `size`), not a number the server reports: anchor records are signed by
creators and public for good, so the operator can't shrink the buckets on the fly. Without a
verified copy (an SDK client built on a plain transport) the full 16-bit bucket is sent, as before.

- Manifests: `GET /v1/manifest-buckets/<prefix>` (1-3 digits, or `all`), paged in (tag, seal)
  order. A static mirror serves the same paths (`framemark mirror sync` writes them). A server
  without buckets gets nothing, never the full tag: a client never falls back to sending it.
- Fingerprints and the frame index: the same endpoints accept 0-3 digit prefixes, all the same
  length, and then return every match under them, paged (`next` / `after`), instead of the
  server-ranked answer for 16-bit buckets.
- Answers are gzipped: the whole store, 16 manifests of 200-240 KB each, is about 384 KB.

**A local copy of the log** (`framemark.local_log`). `RegistryClient.with_local_log` keeps a
verified copy of the whole log in `$FRAMEMARK_HOME/cache/log/`, synced at most hourly with
`sync_mirror` (signed head, consistency proof, every entry replayed; a rollback or fork is
refused), and answers creator, anchor and checkpoint reads from it. The client verifies those
answers exactly as it verifies the registry's. Lookalike and parent-domain hints are computed
from the copy. A creator or anchor missing from the copy, or a status a newer entry could
change (`identity_stale`, `identity_failed`, `log_stale`, `unregistered`), triggers one more
sync before the answer is final; a sync names no one. A revocation logged since the last sync
shows within the hour, as with the per-creator cache before.
`framemark verify`, the players and the viewer use it (`FRAMEMARK_LOCAL_LOG=0` turns it off);
writes (`rotate`, `revoke`, ...) and `framemark lookup` still ask the registry, because they
need the latest entry and name a creator the user typed anyway.

**Access log.** The server runs uvicorn without its access log and logs method, route template,
status and time (`framemark_api/access_log.py` in the platform): no tag, prefix, query or client
address. The host's HTTP logs are outside the app.

**Fallback to a static mirror (D6).** The production registry's mirror is published hourly by
`framemark mirror sync` to GitHub Pages at `https://mirror.framemark.io`
(`defaults.SHIPPED_MIRROR`; the job is in the public `Yca18/framemark-mirror` repo). The CLI and
SDK read the registry first and the mirror only when the registry fails: a connection error, a
timeout or a 5xx (`mirror.FallbackGet`, used by `RegistryClient`, the local log copy and the
CLI). Then:

- Only the mirror's 200 answers are used. A 404 from the mirror, a path it doesn't serve (the
  frame index and "first signed by" lookups) or a mirror that is down gives back the registry's
  own failure, so a mirror that lags never becomes "not registered" or "no manifest".
- Its answers are verified exactly like the registry's, so it needs no trust: it can lag (up to
  an hour, plus the time since the registry last signed a head, which `log_stale` bounds) but
  not forge. A client whose copy of the log is newer than the mirror keeps its copy.
- After a failure the registry is skipped for a minute, so an outage costs one timeout.
- `FRAMEMARK_FALLBACK_MIRROR` sets another mirror (for any registry) or `off`. Other registries
  have no fallback unless it is set.
- The mirror keeps only the bucket level clients ask for (`buckets.lookup_chars` of the signed
  anchor count) plus one file per tag, so each manifest is stored twice.

Writes (register, anchor, publish) still need the registry.

**What's left.** Bucket lookups still show that someone at an address checked *some* video in a
bucket, at a time; during an outage that record is in the mirror host's logs instead.

## 5. Phased milestones

**Phase 1 — verifiable registry (this change)**
- RFC 6962 Merkle log, signed checkpoints, inclusion + consistency proofs (`translog.py`).
- Records `register` / `add_key` / `rotate` / `revoke`, shared state machine, domain
  proof by DNS TXT or `.well-known` (`registry.py`).
- REST API under `/v1/registry/*`; SQLite-backed append-only log; log key generated on
  first start (`FRAMEMARK_LOG_KEY`, `FRAMEMARK_LOG_ORIGIN`).
- SDK `RegistryClient` / `RegistryResolver` that verifies everything and caches;
  `VideoVerifier` honors key status; full-log `audit()` for monitors and mirrors.
- CLI: `framemark register`, `rotate`, `revoke`, `lookup`.
- Lookalike skeleton warnings. Legacy `/v1/keys` kept for compatibility but deprecated.

**Phase 1.5 — creator onboarding (this change)**
- Typed `creator_id`s: domains plus `twitch:`, `tiktok:`, `youtube:` stable account ids.
- OAuth sign-in proofs with short-lived tickets (`framemark/api/identity.py`).
- `attest` / `revoke_attest` records; assurance levels (`CreatorState.identity()`);
  verification request queue and reviewer page; client trust policy for attesters.
- `/claim` web page (in-browser keys, proof dry-run, platform sign-in, claim, verification
  request, lookup) and `/admin/verifications`.
- Human dispute review for contested identities: `/dispute` form with fresh proof,
  `/admin/disputes` reviewer queue with full log history, `resolve_dispute` record signed
  by the attester key, `disputed` key status for clients that don't trust the attester.
- 72-hour time-lock on re-registrations that no existing key co-signs; `veto` record and
  `framemark veto`; `pending` key status rejected by verifiers and hosted signing.
- Email alerts for pending re-registrations: signed subscribe/unsubscribe, confirmation links,
  an alert when the change is logged and a reminder 24 hours before it takes effect (SMTP).
- Platform sign-in reminders: the same contacts are emailed 14 and 3 days before a platform
  identity goes stale, and `/claim` renews an existing platform identity with a `reverify`.

**Phase 1.6 — recent validity (this change)**
- `TrustPolicy` (identity window, max log age) and `evaluate_key`, shared by SDK, API and CLI.
- `reverify` records: scheduled domain re-checks with a failure grace period, owner refresh
  (`framemark reverify`, platform sign-in), `identity_stale` / `identity_failed`.
- Server re-signs its tree head hourly; clients reject tree heads older than `max_log_age`.
- `lost` / `transferred` now revoke; short-lived keys via `add_key` `expires_at`.
- Reason codes in `VerifyResult`, `/v1/verify`, `framemark verify --registry`, and
  `--registry` for the player, viewer and monitor (`framemark-debugger`).

**Phase 1.7 — seal anchoring (this change)**
- `anchor` record (batched Merkle root of seal hashes, outside the creator's `prev` chain),
  refused from keys that aren't active and unexpired.
- `GET /v1/registry/anchors/{seal_hash}`; `RegistryClient.find_anchor` checks every proof
  and replays the chain; `anchored` trust status with `anchored_at` in `VerifyResult`,
  `/v1/verify/manifest` and `framemark verify --registry`.
- `framemark sign --anchor --registry URL`, `framemark anchor MANIFEST...`,
  `framemark.sdk.anchor_seal`. Later: segment manifests became anchorable too, and `sign`
  anchors by default whenever a registry is configured (`--no-anchor` opts out).

**Phase 2 — identity provider**
- ~~Anchor proof bundles stored next to the manifest (offline anchored verification).~~ Done:
  `framemark/bundle.py`, `framemark bundle`, `verify --bundle/--offline`, the
  `anchored_offline` status, bundles from `sign`, `anchor` and `/v1/jobs/{id}/anchor` (§4.6,
  "Proof bundles").
- ~~`delegate` records; rebuild `/v1/jobs` hosted signing on delegated keys.~~ Done:
  `delegate` record and `delegated` status, `framemark delegate`, `/claim` card,
  `/v1/delegations`, token-authenticated `/v1/jobs` (key uploads return 410).
  Follow-ups: encrypt operator keys at rest (KMS/HSM), per-delegation token rotation.
  (Anchoring hosted-signed seals automatically is done: §4.2 "Hosted signing", step 5.)
- Webhook alerts for pending re-registrations (email alerts and human dispute review are
  done; see phase 1.5).
- `link` records (organization ↔ platform accounts); more platforms (Instagram, X).
- Assurance levels in player/viewer UIs and `VerifyResult`; reviewer audit trail and
  per-reviewer accounts instead of a shared token.
- C2PA interop: issue registry-backed signing certificates, emit C2PA manifests alongside
  framemark signatures.
- DNS-provider automation; key management (rotate/revoke) in the web page.
- ~~Proof bundles in the MP4 metadata~~ (done, §4.6 "Proof bundles"); signed snapshots
  for players.
- ~~Witness cosign endpoint and a reference witness~~ (done, §4.13; the witness and mirror
  commitments are adopted there, and witnesses and mirrors are not yet recruited); creator monitor with webhook alerts.
- Registry panel in the admin UI; rate limiting. ~~Remove legacy `/v1/keys` writes.~~ Done:
  `POST /v1/keys` returns 410 and `/v1/verify` no longer reads legacy rows (§6).

**Phase 3 — decentralized and hardened**
- Passkey admin credentials, recovery keys that override a veto, time-locked rotation for
  high-value creators.
- Verifiable map for "latest state" proofs; multiple independent logs.
- Third-party attesters onboarded; `person`-level verification.
- Signing formats for images and audio against the same registry.
- IDN support with confusable checks.

---

## 6. Known limitations of phase 1

Planned fixes for keeping videos valid after their key expires or is revoked are tracked on the project's [roadmap](../ROADMAP.md).
Re-signing, lookalike names at verify time, abuse by valid registrants and platform
cropping are covered in [threat-model-adoption.md](threat-model-adoption.md), with proposed
fixes on the [roadmap](../ROADMAP.md).

- Domain proof evidence is attested by the log operator, not independently re-checkable
  after the fact.
- A lookup can be *stale* (newest records withheld) until monitors or the phase 3 map catch it.
- Revocation and expiry only spare videos whose seals were anchored before the cut-off.
  Un-anchored videos from a revoked or expired key fail, even genuine ones. Hosted signing
  anchors every job and `framemark sign` anchors by default, so this hits videos signed with
  `--no-anchor` or without a registry, and those made before anchoring became the default.
- Un-anchored videos from a key retired on or after the cut-over (2026-11-28) are only a
  warning ("partly unverified"), even when genuine, since their signing time can't be shown
  to predate the retirement. Keys retired before the cut-over keep an unbounded pass, so a
  leak of one of those old keys can still sign videos that pass until the owner revokes it.
- An anchored video from a creator whose identity has lapsed stays trusted, shown amber
  ("identity verified at signing, not currently verified"). Un-anchored ones still turn
  `identity_stale` / `identity_failed`. The registry accepts anchors while the identity is
  stale (freshness is each verifier's policy), but they don't count; `framemark sign` doesn't
  warn about that yet.
- A hosted signing job whose anchor is refused or errors fails, and the creator has to
  submit the video again; there is no automatic retry. The video still counts against
  `scope.max_videos`.
- Anchor time is the log operator's clock. A dishonest operator could backdate a thief's
  anchor; that is detectable (tree heads, witnesses) but not prevented. Without
  `compromised_since`, anchors made between a theft and the revocation still count.
- Without a proof bundle, verifiers fetch anchors by seal hash, which tells the registry (or
  mirror) that someone is checking that video. This only happens for revoked, expired or
  (after the cut-over) retired keys, and for creators whose identity has lapsed. With the
  video's bundle (`clip.anchor.json`) the seal is never sent; it only helps if the bundle is
  published alongside the video.
- Offline verification from a proof bundle (`anchored_offline`) can't see anything logged
  after the bundle's tree head, such as a later revocation for compromise. Whoever supplies
  the bundle chooses that snapshot and can drop the newest chain entries, so offline only firmly
  proves that the key and identity were good when the anchor was logged (§4.6, "Proof
  bundles"). Online verification still does the live lookup and catches it.
- Platform identities can't be re-verified without the owner, so they need a manual sign-in
  every 90 days. Reminder emails for that, and for the yearly rotation nudge, are phase 2.
- ~~Lookalike detection is a fixed skeleton table, not full Unicode confusables.~~ Done: UTS #39
  skeletons plus mixed/whole-script checks (§4.1 "Lookalikes"). IDN registration is still off.
- No witnesses or mirrors run yet. Until they do (§4.13: commitments adopted, operators not yet recruited), an operator
  that forks the log is caught only by clients that compare heads with each other, and an
  operator that disappears takes the anchors with it. Mirrors serve lookups by downloading
  the whole log, which is fine at today's size but not at millions of entries.
- Operator-held delegate keys are stored unencrypted in the server's SQLite database, and the
  job token is a bearer secret. Either one lets its holder sign as "<operator> for <creator>"
  until the delegation ends. Keep delegations short; HSM/KMS storage is phase 2.
- Hosted signing serves only registry creators. Legacy `/v1/keys`-only creators can no longer
  use `/v1/jobs`.
- Legacy `/v1/keys` rows (T1) stay in `creator_keys` and readable at `GET /v1/keys/{id}`,
  but nothing trusts them: `POST /v1/keys` returns `410 Gone`
  (`legacy_key_registration_removed`), and `/v1/verify` resolves keys from the registry log
  only, so a creator who isn't in the log is `unverified`, the same answer the CLI and SDK
  give. Decided 2026-11-29 (option a: remove the write path and the verify fallback, keep
  the rows). Creators who relied on a legacy row re-register with `framemark register`.
- Several API workers are supported on one host with SQLite, and on several hosts with
  Postgres (§4.12). Production stays on one replica until hosted-signing job files move off
  the volume.
- If a worker dies between appending a dispute ruling or attestation and recording the
  decision, the item stays open with the record already in the log; the reviewer should
  check the log before approving it again. A signing job on a worker that dies stays
  `processing`.
- Reviewer access is a single shared bearer token, and dispute rulings need only one
  reviewer. Per-reviewer accounts and two-person approval for `resolve_dispute` are phase 2.
- Dispute review has no built-in waiting period or notice to the current key holder. The
  reviewer is expected to contact them out of band before approving.
- The default DNS resolver uses `dnspython` if installed, otherwise DNS-over-HTTPS
  (`FRAMEMARK_DOH_URL`, default Cloudflare). Operators should set this deliberately.
