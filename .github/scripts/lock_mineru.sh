#!/usr/bin/env bash
# Regenerate MinerU Docker lockfiles. Use uv 0.13.10 (same as CI and mineru.Dockerfile).
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

if [[ "$(uv --version)" != uv\ 0.13.10* ]]; then
  echo "mineru locks expect uv 0.13.10; got $(uv --version)" >&2
  exit 1
fi

for target in cpu gpu; do
  echo "locking docker/mineru/${target}..."
  (cd "${root}/docker/mineru/${target}" && uv lock)
done