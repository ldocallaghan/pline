#!/usr/bin/env bash
# Install pinned command-line tools into .tools/bin.
# Each download is checked against the checksum file its project publishes.
#   scripts/tools.sh                 every tool
#   scripts/tools.sh gitleaks trivy  only the tools named
set -euo pipefail

ALL="kind kubectl flux kubeconform kube-linter tofu tflint gitleaks trivy"
WANT="${*:-$ALL}"
for t in $WANT; do
  case " $ALL " in *" $t "*) ;; *) echo "unknown tool: $t (known: $ALL)" >&2; exit 2 ;; esac
done
want() { case " $WANT " in *" $1 "*) return 0 ;; *) return 1 ;; esac; }

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BIN="$ROOT/.tools/bin"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$BIN"

# shellcheck source=versions.env
source "$ROOT/scripts/versions.env"

OS=linux
ARCH=amd64
GH=https://github.com

have() { [ -x "$BIN/$1" ] && grep -qx "$2" "$BIN/.$1.version" 2>/dev/null; }
mark() { echo "$2" > "$BIN/.$1.version"; }

check() { # file sums-file
  local name; name="$(basename "$1")"
  (cd "$(dirname "$1")" && grep -E "[ *]${name}\$" "$2" | sha256sum -c --status) || {
    echo "checksum failed for $name" >&2; exit 1; }
}

# --retry alone does not retry HTTP codes curl does not know, such as 618.
fetch() { curl -fsSL --retry 3 --retry-all-errors -o "$2" "$1"; }

if want kind && ! have kind "$KIND_VERSION"; then
  fetch "$GH/kubernetes-sigs/kind/releases/download/$KIND_VERSION/kind-$OS-$ARCH" "$TMP/kind-$OS-$ARCH"
  fetch "$GH/kubernetes-sigs/kind/releases/download/$KIND_VERSION/kind-$OS-$ARCH.sha256sum" "$TMP/kind.sha"
  check "$TMP/kind-$OS-$ARCH" "$TMP/kind.sha"
  install -m 0755 "$TMP/kind-$OS-$ARCH" "$BIN/kind"; mark kind "$KIND_VERSION"
fi

if want kubectl && ! have kubectl "$KUBECTL_VERSION"; then
  fetch "https://dl.k8s.io/release/$KUBECTL_VERSION/bin/$OS/$ARCH/kubectl" "$TMP/kubectl"
  fetch "https://dl.k8s.io/release/$KUBECTL_VERSION/bin/$OS/$ARCH/kubectl.sha256" "$TMP/kubectl.sha"
  echo "$(cat "$TMP/kubectl.sha")  kubectl" > "$TMP/kubectl.sums"
  check "$TMP/kubectl" "$TMP/kubectl.sums"
  install -m 0755 "$TMP/kubectl" "$BIN/kubectl"; mark kubectl "$KUBECTL_VERSION"
fi

if want flux && ! have flux "$FLUX_VERSION"; then
  v="${FLUX_VERSION#v}"
  fetch "$GH/fluxcd/flux2/releases/download/$FLUX_VERSION/flux_${v}_${OS}_${ARCH}.tar.gz" "$TMP/flux_${v}_${OS}_${ARCH}.tar.gz"
  fetch "$GH/fluxcd/flux2/releases/download/$FLUX_VERSION/flux_${v}_checksums.txt" "$TMP/flux.sums"
  check "$TMP/flux_${v}_${OS}_${ARCH}.tar.gz" "$TMP/flux.sums"
  tar -xzf "$TMP/flux_${v}_${OS}_${ARCH}.tar.gz" -C "$TMP" flux
  install -m 0755 "$TMP/flux" "$BIN/flux"; mark flux "$FLUX_VERSION"
fi

if want kubeconform && ! have kubeconform "$KUBECONFORM_VERSION"; then
  fetch "$GH/yannh/kubeconform/releases/download/$KUBECONFORM_VERSION/kubeconform-$OS-$ARCH.tar.gz" "$TMP/kubeconform-$OS-$ARCH.tar.gz"
  fetch "$GH/yannh/kubeconform/releases/download/$KUBECONFORM_VERSION/CHECKSUMS" "$TMP/kc.sums"
  check "$TMP/kubeconform-$OS-$ARCH.tar.gz" "$TMP/kc.sums"
  tar -xzf "$TMP/kubeconform-$OS-$ARCH.tar.gz" -C "$TMP" kubeconform
  install -m 0755 "$TMP/kubeconform" "$BIN/kubeconform"; mark kubeconform "$KUBECONFORM_VERSION"
