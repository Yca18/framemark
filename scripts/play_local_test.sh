#!/usr/bin/env bash
# One-shot: scaffold local_testing/ if needed, sign the sample (or a named
# video), and immediately launch the player on it — the fastest way to
# eyeball a change.
#
# Usage:
#   scripts/play_local_test.sh                    # auto-picks the only file in input/
#   scripts/play_local_test.sh myvideo.mp4         # picks input/myvideo.mp4
#   scripts/play_local_test.sh --debug             # any extra flags are forwarded to framemark-player
#   scripts/play_local_test.sh myvideo.mp4 --debug
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOCAL="$ROOT/local_testing"
INPUT_DIR="$LOCAL/input"
OUTPUT_DIR="$LOCAL/output"
PUBKEY="$LOCAL/keys/key.pub.pem"

# Split args into an optional leading filename (doesn't start with '-') and
# everything else, which is forwarded to framemark-player untouched (e.g. --debug).
VIDEO_NAME=""
PLAYER_ARGS=()
for arg in "$@"; do
    if [[ -z "$VIDEO_NAME" && "$arg" != -* ]]; then
        VIDEO_NAME="$arg"
    else
        PLAYER_ARGS+=("$arg")
    fi
done

"$ROOT/scripts/setup_local_testing.sh" >/dev/null
"$ROOT/scripts/sign_local_test.sh" ${VIDEO_NAME:+"$VIDEO_NAME"}

if [[ -n "$VIDEO_NAME" ]]; then
    VIDEO="$INPUT_DIR/$VIDEO_NAME"
else
    CANDIDATES=()
    while IFS= read -r -d '' f; do CANDIDATES+=("$f"); done \
        < <(find "$INPUT_DIR" -maxdepth 1 -type f ! -name ".*" -print0)
    VIDEO="${CANDIDATES[0]}"
fi

NAME="$(basename "${VIDEO%.*}")"
SIGNED="$OUTPUT_DIR/${NAME}.signed.mp4"

echo
echo "Playing $SIGNED ..."
framemark-player --video "$SIGNED" --key "$PUBKEY" "${PLAYER_ARGS[@]+"${PLAYER_ARGS[@]}"}"
