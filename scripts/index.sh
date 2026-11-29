#!/usr/bin/env bash
# Build an index artefact from the embedded corpus, upload it to the
# artefact store and load it into the cluster with a Job.
#
#   scripts/index.sh <build-id> [passage limit]
#
# The Job registers the index only if its exact counts and its probe recall
# pass. The probe set's ground truth is copied to probe/groundtruth/ so the
# outside probe can score answers from this index.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
export PATH="$ROOT/.tools/bin:$PATH"
BUILD_ID="$1"
LIMIT="${2:-0}"
MODEL="${MODEL:-minilm-l6-v2}"
TOOLS_TAG="$(grep -A2 'name: plumbline-tools' deploy/apps/plumbline/local/kustomization.yaml | awk '/newTag/ {print $2}')"

out="$(.venv/bin/python pipeline/build_artifact.py --emb "data/emb/$MODEL" --model "data/models/$MODEL" \
  --out data/artefacts --build-id "$BUILD_ID" --limit "$LIMIT" --probe-size "${PROBE_SIZE:-500}")"
echo "$out"
version="$(echo "$out" | tail -1 | python3 -c 'import json,sys; print(json.load(sys.stdin)["index_version"])')"

mkdir -p probe/groundtruth
python3 - "$version" <<'EOF'
import json, sys
v = sys.argv[1]
probe = json.load(open(f"data/artefacts/{v}/probe.json"))
json.dump(probe, open(f"probe/groundtruth/{v}.json", "w"), ensure_ascii=False, indent=0)
print("ground truth written for", v)
EOF

.venv/bin/python scripts/upload_artefact.py "data/artefacts/$version" "$version"

job="index-load-$(echo "$version" | tr '[:upper:]' '[:lower:]' | cut -c1-40)"
kubectl -n plumbline delete job "$job" --ignore-not-found >/dev/null
cat <<EOF | kubectl apply -f -
apiVersion: batch/v1
kind: Job
metadata:
  name: $job
  namespace: plumbline
spec:
  backoffLimit: 0
  activeDeadlineSeconds: 7200
  template:
    metadata:
      labels:
        app: plumbline-index-load
    spec:
      restartPolicy: Never
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: load
          image: localhost:5001/plumbline-tools:$TOOLS_TAG
          args: [plumbline.jobs, load-index, --version, "$version"]
          envFrom:
            - configMapRef:
                name: plumbline-storage
            - secretRef:
                name: plumbline-s3-credentials
          env:
            - name: PLUMBLINE_QDRANT_URL
              value: http://qdrant.plumbline:6333
            - name: PLUMBLINE_QDRANT_API_KEY
              valueFrom:
                secretKeyRef:
                  name: qdrant-api-key
                  key: api-key
          resources:
            requests: {cpu: 500m, memory: 1Gi}
            limits: {memory: 3Gi}
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: [ALL]
EOF
echo "waiting for $job"
kubectl -n plumbline wait job/"$job" --for=condition=complete --timeout=7200s || {
  kubectl -n plumbline logs job/"$job" --tail=30; exit 1; }
kubectl -n plumbline logs job/"$job" --tail=3
echo "index $version is loaded and registered."
echo "To serve it, set PLUMBLINE_INDEX_VERSION in deploy/apps/plumbline/base/api.yaml and jobs.yaml, commit, and push."
