# Getting started

- **[For viewers](#for-viewers):** check who a video you're watching really came from, and
  that nobody changed it. A browser extension, a few minutes.
- **[For creators](#for-creators):** sign your videos so viewers can see they came from you. You
  need a website you control and a computer.

## For viewers

framemark checks a signed video while it plays. A badge on the video's top edge shows who signed
it and whether it was changed, and the extension's toolbar icon shows the same color. Nothing is
ever drawn inside the picture.

It checks how the picture looks and how the sound sounds, not the file itself. So a copy that a
video platform compressed or resized still matches, while one that was edited, cut or dubbed
doesn't.

### Check videos in Chrome

1. Add the [framemark extension to Chrome](https://chromewebstore.google.com/detail/framemark/oidcgmdcclcmgnbkncjkbbdoanmliieg)
    on your computer.
2. Click its toolbar icon and turn it on for YouTube. It asks for access to that site only.
3. Play a video. The badge reads "checking…" for a few seconds, then gives its verdict.

To see every verdict, play the videos on the [demo videos page](demo-videos.md): signed,
tampered, shuffled and trimmed copies of the same public-domain launch footage.

### What the badge tells you

- **Green, "Picture and sound signed by example.org":** the frames and the sound are the ones
  its creator signed, and the registry ties their key to that domain. For the first seconds,
  while the sound is still being checked, it reads "Picture signed by example.org".
- **Amber, such as "Excerpt · picture and sound signed by example.org":** signed, but with
  something to know. Only part of the video is here, or it's cropped, or something is drawn over
  its edges, or the sound is muted in places, or the name looks like another creator's. The badge
  says which.
- **Red, "Changed since signing" or "Sound changed since signing":** frames were changed, cut
  out or reordered after signing, or the picture matches but the sound was replaced, cut or
  dubbed; or the key isn't the creator's any more.
- **Gray, "No framemark signature found":** nothing to check. The video was never signed, or
  its signature didn't survive. Most videos online aren't signed yet.

**Click the badge for the details** (extension versions after 0.3.0). It opens next to the video
and says what was checked, and by whom:

- **Picture and Sound:** whether they match what was signed. Your own computer checks this.
- **Identity:** framemark checked that the signer controls example.org, how, and when. You rely on
  framemark for this part.
- **Public record:** the signer's key is in framemark's public list. Your computer keeps its own
  copy, so entries can't be quietly changed later.
- **Independent witnesses:** "Not available yet". Nobody outside framemark confirms the public
  record so far.

A web page could draw a fake badge or a fake panel. It can't fake framemark's own popup, so if it
matters, press **Open the full details**, or click the framemark icon in Chrome's toolbar.

Version 0.3.0 has only the badge and the popup. It adds "domain verified" after the name, which
means the same check by framemark.

"Picture and sound signed by example.org" means the owner of example.org signed them. It doesn't mean the video is
true: whether to believe example.org is up to you. That's why the badge never says "verified"
or "authentic".

### What it can't do yet

- **Computers only.** The extension runs in desktop Chrome. Checking on a phone, from the share
  menu, is planned but not built yet.
- **Older videos: the picture only.** Videos signed before framemark 0.3.0 (December 2026)
  carry no sound hashes, so their soundtrack could have been replaced. Their badge says
  "Picture signed by" and that the sound isn't checked.
- **The sound, as it plays.** The badge checks the sound in 10-second stretches while the video
  plays, muted or not. A part you skipped wasn't checked.
- **Not DRM-protected video,** such as paid streaming services: the browser doesn't let
  extensions read those frames, so the badge reads "Can't check this video".

Have a video file instead? The command line checks files: see
[Check a video file](#7-check-a-video-file).

## For creators

Sign your videos, and viewers can see that they really came from you. It's free. You need:

- **a website you control.** Its address is the name viewers see, as in "Signed by example.test".
- **a computer** running macOS, Windows or Linux. Signing is done by typing commands in a
  terminal; there's no app for it yet.

**The short version:**

1. **[Claim your identity](https://registry.framemark.io/claim)** in your browser. The page makes
   your key and shows you how to prove the website is yours.
2. **[Install framemark](#2-install)** on your computer.
3. **[Sign your video](#5-sign-a-video)** with one command. The claim page writes it out for you.
4. **Upload the signed copy** wherever you normally post.

The rest of this page explains each step in detail. The examples use the made-up website
`example.test`: use your own.

**Good to know first:** what you register or sign goes into a public record at
`https://registry.framemark.io`, and entries there are permanent. The video itself is never
uploaded. To try signing without adding anything to that record, see
[Practice without the registry](#practice-without-the-registry).

## 1. What framemark proves, and what it doesn't

framemark proves **who signed a video**, and that the picture and the sound are still what they
signed.

- **Who:** you prove that you control a website, and your key is listed under it in a public
  record. Viewers see "Signed by example.test".
- **The picture:** framemark takes a fingerprint of how every frame looks. Compressing or
  resizing the video doesn't break the match. Editing, cutting, adding or reordering frames does.
- **The sound:** it's checked the same way. Replaced or dubbed sound fails, and so does sound
  added to a video that was signed without any. Videos signed with framemark before 0.3.0 cover
  the picture only.

It does **not** prove the video is true, unedited before you signed it, or that you
filmed it. A signature says "this came from example.test". Whether to believe
example.test is up to the viewer. That's why results say "Signed by X", never
"Verified" or "authentic".

How it works underneath is in the [white paper](whitepaper.md).

## 2. Install

You need Python 3.11 or newer and `ffmpeg`/`ffprobe` on your `PATH`.

**ffmpeg first:**

| OS | Command |
|---|---|
| macOS | `brew install ffmpeg` |
| Debian / Ubuntu | `sudo apt install ffmpeg` |
| Windows | `winget install Gyan.FFmpeg` |

Check it: `ffmpeg -version`.

**Then the CLI**, with [pipx](https://pipx.pypa.io/) (`brew install pipx`,
`sudo apt install pipx`, or `py -m pip install --user pipx` on Windows):

```bash
pipx install framemark
framemark --help
```

This installs `framemark`, `framemark-player`, `framemark-viewer` and `framemark-debugger`
from [PyPI](https://pypi.org/project/framemark/); `pipx upgrade framemark` updates it. If
pipx picks a Python older than 3.11, point it at a newer one:
`pipx install --python python3.13 framemark`.

**Or from source**, to read the code or run the tests:

```bash
git clone https://github.com/Yca18/framemark.git
cd framemark
python3.13 -m venv .venv          # any 3.11+; on macOS plain `python3` is often 3.9
.venv/bin/pip install -e .
.venv/bin/framemark --help
```

Put `.venv/bin` on your `PATH`, or call `.venv/bin/framemark` directly.

**No registry setup needed.** The CLI uses the framemark registry
(`https://registry.framemark.io`) by default, and its log key is built in. The
CLI checks every answer the registry gives against that key, so nobody in between can change
an answer.

To use another registry, set `FRAMEMARK_REGISTRY_URL` (and that registry's
`FRAMEMARK_LOG_PUBLIC_KEY`) or pass `--registry` / `--log-key`. To use none, set
`FRAMEMARK_REGISTRY_URL=off`.

## 3. Make a key and keep it safe

```bash
framemark keygen --output my-key.pem
```

It asks for a new passphrase twice, then prints:

```
Private key : my-key.pem
Public key  : my-key.pub.pem
Public key  (base64): qFXU1LxMd65QxyYMu3M2o5dFUH5y2bV08vkMxxMb5kg=
```

- `my-key.pem` is your **private** key. Anyone who has it can sign as you. Treat it
  like a password.
- `my-key.pub.pem` is public. Share it freely.
- The passphrase encrypts the private key, so a copied or leaked file is useless without it.
  `sign`, `register`, `rotate` and the other commands ask for it when they open the key.
- `keygen` never replaces an existing file.
- Skipping `keygen` is fine: `framemark register DOMAIN` creates a key at
  `~/.framemark/keys/DOMAIN.pem` if you don't give `--key`.

**Using framemark 0.3.0 or older?** It makes unprotected keys unless you add `--password`. Run
`pipx upgrade framemark` first.

**Choose a long passphrase** (a few random words, or one from your password manager) and save
it in the password manager before you use the key. Nobody can recover it for you.

**Already have a key without a password?** Load it at `/claim` (step 2), type a password and
press **Download a password-protected copy**. It all happens in your browser. Or use OpenSSL 3
or later (the `openssl` that comes with macOS can't read these keys):

```bash
openssl pkcs8 -topk8 -v2 aes-256-cbc -iter 600000 -in my-key.pem -out my-key.protected.pem
```

It's the same key, so your registration doesn't change. Check that the new file signs a video,
back it up, then delete the old one, including any copy in Downloads or a backup.

**Signing automatically** (a build server, a cron job)? Nobody is there to type a passphrase, so
this is the one case for a key without one: add `--no-password` to `keygen`. Keep the file in a
secrets manager, never in the code or a container image, and revoke the key if the machine is ever compromised.

**Back it up.** Keep a copy of the key file and its passphrase in a password manager, or the
file on a USB stick and the passphrase somewhere else. If you lose either, you can recover the
identity with a fresh domain proof (see
[section 8](#8-rotate-revoke-and-what-happens-to-old-videos)), but it's slower and viewers see
the change. Never commit the key to git or upload it anywhere: the
`/claim` page and hosted signing never need it.

## 4. Register your identity

Registering lists your key under your website in the public record. If you already did this
[in your browser](https://registry.framemark.io/claim), skip to [section 5](#5-sign-a-video).

You prove the website is yours in one of two ways:

- **DNS TXT record** at `_framemark.<domain>`, or
- **a file** at `https://<domain>/.well-known/framemark.json`.

Platform sign-in (YouTube, Twitch, TikTok) is coming. It isn't switched on in
production yet, so today only domains work.

### With the CLI

1. Start registration. Without `-y` it prints what to publish and waits:

    ```bash
    framemark register example.test --key my-key.pem
    ```

    ```
    Using key my-key.pem  (key id 2f6601695f59a3c9…)

    Prove you control the domain with EITHER:
      DNS   TXT  _framemark.example.test  "framemark-v1 key=2f6601695f59a3c912e888a3b004e731c353c3a785616133ebc11e06ff4ba11f"
      HTTPS publish example.test.framemark.json at https://example.test/.well-known/framemark.json

    Published? Submit registration now [Y/n]:
    ```

    It also writes `example.test.framemark.json` in the current folder.

2. Publish **one** of them:
    - **DNS:** in your DNS provider, add a `TXT` record. Name/host `_framemark`
      (some providers want the full `_framemark.example.test`). Value: the quoted
      `framemark-v1 key=…` string. Wait a few minutes, then check with
      `dig +short TXT _framemark.example.test`.
    - **File:** upload `example.test.framemark.json` so it is served at
      `https://example.test/.well-known/framemark.json`, over HTTPS. A redirect to
      `https://www.example.test/...` is fine; a redirect to any other host is refused. Check with
      `curl -L https://example.test/.well-known/framemark.json`. Site builders such as
      Squarespace can't serve a file at that path, so use the DNS record there.

3. Press Enter. The registry checks the proof and logs the key:

    ```
    ✓ Registered example.test at log index 0 (tree size 1).
    Sign videos with: framemark sign VIDEO --key my-key.pem --creator-id example.test
    ```

    Use `--method dns` or `--method well-known` to try only one. Use `-y` to skip the
    prompt when the proof is already live.

4. Check it:

    ```bash
    framemark lookup example.test
    ```

    ```
    example.test  [domain verified]  — example.test, verified against log checkpoint of size 1
      identity: fresh (last verified 2026-11-30T21:49:45+00:00)
      active    2f6601695f59a3c9…  added at index 0
    ```

**Keep the proof published.** The registry re-checks domains regularly. Verifiers stop
trusting an identity that hasn't been re-verified within 30 days. If a check fails, fix
the record and run `framemark reverify example.test`.

### On the web: `/claim`

Open `https://registry.framemark.io/claim`:

1. Choose **A website or organization**.
2. **Create a new key**: choose a password for the key file, and it is made in your browser
    and downloaded. The key and the password are never uploaded. Or load a `.pem` you
    already have; the page asks for its password if it has one.
3. Enter your domain, press **Show me what to add**, add the DNS record or the
    file, then press **Check**.

The page shows the `framemark sign` command to use next.

## 5. Sign a video

```bash
framemark sign talk.mp4 --key my-key.pem --creator-id example.test --output talk.signed.mp4
```

```
Video       : talk.mp4  (854×480 @ 30.000 fps, ~600 frames)
Creator     : example.test  |  Video ID: talk
Style       : dctmark
Signed 600 frames in 20 segments.
Sound        : signed (one audio hash per frame)
Signed video : talk.signed.mp4  (manifest also in MP4 metadata)
Segments     : talk.signed.segments.json  (205 KB)
  (proof bundle also in talk.signed.mp4's metadata)
Anchored     : manifest 7f8e96265b8cef84… at log index 1 (2026-11-30T21:51:07+00:00)
Proof bundle : talk.signed.anchor.json
C2PA         : Content Credentials record embedded (signer shows as untrusted in C2PA tools)
Published    : video tag f3e8 at https://…/v1/manifests/f3e8
```

`framemark sign` takes a perceptual hash of every frame (the whole frame, and a 4×4 grid of
tiles) and of the sound at each frame, signs the hashes in short segments with your key, and
writes them into a manifest. A video with no sound is signed as silent, so sound added to it
later fails. `--no-audio` leaves the sound unsigned, as before 0.3.0.
Signing re-encodes every frame, on all your CPU cores (up to 8; `--workers N` to change it).
On a recent laptop it is faster than the video plays at 480p (this 20-second clip took about
5 seconds) and about as fast as it plays at 1080p; expect longer on fewer cores.

`--creator-id` must be the domain you registered. The default style, `edgestrip`, puts a
tag in a thin strip along the bottom edge of every frame. Pick another with `--style` (below).

### Choosing a style

Every style signs the same frames with the same key. They differ in what they add to the
picture, and so in how the result looks and how a copy is found again once a platform has
stripped the file's metadata.

| `--style` | What viewers see | Picture quality | Found again on YouTube etc.? | Signing speed |
|---|---|---|---|---|
| `edgestrip` (default) | A thin coded strip along the bottom edge (about 1% of the frame, where the player's progress bar sits) | The rest of the picture is untouched | Yes, by the tag in the strip. It's the most robust style: reads after CRF 40 | 1.5–2.5× faster than `dctmark` |
| `dctmark` | A visible texture over the whole picture, strongest on smooth or dark areas (sky, sea, walls, night scenes) | About 37 dB PSNR: slightly softer than the original | Yes, by the tag in the picture | Baseline |
| `phash` | Nothing: the picture isn't changed | Identical to the original | **No.** There's no tag, so a copy can only be checked with its manifest file | Fast |

```bash
framemark sign talk.mp4 --key my-key.pem --creator-id example.test --style dctmark --output talk.signed.mp4
```

- **Most videos:** keep the default, `edgestrip`. It covers the bottom 1% of the frame and leaves
  the rest of the picture clean. framemark's own player hides the strip once it has read it.
- **Don't want a strip on the picture?** Use `dctmark`, which adds a visible texture instead. Watch
  the signed file before you post it: fine detail covers the texture, while smooth and dark areas
  show it most.
- **Leave the strip where it is.** Cropping the bottom edge off or covering it removes the tag, so
  a copy can't be looked up, and a cropped copy no longer matches what was signed. The same
  crop breaks `dctmark` too.
- **Posting upright phone video to TikTok, Reels or Shorts?** Both styles verify a 9:16
  clip after platform-style compression, down to 240p. `edgestrip` still reads its tag on
  every frame there; `dctmark`'s tag fades at low bitrates, so frames are matched by
  picture alone. If you sign landscape and the platform crops it to fill the screen, a source
  of 720p or more still verifies, as "cropped" in amber: only the center was checked. Export in
  9:16 before signing if you want green.
- **Can't change the picture at all?** Use `phash`, and post the `.segments.json` manifest
  next to the video, because a re-uploaded copy can't be looked up without it.

`edgestrip` is the default since framemark 0.4.0; older versions use `dctmark` unless you pass
`--style edgestrip`. The browser extension reads both. Full measurements (every
re-encode, downscale and platform rendition, and the legacy `qr`, `chromawave` and
`pixelcode` styles, which don't survive re-encoding) are in
[verification-markers.md](verification-markers.md#choosing-a-method).

**What you get:**

| File | What it is | Do you share it? |
|---|---|---|
| `talk.signed.mp4` | The video, with its tag in every frame (a thin strip along the bottom edge with the default style). Its MP4 metadata also holds the manifest, the proof bundle and, with the `framemark[c2pa]` extra, a C2PA record. | Yes: this is what you post. |
| `talk.signed.segments.json` | The **manifest**: one signature per second of video, covering every frame's fingerprint. | Optional. The registry has a copy. |
| `talk.signed.anchor.json` | The **proof bundle**: the registry's receipt that this manifest was logged at a given time, plus the proofs to check it offline. | Optional. Keep it; post it next to the video if you can. |

Because a registry is configured, `sign` also did two things on the registry:

- **Anchored** the manifest: logged its hash with a timestamp. That keeps the video
  verifying after you rotate or retire the key (section 8). `--no-anchor` skips it.
- **Published** the manifest, so a copy whose metadata was stripped can still be
  checked by the tag in its picture. `--no-publish` skips it.

If anchoring fails (registry down, key not registered yet), the signed files are kept,
`sign` exits 1, and it prints the `framemark anchor` command to retry.

## 6. Publish or upload

Upload `talk.signed.mp4` wherever you normally post. Don't edit it after signing: sign
the final cut.

**What survives:**

| What happens to the video | Result |
|---|---|
| Platform re-encodes it and strips the metadata | Usually still checks. The tag in the picture finds the published manifest. In our test a CRF 28 re-encode with metadata removed passed. |
| Downscaled hard (to 360p at CRF 30) | May fail on a frame or two. In our test one frame in 600 failed, so the result was red. |
| Trimmed (opening or ending cut off) | `verify` fails, reporting "Reached end: NO — trimmed?". The extension shows amber "Excerpt" and names the part of the signed video the copy is. |
| Cut in the middle or reordered | Fails, by design. |
| Cropped to 9:16 or square around the center (a landscape source of 720p or more) | Amber "cropped": the part shown matches, what was cut away wasn't checked. With no tag left, `verify` and the extension's popup check find the manifest from the frames. |
| Cropped elsewhere, filtered, overlaid with captions | Fails, or amber where only the edges changed. |
| Screen-recorded or re-filmed | Fails. |

The benchmark numbers behind this are in [verification-markers.md](verification-markers.md).
If you can, also post the signed file somewhere that keeps it byte for byte (your own
site), and link to it.

## 7. Check a video file

To check your own signed video, or any file someone sent you, use the CLI (section 2). It checks the framemark registry by default, so:

```bash
framemark verify talk.signed.mp4
```

With the registry set, the CLI checks that the signing key belongs to the creator the
video names:

```
Frames checked : 600  (ok=600)
Reached end    : yes

PASS  — all frames match the signed manifest.
TRUSTED — signed by example.test (domain verified); identity verified 2026-11-30T21:49:45+00:00
Sound          : matches what was signed (worst 200 ms: 0.00, delay +0 ms)
```

The same video with other speech dubbed over it:

```
Frames checked : 600  (ok=600)
Reached end    : yes
Sound          : CHANGED at 0:00.0–0:00.2, 0:00.8–0:02.6, 0:02.8–0:03.7, 0:03.9–0:04.2, 0:04.2–0:05.8 … (worst 200 ms: 0.62, threshold 0.29)

FAIL — the picture matches, but the sound was changed since signing.
```

A copy with no sound at all passes, with "Sound: not checked: this copy has none". A video
signed before 0.3.0 passes with "Sound not checked: framemark signs the picture only".

A re-uploaded copy with no metadata is looked up by its tag:

```
Manifest       : fetched by video tag f3e8 from https://… (example.test / talk); verified locally like any other
```

Other ways to check:

- `framemark verify VIDEO --key creator.pub.pem` checks against a public key you got
  from the creator, with no registry.
- `framemark verify VIDEO --offline` checks from the proof bundle alone
  (`talk.signed.anchor.json`, or the copy in the MP4's metadata). It can't see
  revocations logged after the bundle was made.
- `framemark-viewer VIDEO` (or `framemark-player VIDEO`) plays the video with a status bar. Like `framemark verify`, both check the framemark registry by default (override with `--registry` / `FRAMEMARK_REGISTRY_URL`; `FRAMEMARK_REGISTRY_URL=off` for none).
  `framemark-player` is the faster player; `framemark-debugger` shows per-frame detail.

### Try it on real uploads

The [demo videos page](demo-videos.md) has signed and tampered uploads on YouTube, which
re-encodes everything. Play them with the [Chrome extension](#check-videos-in-chrome).

### Reading the result

The players show one colored status bar; `verify` prints the same verdict as text and an
exit code. The players check the picture only: use `verify` or the extension for the sound.

| Color | Player shows | `verify` says (exit code) | What it means |
|---|---|---|---|
| **Green** | ✓ Signed by example.test | `PASS` + `TRUSTED` (0) | Intact, and the registry ties the key to that creator. |
| **Amber** | ? Signer not checked | `UNVERIFIED` (3) | Intact, but nothing checked who owns the key (no registry and no `--key`). Anyone can make a key and call themselves anything. |
| **Amber** | ~ Signed by X, identity verified at signing | `TRUSTED`, with a note | Anchored while the identity was good; the identity isn't current any more. |
| **Amber** | ~ Signed by X, except where something is drawn over it | partial match | Matches except at the edges (captions, a logo bug). |
| **Amber** | ! Signed by X | lookalike or foreign | The name looks like another creator's, or the frames also carry another framemark signature (someone re-signed a copy). |
| **Amber** | ~ Signed by X, cropped | `CROPPED` (3) | A vertical or square crop of X's signed video: the part shown matches, what was cut away wasn't checked. |
| **Amber** | ! Partly unverified | warnings | Some frames couldn't be read. |
| **Amber** | ~ Excerpt, signed by X | `FAIL` (1), "Reached end: NO — trimmed?" | Part of X's signed video, its opening or ending cut off: what's shown matches, and the player names the part that's missing. |
| **Amber** | (picture only) | `PARTLY UNVERIFIED` (3), "the sound is muted at …" | The picture matches; the sound is muted in places (as a platform's copyright mute leaves it), so what was said there wasn't checked. |
| **Red** | ✗ Changed since signing / not from creator | `FAIL` or `UNTRUSTED` (1) | Frames changed, missing or reordered; or the key is revoked or not the creator's. `verify` also fails a trimmed file. |
| **Red** | (picture only) | `FAIL` (1), "the picture matches, but the sound was changed" | The sound was replaced, cut, spliced or dubbed, is out of sync with the picture, or was added to a video signed silent. |
| **Gray** | No framemark signature | `FAIL` (1) | Nothing to check: the video was never signed, or the tag was destroyed. |

"First signed by X on <date>" in amber means the same footage was anchored earlier by
another creator. That's evidence of an earlier signature, not proof of who made it.

"Clip of X's video" next to "Signed by Y" means Y signed a clip and declared X's video as its
source, and the clip's frames match X's signed ones. It's a note, not an endorsement: X didn't
approve the clip. In amber, "Claims to use X's video; the frames don't match it" means the
declaration is false (Y's signature still holds). To publish your own clip of someone's signed
video this way:

```bash
framemark sign clip.mp4 --key me.pem --creator-id me.example --derived-from their_video.segments.json
```

## 8. Rotate, revoke, and what happens to old videos

**Rotate** to replace your key (for example, once a year):

```bash
framemark rotate example.test --key my-key.pem
```

```
✓ Rotated example.test at log index 2. New key: my-key.pem
The old key is kept as my-key.old.pem
Update your domain proof to the new key so re-verification keeps passing:
  DNS TXT _framemark.example.test  "framemark-v1 key=773a4bc6763d3dcaacf480e8bcc4d9e701e335be7448ea663188eb3bc524b734"
```

It asks for the old key's passphrase, then for one for the new key. **Update your DNS record
or `.well-known` file to the new key**, or the next re-check fails.

Old videos keep verifying because they were **anchored**: the registry logged them
while the old key was active.

```
TRUSTED — signed by example.test (domain verified) — signed before the key was retired, anchored at 2026-11-30T21:51:07+00:00 (log index 1); …
```

**Revoke** a key you no longer trust:

```bash
framemark revoke example.test --key my-key.old.pem --reason compromised \
  --compromised-since 2026-11-30T21:52:00Z
```

```
✓ Key 2f6601695f59a3c9… compromised at log index 4.
```

- `--reason retired` or `lost`: videos signed with that key stay valid.
- `--reason compromised`: videos anchored **before** `--compromised-since` stay valid;
  videos anchored later, or never anchored, are red. Without `--compromised-since`, the
  cutoff is the time the revocation is logged, so give the earliest time the key could
  have leaked.
- `--key` is a key that signs the revocation: the revoked key itself or another active
  key. Use `--key-id` to name a different key to revoke.

**Lost every key?** Publish a new proof and register again with
`framemark register example.test --key new.pem --replace-keys lost` (or
`compromised`). The fresh domain proof supersedes the old keys.

## 9. Hosted signing (delegation)

If you can't run ffmpeg yourself, the registry's hosted signing service can sign for
you. You never upload your private key. Instead you sign a short-lived `delegate`
record that lets the service's own key sign for your domain:

```bash
framemark delegate example.test --key my-key.pem --days 7 --max-videos 5
```

```
✓ framemark hosted signing may sign videos for example.test until 2026-12-07T21:53:50+00:00 (delegate key 5fc7172e6e834d70…, log index 3).
Job token saved to ~/.framemark/delegations/example.test.token (keep it secret; it lets the holder submit signing jobs).
Submit videos with:
  curl -H "Authorization: Bearer $(cat ~/.framemark/delegations/example.test.token)" -F video=@video.mp4 -F creator_id=example.test …/v1/jobs
```

Poll `GET /v1/jobs/<job_id>` until `completed`, then download
`/v1/jobs/<job_id>/signed-video`. Viewers see "signed via framemark for example.test".
End a delegation early with the `framemark revoke` command it prints.

## 10. Troubleshooting

| Problem | Fix |
|---|---|
| `register` fails with `HTTP 422: dns: no TXT record …; well-known: could not fetch …` | The proof isn't visible yet. Check `dig +short TXT _framemark.<domain>` or `curl https://<domain>/.well-known/framemark.json`. DNS can take minutes; the file must be HTTPS with no cross-host redirect. |
| `dns: … has a framemark record for a different key (…), but this key is …` | The record names another key: an older key, or one made by a second click on `/claim`. Set the record to this key's value. If you've just changed it, wait a few minutes for your DNS host's nameservers to update, then check again. |
| `sign` says it signed "without anchoring or publishing" | The identity isn't registered at the registry yet (or the registry couldn't be reached). Register on `/claim`, then run `framemark anchor` on the `.segments.json`. |
| `pipx install` says `requires a different Python` | pipx is using a Python older than 3.11. Add `--python python3.13` (or any 3.11+) to the install command. |
| `pip install -e .` says editable mode needs setuptools, or the install fails | Your Python is older than 3.11. Use `python3.13 -m venv .venv` (or any 3.11+). |
| `Password was not given but private key is encrypted` | The key file has a passphrase, and framemark is 0.3.0 or older. Run `pipx upgrade framemark`, or add `--password` to the command. |
| `… no terminal to type one in` | The command ran in a script. For automated signing, make the key with `--no-password` (section 3). |
| `sign` exits 1 after "Signed …" with an anchoring error | The signed files are kept. Register the key first, then run the `framemark anchor …` command it printed. |
| `verify` says `UNVERIFIED` (exit 3) | Nothing checked who owns the key: the registry couldn't be reached, or `FRAMEMARK_REGISTRY_URL=off`. Check your connection, or pass `--key PUB.pem`. |
| `verify` says `UNTRUSTED` | The key isn't an active key for that creator, is revoked, or the identity is stale. Run `framemark lookup <domain>`. |
| `verify` on an unsigned video talks about QR codes and a missing seal | It found no framemark tag and fell back to the oldest format. The video isn't signed (gray). |
| Identity shows `stale` | The registry couldn't re-check your domain within 30 days. Fix the record, then `framemark reverify <domain>`. |
| `ffmpeg` / `ffprobe` not found | Install ffmpeg (section 2) and make sure it's on your `PATH`. |

## Practice without the registry

To try signing and verifying without writing anything to the public log, turn the default
registry off and check against your public key file instead:

```bash
export FRAMEMARK_REGISTRY_URL=off
framemark keygen --no-password --output /tmp/practice.pem
framemark sign samples/apollo11_one_small_step.mp4 -k /tmp/practice.pem \
  --creator-id example.test -o /tmp/practice.signed.mp4
framemark verify /tmp/practice.signed.mp4 -k /tmp/practice.pub.pem
```

A sample clip is in `samples/apollo11_one_small_step.mp4`. Registry commands (`register`,
`anchor`, `lookup`) need a registry, so they can't be practiced this way.

More detail: [README.md](../README.md), the design in
[trust-registry.md](trust-registry.md), and the threat model in
[threat-model-adoption.md](threat-model-adoption.md).
