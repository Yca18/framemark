#!/usr/bin/env bash
# Install Ubuntu packages on a CI runner without letting a slow mirror eat the job.
#
# A plain `apt-get update && apt-get install` once hung for 15+ minutes on GitHub's runner and
# the 20-minute job timed out before the tests could finish. Each attempt is capped (2 + 2.5 min),
# apt's own network timeouts and retries are set, and the whole thing is tried 3 times.
#
#   .github/scripts/apt-install.sh ffmpeg clang lld
set -euo pipefail

APT_OPTS=(-o Acquire::Retries=3 -o Acquire::http::Timeout=30 -o Acquire::https::Timeout=30
          -o Dpkg::Use-Pty=0 -o APT::Get::Assume-Yes=true)

for attempt in 1 2 3; do
  echo "apt attempt $attempt: $*"
  if timeout 120 sudo apt-get "${APT_OPTS[@]}" update -qq \
     && timeout 150 sudo apt-get "${APT_OPTS[@]}" install -y -qq --no-install-recommends "$@"; then
    exit 0
  fi
  echo "::warning::apt attempt $attempt failed or timed out; retrying"
  # A killed apt can leave a lock held or dpkg half-configured: clear both before retrying.
  sudo pkill -x apt-get || true
  sudo dpkg --configure -a || true
  sleep $((attempt * 10))
done
echo "::error::apt couldn't install $* after 3 attempts"
exit 1
