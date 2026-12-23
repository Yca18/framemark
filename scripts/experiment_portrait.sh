#!/usr/bin/env bash
# Portrait (9:16) phone-video experiment (docs/threat-model-adoption.md §4, "Portrait phone video").
#
# Builds a 10 s, 30 fps, 1080x1920 clip from SRC (a 540x960 window at CROP_X,CROP_Y, scaled 2x), once
# clean and once with temporal grain like a phone sensor's, signs each with dctmark and edgestrip using
# a throwaway local key (--no-anchor: nothing is published), derives phone and platform renditions,
# verifies each against the sidecar manifest, and measures the marker's picture cost (PSNR/SSIM
# signed vs. unsigned; for edgestrip also above the strip).
#
#   PYTHON=.venv/bin/python scripts/experiment_portrait.sh SRC.mp4 /tmp/portrait
# The published numbers used NASA's public-domain "Earth_wAtmos_spin_02_1080p60.mp4" (CROP_X=690,
# CROP_Y=60, SS=5). Writes WORK/results.md. Verify exits 1 because the throwaway key is unregistered;
# the frame counts are what matter.
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="${1:?usage: experiment_portrait.sh SRC.mp4 [WORK]}"
D="${2:-$ROOT/portrait-work}"; mkdir -p "$D"
PY="${PYTHON:-python3}"
FF="${FFMPEG:-ffmpeg}"
CROP_X="${CROP_X:-690}"; CROP_Y="${CROP_Y:-60}"; SS="${SS:-5}"
fm() { PYTHONPATH="$ROOT" "$PY" -c 'import sys; from framemark.cli import cli; sys.argv[0] = "framemark"; cli()' "$@"; }

KEY=$D/creator.pem
[[ -f $KEY ]] || fm keygen --no-password -o "$KEY" > /dev/null

# 10 s at 30 fps (phone default), 1080x1920: a 540x960 window inside the globe, scaled 2x.
CROP="crop=540:960:$CROP_X:$CROP_Y,scale=1080:1920:flags=lanczos,fps=30"
[[ -f $D/src-clean.mp4 ]] || $FF -v error -y -ss "$SS" -i "$SRC" -t 10 -vf "$CROP" -an -c:v libx264 -crf 16 -pix_fmt yuv420p "$D/src-clean.mp4"
[[ -f $D/src-grain.mp4 ]] || $FF -v error -y -ss "$SS" -i "$SRC" -t 10 -vf "$CROP,noise=alls=8:allf=t" -an -c:v libx264 -crf 16 -pix_fmt yuv420p "$D/src-grain.mp4"

P=(-map_metadata -1 -an -pix_fmt yuv420p)
render() {  # in out cond
  local i=$1 o=$2
  case $3 in
    tiktok_1080)  $FF -v error -y -i "$i" -c:v libx264 -preset fast -g 60 -bf 2 -b:v 2000k -maxrate 2000k -bufsize 4000k "${P[@]}" "$o" ;;
    reels_1080)   $FF -v error -y -i "$i" -c:v libx264 -preset fast -g 60 -bf 2 -b:v 3000k -maxrate 3000k -bufsize 6000k "${P[@]}" "$o" ;;
    low_1080_1M)  $FF -v error -y -i "$i" -c:v libx264 -preset fast -g 60 -bf 2 -b:v 1000k -maxrate 1000k -bufsize 2000k "${P[@]}" "$o" ;;
    hevc_crf28)   $FF -v error -y -i "$i" -c:v libx265 -preset fast -crf 28 -tag:v hvc1 -x265-params log-level=error "${P[@]}" "$o" ;;
    m720_1200k)   $FF -v error -y -i "$i" -vf scale=720:1280 -c:v libx264 -preset fast -g 60 -b:v 1200k -maxrate 1200k -bufsize 2400k "${P[@]}" "$o" ;;
    m480_700k)    $FF -v error -y -i "$i" -vf scale=480:854 -c:v libx264 -preset fast -g 60 -b:v 700k -maxrate 700k -bufsize 1400k "${P[@]}" "$o" ;;
    m360_400k)    $FF -v error -y -i "$i" -vf scale=360:640 -c:v libx264 -preset fast -g 60 -b:v 400k -maxrate 400k -bufsize 800k "${P[@]}" "$o" ;;
    m240_250k)    $FF -v error -y -i "$i" -vf scale=240:426 -c:v libx264 -preset fast -g 60 -b:v 250k -maxrate 250k -bufsize 500k "${P[@]}" "$o" ;;
    pillarbox_yt) $FF -v error -y -i "$i" -vf "scale=-2:1080,pad=1920:1080:(ow-iw)/2:0:black" -c:v libx264 -preset fast -crf 23 "${P[@]}" "$o" ;;
  esac
}
CONDS="as_signed tiktok_1080 reels_1080 low_1080_1M hevc_crf28 m720_1200k m480_700k m360_400k m240_250k pillarbox_yt"

OUT=$D/results.md
echo "| clip | style | sign s | PSNR | SSIM |$(for c in $CONDS; do printf ' %s |' $c; done)" > "$OUT"
echo "|---|---|---|---|---|$(for c in $CONDS; do printf -- '---|'; done)" >> "$OUT"
for clip in clean grain; do
  for style in dctmark edgestrip; do
    R=$D/$clip-$style; mkdir -p "$R"; S=$R/as_signed.mp4
    t0=$(date +%s)
    [[ -f $S ]] || fm sign "$D/src-$clip.mp4" -k "$KEY" --creator-id creator.test --style $style --no-anchor -o "$S" > "$R/sign.log" 2>&1
    secs=$(( $(date +%s) - t0 ))
    q=$($FF -i "$S" -i "$D/src-$clip.mp4" -lavfi "[0:v][1:v]psnr;[0:v][1:v]ssim" -f null - 2>&1)
    psnr=$(echo "$q" | grep -Eo 'PSNR .*average:[0-9.inf]+' | grep -Eo 'average:[0-9.]+' | cut -d: -f2)
    ssim=$(echo "$q" | grep -Eo 'SSIM .*All:[0-9.]+' | grep -Eo 'All:[0-9.]+' | cut -d: -f2)
    above=""
    if [[ $style == edgestrip ]]; then
      above=$($FF -i "$S" -i "$D/src-$clip.mp4" -lavfi "[0:v]crop=iw:ih-ih/90:0:0[a];[1:v]crop=iw:ih-ih/90:0:0[b];[a][b]psnr" \
              -f null - 2>&1 | grep -Eo 'average:[0-9.]+' | cut -d: -f2)
    fi
    row="| $clip | $style | $secs | $psnr${above:+ (above strip $above)} | $ssim |"
    for c in $CONDS; do
      o=$R/$c.mp4; [[ $c == as_signed ]] || render "$S" "$o" $c
      fm verify "$o" -s "$R/as_signed.segments.json" > "$R/verify-$c.log" 2>&1; code=$?
      fr=$(grep -E '^Frames checked' "$R/verify-$c.log" | sed 's/Frames checked *: //')
      ix=$(grep -E '^Index source' "$R/verify-$c.log" | sed 's/Index source *: //')
      cell="exit $code: ${fr:-$(tail -1 "$R/verify-$c.log" | cut -c1-80)}${ix:+ [$ix]}"
      row="$row $cell |"; echo "$clip/$style/$c -> $cell"
    done
    echo "$row" >> "$OUT"
  done
done
echo; cat "$OUT"
