#!/usr/bin/env bash
# Build an index artefact from the embedded corpus and copy the probe set's
# ground truth to probe/groundtruth/, so the outside probe can score
# answers from this index.
#
#   scripts/index-build.sh <build-id> [passage limit]
#
# Prints the index version on the last line.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
export PATH="$ROOT/.tools/bin:$PATH"
BUILD_ID="$1"
LIMIT="${2:-0}"
MODEL="${MODEL:-minilm-l6-v2}"
EMB="${EMB:-data/emb/$MODEL}"

out="$(.venv/bin/python pipeline/build_artifact.py --emb "$EMB" --model "data/models/$MODEL" \
  --out data/artefacts --build-id "$BUILD_ID" --limit "$LIMIT" --probe-size "${PROBE_SIZE:-500}")"
echo "$out" >&2
version="$(echo "$out" | tail -1 | python3 -c 'import json,sys; print(json.load(sys.stdin)["index_version"])')"

mkdir -p probe/groundtruth
python3 - "$version" <<'EOF'
import json, sys
v = sys.argv[1]
probe = json.load(open(f"data/artefacts/{v}/probe.json"))
json.dump(probe, open(f"probe/groundtruth/{v}.json", "w"), ensure_ascii=False, indent=0)
print("ground truth written for", v, file=sys.stderr)
EOF

echo "$version"
