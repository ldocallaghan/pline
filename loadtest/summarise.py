"""Summarise k6 results into loadtest/RESULTS.md.

    python loadtest/summarise.py

Every number in RESULTS.md comes from a file in loadtest/results/. The
notes section of RESULTS.md is kept as written.
"""

from __future__ import annotations

import glob
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
MARK = "<!-- generated table: change loadtest/summarise.py and run it again -->"


def count(m: dict, name: str) -> int:
    return int((m.get(name) or {}).get("values", {}).get("count", 0))


def row(path: str) -> str:
    with open(path) as fh:
        r = json.load(fh)
    m = r["metrics"]
    total = count(m, "http_reqs")
    complete = count(m, "result_complete")
    refused = count(m, "result_429")
    unavailable = count(m, "result_503")
    errors = count(m, "result_error")
    degraded = count(m, "result_degraded")
    lat = (m.get("complete_latency") or {}).get("values", {})
    rps = m["http_reqs"]["values"]["rate"]
    complete_rps = complete / (total / rps) if total and rps else 0
    name = os.path.basename(path).rsplit(".", 1)[0]

    def ms(key: str) -> str:
        v = lat.get(key)
        return f"{v:.0f}" if v is not None else ""

    return (
        f"| `{name}` | {r['scenario']} | {r['rate']} | {rps:.1f} | {complete_rps:.1f} | {total} | {complete} | {degraded} | "
        f"{refused} | {unavailable} | {errors} | {ms('med')} | {ms('p(95)')} | {ms('p(99)')} |"
    )


def main() -> None:
    files = sorted(glob.glob(os.path.join(HERE, "results", "*.json")))
    machines = set()
    for f in files:
        with open(f) as fh:
            machines.add(json.load(fh).get("machine", "unknown"))
    table = [
        MARK,
        "",
        "Machine: " + "; ".join(sorted(machines)) + ". k6 ran on the same machine as the cluster.",
        "",
        "| Run | Scenario | Offered req/s | Sent req/s | Complete req/s | Requests | Complete | Degraded | 429 | 503 | Other errors | p50 ms | p95 ms | p99 ms |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    table += [row(f) for f in files]
    table.append("")
    table.append("Latency columns are for complete answers only, measured by k6 from the host through the gateway.")
    path = os.path.join(HERE, "RESULTS.md")
    notes = ""
    if os.path.exists(path):
        text = open(path).read()
        if MARK in text:
            notes = text.split(MARK)[0]
    with open(path, "w") as fh:
        fh.write((notes or "# Load test results\n\n") + "\n".join(table) + "\n")
    print("wrote", path, len(files), "runs")


if __name__ == "__main__":
    main()
