"""Recall checker: promotion gate and in-cluster prober.

Gate: Flagger calls POST /gate/recall before it sends any traffic to a
canary, and POST /gate/smoke at each step. The checker sends probe queries
to the canary Service directly and answers 200 only when every response is
complete, every response names a registered index version, and recall meets
the thresholds. Any other answer makes Flagger halt and roll back.

Prober: a background loop sends probe queries through the gateway at a fixed
rate. It records recall against exact ground truth for each response. The
counter plumbline_probe_complete_below_threshold_total counts responses that
were marked complete but missed the per-query recall threshold. It must stay
at zero; an alert fires if it moves.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import time
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

from plumbline.index import REGISTRY_COLLECTION, registry_point_id
from plumbline.recall import ProbeQuery, load_probe, recall_at_k, summarise
from plumbline.secrets import read_secret

log = logging.getLogger("plumbline.checker")

# Defined here so the checker does not import the API's metrics module,
# which would register the API's gauges in this process.
LATENCY_BUCKETS = (0.005, 0.01, 0.02, 0.03, 0.05, 0.075, 0.1, 0.15, 0.2, 0.3, 0.5, 0.75, 1.0, 2.0, 5.0)

PROBE_REQUESTS = Counter("plumbline_probe_requests_total", "Prober requests by outcome.", ["outcome"])
PROBE_LATENCY = Histogram("plumbline_probe_duration_seconds", "Prober request duration.", buckets=LATENCY_BUCKETS)
PROBE_RECALL_SUM = Counter("plumbline_probe_recall_sum", "Sum of recall over complete responses.")
PROBE_RECALL_COUNT = Counter("plumbline_probe_recall_count", "Complete responses scored for recall.")
PROBE_BELOW = Counter(
    "plumbline_probe_complete_below_threshold_total",
    "Responses marked complete whose recall was below the per-query threshold.",
)
PROBE_DEGRADED_RECALL_SUM = Counter("plumbline_probe_degraded_recall_sum", "Sum of recall over degraded responses.")
PROBE_DEGRADED_COUNT = Counter("plumbline_probe_degraded_count", "Degraded responses scored for recall.")
GATE_RESULTS = Counter("plumbline_gate_results_total", "Gate decisions.", ["gate", "decision"])
GATE_LAST_RECALL = Gauge("plumbline_gate_last_recall_mean", "Mean recall in the last gate run.", ["gate"])


@dataclass
class Settings:
    qdrant_url: str = os.environ.get("PLUMBLINE_QDRANT_URL", "http://qdrant:6333")
    qdrant_api_key: str | None = field(default_factory=lambda: read_secret("PLUMBLINE_QDRANT_API_KEY"))
    probe_target: str = os.environ.get("PLUMBLINE_PROBE_TARGET", "")
    probe_rps: float = float(os.environ.get("PLUMBLINE_PROBE_RPS", "4"))
    recall_mean_min: float = float(os.environ.get("PLUMBLINE_RECALL_MEAN_MIN", "0.97"))
    recall_query_min: float = float(os.environ.get("PLUMBLINE_RECALL_QUERY_MIN", "0.8"))
    gate_concurrency: int = int(os.environ.get("PLUMBLINE_GATE_CONCURRENCY", "1"))
    smoke_queries: int = int(os.environ.get("PLUMBLINE_SMOKE_QUERIES", "50"))


@dataclass
class Observation:
    status: int
    result: str
    index_version: str
    ids: list[int] = field(default_factory=list)
    took_s: float = 0.0
    error: str = ""


# post(url, json body, headers, timeout) -> (status, parsed body, headers)
Post = Callable[[str, dict, dict, float], Awaitable[tuple[int, dict, dict]]]


def aiohttp_post(session) -> Post:
    import aiohttp

    async def post(url: str, body: dict, headers: dict, timeout: float) -> tuple[int, dict, dict]:
        async with session.post(url, json=body, headers=headers, timeout=aiohttp.ClientTimeout(total=timeout)) as r:
            text = await r.text()
            try:
                data = json.loads(text) if text else {}
            except ValueError:
                data = {}
            return r.status, data, dict(r.headers)

    return post


class GroundTruth:
    def __init__(self, settings: Settings):
        from plumbline.qdrant import _AsyncHTTP

        headers = {"api-key": settings.qdrant_api_key} if settings.qdrant_api_key else {}
        self._http = _AsyncHTTP(settings.qdrant_url, headers, max_connections=4)
        self._cache: dict[str, tuple[str, list[ProbeQuery]]] = {}

    async def close(self) -> None:
        await self._http.aclose()

    async def get(self, version: str) -> tuple[str, list[ProbeQuery]] | None:
        if version in self._cache:
            return self._cache[version]
        resp = await self._http.post(
            f"/collections/{REGISTRY_COLLECTION}/points",
            {"ids": [registry_point_id(version)], "with_payload": True},
            10,
        )
        if resp.status_code != 200 or not resp.json()["result"]:
            return None
        payload = resp.json()["result"][0]["payload"]
        entry = (payload.get("status", ""), load_probe(payload["probe"]))
        if entry[0] == "ready":
            self._cache[version] = entry
        return entry

    async def any_queries(self) -> list[ProbeQuery]:
        for _, queries in self._cache.values():
            return queries
        return []


async def ask(post: Post, target: str, text: str, retries: int = 5, gate: bool = False) -> Observation:
    for attempt in range(retries + 1):
        start = time.monotonic()
        try:
            headers = {"X-Plumbline-Traffic": "gate"} if gate else {}
            status, body, resp_headers = await post(f"{target}/v1/search", {"q": text, "k": 10}, headers, 5)
        except Exception as exc:  # noqa: BLE001
            return Observation(0, "transport_error", "", error=type(exc).__name__, took_s=time.monotonic() - start)
        took = time.monotonic() - start
        if status == 429 and attempt < retries:
            await asyncio.sleep(min(2.0, float(resp_headers.get("Retry-After", "1"))))
            continue
        if status == 200:
            return Observation(
                200,
                body.get("result", ""),
                body.get("index", {}).get("version", ""),
                [int(h["id"]) for h in body.get("hits", [])],
                took,
            )
        return Observation(status, body.get("error", "error"), body.get("index_version", ""), took_s=took)
    return Observation(429, "overloaded", "", took_s=0.0)


async def run_gate(
    settings: Settings, gt: GroundTruth, http: Post, target: str, n: int | None, seed: int
) -> tuple[bool, dict]:
    # The gate needs the ground truth for the index version the canary
    # serves, so it asks once and reads that version from the answer.
    first_text = (await gt.any_queries() or [ProbeQuery("x", "neural networks", [], [])])[0].text
    # The gate keeps within the canary's admission limits: it retries 429
    # answers after their Retry-After time.
    first = await ask(http, target, first_text, retries=10, gate=True)
    if first.status != 200:
        return False, {"reason": f"canary answered {first.status} {first.result}"}
    entry = await gt.get(first.index_version)
    if entry is None or entry[0] != "ready":
        return False, {"reason": f"index version {first.index_version!r} is not registered as ready"}
    queries = entry[1]
    if n is not None and n < len(queries):
        queries = random.Random(seed).sample(queries, n)
    sem = asyncio.Semaphore(settings.gate_concurrency)

    async def one(q: ProbeQuery) -> tuple[ProbeQuery, Observation]:
        async with sem:
            return q, await ask(http, target, q.text, retries=10, gate=True)

    results = await asyncio.gather(*(one(q) for q in queries))
    recalls: list[float] = []
    problems: dict[str, int] = {}
    versions = set()
    for q, obs in results:
        versions.add(obs.index_version)
        if obs.status != 200 or obs.result != "complete":
            key = f"{obs.status}:{obs.result}"
            problems[key] = problems.get(key, 0) + 1
            continue
        recalls.append(recall_at_k(obs.ids, q, 10))
    summary = summarise(recalls, settings.recall_query_min).to_json()
    report = {
        "index_version": first.index_version,
        "queries": len(queries),
        "recall": summary,
        "problems": problems,
        "versions_seen": sorted(versions),
        "thresholds": {"mean": settings.recall_mean_min, "per_query": settings.recall_query_min},
    }
    ok = (
        not problems
        and len(versions) == 1
        and summary["n"] == len(queries)
        and summary["mean"] >= settings.recall_mean_min
        and summary["below_threshold"] == 0
    )
    return ok, report


async def prober(settings: Settings, gt: GroundTruth, http: Post) -> None:
    if not settings.probe_target or settings.probe_rps <= 0:
        return
    rng = random.Random()
    interval = 1.0 / settings.probe_rps
    queries: list[ProbeQuery] = []
    while True:
        started = time.monotonic()
        try:
            if not queries:
                obs = await ask(http, settings.probe_target, "graph neural networks", retries=0)
                if obs.index_version:
                    entry = await gt.get(obs.index_version)
                    queries = entry[1] if entry else []
                if not queries:
                    PROBE_REQUESTS.labels("no_ground_truth").inc()
                    await asyncio.sleep(5)
                    continue
            q = rng.choice(queries)
            obs = await ask(http, settings.probe_target, q.text, retries=0)
            PROBE_LATENCY.observe(obs.took_s)
            if obs.status == 200:
                entry = await gt.get(obs.index_version)
                if entry is None:
                    PROBE_REQUESTS.labels("unknown_index").inc()
                else:
                    # The served index may have changed; score against the
                    # ground truth of the version named in the response.
                    by_text = {p.text: p for p in entry[1]}
                    target_q = by_text.get(q.text)
                    if target_q is None:
                        queries = entry[1]
                        PROBE_REQUESTS.labels("query_not_in_probe_set").inc()
                    else:
                        r = recall_at_k(obs.ids, target_q, 10)
                        if obs.result == "complete":
                            PROBE_RECALL_SUM.inc(r)
                            PROBE_RECALL_COUNT.inc()
                            if r < settings.recall_query_min:
                                PROBE_BELOW.inc()
                                log.error("complete response below recall threshold: qid=%s recall=%.2f", q.qid, r)
                        else:
                            PROBE_DEGRADED_RECALL_SUM.inc(r)
                            PROBE_DEGRADED_COUNT.inc()
                        PROBE_REQUESTS.labels(obs.result).inc()
            else:
                PROBE_REQUESTS.labels(obs.result or str(obs.status)).inc()
        except Exception:  # noqa: BLE001
            log.exception("probe loop error")
            PROBE_REQUESTS.labels("checker_error").inc()
        await asyncio.sleep(max(0.0, interval - (time.monotonic() - started)))


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        import aiohttp

        gt = GroundTruth(settings)
        session = aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=32))
        http = aiohttp_post(session)
        app.state.gt = gt
        app.state.http = http
        task = asyncio.create_task(prober(settings, gt, http))
        try:
            yield
        finally:
            task.cancel()
            await session.close()
            await gt.close()

    app = FastAPI(title="Plumbline checker", lifespan=lifespan, docs_url=None, redoc_url=None)

    @app.get("/healthz")
    async def healthz() -> PlainTextResponse:
        return PlainTextResponse("ok")

    @app.get("/metrics")
    async def prom() -> PlainTextResponse:
        return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    async def gate(request: Request, name: str, n: int | None) -> JSONResponse:
        payload = await request.json()
        meta = payload.get("metadata") or {}
        target = meta.get("target")
        if not target:
            return JSONResponse({"reason": "metadata.target is required"}, status_code=400)
        seed = int(time.time())
        ok, report = await run_gate(settings, request.app.state.gt, request.app.state.http, target.rstrip("/"), n, seed)
        GATE_RESULTS.labels(name, "pass" if ok else "fail").inc()
        if "recall" in report:
            GATE_LAST_RECALL.labels(name).set(report["recall"]["mean"])
        log.info(
            "gate %s %s for %s/%s: %s",
            name,
            "pass" if ok else "fail",
            payload.get("namespace"),
            payload.get("name"),
            report,
        )
        return JSONResponse({"pass": ok, **report}, status_code=200 if ok else 412)

    @app.post("/gate/recall")
    async def gate_recall(request: Request) -> JSONResponse:
        return await gate(request, "recall", None)

    @app.post("/gate/smoke")
    async def gate_smoke(request: Request) -> JSONResponse:
        return await gate(request, "smoke", settings.smoke_queries)

    return app


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    uvicorn.run(
        create_app(), host="0.0.0.0", port=int(os.environ.get("PORT", "8080")), access_log=False, log_level="warning"
    )


if __name__ == "__main__":
    main()
