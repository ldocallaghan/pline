#!/usr/bin/env bash
# Push the current branch to main on the local git server. On the local
# cluster this is what a merged commit is: Flux applies it within a minute.
set -euo pipefail
cd "$(dirname "$0")/.."
git push -q --force http://127.0.0.1:23232/plumbline.git HEAD:main 2>&1 | grep -v "push negotiation\|expected 'acknowledgments'" || true
echo "pushed $(git rev-parse --short HEAD) to the local git server"
