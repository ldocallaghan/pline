#!/usr/bin/env bash
# Pull an image. Docker Hub images fall back to mirror.gcr.io when Docker
# Hub refuses (anonymous rate limits); the image is then tagged with its
# Docker Hub name.
set -euo pipefail
img="$1"
if docker image inspect "$img" >/dev/null 2>&1; then echo "$img"; exit 0; fi
if docker pull -q "$img" >/dev/null 2>&1; then echo "$img"; exit 0; fi
case "$img" in
  docker.io/*) path="${img#docker.io/}" ;;
  */*.*/*|*.*/*) echo "pull failed: $img" >&2; exit 1 ;;
  */*) path="$img" ;;
  *) path="library/$img" ;;
esac
case "$path" in */*) ;; *) path="library/$path" ;; esac
docker pull -q "mirror.gcr.io/$path" >/dev/null
docker tag "mirror.gcr.io/$path" "$img"
echo "$img"
