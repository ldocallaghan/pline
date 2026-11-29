#!/usr/bin/env bash
# Build an index artefact and load it into the cluster.
#   scripts/index.sh <build-id> [passage limit]
set -euo pipefail
cd "$(dirname "$0")/.."
version="$(scripts/index-build.sh "$@" | tail -1)"
scripts/index-load.sh "$version"
