#!/usr/bin/env bash
# Integration run on a throwaway local cluster, as CI runs it.
#
# 1. Embed the CC0 fixture corpus (1,500 abstracts) and build a small index.
# 2. Point the manifests at that index in a local commit.
# 3. Bring the whole system up with scripts/up.sh, which loads the index.
# 4. Check search, the recall gate and one fault through the gateway.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
export PATH="$ROOT/.tools/bin:$PATH"

[ -x .venv/bin/python ] || { python3 -m venv .venv; .venv/bin/pip install -q -r requirements-dev.txt; }
.venv/bin/python pipeline/fetch_model.py minilm-l6-v2 --out data/models

rm -rf data/emb/ci
.venv/bin/python pipeline/embed_corpus.py --records tests/fixtures/arxiv-cs-sample.jsonl \
  --model data/models/minilm-l6-v2 --out data/emb/ci --limit 1400 --holdout-mod 12 --threads 4
version="$(EMB=data/emb/ci PROBE_SIZE=50 scripts/index-build.sh ci 0 | tail -1)"
echo "fixture index: $version"

old="$(awk '/PLUMBLINE_INDEX_VERSION/{getline; print $2; exit}' deploy/apps/plumbline/base/api.yaml)"
sed -i "s/value: $old/value: $version/" deploy/apps/plumbline/base/api.yaml deploy/apps/plumbline/base/jobs.yaml
git -c user.name=ci -c user.email=ci@localhost commit -qam "CI: serve fixture index $version"

MODELS=minilm-l6-v2 scripts/up.sh

.venv/bin/python -m drills.ci_smoke
