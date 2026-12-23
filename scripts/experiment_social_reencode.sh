#!/usr/bin/env bash
# Social-media and screen-capture robustness experiment (docs/threat-model-adoption.md, question 4).
#
# Signs a 720p clip with each style through the real CLI (`framemark sign`),
# then derives renditions that approximate what a viewer's phone ends up with:
#
#   tiktok_letterbox   landscape video letterboxed into 1080x1920, ~2.5 Mbit/s H.264, metadata dropped
#   ig_landscape       1080 px wide, ~2 Mbit/s H.264, metadata dropped
#   reels_fill         center-cropped to 9:16 and scaled to 1080x1920 (the "fill screen" crop)
#   tiktok_unpad       tiktok_letterbox with the black bars cropped off again (what a verifier that
#                      detects letterboxing would check)
#   screencap          tiktok_letterbox shown on a 1170x2532 phone screen with app UI in the bars,
#                      recorded at ~6 Mbit/s (ReplayKit / MediaProjection-like), whole screen
#   screencap_overlay  same, but the UI (buttons, caption) sits on top of the video picture
#   screencap_crop     screencap with the video rectangle cropped back out (a verifier that knows
#                      where the video is on screen)
#   screencap_overlay_crop  screencap_overlay with the video rectangle cropped out (UI still on the picture)
#   screencap_small    screencap_crop downscaled to 360 px high (memory-limited analysis)
#
# Every rendition is verified with `framemark verify` against the creator's sidecar manifest
# (segment styles: platforms drop the MP4 metadata) or on its own (qr).
#
#   PYTHON=.venv/bin/python scripts/experiment_social_reencode.sh /tmp/social
# Env: FRAMES (default 150), STYLES (default "dctmark edgestrip phash qr").
# Writes WORK/results.md.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORK="${1:-$ROOT/social-work}"
FRAMES="${FRAMES:-150}"
STYLES="${STYLES:-dctmark edgestrip phash qr}"
PY="${PYTHON:-python3}"
mkdir -p "$WORK"
fm() { PYTHONPATH="$ROOT" "$PY" -c 'import sys; from framemark.cli import cli; sys.argv[0] = "framemark"; cli()' "$@"; }

KEY="$WORK/creator.pem"
[[ -f "$KEY" ]] || fm keygen --no-password -o "$KEY" > /dev/null
CLIP="$WORK/clip720.mp4"
[[ -f "$CLIP" ]] || ffmpeg -v error -y -i "$ROOT/samples/apollo11_one_small_step.mp4" -frames:v "$FRAMES" \
    -vf scale=1280:720 -an -c:v libx264 -crf 18 "$CLIP"

PLATFORM=(-map_metadata -1 -an -c:v libx264 -preset fast -g 60 -bf 2 -pix_fmt yuv420p)
# Phone screen 1170x2532 (even sizes: yuv420p); the 1080x1920 feed frame is shown at 1170 wide (1170x2080).
SCREEN="scale=1170:2080,pad=1170:2532:0:226:black"
# App chrome in the letterbox bars (status bar, caption, tab bar).
UI_BARS="drawbox=x=0:y=0:w=iw:h=140:c=gray@0.9:t=fill,drawbox=x=40:y=2180:w=900:h=60:c=white@0.8:t=fill,drawbox=x=0:y=2400:w=iw:h=132:c=gray@0.9:t=fill"
# The same UI, but sitting on the video picture (right-hand buttons, caption over the bottom of it).
# The video picture occupies x 0..1170, y 937..1595 of the screen (1080x608 at y 656 in the feed frame, x1.0833, +226).
UI_OVER="drawbox=x=1030:y=1000:w=110:h=500:c=white@0.85:t=fill,drawbox=x=30:y=1530:w=900:h=65:c=white@0.85:t=fill"
VIDEO_RECT="crop=1170:658:0:937"

