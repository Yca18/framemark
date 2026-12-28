# Chrome Web Store listing

Everything the store's developer dashboard asks for, ready to paste. The extension is described
in [extension.md](extension.md); the privacy answers below follow its "How a check runs" and
"Badges" sections and the registry's privacy page (`https://registry.framemark.io/privacy`).
If the extension's network calls or permissions change, update this file, that page and the
dashboard together.

## The package

```bash
extension/wasm/build.sh            # needs clang + lld; or use CI's extension-wasm artifact
python3 extension/tools/package.py # writes dist/framemark-extension-<version>.zip
```

Or download the `extension-zip` artifact from the latest green `tests` run on `main` (job
"extension zip"); it is built from that commit's source. **Upload that one:** its hash is the one
in extension.md. The zip is byte-for-byte reproducible with the same compiler, but another clang,
such as Apple's, compiles a slightly different `verifier.wasm` from the same source, and so a
different zip. `package.py` refuses a stale WASM (its `.source-sha256` must match `verifier.c`
and `tables.h`) and a stale `watch.js`. Each upload needs a higher `version` in
`extension/manifest.json`.

## Store listing tab

**Name:** framemark

**Summary** (from the manifest, at most 132 characters):
Checks framemark signatures on videos: who signed them, and whether the frames still match.

**Category:** Tools. **Language:** English.

**Description:** paste the text inside the box as it is: one line per paragraph and bullet, no
markdown (the store shows its line breaks and any `*` as typed). The same text, ready to copy,
is in [chrome-web-store-description.txt](chrome-web-store-description.txt).

```text
framemark checks whether a video really comes from who it says, and whether it has been changed since they published it.

Publishers sign their videos frame by frame with framemark. This extension checks those signatures while you watch, on the page, without uploading anything.

• Turn on "Check videos on all websites" (one switch) and signed videos get a badge as they play: "checking…" right away, a verdict about 2 seconds in, kept up to date for as long as the video plays:
  – Signed: the picture and sound are signed by example.com, and what played matches what they signed. (Videos signed before December 2026 cover the picture only; the badge says so.)
  – Caution: signed, with a caveat (cropped, sound muted in places, identity not current, a lookalike name).
  – Failed: frames were edited, cut or replaced since signing, or the sound was replaced or dubbed.
  Unsigned videos look exactly as they always did.
• Click a badge to see what was checked, and by whom: the picture and sound (your computer), who the signer is (framemark), and the public record.
• Prefer fewer permissions? Leave that off and turn framemark on for one site at a time from the toolbar button. Either way the badge sits on the player's edge, with a mark on the toolbar button: framemark never draws inside the picture, so a "Signed by" label inside a video is part of the video, not from us. Nothing runs on a site until you turn it on.
• Paste a link to a video file to check it too.

Why Chrome says "read and change": that is Chrome's standard warning for any extension that runs on web pages, the same one password managers and ad blockers show. framemark only looks at the videos on a page and draws its badge beside the player. It never reads the page's text, forms or passwords.

Private by design: frames and sound are checked on your computer and never leave it. The extension sends no browsing history and no page addresses. It contacts only the framemark registry (or, while the registry is down, its public mirror), and only to download its public key log and to look up the signature of a video that carries a framemark marker. No accounts, no analytics.

Open about its limits: videos signed before December 2026 cover the picture, not the sound; it checks the frames and sound that play, at least 5 times a second (up to 20 on a fast computer), not every frame of the file; skipped parts aren't checked; DRM-protected video can't be read; and a page can draw a fake badge, so the verdict that counts is the one in the extension's own popup and toolbar mark.

About framemark: https://www.framemark.io
How it works and the registry it trusts: https://registry.framemark.io/getting-started
```

**Icon:** `extension/icons/icon-128.png` (also inside the zip).

**Screenshots** (1280×800 PNG, at most 5; take them in a normal Chrome window at 100 % zoom,
cropped to 1280×800, with the popup open where it applies):

1. The in-page badge on a signed video on YouTube (the Earth A dctmark example,
   https://youtu.be/dF-NYPY5GVs): the green tab on the player's top edge (outside the picture,
   never on it), the ✓ on the toolbar icon, and the badge's tooltip visible. From
   0.4.0: the badge clicked, with its panel open, instead of the tooltip.
