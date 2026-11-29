"""Smoke checks for the CI integration run.

    .venv/bin/python -m drills.ci_smoke

1. The API answers through the gateway, every answer is complete, and recall
   meets the thresholds.
2. The promotion gate passes the primary.
3. One Qdrant pod is deleted; while it restarts, no answer marked complete
   misses the per-query recall threshold, and the service recovers.
"""

from __future__ import annotations

import json
import sys
import time
import urllib.request

from drills.lib import GATEWAY, Traffic, all_qdrant_ready, kjson, kubectl, now, wait_for


def info_ok() -> bool:
    with urllib.request.urlopen(f"{GATEWAY}/v1/info", timeout=5) as resp:
        body = json.load(resp)
    return bool(body.get("index")) and not body.get("unverified_shards")


def main() -> int:
    failures: list[str] = []
    wait_for(info_ok, 900, interval=5, what="API through the gateway")
    wait_for(
        lambda: (
            kjson("-n", "plumbline", "get", "canary", "plumbline-api").get("status", {}).get("phase")
            in ("Initialized", "Succeeded")
        ),
        900,
        interval=5,
        what="canary initialised",
    )
    traffic = Traffic(rate=5, degraded_share=0.0).start()
    time.sleep(40)
    s = Traffic.summary(traffic.obs)
    print("steady state:", json.dumps(s))
    if s["requests"] == 0 or s["complete"] != s["requests"]:
        failures.append(f"not every answer was complete: {s['by_outcome']}")
    if (s["complete_recall_mean"] or 0) < 0.97 or s["complete_below_threshold"]:
        failures.append(f"recall below thresholds: {s['complete_recall_mean']}, {s['complete_below_threshold']} below")

    gate = kubectl(
        "-n",
        "plumbline",
        "exec",
        "deploy/plumbline-checker",
        "--",
        "python",
        "-c",
        "from plumbline.qdrant import _SyncHTTP;"
        "r=_SyncHTTP('http://localhost:8080',{},120).post('/gate/recall',"
        "{'name':'ci','namespace':'plumbline','metadata':{'target':'http://plumbline-api-primary.plumbline:8080'}});"
        "print(r.status_code, r.text)",
    ).strip()
    print("gate:", gate)
    if not gate.startswith("200"):
        failures.append(f"gate did not pass the primary: {gate[:300]}")

    t_fault = now()
    kubectl("-n", "plumbline", "delete", "pod", "qdrant-1", "--wait=false")
    print("deleted qdrant-1")
    time.sleep(20)
    wait_for(all_qdrant_ready, 600, interval=5, what="qdrant ready")
    rec = None
    try:
        wait_for(lambda: traffic.recovered_at(t_fault, 20) is not None, 300, interval=5, what="recovery")
        rec = traffic.recovered_at(t_fault, 20)
    except TimeoutError:
        pass
    traffic.stop()
    s = Traffic.summary(traffic.window(t_fault, now()))
    print("during and after the fault:", json.dumps(s))
    if s["complete_below_threshold"]:
        failures.append("an answer marked complete missed the recall threshold during the fault")
    if rec is None:
        failures.append("the service did not recover within 5 minutes")
    for f in failures:
        print("FAIL:", f)
    print("PASSED" if not failures else "FAILED")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
