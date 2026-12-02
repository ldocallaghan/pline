"""Shared tools for drills: traffic with recall scoring, alert watching,
a timeline, assertions and the written report.

Every drill runs against the local cluster through the public gateway at
http://127.0.0.1:8080, the same path users take.
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import os
import platform
import random
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from plumbline.recall import ProbeQuery, load_probe, recall_at_k

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
GATEWAY = os.environ.get("PLUMBLINE_GATEWAY", "http://127.0.0.1:8080")
PROM = os.environ.get("PLUMBLINE_PROMETHEUS", "http://127.0.0.1:9090")
KUBECTL = os.path.join(ROOT, ".tools", "bin", "kubectl")
os.environ["PATH"] = os.path.join(ROOT, ".tools", "bin") + os.pathsep + os.environ.get("PATH", "")
PER_QUERY_MIN = 0.8
CLUSTER = "plumbline"


def sh(*args: str, check: bool = True, input: str | None = None, timeout: float = 600) -> str:
    res = subprocess.run(list(args), capture_output=True, text=True, input=input, timeout=timeout)
    if check and res.returncode != 0:
        raise RuntimeError(f"{' '.join(args)} failed: {res.stderr.strip()[:500]}")
    return res.stdout


def kubectl(*args: str, check: bool = True, input: str | None = None, timeout: float = 600) -> str:
    return sh(KUBECTL, "--context", f"kind-{CLUSTER}", *args, check=check, input=input, timeout=timeout)


def kjson(*args: str) -> dict:
    return json.loads(kubectl(*args, "-o", "json"))


def secret(ns: str, name: str, key: str) -> str:
    return base64.b64decode(kjson("-n", ns, "get", "secret", name)["data"][key]).decode()


def prom(query: str) -> list[dict]:
    url = f"{PROM}/api/v1/query?" + urllib.parse.urlencode({"query": query})
    with urllib.request.urlopen(url, timeout=10) as resp:
        return json.load(resp)["data"]["result"]


def prom_value(query: str) -> float | None:
    res = prom(query)
    return float(res[0]["value"][1]) if res else None


def now() -> float:
    return time.time()


def iso(t: float) -> str:
    return dt.datetime.fromtimestamp(t, dt.UTC).strftime("%Y-%m-%d %H:%M:%S")


def machine() -> str:
    cpu = "unknown"
    with open("/proc/cpuinfo") as fh:
        for line in fh:
            if line.startswith("model name"):
                cpu = line.split(":", 1)[1].strip()
                break
    with open("/proc/meminfo") as fh:
        mem = int(fh.readline().split()[1]) // 1024 // 1024
    return f"{cpu}, {os.cpu_count()} vCPU, {mem} GiB RAM, {platform.system()} {platform.release()}"


def wait_for(pred, timeout: float, interval: float = 2.0, what: str = "condition") -> float:
    start = now()
    while now() - start < timeout:
        try:
            if pred():
                return now() - start
        except Exception:  # noqa: BLE001
            pass
        time.sleep(interval)
    raise TimeoutError(f"timed out after {timeout}s waiting for {what}")


# ------------------------------------------------------------------ traffic


def served_version() -> str:
    body = json.loads(urllib.request.urlopen(f"{GATEWAY}/v1/info", timeout=5).read())
    return body["index"]["version"]


def load_groundtruth(version: str) -> dict[str, ProbeQuery]:
    with open(os.path.join(ROOT, "probe", "groundtruth", f"{version}.json")) as fh:
        return {q.text: q for q in load_probe(json.load(fh))}


@dataclass
class Obs:
    t: float
    status: int
    result: str
    latency_ms: float
    recall: float | None
    allow_degraded: bool
    index_version: str = ""
    missing: list[str] = field(default_factory=list)
    retry_after: str | None = None


class Traffic:
    """Sends probe queries through the gateway at a fixed rate and scores
    every answer against exact ground truth."""

    def __init__(self, rate: float = 10.0, degraded_share: float = 0.5, seed: int = 1):
        self.rate = rate
        self.degraded_share = degraded_share
        self.rng = random.Random(seed)
        self.obs: list[Obs] = []
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._gt: dict[str, dict[str, ProbeQuery]] = {}
        version = served_version()
        self._gt[version] = load_groundtruth(version)
        self.texts = list(self._gt[version])
        self._pool = ThreadPoolExecutor(max_workers=64)
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def _gt_for(self, version: str) -> dict[str, ProbeQuery] | None:
        if version not in self._gt:
            try:
                self._gt[version] = load_groundtruth(version)
            except FileNotFoundError:
                self._gt[version] = {}
        return self._gt[version] or None

    def _one(self, text: str, allow_degraded: bool) -> None:
        body = json.dumps({"q": text, "k": 10, "allow_degraded": allow_degraded}).encode()
        req = urllib.request.Request(
            f"{GATEWAY}/v1/search", data=body, method="POST", headers={"Content-Type": "application/json"}
        )
        t0 = now()
        status, payload, retry_after = 0, {}, None
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                status = resp.status
                payload = json.loads(resp.read())
        except urllib.error.HTTPError as err:
            status = err.code
            retry_after = err.headers.get("Retry-After")
            try:
                payload = json.loads(err.read() or b"{}")
            except ValueError:
                payload = {}
        except Exception:  # noqa: BLE001
            status = 0
        lat = (now() - t0) * 1000
        result = payload.get("result") if status == 200 else (payload.get("error") or str(status))
        version = payload.get("index", {}).get("version", "") if status == 200 else payload.get("index_version", "")
        recall = None
        if status == 200:
            gt = self._gt_for(version)
            if gt and text in gt:
                recall = recall_at_k([int(h["id"]) for h in payload.get("hits", [])], gt[text], 10)
        o = Obs(
            t0,
            status,
            result or "",
            lat,
            recall,
            allow_degraded,
            version,
            payload.get("missing_shards", []) or [],
            retry_after,
        )
        with self._lock:
            self.obs.append(o)

    def _loop(self) -> None:
        interval = 1.0 / self.rate
        nxt = now()
        while not self._stop.is_set():
            text = self.rng.choice(self.texts)
            self._pool.submit(self._one, text, self.rng.random() < self.degraded_share)
            nxt += interval
            time.sleep(max(0.0, nxt - now()))

    def start(self) -> Traffic:
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._thread.join()
        self._pool.shutdown(wait=True)

    def window(self, a: float, b: float) -> list[Obs]:
        with self._lock:
            return [o for o in self.obs if a <= o.t < b]

    @staticmethod
    def summary(obs: list[Obs]) -> dict:
        n = len(obs)
        by: dict[str, int] = {}
        for o in obs:
            key = f"{o.status} {o.result}"
            by[key] = by.get(key, 0) + 1
        complete = [o for o in obs if o.status == 200 and o.result == "complete"]
        degraded = [o for o in obs if o.status == 200 and o.result == "degraded"]
        scored = [o.recall for o in complete if o.recall is not None]
        bad = [o for o in obs if o.status in (0, 409) or o.status >= 500]
        lats = sorted(o.latency_ms for o in complete)
        return {
            "requests": n,
            "by_outcome": dict(sorted(by.items())),
            "complete": len(complete),
            "degraded": len(degraded),
            "error_ratio": round(len(bad) / n, 4) if n else None,
            "complete_scored": len(scored),
            "complete_recall_mean": round(sum(scored) / len(scored), 4) if scored else None,
            "complete_recall_min": round(min(scored), 4) if scored else None,
            "complete_below_threshold": sum(1 for r in scored if r < PER_QUERY_MIN),
            "degraded_recall_mean": round(
                sum(o.recall for o in degraded if o.recall is not None)
                / max(1, sum(1 for o in degraded if o.recall is not None)),
                4,
            )
            if degraded
            else None,
            "complete_p50_ms": round(lats[len(lats) // 2], 1) if lats else None,
            "complete_p95_ms": round(lats[min(len(lats) - 1, int(0.95 * (len(lats) - 1)))], 1) if lats else None,
            "complete_p99_ms": round(lats[min(len(lats) - 1, int(0.99 * (len(lats) - 1)))], 1) if lats else None,
        }

    def recovered_at(self, after: float, hold_s: float = 30.0) -> float | None:
        """First time after `after` from which every strict request for
        `hold_s` seconds was answered 200 complete."""
        with self._lock:
            # 429 refusals are admission control at work; they neither break
            # nor count towards the run of complete answers.
            strict = sorted(
                (o for o in self.obs if o.t >= after and not o.allow_degraded and o.status != 429), key=lambda o: o.t
            )
        start = None
        for o in strict:
            ok = o.status == 200 and o.result == "complete"
            if ok and start is None:
                start = o.t
            elif not ok:
                start = None
            if start is not None and o.t - start >= hold_s:
                return start
        return None


# ------------------------------------------------------------------ alerts


class AlertWatcher:
    def __init__(self, interval: float = 5.0):
        self.first_firing: dict[str, float] = {}
        self.first_pending: dict[str, float] = {}
        self.last_firing: dict[str, float] = {}
        self._stop = threading.Event()
        self._interval = interval
        self._baseline: set[str] = set()
        self.polls_read = 0
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def _poll(self) -> list[tuple[str, str]]:
        with urllib.request.urlopen(f"{PROM}/api/v1/alerts", timeout=10) as resp:
            alerts = json.load(resp)["data"]["alerts"]
        return [(a["labels"]["alertname"], a["state"]) for a in alerts]

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                t = now()
                for name, state in self._poll():
                    if state == "firing":
                        self.first_firing.setdefault(name, t)
                        self.last_firing[name] = t
                    elif state == "pending":
                        self.first_pending.setdefault(name, t)
                self.polls_read += 1
            except Exception:  # noqa: BLE001
                pass
            self._stop.wait(self._interval)

    def start(self) -> AlertWatcher:
        # Without the baseline, an alert firing before the drill would count as fired during it.
        self._baseline = {n for n, s in self._poll() if s == "firing"}
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._thread.join()

    def firing_now(self) -> set[str]:
        return {n for n, s in self._poll() if s == "firing"}

    @property
    def baseline(self) -> set[str]:
        return self._baseline


# ------------------------------------------------------------------ report


@dataclass
class Check:
    name: str
    passed: bool
    detail: str


class Drill:
    def __init__(self, drill_id: str, title: str, description: str):
        self.id = drill_id
        self.title = title
        self.description = description
        self.events: list[tuple[float, str]] = []
        self.checks: list[Check] = []
        self.metrics: dict = {}
        self.start = now()
        self.steps: list[str] = []

    def event(self, text: str) -> None:
        self.events.append((now(), text))
        print(f"[{iso(now())}] {text}", flush=True)

    def check(self, name: str, passed: bool, detail: str = "") -> None:
        self.checks.append(Check(name, bool(passed), detail))
        print(f"  {'PASS' if passed else 'FAIL'} {name}: {detail}", flush=True)

    @property
    def passed(self) -> bool:
        return all(c.passed for c in self.checks)

    def write(self, alerts: AlertWatcher | None) -> str:
        day = dt.datetime.fromtimestamp(self.start, dt.UTC).strftime("%Y-%m-%d")
        out_dir = os.path.join(ROOT, "drills", "reports")
        os.makedirs(out_dir, exist_ok=True)
        base = os.path.join(out_dir, f"{day}-{self.id}")
        record = {
            "drill": self.id,
            "title": self.title,
            "started": iso(self.start),
            "machine": machine(),
            "events": [{"t": iso(t), "offset_s": round(t - self.start, 1), "text": e} for t, e in self.events],
            "alerts": {
                "baseline": sorted(alerts.baseline) if alerts else [],
                "first_firing": {k: round(v - self.start, 1) for k, v in sorted(alerts.first_firing.items())}
                if alerts
                else {},
                "first_pending": {k: round(v - self.start, 1) for k, v in sorted(alerts.first_pending.items())}
                if alerts
                else {},
            },
            "metrics": self.metrics,
            "checks": [c.__dict__ for c in self.checks],
            "passed": self.passed,
        }
        with open(base + ".json", "w") as fh:
            json.dump(record, fh, indent=1)
        notes_path = os.path.join(ROOT, "drills", "notes", f"{self.id}.md")
        notes = open(notes_path).read().strip() if os.path.exists(notes_path) else "Not yet written."
        lines = [
            f"# Drill: {self.title}",
            "",
            f"Run {iso(self.start)} UTC on the local cluster. Machine: {record['machine']}.",
            "Result: " + ("all assertions passed." if self.passed else "one or more assertions failed."),
            "",
            "## What was done",
            "",
            self.description,
            "",
            "## Timeline",
            "",
            "| Time (UTC) | Offset | Event |",
            "|---|---|---|",
        ]
        timeline = [(t, e) for t, e in self.events]
        if alerts:
            timeline += [(t, f"Alert {n} firing") for n, t in alerts.first_firing.items() if n not in alerts.baseline]
        for t, e in sorted(timeline):
            lines.append(f"| {iso(t)[11:]} | +{t - self.start:.0f} s | {e} |")
        lines += ["", "## What the monitoring showed", ""]
        if alerts:
            fired = [n for n in sorted(alerts.first_firing, key=alerts.first_firing.get) if n not in alerts.baseline]
            if fired:
                for n in fired:
                    lines.append(f"- {n}: firing at +{alerts.first_firing[n] - self.start:.0f} s.")
            elif alerts.polls_read:
                lines.append("- No alert fired.")
            else:
                lines.append("- Alerts could not be read from Prometheus during the drill.")
            if alerts.baseline:
                lines.append(f"- Already firing before the drill: {', '.join(sorted(alerts.baseline))}.")
        lines += ["", "## Measurements", ""]
        for k, v in self.metrics.items():
            if isinstance(v, dict):
                lines.append(f"- {k}:")
                for kk, vv in v.items():
                    lines.append(f"  - {kk}: {vv}")
            else:
                lines.append(f"- {k}: {v}")
        lines += ["", "## Assertions", "", "| Assertion | Result | Detail |", "|---|---|---|"]
        for c in self.checks:
            lines.append(f"| {c.name} | {'pass' if c.passed else 'fail'} | {c.detail} |")
        lines += ["", "## What was changed afterwards", "", notes, ""]
        with open(base + ".md", "w") as fh:
            fh.write("\n".join(lines))
        print("report:", base + ".md")
        return base + ".md"


def steady_state(drill: Drill, traffic: Traffic, seconds: float = 30) -> dict:
    a = now()
    time.sleep(seconds)
    s = Traffic.summary(traffic.window(a, now()))
    drill.check(
        "steady state before the fault",
        s["requests"] > 0 and s["error_ratio"] == 0 and s["degraded"] == 0 and s["complete_below_threshold"] == 0,
        f"{s['requests']} requests, error ratio {s['error_ratio']}, recall mean {s['complete_recall_mean']}",
    )
    return s


def common_checks(drill: Drill, traffic: Traffic) -> dict:
    s = Traffic.summary(traffic.obs)
    drill.check(
        "every complete answer meets the per-query recall threshold",
        s["complete_below_threshold"] == 0,
        f"{s['complete_scored']} complete answers scored, {s['complete_below_threshold']} below {PER_QUERY_MIN}, minimum {s['complete_recall_min']}",
    )
    degraded_marked = all(o.missing for o in traffic.obs if o.status == 200 and o.result == "degraded")
    drill.check("every degraded answer names its missing shards", degraded_marked, f"{s['degraded']} degraded answers")
    return s


def qdrant_pods() -> dict[str, str]:
    pods = kjson("-n", "plumbline", "get", "pods", "-l", "app=qdrant")["items"]
    return {p["metadata"]["name"]: p["spec"].get("nodeName", "") for p in pods}


def all_qdrant_ready() -> bool:
    pods = kjson("-n", "plumbline", "get", "pods", "-l", "app=qdrant")["items"]
    if len(pods) != 3:
        return False
    for p in pods:
        conds = {c["type"]: c["status"] for c in p.get("status", {}).get("conditions", [])}
        if conds.get("Ready") != "True":
            return False
    return True
