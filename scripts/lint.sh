#!/usr/bin/env bash
# Lint and validate code, manifests and infrastructure configuration.
# Run by CI and before every commit.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
export PATH="$ROOT/.tools/bin:$PATH"
OUT="$ROOT/.out/rendered"
rm -rf "$OUT"; mkdir -p "$OUT"

echo "== python"
.venv/bin/ruff check .
.venv/bin/ruff format --check .

echo "== shell"
if command -v shellcheck >/dev/null; then
  shellcheck -S warning scripts/*.sh loadtest/run.sh
else
  echo "shellcheck not installed; bash -n only"
  for f in scripts/*.sh loadtest/run.sh; do bash -n "$f"; done
fi

echo "== manifests: render"
for d in deploy/clusters/local deploy/platform/gateway deploy/platform/gateway-config deploy/platform/flagger \
         deploy/platform/monitoring deploy/platform/storage deploy/platform/local-access deploy/apps/plumbline/local; do
  kubectl kustomize "$d" > "$OUT/$(echo "$d" | tr / _).yaml"
done

echo "== manifests: kubeconform (vendored upstream CRD definitions are skipped)"
kubeconform -strict -summary -kubernetes-version 1.37.0 \
  -skip CustomResourceDefinition -schema-location default \
  -schema-location 'https://raw.githubusercontent.com/datreeio/CRDs-catalog/main/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json' \
  "$OUT"/*.yaml deploy/flux/local-source.yaml

echo "== manifests: kube-linter (Plumbline and monitoring)"
kube-linter lint --config .kube-linter.yaml "$OUT/deploy_apps_plumbline_local.yaml" "$OUT/deploy_platform_monitoring.yaml" "$OUT/deploy_platform_storage.yaml"

echo "== infrastructure"
(cd infra/hetzner
 tofu fmt -check -recursive
 tofu init -backend=false -input=false >/dev/null
 TF_VAR_state_passphrase=validation-only-passphrase tofu validate
 tflint --init >/dev/null
 tflint --format compact)
echo "lint ok"
