#!/usr/bin/env bash
# Build extension/lib/verifier.wasm from verifier.c (docs/extension.md, "Building the WASM core").
#
# Needs clang with the wasm32 target and wasm-ld (LLVM's lld). macOS: Apple clang has the
# target; `brew install lld` adds wasm-ld. Debian/Ubuntu: `apt-get install clang lld`.
# Override the tools with CLANG=... and WASM_LD=... (WASM_LD may be a versioned wasm-ld-18).
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
out="${1:-$here/../lib/verifier.wasm}"
clang="${CLANG:-clang}"
ld="${WASM_LD:-$(command -v wasm-ld || ls /usr/bin/wasm-ld-* /opt/homebrew/opt/lld/bin/wasm-ld 2>/dev/null | sort -V | tail -1 || true)}"
if [ -z "$ld" ]; then
  echo "wasm-ld not found: install lld (brew install lld / apt-get install lld) or set WASM_LD" >&2
  exit 1
fi
# Compile and link separately: newer clang ignores --ld-path for wasm32 (and -Werror then fails
# the build), so wasm-ld is called directly. -ffp-contract=off: no fused multiply-add, so float
# results match the reference rounding.
tmp="$(mktemp -d)"; obj="$tmp/verifier.o"
trap 'rm -rf "$tmp"' EXIT
"$clang" --target=wasm32 -O2 -std=c11 -Wall -Wextra -Werror \
  -ffreestanding -nostdlib -ffp-contract=off -fvisibility=hidden \
  -c -o "$obj" "$here/verifier.c"
"$ld" --no-entry --export-dynamic -z stack-size=1048576 --strip-all -o "$out" "$obj"
# Record which source the binary came from; tests/test_extension_parity.py checks it.
(cd "$here" && cat verifier.c tables.h | shasum -a 256 | cut -d' ' -f1) > "$out.source-sha256"
echo "built $out ($(wc -c < "$out") bytes)"
