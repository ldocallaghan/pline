#!/usr/bin/env bash
# Run a k6 scenario against the local cluster's gateway.
#
#   loadtest/run.sh steady 40 3m
#   loadtest/run.sh ramp 200 40s      (MAX_RATE, time held at each step)
#   loadtest/run.sh overload 120 3m
#
# k6 runs in a container on the host network. It shares the machine with
# the cluster, which the recorded results state.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
# shellcheck source=../scripts/versions.env
source scripts/versions.env
SCENARIO="$1"; RATE="$2"; DURATION="${3:-3m}"
TARGET="${TARGET:-http://127.0.0.1:8080}"
gt="$(ls -t probe/groundtruth/*.json | head -1)"
mkdir -p loadtest/results .out
python3 -c "import json,sys; print(json.dumps([q['text'] for q in json.load(open(sys.argv[1]))['queries']]))" "$gt" > .out/queries.json
machine="$(python3 - <<'EOF'
import os, platform
cpu = "unknown"
for line in open("/proc/cpuinfo"):
    if line.startswith("model name"):
        cpu = line.split(":", 1)[1].strip(); break
mem = int(open("/proc/meminfo").readline().split()[1]) // 1024 // 1024
print(f"{cpu}, {os.cpu_count()} vCPU, {mem} GiB RAM, {platform.system()} {platform.release()}")
EOF
)"
scripts/pull.sh "$K6_IMAGE" >/dev/null
envs=(-e SCENARIO="$SCENARIO" -e TARGET="$TARGET" -e DURATION="$DURATION" -e MACHINE="$machine")
if [ "$SCENARIO" = ramp ]; then envs+=(-e MAX_RATE="$RATE"); else envs+=(-e RATE="$RATE"); fi
docker run --rm --network host -u "$(id -u):$(id -g)" \
  -v "$ROOT/loadtest:/scripts:ro" -v "$ROOT/.out/queries.json:/queries.json:ro" -v "$ROOT/loadtest/results:/results" \
  "${envs[@]}" "$K6_IMAGE" run --quiet /scripts/search.js
