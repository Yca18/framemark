#!/usr/bin/env bash
# Scaffold a gitignored local_testing/ directory with input/keys/output
# folders and a throwaway key pair, for trying framemark on your own videos
# without touching git-tracked files.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOCAL="$ROOT/local_testing"
SAMPLE="$ROOT/samples/apollo11_one_small_step.mp4"

mkdir -p "$LOCAL/input" "$LOCAL/keys" "$LOCAL/output"

if [[ ! -f "$LOCAL/keys/key.pem" ]]; then
    echo "Generating local test key pair..."
    framemark keygen --no-password --output "$LOCAL/keys/key.pem"
else
    echo "Key pair already exists at $LOCAL/keys/key.pem"
fi

# Seed input/ with the tracked quickstart sample if it's otherwise empty, so
# a fresh clone can run sign_local_test.sh immediately with no extra steps.
if [[ -z "$(find "$LOCAL/input" -maxdepth 1 -type f ! -name '.*' -print -quit)" && -f "$SAMPLE" ]]; then
    cp "$SAMPLE" "$LOCAL/input/"
    echo "Seeded input/ with the quickstart sample: $(basename "$SAMPLE")"
fi

cat <<EOF

Local testing is set up at: $LOCAL
  input/   — drop a source video here (e.g. sample.mp4)
  keys/    — key.pem (private) / key.pub.pem (public)
  output/  — signed videos + manifests land here

Next steps:
  1. (optional) Copy your own video into $LOCAL/input/
  2. Run: scripts/sign_local_test.sh [filename]
     (omit the filename to auto-pick the only file in input/ —
     that's the Apollo 11 sample if you haven't added your own)
EOF
