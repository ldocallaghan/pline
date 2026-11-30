"""Outside probe.

Runs on a schedule outside the cluster. Each run sends a fixed number of
probe queries to the public API, scores each complete answer against exact
ground truth for the index version the answer names, and appends one line
to a JSON Lines file per month:

    status/data/YYYY-MM.jsonl

The status page is built from these files alone, so it keeps working when
the cluster is down. A run that cannot reach the API is still recorded.
A period with no runs has no line, and the page shows it as a gap.

    python probe/probe.py --target https://api.example --data status/data
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import random
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from plumbline.recall import load_probe, recall_at_k  # noqa: E402

GT_DIR = os.path.join(os.path.dirname(__file__), "groundtruth")
PER_QUERY_MIN = 0.8
USER_AGENT = "plumbline-probe/1.0"


def post(url: str, body: dict, timeout: float) -> tuple[int, dict, float]:
    data = json.dumps(body).encode()
    req = urllib.request.Request(
        url, data=data, method="POST", headers={"Content-Type": "application/json", "User-Agent": USER_AGENT}
    )
    start = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read() or b"{}")
            return resp.status, payload, time.monotonic() - start
    except urllib.error.HTTPError as err:
        try:
            payload = json.loads(err.read() or b"{}")
        except ValueError:
            payload = {}
        return err.code, payload, time.monotonic() - start
    except (urllib.error.URLError, OSError, ValueError) as err:
        return 0, {"error": type(err).__name__}, time.monotonic() - start


def load_groundtruth(version: str):
    path = os.path.join(GT_DIR, f"{version}.json")
    if not os.path.exists(path):
        return None
    with open(path) as fh:
        return load_probe(json.load(fh))


def any_probe_texts() -> list[str]:
    for name in sorted(os.listdir(GT_DIR)):
        if name.endswith(".json"):
            with open(os.path.join(GT_DIR, name)) as fh:
                return [q["text"] for q in json.load(fh)["queries"]]
    return []


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    return s[min(len(s) - 1, int(round(p * (len(s) - 1))))]


def run(target: str, n: int, timeout: float, seed: int) -> dict:
    texts = any_probe_texts()
    rng = random.Random(seed)
    sample = rng.sample(texts, min(n, len(texts)))
    gt_cache: dict[str, dict | None] = {}
    codes: dict[str, int] = {}
    latencies: list[float] = []
    recalls: list[float] = []
    complete = degraded = scored = below = 0
    versions: set[str] = set()
    for text in sample:
        status, body, took = post(f"{target.rstrip('/')}/v1/search", {"q": text, "k": 10}, timeout)
        if status == 429:
            # A refusal says when to come back. Wait that long (at most five
            # seconds) and ask once more, as a client following the API would.
            time.sleep(min(5.0, float(body.get("retry_after_s", 1))))
            status, body, took = post(f"{target.rstrip('/')}/v1/search", {"q": text, "k": 10}, timeout)
        codes[str(status)] = codes.get(str(status), 0) + 1
        if status != 200:
            continue
        latencies.append(took * 1000)
        result = body.get("result")
        version = body.get("index", {}).get("version", "")
        versions.add(version)
        if result == "degraded":
            degraded += 1
            continue
        if result != "complete":
            continue
        complete += 1
        if version not in gt_cache:
            queries = load_groundtruth(version)
            gt_cache[version] = {q.text: q for q in queries} if queries else None
        gt = gt_cache[version]
        if gt is None or text not in gt:
            continue
        r = recall_at_k([int(h["id"]) for h in body.get("hits", [])], gt[text], 10)
        recalls.append(r)
        scored += 1
        if r < PER_QUERY_MIN:
            below += 1
    return {
        "ts": dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "target": target,
        "sent": len(sample),
        "complete": complete,
        "degraded": degraded,
        "codes": codes,
        "latency_ms": {
            "p50": round(percentile(latencies, 0.5), 1) if latencies else None,
            "p95": round(percentile(latencies, 0.95), 1) if latencies else None,
            "max": round(max(latencies), 1) if latencies else None,
        },
        "latencies_ms": [round(x, 1) for x in latencies],
        "recall": {
            "scored": scored,
            "mean": round(sum(recalls) / len(recalls), 4) if recalls else None,
            "min": round(min(recalls), 4) if recalls else None,
            "complete_below_threshold": below,
        },
        "index_versions": sorted(v for v in versions if v),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", required=True)
    ap.add_argument("--data", required=True)
    ap.add_argument("--queries", type=int, default=20)
    ap.add_argument("--timeout", type=float, default=5.0)
    args = ap.parse_args()
    seed = int(time.time() // 60)
    record = run(args.target, args.queries, args.timeout, seed)
    os.makedirs(args.data, exist_ok=True)
    path = os.path.join(args.data, record["ts"][:7] + ".jsonl")
    with open(path, "a") as fh:
        fh.write(json.dumps(record, sort_keys=True) + "\n")
    print(json.dumps(record))
    return 0


if __name__ == "__main__":
    sys.exit(main())
