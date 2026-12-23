#!/usr/bin/env bash
# Sign (and verify) whatever video you dropped into local_testing/input/,
# using the key pair scaffolded by setup_local_testing.sh.
#
# Usage:
#   scripts/sign_local_test.sh              # auto-picks the only file in input/
#   scripts/sign_local_test.sh myvideo.mp4  # picks input/myvideo.mp4
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOCAL="$ROOT/local_testing"
INPUT_DIR="$LOCAL/input"
OUTPUT_DIR="$LOCAL/output"
KEY="$LOCAL/keys/key.pem"
PUBKEY="$LOCAL/keys/key.pub.pem"

if [[ ! -f "$KEY" ]]; then
    echo "No local key pair found — run scripts/setup_local_testing.sh first." >&2
    exit 1
fi

if [[ $# -ge 1 ]]; then
    VIDEO="$INPUT_DIR/$1"
else
    CANDIDATES=()
    while IFS= read -r -d '' f; do CANDIDATES+=("$f"); done \
        < <(find "$INPUT_DIR" -maxdepth 1 -type f ! -name ".*" -print0)

    if [[ ${#CANDIDATES[@]} -eq 0 ]]; then
        echo "No video found in $INPUT_DIR — drop one in and re-run." >&2
        exit 1
    elif [[ ${#CANDIDATES[@]} -gt 1 ]]; then
        echo "Multiple files in $INPUT_DIR — specify which one:" >&2
        for f in "${CANDIDATES[@]}"; do echo "  $(basename "$f")" >&2; done
        exit 1
    fi
    VIDEO="${CANDIDATES[0]}"
fi

if [[ ! -f "$VIDEO" ]]; then
    echo "File not found: $VIDEO" >&2
    exit 1
fi

NAME="$(basename "${VIDEO%.*}")"
SIGNED="$OUTPUT_DIR/${NAME}.signed.mp4"

echo "Signing $VIDEO ..."
framemark sign "$VIDEO" \
    --key "$KEY" \
    --creator-id "local-test" \
    --video-id "$NAME" \
    --output "$SIGNED" \
    --style edgestrip \
    --no-anchor

echo
echo "Verifying $SIGNED ..."
framemark verify "$SIGNED" --key "$PUBKEY"

echo
echo "Signed video: $SIGNED"
