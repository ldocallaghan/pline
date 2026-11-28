#!/usr/bin/env bash
# Mirror every third-party image the manifests use into the local registry,
# then build and push the Plumbline images. Nodes pull from the local
# registry first, so the cluster needs no registry access of its own.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
export PATH="$ROOT/.tools/bin:$PATH"
# shellcheck source=versions.env
source scripts/versions.env

list="$(
  { for d in deploy/platform/gateway deploy/platform/gateway-config deploy/platform/flagger deploy/platform/monitoring deploy/platform/storage deploy/apps/plumbline/base; do
      kubectl kustomize "$d"; done; cat deploy/flux/flux-v2.10.1.yaml; } |
  grep -Eo '^\s+image: [^ ]+' | awk '{print $2}' | tr -d '"' | grep -v '^plumbline-' | sort -u
)"
for img in $list "$K6_IMAGE"; do
  case "$img" in
    *.*/*) full="$img" ;;
    */*) full="docker.io/$img" ;;
    *) full="docker.io/library/$img" ;;
  esac
  path="${full#*/}"
  if curl -sf "http://localhost:5001/v2/${path%%:*}/manifests/${path##*:}" \
      -H 'Accept: application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json' >/dev/null; then
    continue
  fi
  scripts/pull.sh "$full" >/dev/null
  docker tag "$full" "localhost:5001/$path"
  docker push -q "localhost:5001/$path" >/dev/null
  echo "mirrored $full"
done

scripts/build.sh
