#!/usr/bin/env bash
# Create the local cluster and bring up the whole system.
#
#   scripts/up.sh
#
# Steps: tools, local registry and git server, kind cluster with three
# workers, fixed-size Qdrant disks, image mirror, Plumbline images, secrets,
# Flux, and a push of this repository to the local git server. Flux then
# applies everything under deploy/. Loading the index is a separate step:
# scripts/index.sh.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
# shellcheck source=versions.env
source scripts/versions.env
export PATH="$ROOT/.tools/bin:$PATH"

CLUSTER=plumbline
REGISTRY=plumbline-registry
GITSRV=plumbline-git
QDRANT_DISK_SIZE=${QDRANT_DISK_SIZE:-3G}
WORK="$ROOT/.out"
mkdir -p "$WORK"

log() { printf '\n== %s\n' "$*"; }

log "tools"
scripts/tools.sh >/dev/null
if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv
  .venv/bin/pip install -q -r requirements-dev.txt
fi

log "kind network, registry and git server"
# Docker 28 gives a container a fixed --ip only on a network created with an explicit subnet.
docker network inspect kind >/dev/null 2>&1 || docker network create --subnet 172.30.0.0/16 kind >/dev/null
# The git server has a fixed address near the top of the kind subnet, which
# the cluster's EndpointSlice names. Docker gives other containers new
# addresses from the bottom of the range when they restart.
subnet="$(docker network inspect -f '{{(index .IPAM.Config 0).Subnet}}' kind)"
GIT_IP="$(python3 -c 'import ipaddress, sys; print(ipaddress.ip_network(sys.argv[1])[-6])' "$subnet")"
if ! docker inspect "$REGISTRY" >/dev/null 2>&1; then
  scripts/pull.sh "$REGISTRY_IMAGE" >/dev/null
  docker run -d --restart=always --name "$REGISTRY" --network kind -p 127.0.0.1:5001:5000 "$REGISTRY_IMAGE" >/dev/null
fi
if ! docker inspect "$GITSRV" >/dev/null 2>&1; then
  scripts/pull.sh "$SOFT_SERVE_IMAGE" >/dev/null
  # Anonymous read and write is acceptable here: the server listens on the
  # loopback address and on the kind network only.
  docker run -d --restart=always --name "$GITSRV" --network kind --ip "$GIT_IP" -p 127.0.0.1:23232:23232 \
    -e SOFT_SERVE_ANON_ACCESS=read-write -v plumbline-git-data:/soft-serve "$SOFT_SERVE_IMAGE" >/dev/null
fi

log "kind cluster"
if ! kind get clusters 2>/dev/null | grep -qx "$CLUSTER"; then
  cfg="$WORK/kind-cluster.yaml"
  .venv/bin/python scripts/kind_config.py deploy/kind/cluster.yaml > "$cfg"
  kind create cluster --name "$CLUSTER" --config "$cfg" --wait 120s
fi
kubectl config use-context "kind-$CLUSTER" >/dev/null

log "registry mirrors on each node"
for node in $(kind get nodes --name "$CLUSTER"); do
  for host in localhost:5001 docker.io quay.io ghcr.io registry.k8s.io; do
    dir="/etc/containerd/certs.d/$host"
    upstream="https://$host"
    [ "$host" = docker.io ] && upstream="https://registry-1.docker.io"
    [ "$host" = localhost:5001 ] && upstream="http://$REGISTRY:5000"
    docker exec "$node" mkdir -p "$dir"
    printf 'server = "%s"\n\n[host."http://%s:5000"]\n  capabilities = ["pull", "resolve"]\n' \
      "$upstream" "$REGISTRY" | docker exec -i "$node" cp /dev/stdin "$dir/hosts.toml"
  done
done

log "fixed-size Qdrant disks on workers"
# The disk image is in /var, which kind keeps on a volume. A systemd unit on
# each node mounts it before the kubelet starts, so a node restart brings the
# disk back. The marker file tells the Qdrant pod it is on the disk.
for node in $(kind get nodes --name "$CLUSTER" | grep worker); do
  docker exec "$node" sh -c "
    set -e
    if [ ! -f /var/plumbline-qdrant.img ]; then
      truncate -s $QDRANT_DISK_SIZE /var/plumbline-qdrant.img
      mkfs.ext4 -q /var/plumbline-qdrant.img
    fi
    mkdir -p /mnt/plumbline-qdrant
    cat > /etc/systemd/system/plumbline-qdrant-disk.service <<'UNIT'
[Unit]
Description=Mount the Qdrant disk image
Before=kubelet.service
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/sh -c 'mountpoint -q /mnt/plumbline-qdrant || mount -o loop /var/plumbline-qdrant.img /mnt/plumbline-qdrant'
[Install]
WantedBy=kubelet.service
UNIT
    systemctl daemon-reload
    systemctl enable --now plumbline-qdrant-disk.service
    mountpoint -q /mnt/plumbline-qdrant
    chown 1000:1000 /mnt/plumbline-qdrant
    touch /mnt/plumbline-qdrant/.plumbline-disk"
