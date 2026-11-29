import datetime as dt
import json
import re

from probe import statuspage


def run_at(t: dt.datetime, complete=20, sent=20, recall=1.0) -> dict:
    return {
        "ts": t.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sent": sent,
        "complete": complete,
        "degraded": 0,
        "codes": {"200": complete, "503": sent - complete},
        "latency_ms": {"p50": 20.0, "p95": 40.0, "max": 60.0},
        "latencies_ms": [20.0] * complete,
        "recall": {"scored": complete, "mean": recall, "min": recall, "complete_below_threshold": 0},
        "index_versions": ["v1-mabc"],
    }


def test_gaps_are_drawn_and_page_is_self_contained(tmp_path):
    now = dt.datetime(2026, 11, 28, 12, 0, tzinfo=dt.UTC)
    runs = []
    # Six hours of runs, then three hours with none, then two more hours.
    for minutes in range(0, 6 * 60, 5):
        runs.append(run_at(now - dt.timedelta(hours=11) + dt.timedelta(minutes=minutes)))
    for minutes in range(0, 2 * 60, 5):
        runs.append(run_at(now - dt.timedelta(hours=2) + dt.timedelta(minutes=minutes), complete=19))
    data = tmp_path / "data"
    data.mkdir()
    (data / "2026-11.jsonl").write_text("".join(json.dumps(r) + "\n" for r in runs))
    loaded = statuspage.load(str(data))
    html = statuspage.page(loaded, now, "Status")
    assert 'class="gap"' in html
    hourly = statuspage.buckets(loaded, now, 12, dt.timedelta(hours=1))
    empty = [t for t, s in hourly if s is None]
    assert len(empty) == 4  # three hours with no runs and the hour before the first run
    # Nothing is loaded from elsewhere.
    assert not re.search(r'(src|href)="https?://', html)
    assert "<script" not in html
    assert "—" not in html and "–" not in html


def test_summary_counts():
    now = dt.datetime(2026, 11, 28, 12, 0, tzinfo=dt.UTC)
    runs = [run_at(now - dt.timedelta(minutes=5 * i), complete=19) for i in range(10)]
    for r in runs:
        r["_t"] = dt.datetime.strptime(r["ts"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.UTC)
    s = statuspage.summarise(runs)
    assert s["sent"] == 200 and abs(s["availability"] - 0.95) < 1e-9 and s["recall"] == 1.0
