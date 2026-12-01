#!/usr/bin/env bash
# Build the Plumbline images and push them to the local registry.
#   scripts/build.sh                 tags from deploy/apps/plumbline/local
#   VERSION=0.1.1 scripts/build.sh   another version
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
VERSION="${VERSION:-$(grep -A2 'name: plumbline-tools' deploy/apps/plumbline/local/kustomization.yaml | awk '/newTag/ {print $2}')}"
MODELS="${MODELS:-minilm-l6-v2 bge-small-en-v1.5}"
args=()
# Builds behind an HTTPS proxy pass pip its settings as build secrets.
# PROXY_CA_BUNDLE names the proxy's CA certificate file; with it unset, no proxy settings are passed.
if [ -n "${HTTPS_PROXY:-}" ] && [ -n "${PROXY_CA_BUNDLE:-}" ]; then
  mkdir -p .out
  printf '[global]\nproxy = %s\ncert = /etc/ssl/certs/build-ca.pem\n' "$HTTPS_PROXY" > .out/pip.conf
  printf 'Acquire::https::Proxy "%s";\nAcquire::https::CAInfo "/usr/local/share/ca-certificates/build-ca.crt";\n' "$HTTPS_PROXY" > .out/apt.conf
  args+=(--network host --secret "id=pipconf,src=.out/pip.conf" --secret "id=aptconf,src=.out/apt.conf" --secret "id=ca,src=$PROXY_CA_BUNDLE")
fi
scripts/pull.sh docker.io/library/python:3.13-slim >/dev/null
for m in $MODELS; do
  [ -f "data/models/$m/model.onnx" ] || .venv/bin/python pipeline/fetch_model.py "$m" --out data/models
done
docker build -q "${args[@]}" --target tools -t "localhost:5001/plumbline-tools:$VERSION" . >/dev/null
docker push -q "localhost:5001/plumbline-tools:$VERSION" >/dev/null
echo "built plumbline-tools:$VERSION"
for m in $MODELS; do
  docker build -q "${args[@]}" --target api --build-arg MODEL="$m" -t "localhost:5001/plumbline-api:$VERSION-$m" . >/dev/null
  docker push -q "localhost:5001/plumbline-api:$VERSION-$m" >/dev/null
  echo "built plumbline-api:$VERSION-$m"
done