done

log "images"
scripts/images.sh

log "secrets (generated here, never committed)"
rand() { python3 -c 'import secrets; print(secrets.token_urlsafe(32))'; }
for ns in plumbline plumbline-scratch monitoring backup-store flux-system; do
  kubectl create namespace "$ns" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
done
kubectl label namespace plumbline plumbline.dev/public=true --overwrite >/dev/null
if ! kubectl -n plumbline get secret qdrant-api-key >/dev/null 2>&1; then
  key="$(rand)"
  for ns in plumbline monitoring; do
    kubectl -n "$ns" create secret generic qdrant-api-key --from-literal=api-key="$key" >/dev/null
  done
  # Qdrant reads its key from a config file.
  kubectl -n plumbline create secret generic qdrant-config \
    --from-literal=local.yaml="$(printf 'service:\n  api_key: %s\n' "$key")" >/dev/null
fi
if ! kubectl -n plumbline get secret plumbline-s3-credentials >/dev/null 2>&1; then
  ak="plumbline$(python3 -c 'import secrets; print(secrets.token_hex(6))')"
  sk="$(rand)"
  for ns in plumbline plumbline-scratch; do
    kubectl -n "$ns" create secret generic plumbline-s3-credentials \
      --from-literal=credentials="$(printf '[default]\naws_access_key_id = %s\naws_secret_access_key = %s\n' "$ak" "$sk")" >/dev/null
  done
  printf '{"identities":[{"name":"plumbline","credentials":[{"accessKey":"%s","secretKey":"%s"}],"actions":["Admin","Read","Write","List","Tagging"]}]}' "$ak" "$sk" \
    > "$WORK/s3.json"
  kubectl -n backup-store create secret generic seaweedfs-s3-config --from-file=s3.json="$WORK/s3.json" >/dev/null
  rm -f "$WORK/s3.json"
fi
if ! kubectl -n monitoring get secret grafana-admin >/dev/null 2>&1; then
  kubectl -n monitoring create secret generic grafana-admin --from-literal=password="$(rand)" >/dev/null
fi

log "flux"
kubectl apply --server-side -f deploy/flux/flux-v2.10.1.yaml >/dev/null
kubectl -n flux-system rollout status deploy/source-controller --timeout=180s
kubectl -n flux-system rollout status deploy/kustomize-controller --timeout=180s
# The git server runs outside the cluster on the kind network. A Service
# with a fixed endpoint gives it a cluster DNS name.
if [ "$(docker inspect -f '{{(index .NetworkSettings.Networks "kind").IPAddress}}' "$GITSRV")" != "$GIT_IP" ]; then
  docker network disconnect kind "$GITSRV"
  docker network connect --ip "$GIT_IP" kind "$GITSRV"
fi
cat <<EOF | kubectl apply -f - >/dev/null
apiVersion: v1
kind: Service
metadata:
  name: plumbline-git
  namespace: flux-system
spec:
  ports:
    - name: http
      port: 23232
---
apiVersion: discovery.k8s.io/v1
kind: EndpointSlice
metadata:
  name: plumbline-git
  namespace: flux-system
  labels:
    kubernetes.io/service-name: plumbline-git
addressType: IPv4
ports:
  - name: http
    port: 23232
endpoints:
  - addresses: ["$GIT_IP"]
EOF

log "push this repository to the local git server"
scripts/push-local.sh

kubectl apply -f deploy/flux/local-source.yaml >/dev/null
echo "waiting for Flux to apply the platform (this takes a few minutes)"
for ks in gateway flagger monitoring backup-store gateway-config local-access plumbline; do
  until kubectl -n flux-system get kustomization "$ks" >/dev/null 2>&1; do sleep 3; done
  kubectl -n flux-system wait kustomization/"$ks" --for=condition=Ready --timeout=15m
done

log "buckets"
# The S3 NodePort refuses connections for a few seconds after its Service is created.
for _ in $(seq 60); do curl -s --max-time 5 -o /dev/null http://127.0.0.1:8333/ && break; sleep 2; done
.venv/bin/python scripts/buckets.py

log "index"
version="$(awk '/PLUMBLINE_INDEX_VERSION/{getline; print $2; exit}' deploy/apps/plumbline/base/api.yaml)"
if [ -d "data/artefacts/$version" ]; then
  kubectl -n plumbline rollout status statefulset/qdrant --timeout=10m
  if [ "$(kubectl -n plumbline get job "index-load-$version" -o jsonpath='{.status.succeeded}' 2>/dev/null)" = 1 ]; then
    echo "index $version already loaded"
  else
    scripts/index-load.sh "$version"
  fi
else
  echo "no artefact for index $version in data/artefacts; build one with scripts/index.sh"
fi

cat <<EOF

The cluster is up.
  API (through the gateway)  http://localhost:8080/v1/search
  Grafana                    http://localhost:3000   (user admin, password: kubectl -n monitoring get secret grafana-admin -o jsonpath='{.data.password}' | base64 -d)
  Prometheus                 http://localhost:9090
Next: scripts/index.sh to build and load the index.
EOF
