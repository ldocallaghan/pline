#!/usr/bin/env bash
# Push the current branch to main on the local git server. On the local
# cluster this is what a merged commit is: Flux applies it within a minute.
set -euo pipefail
cd "$(dirname "$0")/.."
url=http://127.0.0.1:23232/plumbline.git
# The server asks for credentials when it has no such repository; fail there, not at a prompt.
export GIT_TERMINAL_PROMPT=0
sha="$(git rev-parse HEAD)"
status=0
out="$(git push -q --force "$url" HEAD:main 2>&1)" || status=$?
# The push counts only once the server's main names the pushed commit.
remote="$(git ls-remote "$url" refs/heads/main 2>&1)" || status=$?
if [ "${remote%%$'\t'*}" != "$sha" ]; then
  printf '%s\n' "$out" "$remote" | sed '/^$/d' >&2
  echo "push to the local git server failed (exit $status): its main is not $sha" >&2
  exit 1
fi
printf '%s\n' "$out" | sed "/^$/d; /push negotiation/d; /expected 'acknowledgments'/d"
echo "pushed $(git rev-parse --short HEAD) to the local git server"
