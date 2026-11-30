#!/usr/bin/env bash
# Upload an index artefact to the artefact store and load it into the
# cluster with a Job. The Job registers the index only if its exact counts
# and its probe recall pass.
#
#   scripts/index-load.sh <index version>
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
export PATH="$ROOT/.tools/bin:$PATH"
version="$1"
TOOLS_TAG="$(grep -A2 'name: plumbline-tools' deploy/apps/plumbline/local/kustomization.yaml | awk '/newTag/ {print $2}')"
[ -d "data/artefacts/$version" ] || { echo "no artefact at data/artefacts/$version" >&2; exit 1; }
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
      serviceAccountName: plumbline-jobs
      automountServiceAccountToken: false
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
          env:
            - name: PLUMBLINE_QDRANT_URL
              value: http://qdrant.plumbline:6333
            - name: PLUMBLINE_QDRANT_API_KEY_FILE
              value: /var/run/secrets/plumbline/qdrant/api-key
            - name: AWS_SHARED_CREDENTIALS_FILE
              value: /var/run/secrets/plumbline/s3/credentials
            - name: PLUMBLINE_QDRANT_PEERS
              value: http://qdrant-0.qdrant-headless.plumbline.svc:6333,http://qdrant-1.qdrant-headless.plumbline.svc:6333,http://qdrant-2.qdrant-headless.plumbline.svc:6333
          volumeMounts:
            - {name: qdrant-key, mountPath: /var/run/secrets/plumbline/qdrant, readOnly: true}
            - {name: s3, mountPath: /var/run/secrets/plumbline/s3, readOnly: true}
          resources:
            requests: {cpu: 500m, memory: 1Gi}
            limits: {memory: 3Gi}
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: [ALL]
      volumes:
        - {name: qdrant-key, secret: {secretName: qdrant-api-key}}
        - {name: s3, secret: {secretName: plumbline-s3-credentials}}
EOF
echo "waiting for $job"
kubectl -n plumbline wait job/"$job" --for=condition=complete --timeout=7200s || {
  kubectl -n plumbline logs job/"$job" --tail=30; exit 1; }
kubectl -n plumbline logs job/"$job" --tail=3
echo "index $version is loaded and registered."
echo "To serve it, set PLUMBLINE_INDEX_VERSION in deploy/apps/plumbline/base/api.yaml and jobs.yaml, commit, and push."