2. The same video with the popup open: the green "Picture and sound signed by …" card (once a
   demo video signed with sound is up; until then "Picture signed by …"), "Check videos on all
   websites" on.
3. The red "Changed since signing" badge and popup card on the tampered example with a region
   blacked out (https://youtu.be/iqCrR0xvx84).
4. "framemark · checking…" on the player's edge, in the first second of a signed video.
5. The popup on a site that's off: "Off on <site>", with "Enabled on <site>" unticked, and
   Chrome's permission prompt after ticking it.

**Small promo tile** (440×280, the dashboard asks for it): the 128 px icon on the accent blue
`#3b4fd8` with "framemark" and "Check who signed this video" in white.

**What's new in 0.3.0** (for the listing's description, if it has a changes line): "Checks the
sound too, for videos signed with framemark 0.3.0: a dubbed or spliced soundtrack reads red."
No permission changes: the sound is read from the playing video on the page, like its frames.

**Homepage URL:** `https://www.framemark.io`
**Support URL:** `https://registry.framemark.io/getting-started`. The dashboard's account
contact email (shown to users as the support address) is `privacy@framemark.io`, which forwards.

## Privacy practices tab

**Single purpose:**
Check framemark signatures on videos the user watches: show who signed a video and whether its
frames still match what they signed.

**Permission justifications:**

| Permission | Justification to paste |
|---|---|
| `scripting` | Register the badge script only on the sites the user turned framemark on for (all websites, or one site at a time), after they granted that site's permission. |
| `offscreen` | Download and decode a video file whose link the user pasted, in an offscreen document (the service worker can't decode video). |
| `storage` | Keep a local copy of the framemark registry's public key log and the list of sites the user switched badges on for. Stored on the user's computer only. |
| Host permission `https://registry.framemark.io/*` | The server the extension talks to: it downloads the public key log and looks up the signature for a signed video's tag. Only when it doesn't answer, the same reads go to its public mirror at mirror.framemark.io (GitHub Pages, cross-origin reads allowed, so no permission is needed for it). |
| Optional host permission `https://*/*` | Requested at run time, never at install: all of it only when the user turns on "Check videos on all websites" (with a per-site off switch); one site's origin when the user turns framemark on for that site, or pastes a link to a video file there. The popup explains Chrome's "read and change" warning before it appears. On those sites the script only finds `<video>` elements, reads their frames on the device and draws a badge beside the player: it never reads page text, forms, passwords or cookies, and changes nothing else. Nothing is sent unless a video carries a framemark tag. |

**Remote code:** No. All code, including the WebAssembly verifier, is in the package
(`wasm-unsafe-eval` in the CSP only lets the packaged `lib/verifier.wasm` compile).

**Data usage** (what the dashboard calls "collected" means sent off the user's device):

| Category | Answer | Why |
|---|---|---|
| Personally identifiable information | No | |
| Health information | No | |
| Financial and payment information | No | |
| Authentication information | No | |
| Personal communications | No | |
| Location | No | |
| Web history | No | Page addresses and history are never sent. |
| User activity | No | No clicks, keystrokes or scrolling are recorded or sent. |
| Website content | **Yes** | To look up a video's signature, the extension asks the registry for a group of signed videos chosen by a few leading digits of a number read from the frames (its video tag, or for a crop the user checks, frame fingerprints). While the registry is small it downloads all of them and sends nothing about the video. Frames, hashes and page content stay on the device. |

Tick all three certifications: not sold to third parties; not used or transferred for purposes
unrelated to the single purpose; not used to determine creditworthiness or for lending.

**Privacy policy URL:** `https://registry.framemark.io/privacy` (live, with the contact address).

## Distribution tab

Visibility: Public (or Unlisted for a first round). Regions: all. Price: free.

## Listing

Approved 2026-12-13: <https://chromewebstore.google.com/detail/framemark/oidcgmdcclcmgnbkncjkbbdoanmliieg>. Each new version is uploaded under the same listing; bump
`version` in `extension/manifest.json` first.
