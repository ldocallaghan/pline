"""The search API.

POST /v1/search  {"q": "...", "k": 10, "allow_degraded": false}

The query travels in the request body so that it does not appear in URLs,
and so in no access log. The service does not log or store query text and
sets no cookies.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field

from plumbline import __version__, metrics
from plumbline.admission import Admission, Rejected
from plumbline.embedder import Embedder, short_fingerprint
from plumbline.index import IndexManifest, fingerprint_in_version
from plumbline.qdrant import AsyncQdrant
from plumbline.search import ShardedSearcher, ShardVerifier
from plumbline.secrets import read_secret

log = logging.getLogger("plumbline.api")


@dataclass
class Settings:
    model_dir: str = os.environ.get("PLUMBLINE_MODEL_DIR", "/models/current")
    index_version: str = os.environ.get("PLUMBLINE_INDEX_VERSION", "")
    qdrant_url: str = os.environ.get("PLUMBLINE_QDRANT_URL", "http://qdrant:6333")
    qdrant_api_key: str | None = field(default_factory=lambda: read_secret("PLUMBLINE_QDRANT_API_KEY"))
    embed_threads: int = int(os.environ.get("PLUMBLINE_EMBED_THREADS", "2"))
    max_concurrency: int = int(os.environ.get("PLUMBLINE_MAX_CONCURRENCY", "8"))
    max_queue: int = int(os.environ.get("PLUMBLINE_MAX_QUEUE", "16"))
    max_wait_s: float = float(os.environ.get("PLUMBLINE_MAX_WAIT_MS", "150")) / 1000
    shard_timeout_s: float = float(os.environ.get("PLUMBLINE_SHARD_TIMEOUT_MS", "500")) / 1000
    search_ef: int = int(os.environ.get("PLUMBLINE_SEARCH_EF", "0"))
    verify_interval_s: float = float(os.environ.get("PLUMBLINE_VERIFY_INTERVAL_S", "5"))
    verify_max_age_s: float = float(os.environ.get("PLUMBLINE_VERIFY_MAX_AGE_S", "20"))
    count_each_request: bool = os.environ.get("PLUMBLINE_COUNT_EACH_REQUEST", "true") == "true"
    replica_check_interval_s: float = float(os.environ.get("PLUMBLINE_REPLICA_CHECK_INTERVAL_S", "1"))
    # Each Qdrant peer's own address, for the per-replica count check.
    qdrant_peers: list[str] = field(
        default_factory=lambda: [p for p in os.environ.get("PLUMBLINE_QDRANT_PEERS", "").split(",") if p]
    )


class SearchRequest(BaseModel):
    q: str = Field(min_length=1, max_length=512)
    k: int = Field(default=10, ge=1, le=50)
    allow_degraded: bool = False


class State:
    def __init__(self, settings: Settings, embedder, client):
        self.settings = settings
        self.embedder = embedder
        self.client = client
        self.manifest: IndexManifest | None = None
        self.searcher: ShardedSearcher | None = None
        self.verifier: ShardVerifier | None = None
        self.mismatch: str | None = None
        self.admission = Admission(settings.max_concurrency, settings.max_queue, settings.max_wait_s)
        self.pool = ThreadPoolExecutor(max_workers=settings.embed_threads, thread_name_prefix="embed")
        self.tasks: list[asyncio.Task] = []

    def check_binding(self, manifest: IndexManifest) -> str | None:
        """Return a reason when the index was not built by this pod's model."""
        fp = self.embedder.fingerprint
        if manifest.index_version != self.settings.index_version:
            return "registry returned a different index version"
        if fingerprint_in_version(manifest.index_version) != short_fingerprint(fp):
            return "index version names a different model fingerprint"
        if manifest.model_fingerprint != fp:
            return "index manifest names a different model fingerprint"
        if manifest.dim != self.embedder.dim:
            return "vector dimension differs"
        return None

    async def load_manifest(self) -> None:
        delay = 1.0
        while self.manifest is None:
            try:
                m = await self.client.get_manifest(self.settings.index_version)
                if m is None:
                    log.warning("index %s not in registry", self.settings.index_version)
                else:
                    m.validate()
                    self.install(m)
                    return
            except Exception as exc:  # noqa: BLE001
                log.warning("registry read failed: %s", type(exc).__name__)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 15)

    def install(self, m: IndexManifest) -> None:
        self.mismatch = self.check_binding(m)
        metrics.MODEL_INDEX_MATCH.set(0 if self.mismatch else 1)
        metrics.BUILD_INFO.labels(__version__, self.embedder.name, self.embedder.fingerprint, m.index_version).set(1)
        self.verifier = ShardVerifier(self.client, m, max_age_s=self.settings.verify_max_age_s)
        ef = self.settings.search_ef or m.search_ef
        self.searcher = ShardedSearcher(
            self.client,
            m,
            self.verifier,
            ef=ef,
            shard_timeout_s=self.settings.shard_timeout_s,
            count_each_request=self.settings.count_each_request,
        )
        self.manifest = m
        if self.mismatch:
            log.error("model and index do not match: %s", self.mismatch)
        else:
            self.tasks.append(asyncio.create_task(self._verify_loop()))
            if self.settings.qdrant_peers or getattr(self.client, "peers", None):
                self.tasks.append(asyncio.create_task(self._replica_loop()))

    async def _verify_loop(self) -> None:
        assert self.verifier is not None and self.manifest is not None
        while True:
            try:
                await self.verifier.check_once()
            except Exception:  # noqa: BLE001
                log.exception("shard verification failed")
            bad = self.verifier.unverified()
            for key in self.manifest.shard_keys:
                metrics.SHARD_VERIFIED.labels(key).set(0 if key in bad else 1)
            await asyncio.sleep(self.settings.verify_interval_s)

    async def _replica_loop(self) -> None:
        assert self.verifier is not None
        while True:
            await asyncio.sleep(self.settings.replica_check_interval_s)
            try:
                await self.verifier.check_replicas_once()
            except Exception:  # noqa: BLE001
                log.exception("replica check failed")

    async def embed(self, text: str) -> list[float]:
        loop = asyncio.get_running_loop()
        start = time.monotonic()
        vec = await loop.run_in_executor(self.pool, lambda: self.embedder.embed([text], is_query=True)[0])
        metrics.EMBED_LATENCY.observe(time.monotonic() - start)
        return vec.tolist()