fi

if want kube-linter && ! have kube-linter "$KUBE_LINTER_VERSION"; then
  fetch "$GH/stackrox/kube-linter/releases/download/$KUBE_LINTER_VERSION/kube-linter-linux.tar.gz" "$TMP/kube-linter-linux.tar.gz"
  echo "$KUBE_LINTER_SHA256  kube-linter-linux.tar.gz" > "$TMP/kl.sums"
  check "$TMP/kube-linter-linux.tar.gz" "$TMP/kl.sums"
  tar -xzf "$TMP/kube-linter-linux.tar.gz" -C "$TMP" kube-linter
  install -m 0755 "$TMP/kube-linter" "$BIN/kube-linter"; mark kube-linter "$KUBE_LINTER_VERSION"
fi

if want tofu && ! have tofu "$TOFU_VERSION"; then
  v="${TOFU_VERSION#v}"
  fetch "$GH/opentofu/opentofu/releases/download/$TOFU_VERSION/tofu_${v}_${OS}_${ARCH}.tar.gz" "$TMP/tofu_${v}_${OS}_${ARCH}.tar.gz"
  fetch "$GH/opentofu/opentofu/releases/download/$TOFU_VERSION/tofu_${v}_SHA256SUMS" "$TMP/tofu.sums"
  check "$TMP/tofu_${v}_${OS}_${ARCH}.tar.gz" "$TMP/tofu.sums"
  tar -xzf "$TMP/tofu_${v}_${OS}_${ARCH}.tar.gz" -C "$TMP" tofu
  install -m 0755 "$TMP/tofu" "$BIN/tofu"; mark tofu "$TOFU_VERSION"
fi

if want tflint && ! have tflint "$TFLINT_VERSION"; then
  fetch "$GH/terraform-linters/tflint/releases/download/$TFLINT_VERSION/tflint_${OS}_${ARCH}.zip" "$TMP/tflint_${OS}_${ARCH}.zip"
  fetch "$GH/terraform-linters/tflint/releases/download/$TFLINT_VERSION/checksums.txt" "$TMP/tflint.sums"
  check "$TMP/tflint_${OS}_${ARCH}.zip" "$TMP/tflint.sums"
  python3 -c "import zipfile,sys; zipfile.ZipFile(sys.argv[1]).extract('tflint', sys.argv[2])" "$TMP/tflint_${OS}_${ARCH}.zip" "$TMP"
  install -m 0755 "$TMP/tflint" "$BIN/tflint"; mark tflint "$TFLINT_VERSION"
fi

if want gitleaks && ! have gitleaks "$GITLEAKS_VERSION"; then
  v="${GITLEAKS_VERSION#v}"
  fetch "$GH/gitleaks/gitleaks/releases/download/$GITLEAKS_VERSION/gitleaks_${v}_${OS}_x64.tar.gz" "$TMP/gitleaks_${v}_${OS}_x64.tar.gz"
  fetch "$GH/gitleaks/gitleaks/releases/download/$GITLEAKS_VERSION/gitleaks_${v}_checksums.txt" "$TMP/gl.sums"
  check "$TMP/gitleaks_${v}_${OS}_x64.tar.gz" "$TMP/gl.sums"
  tar -xzf "$TMP/gitleaks_${v}_${OS}_x64.tar.gz" -C "$TMP" gitleaks
  install -m 0755 "$TMP/gitleaks" "$BIN/gitleaks"; mark gitleaks "$GITLEAKS_VERSION"
fi

if want trivy && ! have trivy "$TRIVY_VERSION"; then
  v="${TRIVY_VERSION#v}"
  fetch "$GH/aquasecurity/trivy/releases/download/$TRIVY_VERSION/trivy_${v}_Linux-64bit.tar.gz" "$TMP/trivy_${v}_Linux-64bit.tar.gz"
  fetch "$GH/aquasecurity/trivy/releases/download/$TRIVY_VERSION/trivy_${v}_checksums.txt" "$TMP/trivy.sums"
  check "$TMP/trivy_${v}_Linux-64bit.tar.gz" "$TMP/trivy.sums"
  tar -xzf "$TMP/trivy_${v}_Linux-64bit.tar.gz" -C "$TMP" trivy
  install -m 0755 "$TMP/trivy" "$BIN/trivy"; mark trivy "$TRIVY_VERSION"
fi

echo "tools in $BIN:"
for t in $WANT; do
  printf '  %-12s %s\n' "$t" "$(cat "$BIN/.$t.version")"
done
