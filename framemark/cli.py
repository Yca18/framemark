import json
import subprocess
import sys
from pathlib import Path

import click
import cv2
import numpy as np
from PIL import Image

from . import chromawave, dctmark, edgestrip, pixelcode
from .cli_keys import ask_new_passphrase, load_key, new_password_option, open_password_option
from .exceptions import QRDecodeError
from .frame import GENESIS_PREV_HASH, FrameSigner, FrameVerifier, VideoSeal
from .frameio import read_bgr
from .keys import CreatorKey, CreatorPublicKey
from .manifest import VideoManifest
from .qr import decode_qr_payload, extract_qr_region, make_seal_frame, overlay_qr_on_frame
from .sdk import _decode_payload
from .derived import KINDS as DERIVED_KINDS
from .segment_sign import ENCODERS, X264_PRESETS
from .segments import (
    SegmentManifest, compute_phash, compute_tile_hashes, embed_in_mp4,
    find_manifest,
)

# Styles that carry only a 64-bit frame tag (or nothing) in the picture and
# put the signatures in a SegmentManifest -- see docs/verification-markers.md.
SEGMENT_STYLES = ("dctmark", "edgestrip", "phash")

# Signing with chromawave is deprecated: it fails after any re-encode, covers
# 2.6 % of the frame, and is slated for removal. Verifying it stays supported
# so videos already signed with it keep checking out.
CHROMAWAVE_DEPRECATION = (
    "Warning: --style chromawave is deprecated and will be removed in a future "
    "release. It does not survive re-encoding. Use --style edgestrip (thin strip along "
    "the bottom edge) or --style dctmark (visible texture). Existing chromawave "
    "videos will keep verifying."
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _require_ffmpeg() -> None:
    for tool in ("ffmpeg", "ffprobe"):
        result = subprocess.run(["which", tool], capture_output=True)
        if result.returncode != 0:
            raise click.ClickException(
                f"{tool} not found. framemark needs ffmpeg on your PATH. Install it with: macOS `brew install ffmpeg`, Debian/Ubuntu `sudo apt install ffmpeg`, Windows `winget install Gyan.FFmpeg`"
            )


def _video_info(path: Path) -> dict:
    result = subprocess.run(
        ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_streams", str(path)],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise click.ClickException(f"ffprobe failed: {result.stderr.strip()}")

    streams = json.loads(result.stdout).get("streams", [])
    video = next((s for s in streams if s["codec_type"] == "video"), None)
    if video is None:
        raise click.ClickException(f"No video stream found in {path}")

    num, den = video.get("r_frame_rate", "30/1").split("/")
    fps = float(num) / float(den)

    nb = video.get("nb_frames")
    if nb:
        frame_count = int(nb)
    else:
        duration = float(video.get("duration", 0))
        frame_count = max(1, int(duration * fps))

    return {
        "width": int(video["width"]),
        "height": int(video["height"]),
        "fps": fps,
        "frame_count": frame_count,
        "has_audio": any(s["codec_type"] == "audio" for s in streams),
    }


def _open_ffmpeg_writer(output: Path, width: int, height: int, fps: float,
                        audio_source: Path | None) -> subprocess.Popen:
    from .segment_sign import open_ffmpeg_writer
    return open_ffmpeg_writer(output, width, height, fps, audio_source)


# ---------------------------------------------------------------------------
# CLI group
# ---------------------------------------------------------------------------

@click.group()
def cli() -> None:
    """framemark — frame-by-frame cryptographic signing for video."""


# ---------------------------------------------------------------------------
# keygen
# ---------------------------------------------------------------------------

@cli.command()
@click.option("--output", "-o", required=True, type=click.Path(), help="Path for the private key PEM file.")
@new_password_option("the private key")
def keygen(output: str, password: bool) -> None:
    """Generate a new Ed25519 creator key pair. Never replaces an existing file."""
    priv_path = Path(output)
    pub_path = priv_path.with_suffix(".pub.pem")
    for path in (priv_path, pub_path):
        if path.exists():
            raise click.ClickException(f"{path} already exists, and a replaced key can't be recovered. "
                                       "Choose another --output, or move that file first.")

    passphrase = ask_new_passphrase(password)
    key = CreatorKey.generate()
    key.save(priv_path, password=passphrase)
    key.public_key.save(pub_path)

    click.echo(f"Private key : {priv_path}")
    click.echo(f"Public key  : {pub_path}")
    click.echo(f"Public key  (base64): {key.public_key.to_base64()}")


# ---------------------------------------------------------------------------
# well-known  — generate /.well-known/framemark.json for domain identity
# ---------------------------------------------------------------------------

@cli.command("well-known")
@click.argument("domain")
@click.option("--key", "-k", required=True, type=click.Path(exists=True), help="Creator public key PEM file.")
@click.option("--output", "-o", type=click.Path(), default=None, help="Output file (default: framemark.json).")
def well_known(domain: str, key: str, output: str | None) -> None:
    """Generate the JSON file to publish at https://DOMAIN/.well-known/framemark.json.

    Creators host this file on their domain so that the framemark monitor
    can confirm 'Video from DOMAIN (verified)' via TLS.

    Example:\n
        framemark well-known nytimes.com --key nytimes.pub.pem
    """
    from .keys import CreatorPublicKey
    pub = CreatorPublicKey.load(key)
    payload = json.dumps({
        "creator_id": domain,
        "public_key_b64": pub.to_base64(),
    }, indent=2)

    out_path = Path(output) if output else Path("framemark.json")
    out_path.write_text(payload)
    click.echo(f"Written: {out_path}")
    click.echo()
    click.echo("Publish this file at:")
    click.echo(f"  https://{domain}/.well-known/framemark.json")
    click.echo()
    click.echo("The monitor will fetch it over TLS and show:")
    click.echo(f"  ✓ {domain} (verified)")


# ---------------------------------------------------------------------------
# sign
# ---------------------------------------------------------------------------

@cli.command()
@click.argument("input_video", type=click.Path(exists=True))
@click.option("--key", "-k", required=True, type=click.Path(exists=True), help="Creator private key PEM.")
@click.option("--creator-id", required=True, help="Unique creator identifier.")
@click.option("--video-id", default=None, help="Video identifier (defaults to input filename stem).")
@click.option("--output", "-o", default=None, type=click.Path(), help="Output signed video path.")
@click.option("--manifest", "-m", default=None, type=click.Path(),
              help="Output manifest JSON path. Default: <output>.segments.json for segment styles "
                   "(where verify finds it), <input>.manifest.json for per-frame styles.")
@click.option("--position", default="bottom-right",
              type=click.Choice(["top-left", "top-right", "bottom-left", "bottom-right"]),
              show_default=True, help="QR code corner position.")
@click.option("--box-size", default=3, show_default=True, help="QR code module pixel size.")
@click.option("--no-overlay", is_flag=True, default=False,
              help="Produce manifest only; do not write a signed video.")
@click.option("--style", default="edgestrip",
              type=click.Choice(["qr", "chromawave", "pixelcode", *SEGMENT_STYLES]),
              show_default=True,
              help="Verification marker. Segment-signed (signatures in <output>.segments.json + "
                   "MP4 metadata, one per second, binding every frame's pHash): 'edgestrip' "
                   "(default; 64-bit frame tag in a thin strip along the bottom edge, the rest of "
                   "the picture is left alone), 'dctmark' (the tag spread over the whole picture as "
                   "a visible texture, no strip), 'phash' (no marker at all). "
                   "Full signature in every frame: 'qr' (visible corner QR), "
                   "'chromawave' (DEPRECATED visible ring seal), 'pixelcode' (fine grain over the picture). "
                   "chromawave and pixelcode only verify against the as-signed file -- any "
                   "re-encode breaks them (scripts/bench_markers.py). See docs/verification-markers.md.")
@click.option("--segment-frames", default=30, show_default=True,
              help="Frames per signed segment (segment styles only).")
@click.option("--crops/--no-crops", default=None,
              help="Segment styles: also sign each frame's center crop window (manifest format 4), so "
                   "a vertical (9:16) or square re-cut of this video verifies as CROPPED (amber) "
                   "instead of failing, and can be found by its frames. On by default for landscape "
                   "or square sources at least 720 px tall; adds about 5 ms and 100 bytes per frame.")
@click.option("--audio/--no-audio", "sign_audio", default=True, show_default=True,
              help="Segment styles: also sign the sound (manifest format 5), so a copy with its "
                   "soundtrack replaced, dubbed, cut or added fails. A video with no sound is signed "
                   "as silent. --no-audio leaves the sound unsigned (format 3/4). About 5 bytes per frame.")
@click.option("--workers", type=click.IntRange(min=1), default=None,
              help="Processes that mark frames in parallel (segment styles only). Default: "
                   "FRAMEMARK_SIGN_WORKERS, else one per CPU up to 8. The signed video is the "
                   "same whatever the number.")
@click.option("--preset", type=click.Choice(X264_PRESETS), default="medium", show_default=True,
              help="x264 preset for the signed video (segment styles). Faster presets can make larger "
                   "files (ultrafast about 2x); each listed one was checked to keep the mark "
                   "(docs/verification-markers.md, \"Encoders\").")
@click.option("--encoder", type=click.Choice(ENCODERS), default="libx264", show_default=True,
              help="Video encoder for the signed video (segment styles). 'videotoolbox' is the "
                   "Mac's hardware encoder: faster, larger files.")
@open_password_option
@click.option("--anchor/--no-anchor", default=None,
              help="After signing, anchor the seal (segment styles: the segment manifest) in the "
                   "trust registry so the video keeps verifying if this key is later revoked or "
                   "expires. On by default whenever a registry is configured; --no-anchor skips it.")
@click.option("--registry", default=None,
              help="Trust registry base URL (default: FRAMEMARK_REGISTRY_URL, else the production "
                   "registry; FRAMEMARK_REGISTRY_URL=off for none). The video is anchored there "
                   "unless --no-anchor is given.")
@click.option("--publish/--no-publish", default=None,
              help="dctmark/edgestrip: publish the signed segment manifest to the registry, so a "
                   "re-encoded copy without metadata can still be verified by its in-picture tag. "
                   "On by default whenever a registry is configured.")
@click.option("--c2pa/--no-c2pa", "c2pa_record", default=None,
              help="Also embed a C2PA (Content Credentials) record in the output MP4, signed with "
                   "this key (C2PA tools show the signer as untrusted). On by default when the "
                   "framemark[c2pa] extra is installed.")
@click.option("--derived-from", "derived_from", multiple=True, metavar="SOURCE",
              help="Segment styles: this video is cut or edited from SOURCE, a signed video by someone "
                   "else (or you): its segment manifest (.segments.json), the signed video itself, or "
                   "TAG:SEAL_HASH to fetch it from the registry. Signs a 'derived from' record naming "
                   "it, with the matching frames found automatically, so verifiers show \"Clip of "
                   "X's video\". Repeat for several sources.")
@click.option("--derived-kind", type=click.Choice(DERIVED_KINDS), default="clip", show_default=True,
              help="With --derived-from: what this video is, as verifiers will word it.")
def sign(
    input_video: str,
    key: str,
    creator_id: str,
    video_id: str | None,
    output: str | None,
    manifest: str | None,
    position: str,
    box_size: int,
    no_overlay: bool,
    style: str,
    segment_frames: int,
    crops: bool | None,
    sign_audio: bool,
    workers: int | None,
    preset: str,
    encoder: str,
    password: bool,
    anchor: bool | None,
    registry: str | None,
    publish: bool | None,
    c2pa_record: bool | None,
    derived_from: tuple[str, ...],
    derived_kind: str,
) -> None:
    """Sign every frame of INPUT_VIDEO with a creator private key.

    With --registry URL (or FRAMEMARK_REGISTRY_URL), the seal's hash (for segment styles, the
    segment manifest's) is then logged in the trust registry, giving the video a trusted
    signing time (docs/trust-registry.md §4.6), and a proof bundle (receipt plus the log proofs
    that let verifiers check the anchor offline) is written next to the manifest as
    <name>.anchor.json. Pass --no-anchor to skip that. If anchoring fails the
    signed files are kept and sign exits 1; retry with `framemark anchor MANIFEST`, then
    `framemark publish MANIFEST` (dctmark/edgestrip), as the error shows.
    """
    from . import defaults
    from . import segment_sign
    try:
        workers = segment_sign.sign_workers(workers)
    except ValueError as exc:
        raise click.ClickException(f"{exc}. Unset it or pass --workers N.")
    if encoder != "libx264" and not segment_sign.encoder_available(encoder):
        raise click.ClickException(f"This machine's ffmpeg has no {encoder} encoder "
                                   "(videotoolbox needs macOS). Use --encoder libx264.")
    # The built-in production default (no --registry, no FRAMEMARK_REGISTRY_URL) anchors only for
    # creators registered there; a registry the user named, or an explicit --anchor/--publish,
    # fails loudly instead (below).
    implicit = registry is None and defaults.registry_is_implicit()
    if registry is None:
        registry = defaults.default_registry()
    if anchor and not registry:
        raise click.UsageError("--anchor needs a registry: --registry URL (FRAMEMARK_REGISTRY_URL is off).")
    if publish and not registry:
        raise click.UsageError("--publish needs a registry: --registry URL (FRAMEMARK_REGISTRY_URL is off).")
    from . import c2pa_export
    if c2pa_record and not c2pa_export.available():
        raise click.UsageError('--c2pa needs the C2PA extra: pipx install "framemark[c2pa]".')
    if c2pa_record is None:
        c2pa_record = c2pa_export.available() and not no_overlay
    if derived_from and style not in SEGMENT_STYLES:
        raise click.UsageError(f"--derived-from needs a segment style ({', '.join(SEGMENT_STYLES)}), "
                               f"not {style}.")
    _require_ffmpeg()

    input_path = Path(input_video)
    video_id = video_id or input_path.stem

    creator_key = load_key(key, password)
    skipped = None      # the default registry, when this video isn't anchored or published there
    if implicit and registry and not (anchor or publish) and (anchor is None or publish is None):
        ok, why = _registered_at(registry, creator_id, creator_key)
        if not ok:
            click.secho(f"Registry    : {why}; signing without anchoring or publishing.", fg="yellow")
            skipped, registry = registry, None
    later_anchor, later_publish = anchor is not False, publish is not False and style in TAGGED_STYLES
    if anchor is None:
        anchor = bool(registry)
    if publish is None:
        publish = bool(registry)

    output_path = Path(output) if output else input_path.with_stem(input_path.stem + "_signed")
    if manifest:
        manifest_path = Path(manifest)
    elif style in SEGMENT_STYLES:
        # Next to the video, where `verify` and the players look for it.
        manifest_path = output_path.with_suffix(".segments.json")
    else:
        manifest_path = input_path.with_suffix(".manifest.json")

    info = _video_info(input_path)
    width, height, fps = info["width"], info["height"], info["fps"]
    total = info["frame_count"]

    click.echo(f"Video       : {input_path.name}  ({width}×{height} @ {fps:.3f} fps, ~{total} frames)")
    click.echo(f"Creator     : {creator_id}  |  Video ID: {video_id}")
    click.echo(f"Style       : {style}")
    click.echo(f"Output      : {output_path}")
    click.echo(f"Manifest    : {manifest_path}")
    if style == "chromawave":
        click.secho(CHROMAWAVE_DEPRECATION, fg="yellow", err=True)

    if style in SEGMENT_STYLES:
        sources = [_derived_source(s, registry) for s in derived_from]
        seg_manifest = _sign_segments(input_path, output_path, manifest_path, creator_key, creator_id,
                                      video_id, style, segment_frames, info, no_overlay, workers,
                                      encoder, preset, crops, sources, derived_kind, sign_audio)
        if anchor:
            _anchor_seal(registry, creator_id, creator_key, seg_manifest,  # type: ignore[arg-type]
                         manifest_path, key, password,
                         None if no_overlay else output_path, publish and style in TAGGED_STYLES)
        # Last: the bundle's metadata remux (in _anchor_seal) would drop the C2PA box.
        if c2pa_record and not no_overlay:
            _embed_c2pa(output_path, input_path, creator_key, creator_id, seg_manifest, registry)
        if publish and style in TAGGED_STYLES:
            _publish_manifest(registry, seg_manifest, manifest_path)  # type: ignore[arg-type]
        if skipped:
            _print_later(skipped, manifest_path, key, password, later_anchor, later_publish)
        return

    signer = FrameSigner(creator_key, creator_id, video_id)

    # Pass 1: sign every frame to collect signatures and compute the seal.
    # Ed25519 signing is deterministic so pass 2 will produce identical signatures.
    signatures = []
    frame_number = 0
    cap = cv2.VideoCapture(str(input_path))

    with click.progressbar(length=total, label="Signing   (1/2)", width=50) as bar:
        while True:
            bgr = read_bgr(cap)
            if bgr is None:
                break
            pil_frame = Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
            signatures.append(signer.sign_frame(pil_frame, frame_number, frame_number / fps))
            frame_number += 1
            bar.update(1)

    cap.release()
    seal = VideoSeal.create(creator_key, signatures)

    # Pass 2: re-read video, write seal frame first then overlaid content frames.
    # Reuses the signatures pass 1 already computed instead of re-signing
    # (signing is deterministic, so re-running it would just reproduce the
    # same result at the cost of a second full pHash+Ed25519 pass).
    if not no_overlay:
        cap2 = cv2.VideoCapture(str(input_path))
        writer = _open_ffmpeg_writer(
            output_path, width, height, fps,
            audio_source=input_path if info["has_audio"] else None,
        )

        seal_pil = make_seal_frame(seal, width, height, position=position, box_size=box_size)
        writer.stdin.write(np.array(seal_pil).tobytes())

        frame_number = 0
        with click.progressbar(length=total, label="Encoding  (2/2)", width=50) as bar:
            while True:
                bgr = read_bgr(cap2)
                if bgr is None:
                    break
                pil_frame = Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
                sig = signatures[frame_number]
                if style == "chromawave":
                    overlaid = chromawave.overlay_on_frame(pil_frame, sig)
                elif style == "pixelcode":
                    overlaid = pixelcode.overlay_on_frame(pil_frame, sig)
                else:
                    overlaid = overlay_qr_on_frame(pil_frame, sig, position=position, box_size=box_size)
                writer.stdin.write(np.array(overlaid).tobytes())
                frame_number += 1
                bar.update(1)

        cap2.release()
        writer.stdin.close()
        writer.wait()

    manifest_obj = VideoManifest(
        creator_id=creator_id,
        video_id=video_id,
        creator_public_key_b64=creator_key.public_key.to_base64(),
        frames=signatures,
        seal=seal,
    )
    manifest_obj.save(manifest_path)

    click.echo(f"\nSigned {frame_number} frames.")
    if not no_overlay:
        click.echo(f"Signed video : {output_path}")
    click.echo(f"Manifest     : {manifest_path}  ({manifest_path.stat().st_size // 1024} KB)")
    if anchor:
        _anchor_seal(registry, creator_id, creator_key, seal,  # type: ignore[arg-type]
                     manifest_path, key, password, None if no_overlay else output_path)
    # Last: the bundle's metadata remux (in _anchor_seal) would drop the C2PA box.
    if c2pa_record and not no_overlay:
        _embed_c2pa(output_path, input_path, creator_key, creator_id, seal, registry)
    if skipped:
        _print_later(skipped, manifest_path, key, password, later_anchor, later_publish)


def _registry_commands(manifest_path: Path, key_path: str, password: bool, registry: str | None,
                       anchor: bool, publish: bool) -> list[str]:
    """The commands that do afterwards what `sign` couldn't: anchor, then publish (the registry
    stores a manifest only for a registered key, and anchoring alone doesn't publish it).
    ``registry`` None leaves --registry out, for the built-in default."""
    import shlex

    where = ["--registry", registry] if registry else []
    commands = []
    if anchor:
        commands.append(["framemark", "anchor", str(manifest_path), "--key", key_path, *where,
                         *(["--password"] if password else [])])
    if publish:
        commands.append(["framemark", "publish", str(manifest_path), *where])
    return [shlex.join(c) for c in commands]


def _print_later(registry: str, manifest_path: Path, key_path: str, password: bool,
                 anchor: bool, publish: bool) -> None:
    """Last lines of a `sign` that skipped the default registry: how to add the video to it."""
    commands = _registry_commands(manifest_path, key_path, password, None, anchor, publish)
    if not commands:
        return
    click.secho("Not in the registry yet. Once your identity is registered "
                f"({registry.rstrip('/')}/claim) and the registry can be reached, run:", fg="yellow")
    for command in commands:
        click.echo(f"  {command}")


def _embed_c2pa(output_path: Path, input_path: Path, creator_key: CreatorKey, creator_id: str,
                seal: VideoSeal | SegmentManifest, registry: str | None) -> None:
    """Add the C2PA record last (any later ffmpeg pass would drop it).  A failure only warns:
    the framemark signatures don't depend on it."""
    from .c2pa_export import embed_c2pa

    try:
        embed_c2pa(output_path, key=creator_key, creator_id=creator_id, seal=seal, source=input_path,
                   registry=registry)
    except Exception as exc:     # the C2PA library's errors; the signed video is still complete
        click.secho(f"! C2PA record not added: {exc}", fg="yellow", err=True)
        return
    click.echo("C2PA         : Content Credentials record embedded (signer shows as untrusted in C2PA tools)")


def _report_c2pa(input_path: Path, seal: VideoSeal | SegmentManifest | None) -> None:
    """Report a C2PA record if the file has one.  Informational: never changes the verdict."""
    from .c2pa_export import read_c2pa

    info = read_c2pa(input_path)
    if info is None:
        return
    trust = ("trusted signer" if info.trusted else
             "untrusted signer (not on the C2PA trust list)" if info.only_untrusted_signer else
             f"INVALID ({', '.join(c for c in info.failure_codes if c != 'signingCredential.untrusted') or info.state})")
    line = f"C2PA record    : signed by {info.signer or '?'} ({info.alg or '?'}), {trust}"
    match = info.matches(seal) if seal is not None else None
    if match is True:
        line += "; it matches this framemark manifest"
    elif match is False:
        line += "; it names a DIFFERENT framemark manifest"
    click.echo(line)
    click.echo("                 (a claim inside the file; the framemark checks below decide the verdict)")


# Segment styles with a video_tag in the picture: their manifests can be looked up by tag.
TAGGED_STYLES = ("dctmark", "edgestrip")


def _publish_manifest(registry: str, manifest: SegmentManifest, manifest_path: Path) -> None:
    """Publish to the registry's manifest mirror.  A failure only warns: the signed video is
    complete; the manifest can be published later with `framemark publish`."""
    from .cli_registry import publish_segment_manifest

    try:
        data = publish_segment_manifest(registry, manifest)
    except click.ClickException as exc:
        click.secho(f"! Not published: {exc.message}\n  Retry with: framemark publish {manifest_path} "
                    f"--registry {registry}", fg="yellow", err=True)
        return
    click.echo(f"Published    : video tag {data.get('video_tag')} at {registry.rstrip('/')}{data.get('url', '')}")


def _registered_at(registry: str, creator_id: str, key: CreatorKey) -> tuple[bool, str]:
    """(True, "") if ``registry`` lists this key as active for ``creator_id``. Only decides whether
    the default registry is used at all; anchoring itself checks everything again."""
    import json as _json
    import urllib.parse as _up

    from .cli_registry import _http_get
    from .translog import key_id_for
    url = f"{registry.rstrip('/')}/v1/registry/creators/{_up.quote(creator_id, safe='')}"
    try:
        status, body = _http_get(url)
    except OSError as exc:
        return False, f"couldn't reach {registry} ({exc})"
    if status == 404:
        return False, f"{creator_id} is not registered at {registry}"
    if status != 200:
        return False, f"couldn't check {creator_id} at {registry} (HTTP {status})"
    try:
        data = _json.loads(body)
        state = data.get("state") or data
        keys = state.get("keys") or []
    except (ValueError, AttributeError):
        return False, f"couldn't read {registry}'s answer for {creator_id}"
    kid = key_id_for(key.public_key.to_base64())
    if any(k.get("key_id") == kid and k.get("status") == "active" for k in keys if isinstance(k, dict)):
        return True, ""
    return False, f"this key ({kid[:12]}…) is not an active key of {creator_id} at {registry}"


def _anchor_seal(registry: str, creator_id: str, creator_key: CreatorKey,
                 seal: VideoSeal | SegmentManifest, manifest_path: Path, key_path: str,
                 password: bool, video_path: Path | None, publish: bool = False) -> None:
    """Anchor one freshly signed seal and write its receipt next to ``manifest_path``.

    On failure the signed outputs are left in place (they are valid, just not anchored) and
    the command exits 1 with the retry commands, so scripts notice. ``publish``: the manifest was
    to be published next, so the retry includes that."""
    from .cli_registry import _http_post, anchor_receipt_path, write_anchor_bundle
    from .translog import key_id_for
    from .registry_client import AnchorRejected, RegistryUnavailable, anchor_seals

    receipt_path = anchor_receipt_path(manifest_path)
    try:
        receipt = anchor_seals(registry, creator_id, creator_key, [seal], http_post=_http_post)[0]
    except (AnchorRejected, RegistryUnavailable) as exc:
        retry = "\n    ".join(_registry_commands(manifest_path, key_path, password, registry, True, publish))
        kept = ", ".join(str(p) for p in (video_path, manifest_path) if p is not None)
        raise click.ClickException(
            f"The video is signed but NOT anchored: anchoring its seal in {registry} failed: {exc}\n"
            f"  The signed files are valid and were kept: {kept}\n"
            f"  The anchor receipt would have been written to: {receipt_path}\n"
            f"  Retry soon, while the key is still active:\n    {retry}\n"
            f"  (or sign with --no-anchor to skip anchoring)")
    bundled = write_anchor_bundle(receipt_path, registry, creator_id, receipt,
                                  key_id_for(creator_key.public_key.to_base64()),
                                  [video_path] if video_path is not None and video_path.is_file() else [])
    from .cli_registry import _publish_fingerprints
    _publish_fingerprints(registry, [seal])
    what = "manifest" if isinstance(seal, SegmentManifest) else "seal"
    click.echo(click.style(f"Anchored     : {what} {receipt['seal_hash'][:16]}… at log index {receipt['index']} "
                           f"({receipt['logged_at']})", fg="green"))
    click.echo(f"{'Proof bundle' if bundled else 'Receipt     '} : {receipt_path}")


FOREIGN_LINE = "! This video also carries another framemark signature ({n} frame(s) carry a mark from " \
               "another video or signer, e.g. a re-signed copy)."


def _derived_source(text: str, registry: str | None) -> SegmentManifest:
    """A ``--derived-from`` source: a manifest file, a signed video, or TAG:SEAL_HASH fetched from
    the registry (its signatures are checked when signing; its key when verifying)."""
    import re as _re

    from .segments import extract_from_mp4

    path = Path(text)
    if path.is_file():
        try:
            if path.suffix == ".json":
                return SegmentManifest.load(path)
            m = find_manifest(path) or extract_from_mp4(path)
        except (ValueError, KeyError, TypeError, OSError) as exc:
            raise click.BadParameter(f"{text}: not a segment manifest ({exc})", param_hint="--derived-from")
        if m is None:
            raise click.BadParameter(f"{text}: no segment manifest next to or inside this video",
                                     param_hint="--derived-from")
        return m
    ref = _re.fullmatch(r"([0-9a-f]{4}):([0-9a-f]{64})", text.lower())
    if ref is None:
        raise click.BadParameter(f"{text}: not a file, and not TAG:SEAL_HASH", param_hint="--derived-from")
    if not registry:
        raise click.BadParameter("TAG:SEAL_HASH needs a registry (--registry URL)", param_hint="--derived-from")
    from .cli_registry import _http_get
    from .derived import fetcher
    m = fetcher([registry], http_get=_http_get)(int(ref.group(1), 16), ref.group(2))
    if m is None:
        raise click.BadParameter(f"{text}: {registry} has no manifest with that tag and seal hash",
                                 param_hint="--derived-from")
    return m


def _sign_segments(input_path: Path, output_path: Path, sidecar: Path, creator_key: CreatorKey,
                   creator_id: str, video_id: str, style: str, segment_frames: int,
                   info: dict, no_overlay: bool, workers: int = 1, encoder: str = "libx264",
                   preset: str = "medium", crops: bool | None = None,
                   derived_from: list[SegmentManifest] | None = None,
                   derived_kind: str = "clip", sign_audio: bool = True) -> SegmentManifest:
    """Sign in a segment style (``segment_sign.sign_segment_video``, shared with hosted signing)
    and write the sidecar next to the video."""
    from .segment_sign import sign_segment_video

    try:
        with click.progressbar(length=info["frame_count"], label="Signing", width=50) as bar:
            manifest = sign_segment_video(
                input_path, None if no_overlay else output_path, creator_key, creator_id, video_id, style,
                width=info["width"], height=info["height"], fps=info["fps"], has_audio=info["has_audio"],
                segment_frames=segment_frames, progress=bar.update, workers=workers,
                encoder=encoder, preset=preset, crops=crops, derived_from=derived_from or (),
                derived_kind=derived_kind, audio=sign_audio)
    except ValueError as exc:
        if derived_from:
            raise click.ClickException(f"Not signed: {exc}. Check --derived-from.")
        raise
    manifest.save(sidecar)
    if manifest.derived is not None:
        from .derived import DerivedRecord
        rec = DerivedRecord.from_dict(manifest.derived)
        for src, ref in zip(derived_from or [], rec.sources):
            spans = ", ".join(f"frames {r.derived[0]}-{r.derived[1]} ← {r.source[0]}-{r.source[1]}"
                              for r in ref.ranges)
            click.echo(f"Derived from : {rec.kind} of {src.creator_id}'s {src.video_id}, {spans}")
    if not no_overlay:
        click.echo(f"\nSigned {manifest.total_frames} frames in {len(manifest.segments)} segments.")
    if manifest.audio_present:
        click.echo("Sound        : signed (one audio hash per frame)")
    elif manifest.audio_present is False:
        click.echo("Sound        : none; signed as silent, so sound added later fails")
    else:
        click.echo("Sound        : not signed (--no-audio)")
        click.echo(f"Signed video : {output_path}  (manifest also in MP4 metadata)")
    click.echo(f"Segments     : {sidecar}  ({sidecar.stat().st_size // 1024} KB)")
    return manifest


class _DerivedSources:
    """Where ``verify`` finds the source of a "derived from" record and how it checks the
    source's key: ``--source-manifest`` files, then the manifest mirror and registry; a key from
    ``--source-key``, else the registry's verdict (trusted or noted)."""

    def __init__(self, manifest_mirror: str | None = None, manifests: tuple[str, ...] = (),
                 keys: tuple[str, ...] = ()) -> None:
        self.mirror = manifest_mirror
        self.manifests = [SegmentManifest.load(p) for p in manifests]
        self.keys = {CreatorPublicKey.load(p).to_base64() for p in keys}

    def check(self, manifest: SegmentManifest):
        from . import cli_registry as cr
        from .derived import check, fetcher

        if manifest.derived is None:
            return None
        sources = [s for s in (self.mirror, _TRUST_REGISTRY[0] if _TRUST_REGISTRY else None)
                   if s and not s.startswith("offline:")]
        if _TRUST_OPTIONS.get("offline"):
            sources = [s for s in sources if s == self.mirror]

        def key_ok(m: SegmentManifest) -> bool:
            if m.public_key_b64 in self.keys:
                return True
            if _TRUST_REGISTRY is None:
                return False
            url, log_key, is_mirror = _TRUST_REGISTRY
            level, _ = cr.registry_verdict(url, log_key, m.creator_id, m.public_key_b64, m,
                                           mirror=is_mirror, bundles=_TRUST_OPTIONS.get("bundles", ()),
                                           offline=_TRUST_OPTIONS.get("offline", False))
            return level in ("trusted", "noted")

        return check(manifest, fetch=fetcher(sources, http_get=cr._http_get, local=self.manifests),
                     key_ok=key_ok)


def _report_derived(manifest: SegmentManifest, sources: "_DerivedSources | None", verbose: bool) -> None:
    """Print the video's "derived from" note: plain for a matching or unchecked claim (D9), amber
    for an edited clip or a false claim (D10).  Never changes the exit code.  A source the video
    checkably declares replaces its "first signed by" notice."""
    found = (sources or _DerivedSources()).check(manifest)
    if found is None:
        return
    line = f"Derived from   : {found.label()}"
    if found.amber:
        click.secho(line, fg="yellow", bold=True)
    else:
        click.echo(line)
    if verbose:
        for e in found.errors:
            click.echo(f"  derived: {e}")
    _TRUST_OPTIONS["declared"] = {s.creator_id for s in found.sources if found.declares(s.creator_id)}


def _verify_segments(input_path: Path, manifest: SegmentManifest,
                     public_key: CreatorPublicKey | None, verbose: bool,
                     derived_sources: "_DerivedSources | None" = None) -> None:
    click.echo(f"Verifying video: {input_path.name} against segment manifest "
               f"({manifest.total_frames} frames, {len(manifest.segments)} segments)")
    check = manifest.verify(public_key)
    if not check.valid:
        for e in check.errors:
            click.echo(f"  manifest: {e}")
        click.echo(click.style("\nFAIL — segment manifest does not verify.", fg="red", bold=True))
        sys.exit(1)
    _report_derived(manifest, derived_sources, verbose)
    if public_key is None:
        click.echo(f"  Key taken from manifest: {manifest.creator_id} "
                   "(check it against the creator's registered key)")
    from .segment_playback import check_segment_video

    def show(res, r) -> None:
        if verbose or (not r.valid and res.counts[r.status] <= 5):
            click.echo(f"  frame {res.checked - 1:>6}  {r.status}  idx={r.frame_number} "
                       f"d={r.distance} via {r.method}")

    res = check_segment_video(input_path, manifest, on_frame=show)
    if res.crop_text:
        click.echo(f"Bars           : {res.crop_text}")
    counts, complete, bad = res.counts, res.complete, res.bad
    click.echo(f"\nFrames checked : {res.checked}  ({', '.join(f'{k}={v}' for k, v in sorted(counts.items()))})")
    click.echo(f"Index source   : {', '.join(f'{k}={v}' for k, v in sorted(res.methods.items()))}")
    click.echo(f"Reached end    : {'yes' if complete else 'NO — trimmed?'}")
    if res.foreign_marks:
        click.secho(FOREIGN_LINE.format(n=res.foreign), fg="yellow", bold=True)
    if res.intact and res.cropped_frames:
        _trust_gate(manifest.creator_id,
                    public_key or CreatorPublicKey.from_base64(manifest.public_key_b64), manifest)
        # Never green: what was cut away was not checked.
        click.secho(f"\nCROPPED — {res.cropped_frames} frame(s) are a vertical or square crop of "
                    f"{manifest.creator_id}'s signed video; the visible part matches, what was cut "
                    "away was not checked.", fg="yellow", bold=True)
        sys.exit(EXIT_UNVERIFIED)
    if res.intact and res.partial_frames:
        # An untrusted key outranks the overlay: red, exit 1 (the SDK and /v1/verify agree).
        _trust_gate(manifest.creator_id,
                    public_key or CreatorPublicKey.from_base64(manifest.public_key_b64), manifest)
        # Never green: the hidden parts of these frames were not checked.
        click.secho(f"\nPARTLY UNVERIFIED — {res.partial_frames} frame(s) match except where something is "
                    f"drawn over them (median {res.tile_share:.0%} of tiles matched); "
                    "the rest match the signed manifest.", fg="yellow", bold=True)
        sys.exit(EXIT_UNVERIFIED)
    if bad == 0 and complete:
        sound = _check_sound(input_path, manifest) if manifest.signs_audio else None
        _pass_or_unverified("all frames match the signed manifest", manifest.creator_id,
                            public_key or CreatorPublicKey.from_base64(manifest.public_key_b64), manifest,
                            key_pinned=public_key is not None, sound=sound)
    else:
        click.echo(click.style("\nFAIL — see above.", fg="red", bold=True))
        sys.exit(1)


def _clock(s: float) -> str:
    return f"{int(s // 60)}:{s % 60:04.1f}"


def _check_sound(input_path: Path, manifest: SegmentManifest) -> str:
    """A v5 manifest whose picture matches: compare the sound.  Returns the line printed after
    PASS; a changed, out-of-sync or added sound is a FAIL (exit 1) here.  The picture's verdict
    is printed first, so the output says which part failed (docs/design-30-audio.md, P4)."""
    from . import audio as fm_audio

    sound = fm_audio.decode(input_path)
    if not manifest.audio_present:
        res = fm_audio.check_added(sound)
        if res.ok:
            return "Sound          : none, as signed"
        click.echo("Sound          : this copy has sound; the video was signed without any")
        click.secho("\nFAIL — the picture matches, but sound was added since signing.", fg="red", bold=True)
        sys.exit(1)
    res = fm_audio.compare(manifest.all_audio(), sound, manifest.fps)
    if res.status == "missing":
        return ("Sound          : not checked: this copy has none (the video was signed with sound, "
                "so nothing it says was changed)")
    if res.ok:
        return f"Sound          : matches what was signed (worst 200 ms: {res.worst:.2f}, delay {res.offset_ms:+d} ms)"
    spans = lambda rs: ", ".join(f"{_clock(a)}–{_clock(b)}" for a, b in rs[:5]) + (" …" if len(rs) > 5 else "")
    if res.status == "muted":
        # Amber, as an overlay is: nothing new is said, but what was muted wasn't checked.
        click.echo(f"Sound          : muted at {spans(res.muted)}; the rest matches what was signed")
        _trust_gate(manifest.creator_id, CreatorPublicKey.from_base64(manifest.public_key_b64), manifest)
        click.secho(f"\nPARTLY UNVERIFIED — the picture matches; the sound is muted at {spans(res.muted)}, "
                    "so what was said there wasn't checked.", fg="yellow", bold=True)
        sys.exit(EXIT_UNVERIFIED)
    if res.ranges:
        # Changed: only where. Muted and shifted stretches among changed ones say nothing more
        # (other speech matches somewhere now and then), and the extension shows only these too.
        click.echo(f"Sound          : CHANGED at {spans(res.ranges)} (worst 200 ms: {res.worst:.2f}, "
                   f"threshold {fm_audio.THRESHOLD})")
    else:
        if res.muted:
            click.echo(f"Sound          : muted at {spans(res.muted)}")
        click.echo(f"Sound          : out of sync at {spans(res.shifted)} (matches, but shifted against the rest)")
    what = "the sound was changed" if res.ranges else "the sound is out of sync"
    click.secho(f"\nFAIL — the picture matches, but {what} since signing.", fg="red", bold=True)
    sys.exit(1)


# ---------------------------------------------------------------------------
# verify
# ---------------------------------------------------------------------------

@cli.command()
@click.argument("input", type=click.Path(exists=True))
@click.option("--key", "-k", default=None, type=click.Path(exists=True),
              help="Creator public key PEM: the key you trust for this creator. Without it (or --registry) a "
                   "video signed with the key embedded in it is only UNVERIFIED (exit 3).")
@click.option("--manifest", "-m", default=None, type=click.Path(exists=True),
              help="Companion manifest JSON. If provided, verifies against manifest (fast path).")
@click.option("--position", default="bottom-right",
              type=click.Choice(["top-left", "top-right", "bottom-left", "bottom-right"]),
              show_default=True, help="QR code position (visual path only).")
@click.option("--segments", "-s", default=None, type=click.Path(exists=True),
              help="SegmentManifest JSON (dctmark/edgestrip/phash styles). Auto-detected from "
                   "<video>.segments.json or the MP4's metadata if omitted.")
@click.option("--verbose", "-v", is_flag=True, default=False, help="Print per-frame results.")
@click.option("--registry", default=None,
              help="Check the signing key against this trust registry (default: FRAMEMARK_REGISTRY_URL, "
                   "else the production registry; FRAMEMARK_REGISTRY_URL=off for none): it must belong "
                   "to the creator, not be revoked or expired, and the identity must be freshly verified.")
@click.option("--log-key", envvar="FRAMEMARK_LOG_PUBLIC_KEY", default=None,
              help="Pinned base64 public key of the registry log (with --registry).")
@click.option("--bundle", "bundle_path", default=None, type=click.Path(exists=True),
              help="Proof bundle (<name>.anchor.json) of the video's anchor. Auto-detected next to "
                   "the video or manifest. Used instead of asking the registry about this video, "
                   "and on its own when the registry can't be reached.")
@click.option("--offline", is_flag=True, default=False,
              help="Don't contact the registry: check the signing key from the proof bundle (and "
                   "the local registry cache) only. Needs --log-key. Reports \"checked offline\": "
                   "revocations after the bundle's tree head are not checked.")
@click.option("--registry-mirror", envvar="FRAMEMARK_REGISTRY_MIRROR", default=None,
              help="Check the key against a static registry mirror (`framemark mirror sync`; a URL or "
                   "directory) instead of the registry itself. Needs --log-key; verified the same way.")
@click.option("--manifest-mirror", envvar="FRAMEMARK_MANIFEST_MIRROR", default=None,
              help="With no sidecar or metadata manifest, fetch candidates by the in-picture video tag "
                   "from this URL or directory before the registry. Fetched manifests are verified "
                   "like any other; the host is never trusted.")
@click.option("--source-manifest", "source_manifests", multiple=True, type=click.Path(exists=True),
              help="A video with a 'derived from' record (\"Clip of X's video\"): the source's segment "
                   "manifest, used before fetching it from the manifest mirror or registry. Repeatable.")
@click.option("--source-key", "source_keys", multiple=True, type=click.Path(exists=True),
              help="A public key PEM you trust for a source video's creator, as --key is for this "
                   "video's. Without it (or the registry) the claim is shown as not checked. Repeatable.")
def verify(
    input: str,
    key: str | None,
    manifest: str | None,
    segments: str | None,
    position: str,
    verbose: bool,
    registry: str | None,
    log_key: str | None,
    bundle_path: str | None,
    offline: bool,
    registry_mirror: str | None,
    manifest_mirror: str | None,
    source_manifests: tuple[str, ...],
    source_keys: tuple[str, ...],
) -> None:
    """Verify frame signatures in INPUT (video file or manifest JSON).

    Every video carries its signer's public key, so its signatures always check out against
    that key; that only shows the video is intact, not who signed it.  So a video PASSes
    (exit 0) only if its key was checked: given with --key (required for the manifest fast
    path), or trusted by the registry (--registry: otherwise UNTRUSTED, exit 1).  With
    neither, an intact video is UNVERIFIED (exit 3).  Tampered or unsigned: FAIL, exit 1.

    A proof bundle (<name>.anchor.json, written by `sign` / `anchor` / `bundle`) next to the
    video or manifest is checked instead of looking the video's anchor up, so the registry
    never learns which video is being verified. With --offline (or if the registry can't be
    reached) the bundle alone decides: TRUSTED (checked offline: revocations after <tree head
    time> not checked), in yellow.
    """
    from .bundle import load_bundle, load_bundles

    global _TRUST_REGISTRY, _TRUST_OPTIONS, _TRUST_IMPLICIT
    from . import defaults
    _TRUST_IMPLICIT = registry is None and not registry_mirror and defaults.registry_is_implicit()
    if registry is None and not registry_mirror:
        registry = defaults.default_registry()
    if not log_key:
        log_key = defaults.pinned_log_key(registry_mirror or registry)
    if offline and not log_key:
        raise click.UsageError("--offline needs the registry's pinned log key (--log-key or FRAMEMARK_LOG_PUBLIC_KEY).")
    if registry_mirror and not log_key:
        raise click.UsageError("--registry-mirror needs --log-key (or FRAMEMARK_LOG_PUBLIC_KEY): "
                               "a mirror's own copy of the log key proves nothing.")
    if bundle_path:
        b = load_bundle(bundle_path)
        if b is None:
            raise click.UsageError(f"{bundle_path} is not a proof bundle (an old receipt? refresh it with "
                                   f"`framemark bundle {bundle_path}`).")
        bundles = [b]
    else:
        bundles = load_bundles(input, manifest, segments,
                               on_note=(lambda m: click.echo(f"  {m}")) if verbose else None)
    if offline and not registry and not registry_mirror:
        registry = next((b.get("registry") for b in bundles if b.get("registry")), None) or "offline:"
    _TRUST_REGISTRY = ((registry_mirror, log_key, True) if registry_mirror else
                       (registry, log_key, False) if registry else None)
    _TRUST_OPTIONS = {"bundles": bundles, "offline": offline}
    public_key = CreatorPublicKey.load(key) if key else None

    seg = SegmentManifest.load(segments) if segments else (
        None if manifest else find_manifest(input))
    if seg is None and not manifest:
        seg = _lookup_by_tag(Path(input), public_key, manifest_mirror)
    if not manifest:
        _report_c2pa(Path(input), seg)
    if seg is not None:
        _require_ffmpeg()
        _verify_segments(Path(input), seg, public_key, verbose,
                         derived_sources=_DerivedSources(manifest_mirror, source_manifests, source_keys))
        return

    if manifest:
        if public_key is None:
            raise click.UsageError("--key is required when verifying a manifest file.")
        _verify_manifest(Path(manifest), public_key, verbose)
    else:
        _require_ffmpeg()
        _verify_visual(Path(input), public_key, position, verbose)


def _verify_manifest(manifest_path: Path, public_key: CreatorPublicKey, verbose: bool) -> None:
    click.echo(f"Verifying manifest: {manifest_path}")
    m = VideoManifest.load(manifest_path)
    click.echo(f"Creator: {m.creator_id}  |  Video ID: {m.video_id}  |  Frames: {len(m.frames)}")

    results = m.verify_all(public_key)
    seal_valid = m.verify_seal(public_key)

    invalid = [r for r in results if not r.valid]
    broken_chain = [r for r in results if r.chain_valid is False]

    if verbose:
        for r in results:
            status = "OK" if r.valid else "FAIL"
            chain = "chain:ok" if r.chain_valid else ("chain:broken" if r.chain_valid is False else "")
            click.echo(f"  frame {r.frame_number:>6}  {status}  {chain}")
        click.echo(f"  seal    {'ok' if seal_valid else 'INVALID'}")

    _print_summary(len(results), invalid, broken_chain, seal_valid,
                   creator_id=m.creator_id, public_key=public_key, seal=m.seal)


def _verify_visual(
    input_path: Path,
    public_key: CreatorPublicKey | None,
    position: str,
    verbose: bool,
) -> None:
    _require_ffmpeg()
    info = _video_info(input_path)
    total = info["frame_count"]
    fps = info["fps"]

    click.echo(f"Verifying video: {input_path.name}  (~{total} frames)")

    verifier:    FrameVerifier | None    = FrameVerifier(public_key) if public_key else None
    active_key:  CreatorPublicKey | None = public_key
    cap = cv2.VideoCapture(str(input_path))

    invalid = []
    broken_chain = []
    results = []
    prev_hash = GENESIS_PREV_HASH
    frame_number = 0
    qr_failures = 0
    detected_seal: VideoSeal | None = None
    video_ident: tuple[str, str] | None = None   # (creator_id, video_id) of this video
    foreign = 0                                   # payloads from another video or signer

    with click.progressbar(length=total + 1, label="Verifying", width=50) as bar:
        while True:
            bgr = read_bgr(cap)
            if bgr is None:
                break

            pil_frame = Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
            payload   = _decode_payload(pil_frame, qr_position=position)

            if payload is None:
                qr_failures += 1
                bar.update(1)
                frame_number += 1
                continue

            if isinstance(payload, VideoSeal):
                detected_seal = payload
                # Bootstrap key from the embedded VideoSeal if none was provided.
                if verifier is None and payload.public_key_b64:
                    active_key = CreatorPublicKey.from_base64(payload.public_key_b64)
                    verifier   = FrameVerifier(active_key)
                    click.echo(f"  Key extracted from VideoSeal: {payload.creator_id}")
                bar.update(1)
                frame_number += 1
                continue

            if verifier is None:
                qr_failures += 1
                bar.update(1)
                frame_number += 1
                continue

            ident = (payload.creator_id, payload.video_id)
            if video_ident is None:
                video_ident = ((detected_seal.creator_id, detected_seal.video_id)
                               if detected_seal is not None else ident)
            foreign += ident != video_ident
            result = verifier.verify_signature(payload, expected_prev_hash=prev_hash)
            results.append(result)

            if not result.valid:
                invalid.append(result)
            if result.chain_valid is False:
                broken_chain.append(result)

            prev_hash = payload.chain_hash() if result.valid else b"\xff" * 16

            if verbose:
                status = "OK" if result.valid else "FAIL"
                chain = "chain:ok" if result.chain_valid else ("chain:broken" if result.chain_valid is False else "")
                click.echo(f"  frame {frame_number:>6}  {status}  {chain}")

            frame_number += 1
            bar.update(1)

    cap.release()

    if qr_failures:
        click.echo(f"\nWarning: {qr_failures} frame(s) had no readable QR code.")
    if foreign:
        click.secho(FOREIGN_LINE.format(n=foreign), fg="yellow", bold=True)

    if detected_seal is not None:
        seal_valid = detected_seal.verify_standalone(active_key, len(results), prev_hash)
    else:
        click.echo("Warning: no seal frame found — video may have been trimmed.")
        seal_valid = False

    _print_summary(len(results), invalid, broken_chain, seal_valid=seal_valid,
                   creator_id=detected_seal.creator_id if detected_seal else None, public_key=active_key,
                   seal=detected_seal, key_pinned=public_key is not None)


def _lookup_by_tag(input_path: Path, public_key: CreatorPublicKey | None,
                   manifest_mirror: str | None) -> SegmentManifest | None:
    """No local manifest: decode the in-picture video tag and fetch candidates from the manifest
    mirror and the configured registry (docs/trust-registry.md §4.14).  Only with a key to check
    against (--key or a registry): a fetched manifest must be signed by a key the verifier
    already trusts, so fetching never makes a verdict weaker.  Exits 1 if a tag decoded but no
    candidate verifies.  With no tag (a vertical crop, say) the registry's frame index is asked
    instead (``manifest_lookup.lookup_by_frames``); None if that finds nothing."""
    if public_key is None and _TRUST_REGISTRY is None:
        return None
    from . import cli_registry as cr
    from .manifest_lookup import lookup_by_frames, lookup_manifest, sample_video, tag_hex

    sources = [s for s in (manifest_mirror, _TRUST_REGISTRY[0] if _TRUST_REGISTRY else None)
               if s and not s.startswith("offline:")]
    if _TRUST_OPTIONS.get("offline"):
        sources = [s for s in sources if s == manifest_mirror]

    def key_ok(m: SegmentManifest) -> bool:
        if public_key is not None:
            return m.public_key_b64 == public_key.to_base64()
        url, log_key, is_mirror = _TRUST_REGISTRY  # type: ignore[misc]
        level, _ = cr.registry_verdict(url, log_key, m.creator_id, m.public_key_b64, m,
                                       mirror=is_mirror, **_TRUST_OPTIONS)
        return level != "untrusted"

    _require_ffmpeg()
    tag, frames = sample_video(input_path)
    # How much of each bucket the lookup reveals: from the local copy of the log (#26).
    chars = (cr.lookup_chars(_TRUST_REGISTRY[0], _TRUST_REGISTRY[1], _TRUST_REGISTRY[2],
                             offline=bool(_TRUST_OPTIONS.get("offline")))
             if _TRUST_REGISTRY and public_key is None else 4)
    if tag is None:
        # No tag (a vertical crop, or the tag didn't survive): the registry's frame index.
        m, source = lookup_by_frames(input_path, sources, http_get=cr._http_get, key_ok=key_ok,
                                     cache_dir=cr.manifest_cache_dir(), chars=chars)
        if m is not None:
            click.echo(f"Manifest       : found by its frames in the frame index of {source} "
                       f"({m.creator_id} / {m.video_id}); verified locally like any other")
        return m
    m, source, _ = lookup_manifest(input_path, sources, http_get=cr._http_get, key_ok=key_ok,
                                   cache_dir=cr.manifest_cache_dir(), samples=(tag, frames), chars=chars)
    if m is None:
        click.secho(f"FAIL  — no manifest found for video tag {tag_hex(tag)} that is signed by a trusted key "
                    f"and matches these frames (looked in: {', '.join(sources) or 'cache only'}).",
                    fg="red", bold=True)
        sys.exit(1)
    click.echo(f"Manifest       : fetched by video tag {tag_hex(tag)} from {source} "
               f"({m.creator_id} / {m.video_id}); verified locally like any other")
    return m


# Set by ``verify --registry``: (registry URL, pinned log key or None).
_TRUST_REGISTRY: tuple[str, str | None, bool] | None = None   # (url, log key, is a mirror)
# Set by ``verify``: the registry is the built-in default (the user named none), so an
# unreachable registry means "not checked" (UNVERIFIED), not UNTRUSTED.
_TRUST_IMPLICIT = False
# Set by ``verify``: {"bundles": [proof bundles found], "offline": bool}.
_TRUST_OPTIONS: dict = {}


def _trust_verdict(creator_id: str | None, public_key: CreatorPublicKey | None,
                   seal: VideoSeal | SegmentManifest | None = None) -> tuple[str, str]:
    from .cli_registry import registry_verdict

    url, log_key, is_mirror = _TRUST_REGISTRY  # type: ignore[misc]
    return registry_verdict(url, log_key, creator_id, public_key.to_base64() if public_key else None,
                            seal, mirror=is_mirror, unreachable_ok=_TRUST_IMPLICIT, **_TRUST_OPTIONS)


def _trust_gate(creator_id: str | None, public_key: CreatorPublicKey | None,
                seal: VideoSeal | SegmentManifest | None = None) -> None:
    """With --registry: exit 1 (UNTRUSTED) unless the registry trusts this key for this creator now
    (or ``seal`` — a VideoSeal or a SegmentManifest — was anchored in time: a revoked, expired or
    retired key, or a lapsed identity).  Exit 3 for a warning (PARTLY UNVERIFIED, e.g. a retired
    key and no anchor from before the retirement).  Trusted with a note (identity verified at
    signing) prints yellow and exits 0."""
    if _TRUST_REGISTRY is None:
        return
    level, line = _trust_verdict(creator_id, public_key, seal)
    if level == "unreachable":                 # only for the built-in default registry
        click.secho(f"Registry not checked: {line}", fg="yellow")
        return
    click.secho(line, fg={"trusted": "green", "noted": "yellow", "warning": "yellow"}.get(level, "red"),
                bold=True)
    if level == "warning":
        sys.exit(3)
    if level == "untrusted":
        sys.exit(1)


# Exit code for "the signatures check out, but nothing checked who owns the key" (and for the
# registry's "partly unverified" warning): distinct from 1, which means tampered or not signed.
EXIT_UNVERIFIED = 3

# After every PASS: the signature covers the picture, not the sound (roadmap #30), so a copy
# with replaced audio passes too.  The extension says the same (extension/lib/verdict.mjs).
SOUND_NOTE = "Sound not checked: framemark signs the picture only, so the audio could have been replaced."


def _pass_or_unverified(what: str, creator_id: str | None, public_key: CreatorPublicKey | None,
                        seal: VideoSeal | SegmentManifest | None, *, key_pinned: bool,
                        sound: str | None = None) -> None:
    """The video is intact.  It is a PASS only if its key was checked: given with --key, or
    trusted by the registry (``_trust_gate``).  A key taken from the video itself proves only
    that the video is self-consistent -- anyone can sign under any creator id -- so without
    either it is UNVERIFIED, exit 3.  framemark/CLAUDE.md: fail closed."""
    note = None
    if _TRUST_REGISTRY is not None and not key_pinned and _TRUST_IMPLICIT:
        level, line = _trust_verdict(creator_id, public_key, seal)
        if level == "unreachable":
            note = line
    if note is None and (key_pinned or _TRUST_REGISTRY is not None):
        click.secho(f"\nPASS  — {what}.", fg="green", bold=True)
        _trust_gate(creator_id, public_key, seal)
        click.echo(sound or SOUND_NOTE)
        sys.exit(0)
    click.echo(f"\n{what[0].upper()}{what[1:]} (key taken from the video itself).")
    if note:
        click.secho(f"Registry not checked: {note}", fg="yellow")
    click.secho(f"UNVERIFIED — nothing checked that {creator_id or 'the claimed creator'} owns this key.",
                fg="yellow", bold=True)
    click.echo("  Use --key PUB.pem or --registry URL.")
    sys.exit(EXIT_UNVERIFIED)


def _print_summary(
    total: int,
    invalid: list,
    broken_chain: list,
    seal_valid: bool | None,
    *,
    creator_id: str | None = None,
    public_key: CreatorPublicKey | None = None,
    seal: VideoSeal | None = None,
    key_pinned: bool = True,
) -> None:
    seal_failed = seal_valid is False  # None means "not checked" (visual path)
    if not invalid and not broken_chain and not seal_failed:
        seal_note = "" if seal_valid is None else ", seal valid"
        _pass_or_unverified(f"{total} frames verified, chain intact{seal_note}", creator_id, public_key, seal,
                            key_pinned=key_pinned)
    else:
        click.echo()
        if invalid:
            click.secho(f"FAIL  — {len(invalid)} invalid signature(s).", fg="red", bold=True)
            for r in invalid[:5]:
                click.echo(f"  frame {r.frame_number}: {r.error}")
            if len(invalid) > 5:
                click.echo(f"  ... and {len(invalid) - 5} more")
        if broken_chain:
            click.secho(f"FAIL  — {len(broken_chain)} broken chain link(s).", fg="red", bold=True)
            for r in broken_chain[:5]:
                click.echo(f"  frame {r.frame_number}")
        if seal_failed:
            click.secho("FAIL  — video seal invalid (frames may have been trimmed from the end).", fg="red", bold=True)
        sys.exit(1)


# ---------------------------------------------------------------------------
# trust registry: register / rotate / revoke / lookup (see docs/trust-registry.md)
# ---------------------------------------------------------------------------

from .cli_registry import COMMANDS as _REGISTRY_COMMANDS  # noqa: E402

for _cmd in _REGISTRY_COMMANDS:
    cli.add_command(_cmd)

from .cli_longevity import COMMANDS as _LONGEVITY_COMMANDS  # noqa: E402

for _cmd in _LONGEVITY_COMMANDS:
    cli.add_command(_cmd)