def error(status: int, code: str, detail: str, headers: dict | None = None, **extra) -> JSONResponse:
    body = {"error": code, "detail": detail, **extra}
    h = {"Cache-Control": "no-store"}
    h.update(headers or {})
    return JSONResponse(body, status_code=status, headers=h)


def create_app(settings: Settings | None = None, embedder=None, client=None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        emb = embedder or Embedder(settings.model_dir, threads=1)
        cli = client or AsyncQdrant(settings.qdrant_url, settings.qdrant_api_key, peers=settings.qdrant_peers)
        metrics.MODEL_INDEX_MATCH.set(-1)
        state = State(settings, emb, cli)
        app.state.plumbline = state
        state.tasks.append(asyncio.create_task(state.load_manifest()))
        try:
            yield
        finally:
            for t in state.tasks:
                t.cancel()
            state.pool.shutdown(wait=False)
            if client is None:
                await cli.close()

    app = FastAPI(title="Plumbline", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None)

    def st(request: Request) -> State:
        return request.app.state.plumbline

    @app.get("/healthz")
    async def healthz() -> PlainTextResponse:
        return PlainTextResponse("ok")

    @app.get("/readyz")
    async def readyz(request: Request) -> PlainTextResponse:
        s = st(request)
        if s.manifest is None:
            return PlainTextResponse("index manifest not loaded", status_code=503)
        return PlainTextResponse("ready")

    @app.get("/metrics")
    async def prom() -> PlainTextResponse:
        return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.get("/v1/info")
    async def info(request: Request) -> JSONResponse:
        s = st(request)
        m = s.manifest
        body = {
            "service_version": __version__,
            "model": {"name": s.embedder.name, "fingerprint": s.embedder.fingerprint},
            "index": None
            if m is None
            else {
                "version": m.index_version,
                "model_fingerprint": m.model_fingerprint,
                "points": m.total_points,
                "shard_keys": m.shard_keys,
                "replication_factor": m.replication_factor,
                "probe": m.probe,
                "corpus": m.corpus,
            },
            "model_index_match": None if m is None else s.mismatch is None,
            "unverified_shards": s.verifier.unverified() if s.verifier else None,
        }
        return JSONResponse(body, headers={"Cache-Control": "no-store"})

    @app.post("/v1/search")
    async def search(req: SearchRequest, request: Request) -> JSONResponse:
        s = st(request)
        start = time.monotonic()
        result = "error"
        code = 500
        try:
            if s.manifest is None or s.searcher is None:
                result, code = "unavailable", 503
                return error(503, "index_unavailable", "the index manifest is not loaded", {"Retry-After": "5"})
            if s.mismatch is not None:
                result, code = "mismatch", 409
                return error(
                    409,
                    "model_index_mismatch",
                    f"query model and index model differ: {s.mismatch}",
                    model_fingerprint=s.embedder.fingerprint,
                    index_version=s.manifest.index_version,
                    index_model_fingerprint=s.manifest.model_fingerprint,
                )
            try:
                async with s.admission.slot():
                    metrics.ADMISSION_ACTIVE.set(s.admission.active)
                    metrics.ADMISSION_WAITING.set(s.admission.waiting)
                    vec = await s.embed(req.q)
                    outcome = await s.searcher.search(vec, req.k)
            except Rejected as rej:
                metrics.ADMISSION_REJECTED.labels(rej.reason).inc()
                result, code = "overloaded", 429
                return error(
                    429,
                    "overloaded",
                    "too many requests in progress; retry later",
                    {"Retry-After": str(rej.retry_after_s)},
                    retry_after_s=rej.retry_after_s,
                )
            finally:
                metrics.ADMISSION_ACTIVE.set(s.admission.active)
                metrics.ADMISSION_WAITING.set(s.admission.waiting)

            for key, took in outcome.shard_latency_s.items():
                metrics.SHARD_LATENCY.labels(key).observe(took)
            for key, reason in outcome.reasons.items():
                # The label keeps the reason's class only, so its values stay
                # bounded (error, short, count, not yet verified, ...).
                metrics.SHARD_FAILURES.labels(key, reason.split(":")[0]).inc()

            m = s.manifest
            if not outcome.complete and not req.allow_degraded:
                result, code = "incomplete", 503
                return error(
                    503,
                    "incomplete_result",
                    "some shards could not be searched; the result would be partial",
                    {"Retry-After": "1"},
                    missing_shards=outcome.missing,
                    index_version=m.index_version,
                )
            result = "complete" if outcome.complete else "degraded"
            code = 200
            hits = [
                {
                    "id": h.point_id,
                    "score": round(h.score, 6),
                    "arxiv_id": h.payload.get("arxiv_id"),
                    "url": f"https://arxiv.org/abs/{h.payload.get('arxiv_id')}",
                    "title": h.payload.get("title"),
                    "abstract": h.payload.get("abstract"),
                }
                for h in outcome.hits
            ]
            body = {
                "result": result,
                "missing_shards": outcome.missing,
                "model": {"name": s.embedder.name, "fingerprint": s.embedder.fingerprint},
                "index": {"version": m.index_version, "model_fingerprint": m.model_fingerprint},
                "took_ms": round((time.monotonic() - start) * 1000, 2),
                "hits": hits,
            }
            return JSONResponse(
                body,
                headers={
                    "Cache-Control": "no-store",
                    "X-Plumbline-Result": result,
                    "X-Plumbline-Index-Version": m.index_version,
                    "X-Plumbline-Model-Fingerprint": s.embedder.fingerprint,
                },
            )
        finally:
            # Promotion gate requests are labelled so that canary analysis and
            # the service objectives count user traffic only.
            traffic = "gate" if request.headers.get("x-plumbline-traffic") == "gate" else "user"
            metrics.REQUESTS.labels(str(code), result, traffic).inc()
            metrics.LATENCY.labels(result, traffic).observe(time.monotonic() - start)

    return app


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    uvicorn.run(
        create_app(),
        host="0.0.0.0",
        port=int(os.environ.get("PORT", "8080")),
        access_log=False,
        log_level="warning",
        timeout_graceful_shutdown=10,
    )


if __name__ == "__main__":
    main()