render() {   # SRC OUT CONDITION
    local src="$1" out="$2" c="$3"
    case "$c" in
        tiktok_letterbox) ffmpeg -v error -y -i "$src" -vf "scale=1080:-2,pad=1080:1920:0:(oh-ih)/2:black" \
                              -b:v 2500k -maxrate 2500k -bufsize 5000k "${PLATFORM[@]}" "$out" ;;
        ig_landscape)     ffmpeg -v error -y -i "$src" -vf "scale=1080:-2" \
                              -b:v 2000k -maxrate 2000k -bufsize 4000k "${PLATFORM[@]}" "$out" ;;
        tiktok_unpad)     ffmpeg -v error -y -i "$WORK/$style/tiktok_letterbox.mp4" -vf "crop=1080:608:0:656" \
                              -crf 18 "${PLATFORM[@]}" "$out" ;;
        reels_fill)       ffmpeg -v error -y -i "$src" -vf "crop=ih*9/16:ih,scale=1080:1920" \
                              -b:v 2500k -maxrate 2500k -bufsize 5000k "${PLATFORM[@]}" "$out" ;;
        screencap)        ffmpeg -v error -y -i "$WORK/$style/tiktok_letterbox.mp4" -vf "$SCREEN,$UI_BARS" \
                              -b:v 6000k "${PLATFORM[@]}" "$out" ;;
        screencap_overlay) ffmpeg -v error -y -i "$WORK/$style/tiktok_letterbox.mp4" \
                              -vf "$SCREEN,$UI_BARS,$UI_OVER" -b:v 6000k "${PLATFORM[@]}" "$out" ;;
        screencap_crop)   ffmpeg -v error -y -i "$WORK/$style/screencap.mp4" -vf "$VIDEO_RECT" \
                              -crf 18 "${PLATFORM[@]}" "$out" ;;
        screencap_overlay_crop) ffmpeg -v error -y -i "$WORK/$style/screencap_overlay.mp4" -vf "$VIDEO_RECT" \
                              -crf 18 "${PLATFORM[@]}" "$out" ;;
        screencap_small)  ffmpeg -v error -y -i "$WORK/$style/screencap_crop.mp4" -vf "scale=-2:360" \
                              -crf 18 "${PLATFORM[@]}" "$out" ;;
    esac
}

CONDS="as_signed tiktok_letterbox tiktok_unpad ig_landscape reels_fill screencap screencap_overlay screencap_crop screencap_overlay_crop screencap_small"
{
    printf "| style |"; for c in $CONDS; do printf " %s |" "$c"; done; echo
    printf "|---|"; for c in $CONDS; do printf -- "---|"; done; echo
} > "$WORK/results.md"

for style in $STYLES; do
    D="$WORK/$style"; mkdir -p "$D"
    S="$D/as_signed.mp4"
    [[ -f "$S" ]] || fm sign "$CLIP" -k "$KEY" --creator-id creator.test --style "$style" -o "$S" \
        --no-anchor > "$D/sign.log" 2>&1
    row="| $style |"
    for c in $CONDS; do
        out="$D/$c.mp4"
        [[ "$c" == as_signed ]] || render "$S" "$out" "$c"
        log="$D/verify-$c.log"
        if [[ "$style" == qr ]]; then
            fm verify "$out" > "$log" 2>&1; code=$?
            ok=$(grep -Eo "[0-9]+ frames verified" "$log" | head -1)
            nq=$(grep -Eo "[0-9]+ frame\(s\) had no readable QR" "$log" | grep -Eo "^[0-9]+")
            cell="exit $code${ok:+, $ok}${nq:+, $nq unreadable}"
        else
            fm verify "$out" -s "$D/as_signed.segments.json" > "$log" 2>&1; code=$?
            stats=$(grep -E "^Frames checked" "$log" | sed 's/Frames checked : //')
            cell="exit $code: ${stats:-$(tail -1 "$log")}"
        fi
        row="$row $cell |"
        echo "done: $style / $c -> $cell"
    done
    echo "$row" >> "$WORK/results.md"
done
echo; cat "$WORK/results.md"
