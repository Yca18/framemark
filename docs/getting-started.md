# Getting started

- **[For viewers](#for-viewers):** check who a video you're watching really came from, and
  that nobody changed it. A browser extension, a few minutes.
- **[For creators](#for-creators):** sign your videos so viewers can see they came from you. You
  need a website you control and a computer.

## For viewers

framemark checks a signed video while it plays. A badge on the video's top edge shows who signed
it and whether it was changed. It compares how the picture looks and how the sound sounds, so a
copy that was compressed or resized still matches, and one that was edited, cut or dubbed doesn't.
Nothing is ever drawn inside the picture, so a "Signed by" label inside a video means nothing.

### Check videos in Chrome

1. Add the [framemark extension to Chrome](https://chromewebstore.google.com/detail/framemark/oidcgmdcclcmgnbkncjkbbdoanmliieg)
    on your computer.
2. Click its toolbar icon and turn it on for YouTube. It asks for access to that site only.
3. Play a video. The badge reads "checking…" for a few seconds, then gives its verdict.

To see every verdict, play the [demo videos](demo-videos.md).

### What the badge tells you

- **Green, "Picture and sound signed by example.org":** everything checked so far is what
  example.org signed. While the sound is still being checked, it reads "Picture signed by example.org".
- **Amber:** signed, but with something to know. Only part of the video is here, it's cropped,
  something is drawn over its edges, the sound is muted in places, or the name looks like another
  creator's. The badge says which.
- **Red:** the picture or the sound was changed after signing, or the key isn't the creator's any
  more.
- **Gray, "No framemark signature found":** nothing to check. The video was never signed, or its
  signature didn't survive. Most videos online aren't signed yet, so gray doesn't mean fake.

A signature shows who signed a video, not that it's true. Whether to believe example.org is up to
you, which is why the badge never says "verified" or "authentic".

**Click the badge** to see what was checked, and by whom. Your own computer checks the picture, the
sound and the public record. You rely on framemark for one thing: that the signer controls
example.org. Nobody outside framemark confirms the public record yet.

**A web page could draw a fake badge.** It can't fake framemark's own popup. If it matters, click the
framemark icon in Chrome's toolbar, which shows the same color as the real badge.

### What it can't do yet

- **Phones.** The extension runs in Chrome on a computer. Checking on a phone is planned.
- **Sound you skipped.** The sound is checked as it plays, muted or not.
- **Sound in older videos.** Videos signed before framemark 0.3.0 (December 2026) cover the picture
  only. Their sound could have been replaced, and the badge says it isn't checked.
- **Protected video,** such as paid streaming services. The badge reads "Can't check this video".

## For creators

Sign your videos, and viewers can see that they really came from you. It's free. You need:

- **a website you control.** Its address is the name viewers see, as in "Signed by example.test".
  Using a platform account instead, such as YouTube, isn't available yet.
- **a computer** running macOS, Windows or Linux. Signing is done by typing commands in a
  terminal; there's no app for it yet.

**The short version:**

1. **[Claim your identity](https://registry.framemark.io/claim)** in your browser. The page makes
   your key and shows you how to prove the website is yours.
2. **[Install framemark](#2-install)** on your computer.
3. **[Sign your video](#5-sign-a-video)** with one command. The claim page writes it out for you.
4. **Upload the signed copy** wherever you normally post.

The steps below use the made-up website `example.test`: use your own. More options and error messages
are in the [command-line reference](https://github.com/Yca18/framemark/blob/main/docs/cli-reference.md).

## 1. Before you start

- **Entries are permanent.** What you register or sign goes into a public record at
  `https://registry.framemark.io`. The video itself is never uploaded. You can
  [practice without it](#practice-without-the-public-record) first.
- **A signature says "this came from example.test".** It doesn't say the video is true, that you
  filmed it, or that it was unedited before you signed it. The
  [white paper](whitepaper.md) explains what framemark can and can't do.

## 2. Install

You need Python 3.11 or newer, [pipx](https://pipx.pypa.io/) and `ffmpeg`:

| OS | ffmpeg | pipx |
|---|---|---|
| macOS | `brew install ffmpeg` | `brew install pipx` |
| Debian / Ubuntu | `sudo apt install ffmpeg` | `sudo apt install pipx` |
| Windows | `winget install Gyan.FFmpeg` | `py -m pip install --user pipx` |

Then install framemark from [PyPI](https://pypi.org/project/framemark/):

```bash
pipx install framemark
framemark --help
```

If it says `requires a different Python`, point pipx at a newer one:
`pipx install --python python3.13 framemark`. To update later, run `pipx upgrade framemark`.

## 3. Make a key and keep it safe

The [claim page](https://registry.framemark.io/claim) makes your key in your browser and downloads
it. The key and its password are never uploaded. To make it on the command line instead:

```bash
framemark keygen --output my-key.pem
```

- **`my-key.pem` is private.** Anyone who has it and its password can sign as you. Never send it
  to anyone or commit it to git. The claim page opens it in your browser and never uploads it.
- **Choose a long password,** such as a few random words. Nobody can recover it for you.
- **Back up both,** for example in a password manager. If you lose either, you can prove your
  website again and use a new key, but it's slower and viewers see the change.

**Already have a key without a password?** Load it on the claim page, type a password and press
**Download a password-protected copy**. It's the same key, so your registration doesn't change. Check
that the new file signs a video, back it up, then delete every copy of the old one.

**Signing automatically,** on a server? Nobody is there to type a password, so this is the one case
for a key without one: add `--no-password`. Keep the file in a secrets manager, never in the code or
a container image, and revoke the key if the machine is ever compromised.

## 4. Register your website

This lists your key under your website in the public record. The
[claim page](https://registry.framemark.io/claim) walks you through it: choose **A website or
organization**, create or load your key, enter your domain, and press **Show me what to add**. Then add
one of these to your website and press **Check**:

- **a DNS record:** a `TXT` record named `_framemark` with the value the page shows. It can take a few
  minutes to appear.
- **a file** at `https://example.test/.well-known/framemark.json`. Site builders such as Squarespace
  can't serve a file there, so use the DNS record.

Press **Claim identity** to finish. The page then shows the command to sign with.

**Keep the record or file in place.** The registry checks it again regularly, and viewers' software stops
trusting an identity that hasn't passed for 30 days. If a check fails, fix the record and run
`framemark reverify example.test`.

Prefer the command line? Run `framemark register example.test --key my-key.pem` and follow what it prints.

## 5. Sign a video

Finish editing first, then run:

```bash
framemark sign talk.mp4 --key my-key.pem --creator-id example.test --output talk.signed.mp4
```

`--creator-id` is the website you registered. Signing takes about as long as the video plays at 1080p on a
recent laptop. You get three files:

- **`talk.signed.mp4`** is the video to post.
- **`talk.signed.segments.json`** holds the signatures. The registry has a copy.
- **`talk.signed.anchor.json`** is a receipt showing when you signed. Keep it: with it, the video can be
  checked offline.

If it says the registry couldn't be reached or your website isn't registered, the signed files are kept.
Fix that, then run both of these. Without the first, the video stops passing if you ever replace the key.
Without the second, a copy that lost its metadata can't be looked up.

```bash
framemark anchor talk.signed.segments.json --key my-key.pem
framemark publish talk.signed.segments.json
```

### Choosing a style

framemark adds a small tag to the picture, so that a copy can still be checked after a platform strips
the file's metadata.

| `--style` | What viewers see | Checked after an upload? |
|---|---|---|
| `edgestrip` (default) | A thin strip along the bottom edge, about 1% of the picture. The rest is untouched | Yes |
| `dctmark` | A visible texture over the whole picture, strongest on smooth or dark areas such as sky and walls | Yes |
| `phash` | Nothing | **Only with its `.segments.json` file,** so post that next to the video |

Keep the default unless you don't want a strip. If you use `dctmark`, watch the signed file before you
post it.

## 6. Post it

Upload `talk.signed.mp4` wherever you normally post.

- **Don't edit it after signing.** Cuts, filters and captions added afterwards show as changes. Cropping
  off the bottom edge or covering it also removes the tag.
- **Compressing and resizing are fine,** though a very small, heavily compressed copy can fail on a frame
  or two.
- **Trimmed or cropped to vertical around the center?** Viewers see amber, with the reason. A vertical
  crop needs a source of 720p or more. For green, export the vertical version first and sign that.
- **If you can, also post the file on your own site** and link to it, so there is an exact copy.

## 7. Check a video file

To check your own signed video, or a file someone sent you:

```bash
framemark verify talk.signed.mp4
```

```
PASS  — all frames match the signed manifest.
TRUSTED — signed by example.test (domain verified); identity verified 2026-11-30T21:49:45+00:00
Sound          : matches what was signed (worst 200 ms: 0.00, delay +0 ms)
```

- **`PASS` and `TRUSTED`:** intact, and signed by the owner of that website.
- **`UNVERIFIED`:** intact, but nothing checked who owns the key, and anyone can make a key and call
  themselves anything.
- **`UNTRUSTED`:** the key is revoked, isn't that creator's, or their identity is out of date.
- **`FAIL`:** the picture or sound was changed, part is missing, or the video was never signed. The lines
  above it say which.

`framemark-viewer VIDEO` plays the video with the result in a bar. It checks the picture only. The
[reference](https://github.com/Yca18/framemark/blob/main/docs/cli-reference.md#checking-a-video) covers every result, checking offline, and signing a clip of someone
else's video.

## 8. If your key is replaced, lost or stolen

Videos you signed earlier keep verifying, as long as the registry recorded them while the key was good.
`sign` does that by default.

- **Replace it,** say once a year:

    ```bash
    framemark rotate example.test --key my-key.pem
    ```

    Then **update your DNS record or file** to the value it prints, or the next check fails.

- **Stolen or leaked?** Replace it as above first, so that you have a good key. Then revoke the old one, with
  the earliest time it could have leaked:

    ```bash
    framemark revoke example.test --key my-key.old.pem --reason compromised --compromised-since 2026-11-30T21:52:00Z
    ```

    Videos recorded before that time stay valid. Later ones, and any that were never recorded, turn red. If you leave the time out, the
    cutoff is when you revoke it.

- **Lost?** Register again with a new key, and publish the new record or file it prints. It takes effect
  after a 72-hour wait:

    ```bash
    framemark register example.test --key new.pem --replace-keys lost
    ```

## 9. If something goes wrong

| Problem | Fix |
|---|---|
| "no TXT record" or "could not fetch" | Your record or file isn't visible yet. Wait a few minutes and check again. The file must open over HTTPS without redirecting to another site. |
| "a framemark record for a different key" | The record is for an older key, or for one made by a second click on the claim page. Change it to the value shown now. |
| `ffmpeg` not found | Install it ([step 2](#2-install)), then open a new terminal. |

The [reference](https://github.com/Yca18/framemark/blob/main/docs/cli-reference.md#troubleshooting) has more. It also covers
[hosted signing](https://github.com/Yca18/framemark/blob/main/docs/cli-reference.md#hosted-signing), if you can't run ffmpeg yourself.

## Practice without the public record

Turn the registry off and check against your own public key. Nothing leaves your computer, and the last
command should print `PASS`. Registering can't be practiced this way.

```bash
export FRAMEMARK_REGISTRY_URL=off
framemark keygen --no-password --output practice.pem
framemark sign talk.mp4 --key practice.pem --creator-id example.test --output practice.signed.mp4
framemark verify practice.signed.mp4 --key practice.pub.pem
```

On Windows, the first line is `$env:FRAMEMARK_REGISTRY_URL = "off"` in PowerShell. Close the terminal
afterwards, or run `unset FRAMEMARK_REGISTRY_URL`, to turn the registry back on.
