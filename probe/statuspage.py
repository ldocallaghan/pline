"""Build the static status page from the outside probe's records.

    python probe/statuspage.py --data status/data --out status/site

The page is one HTML file with inline styles and inline SVG. It loads no
scripts, fonts or images from anywhere, and sets no cookies. Each bar is
one hour or one day. A bar with no probe runs is drawn as a gap.
"""

from __future__ import annotations

import argparse
import datetime as dt
import glob
import html
import json
import os

EXPECTED_RUNS_PER_HOUR = 12  # one run every five minutes
AVAILABILITY_OBJECTIVE = 0.995
LATENCY_OBJECTIVE_MS = 150.0
RECALL_OBJECTIVE = 0.97


def load(data_dir: str) -> list[dict]:
    runs = []
    for path in sorted(glob.glob(os.path.join(data_dir, "*.jsonl"))):
        with open(path) as fh:
            for line in fh:
                line = line.strip()
                if line:
                    runs.append(json.loads(line))
    for r in runs:
        r["_t"] = dt.datetime.strptime(r["ts"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.UTC)
    return sorted(runs, key=lambda r: r["_t"])


def pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    return s[min(len(s) - 1, int(round(p * (len(s) - 1))))]


def summarise(runs: list[dict]) -> dict:
    sent = sum(r["sent"] for r in runs)
    complete = sum(r["complete"] for r in runs)
    # 429 refusals are counted on their own, as in the service objective.
    refused = sum(int(r["codes"].get("429", 0)) for r in runs)
    counted = sent - refused
    degraded = sum(r["degraded"] for r in runs)
    lats = [x for r in runs for x in r.get("latencies_ms", [])]
    scored = sum(r["recall"]["scored"] for r in runs)
    rsum = sum((r["recall"]["mean"] or 0) * r["recall"]["scored"] for r in runs)
    below = sum(r["recall"]["complete_below_threshold"] for r in runs)
    return {
        "runs": len(runs),
        "sent": sent,
        "availability": complete / counted if counted else None,
        "refused": refused / sent if sent else None,
        "degraded": degraded,
        "p95_ms": pct(lats, 0.95),
        "recall": rsum / scored if scored else None,
        "scored": scored,
        "complete_below_threshold": below,
    }


def buckets(
    runs: list[dict], end: dt.datetime, count: int, width: dt.timedelta
) -> list[tuple[dt.datetime, dict | None]]:
    out = []
    start = end - count * width
    for i in range(count):
        a = start + i * width
        b = a + width
        inside = [r for r in runs if a <= r["_t"] < b]
        out.append((a, summarise(inside) if inside else None))
    return out


def fmt_pct(v: float | None, digits: int = 2) -> str:
    return "no data" if v is None else f"{100 * v:.{digits}f}%"


def fmt_ms(v: float | None) -> str:
    return "no data" if v is None else f"{v:.0f} ms"


def fmt_recall(v: float | None) -> str:
    return "no data" if v is None else f"{v:.3f}"


def colour(kind: str, s: dict | None) -> str:
    if s is None:
        return "gap"
    if kind == "availability":
        v = s["availability"]
        return "gap" if v is None else ("ok" if v >= AVAILABILITY_OBJECTIVE else "warn" if v >= 0.95 else "bad")
    if kind == "latency":
        v = s["p95_ms"]
        return (
            "gap"
            if v is None
            else ("ok" if v <= LATENCY_OBJECTIVE_MS else "warn" if v <= 2 * LATENCY_OBJECTIVE_MS else "bad")
        )
    v = s["recall"]
    if v is None:
        return "gap"
    if s["complete_below_threshold"]:
        return "bad"
    return "ok" if v >= RECALL_OBJECTIVE else "warn"


def strip(title: str, kind: str, bs: list, label_fmt: str) -> str:
    n = len(bs)
    w = 1000 / n
    rects = []
    for i, (t, s) in enumerate(bs):
        c = colour(kind, s)
        if s is None:
            tip = f"{t.strftime(label_fmt)} UTC: no probe data"
        elif kind == "availability":
            tip = f"{t.strftime(label_fmt)} UTC: {fmt_pct(s['availability'])} complete, {s['sent']} probe requests, {fmt_pct(s['refused'], 1)} refused with 429, {s['runs']} runs"
        elif kind == "latency":
            tip = f"{t.strftime(label_fmt)} UTC: p95 {fmt_ms(s['p95_ms'])}"
        else:
            tip = f"{t.strftime(label_fmt)} UTC: recall@10 {fmt_recall(s['recall'])} over {s['scored']} answers"
        rects.append(
            f'<rect class="{c}" x="{i * w:.2f}" y="0" width="{max(w - 1, 0.5):.2f}" height="34"><title>{html.escape(tip)}</title></rect>'
        )
    return (
        f'<div class="strip"><div class="strip-title">{html.escape(title)}</div>'
        f'<svg viewBox="0 0 1000 34" preserveAspectRatio="none" role="img" aria-label="{html.escape(title)}">'
        + "".join(rects)
        + "</svg></div>"
    )


CSS = """
:root{--bg:#fbfbf9;--fg:#1d1f21;--muted:#5d6166;--line:#d9dbd6;--ok:#2f8f5b;--warn:#c98a12;--bad:#c23b33;--gap:#c9ccc6}
@media (prefers-color-scheme:dark){:root{--bg:#141516;--fg:#e8e8e5;--muted:#a3a7ab;--line:#33363a;--ok:#46b277;--warn:#e0a32e;--bad:#e0564d;--gap:#3d4044}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
main{max-width:980px;margin:0 auto;padding:24px 16px 48px}
h1{font-size:22px;margin:0 0 4px}
h2{font-size:17px;margin:32px 0 8px}
p{margin:6px 0;color:var(--muted)}
.now{display:flex;flex-wrap:wrap;gap:12px;margin:16px 0}
.card{flex:1 1 200px;border:1px solid var(--line);border-radius:6px;padding:10px 12px}
.card .k{font-size:13px;color:var(--muted)}
.card .v{font-size:22px;font-variant-numeric:tabular-nums}
.strip{margin:10px 0}
.strip-title{font-size:13px;color:var(--muted);margin-bottom:2px}
svg{width:100%;height:34px;display:block}
rect.ok{fill:var(--ok)}rect.warn{fill:var(--warn)}rect.bad{fill:var(--bad)}rect.gap{fill:var(--gap)}
.axis{display:flex;justify-content:space-between;font-size:12px;color:var(--muted)}
.legend{display:flex;flex-wrap:wrap;gap:14px;font-size:13px;color:var(--muted);margin-top:6px}
.legend i{display:inline-block;width:10px;height:10px;margin-right:5px;vertical-align:-1px}
table{width:100%;border-collapse:collapse;font-size:13px;font-variant-numeric:tabular-nums}
th,td{text-align:left;padding:5px 6px;border-bottom:1px solid var(--line)}
.scroll{overflow-x:auto}
.narrow{display:none}
@media (max-width:640px){.wide{display:none}.narrow{display:block}th,td{padding:5px 4px}}
"""


def page(runs: list[dict], now: dt.datetime, title: str) -> str:
    last = runs[-1] if runs else None
    age = (now - last["_t"]).total_seconds() if last else None
    stale = age is None or age > 20 * 60
    s24 = summarise([r for r in runs if r["_t"] >= now - dt.timedelta(hours=24)])
    s30 = summarise([r for r in runs if r["_t"] >= now - dt.timedelta(days=30)])
    cov30 = s30["runs"] / (30 * 24 * EXPECTED_RUNS_PER_HOUR)
    hour_end = now.replace(minute=0, second=0, microsecond=0) + dt.timedelta(hours=1)
    day_end = now.replace(hour=0, minute=0, second=0, microsecond=0) + dt.timedelta(days=1)
    hourly = buckets(runs, hour_end, 7 * 24, dt.timedelta(hours=1))
    daily = buckets(runs, day_end, 90, dt.timedelta(days=1))

    if last is None:
        state = "No probe data yet."
    elif stale:
        state = f"The last probe run was {int(age // 60)} minutes ago. The current state is unknown."
    else:
        state = f"Last probe run {last['ts']}: {last['complete']} of {last['sent']} requests complete."

    cards = [
        ("Availability, 24 hours", fmt_pct(s24["availability"])),
        ("p95 latency, 24 hours", fmt_ms(s24["p95_ms"])),
        ("Recall@10, 24 hours", fmt_recall(s24["recall"])),
        ("Availability, 30 days", fmt_pct(s30["availability"], 3)),
        ("Recall@10, 30 days", fmt_recall(s30["recall"])),
        ("Refused with 429, 24 hours", fmt_pct(s24["refused"], 1)),
        ("Probe coverage, 30 days", fmt_pct(cov30, 1)),
    ]
    rows = []
    for r in reversed(runs[-24:]):
        rows.append(
            "<tr>"
            f"<td>{html.escape(r['ts'])}</td>"
            f"<td>{r['complete']}/{r['sent']}</td>"
            f"<td>{r['degraded']}</td>"
            f'<td class="wide">{html.escape(", ".join(f"{k}: {v}" for k, v in sorted(r["codes"].items())))}</td>'
            f"<td>{fmt_ms(r['latency_ms']['p95'])}</td>"
            f"<td>{fmt_recall(r['recall']['mean'])}</td>"
            f'<td class="wide">{html.escape(", ".join(r.get("index_versions", [])))}</td>'
            "</tr>"
        )
    legend = (
        '<div class="legend"><span><i style="background:var(--ok)"></i>meets objective</span>'
        '<span><i style="background:var(--warn)"></i>below objective</span>'
        '<span><i style="background:var(--bad)"></i>well below objective, or a complete answer below the recall threshold</span>'
        '<span><i style="background:var(--gap)"></i>no probe data</span></div>'
    )
    body = f"""<!doctype html>
<html lang="en-GB"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)}</title><style>{CSS}</style></head>
<body><main>
<h1>{html.escape(title)}</h1>
<p>{html.escape(state)}</p>
<p>A probe outside the cluster sends {last["sent"] if last else 20} search queries every five minutes. Each complete answer is scored against exact nearest neighbours for the index version it names. Where the probe has no data, the bar is grey.</p>
<div class="now">{"".join(f'<div class="card"><div class="k">{html.escape(k)}</div><div class="v">{html.escape(v)}</div></div>' for k, v in cards)}</div>
<h2>Last 7 days, by hour</h2>
{strip("Availability (objective 99.5%)", "availability", hourly, "%Y-%m-%d %H:00")}
{strip("p95 latency (objective 150 ms)", "latency", hourly, "%Y-%m-%d %H:00")}
{strip("Recall@10 (objective 0.97)", "recall", hourly, "%Y-%m-%d %H:00")}
<div class="axis"><span>{hourly[0][0].strftime("%d %b")}</span><span>now</span></div>
{legend}
<h2>Last 90 days, by day</h2>
{strip("Availability", "availability", daily, "%Y-%m-%d")}
{strip("p95 latency", "latency", daily, "%Y-%m-%d")}
{strip("Recall@10", "recall", daily, "%Y-%m-%d")}
<div class="axis"><span>{daily[0][0].strftime("%d %b %Y")}</span><span>today</span></div>
<h2>Recent probe runs</h2>
<p class="narrow">Status codes and index versions are shown on wider screens.</p>
<div class="scroll"><table><thead><tr><th>Time (UTC)</th><th>Complete</th><th>Degraded</th><th class="wide">Status codes</th><th>p95</th><th>Recall@10</th><th class="wide">Index version</th></tr></thead>
<tbody>{"".join(rows) or '<tr><td colspan="7">No runs.</td></tr>'}</tbody></table></div>
<h2>Definitions</h2>
<p>Availability: the share of probe requests answered with status 200 and a complete result, out of all probe requests except those refused with 429. Degraded answers and errors count against it. This is the definition the service objective uses.</p>
<p>Refused with 429: the share of probe requests that admission control refused, after the probe waited the time the refusal asked for and tried once more.</p>
<p>Latency: the 95th percentile of the time to a status 200 answer, measured by the probe, so it includes the network path.</p>
<p>Recall@10: the share of the exact ten nearest passages that the answer contains, for answers marked complete.</p>
<p>Probe coverage: probe runs recorded as a share of the runs expected at one every five minutes.</p>
<p>Generated {now.strftime("%Y-%m-%d %H:%M")} UTC. Raw data: <a href="status.json">status.json</a>.</p>
</main></body></html>
"""
    return body


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--title", default="Plumbline status")
    ap.add_argument("--now", help="ISO time to render at (for tests)")
    args = ap.parse_args()
    now = dt.datetime.now(dt.UTC) if not args.now else dt.datetime.fromisoformat(args.now.replace("Z", "+00:00"))
    runs = load(args.data)
    os.makedirs(args.out, exist_ok=True)
    with open(os.path.join(args.out, "index.html"), "w") as fh:
        fh.write(page(runs, now, args.title))
    summary = {
        "generated": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "last_24h": summarise([r for r in runs if r["_t"] >= now - dt.timedelta(hours=24)]),
        "last_30d": summarise([r for r in runs if r["_t"] >= now - dt.timedelta(days=30)]),
        "runs": [{k: v for k, v in r.items() if k != "_t"} for r in runs[-288:]],
    }
    with open(os.path.join(args.out, "status.json"), "w") as fh:
        json.dump(summary, fh, indent=1, sort_keys=True)
    print("wrote", os.path.join(args.out, "index.html"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
