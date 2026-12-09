#!/usr/bin/env bash
# Generate 4 tampered variants of the local-testing sample (frames missing
# from the start/middle/end, and one resigned with the wrong key), then
# verify all of them to show framemark catching each kind of tampering.
#
# Usage:
#   scripts/make_invalid_test_videos.sh              # auto-picks the only file in input/
#   scripts/make_invalid_test_videos.sh myvideo.mp4   # picks input/myvideo.mp4
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOCAL="$ROOT/local_testing"
INPUT_DIR="$LOCAL/input"
OUTPUT_DIR="$LOCAL/output"

# Ensure the good signed baseline exists / is fresh.
"$ROOT/scripts/sign_local_test.sh" "$@"

if [[ $# -ge 1 ]]; then
    VIDEO="$INPUT_DIR/$1"
else
    CANDIDATES=()
    while IFS= read -r -d '' f; do CANDIDATES+=("$f"); done \
        < <(find "$INPUT_DIR" -maxdepth 1 -type f ! -name ".*" -print0)
    VIDEO="${CANDIDATES[0]}"
fi

NAME="$(basename "${VIDEO%.*}")"
SIGNED="$OUTPUT_DIR/${NAME}.signed.mp4"

python3 "$ROOT/scripts/make_invalid_test_videos.py" "$VIDEO" "$SIGNED" "$NAME"
