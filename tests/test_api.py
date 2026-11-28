import asyncio
import logging
import time

from fastapi.testclient import TestClient

from plumbline.api import Settings, create_app
from tests.fakes import FakeCluster, FakeEmbedder, Fault

FP = "sha256:" + "a" * 64
OTHER_FP = "sha256:" + "b" * 64


def client_for(cluster: FakeCluster, embedder=None, **overrides) -> TestClient:
    settings = Settings(
        index_version=cluster.manifest.index_version,
        verify_interval_s=0.05,
        verify_max_age_s=5,
        shard_timeout_s=0.05,
        max_concurrency=2,
        max_queue=2,
        max_wait_s=0.05,
    )
    for k, v in overrides.items():
        setattr(settings, k, v)
    app = create_app(settings, embedder=embedder or FakeEmbedder(FP), client=cluster)
    return TestClient(app)


def wait_ready(c: TestClient, verified: bool = True):
    deadline = time.time() + 5
    while time.time() < deadline:
        if c.get("/readyz").status_code == 200:
            info = c.get("/v1/info").json()
            if not verified or not info["unverified_shards"]:
                return
        time.sleep(0.02)
    raise AssertionError("not ready")


def test_complete_search_reports_model_and_index():
    cluster = FakeCluster()
    with client_for(cluster) as c:
        wait_ready(c)
        r = c.post("/v1/search", json={"q": "graph neural networks", "k": 10})
        assert r.status_code == 200
        body = r.json()
        assert body["result"] == "complete"
        assert body["model"]["fingerprint"] == FP
        assert body["index"]["version"] == cluster.manifest.index_version
        assert body["index"]["model_fingerprint"] == FP
        vec = FakeEmbedder(FP).embed(["graph neural networks"], True)[0]
        assert [h["id"] for h in body["hits"]] == cluster.exact(vec, 10)
        assert r.headers["X-Plumbline-Result"] == "complete"
        assert "set-cookie" not in {k.lower() for k in r.headers}


def test_model_index_mismatch_is_refused():
    cluster = FakeCluster(fingerprint=FP)
    with client_for(cluster, embedder=FakeEmbedder(OTHER_FP)) as c:
        wait_ready(c, verified=False)
        r = c.post("/v1/search", json={"q": "anything"})
        assert r.status_code == 409
        body = r.json()
        assert body["error"] == "model_index_mismatch"
        assert body["model_fingerprint"] == OTHER_FP
        assert body["index_model_fingerprint"] == FP
        assert cluster.calls == 0


def test_same_short_fingerprint_but_different_full_fingerprint_is_refused():
    cluster = FakeCluster(fingerprint=FP)
    near = "sha256:" + "a" * 12 + "c" * 52
    with client_for(cluster, embedder=FakeEmbedder(near)) as c:
        wait_ready(c, verified=False)
        assert c.post("/v1/search", json={"q": "x"}).status_code == 409


def test_incomplete_result_is_503_by_default_and_degraded_on_request():
    cluster = FakeCluster()
    with client_for(cluster) as c:
        wait_ready(c)
        cluster.faults["s2"] = Fault.DOWN
        r = c.post("/v1/search", json={"q": "x"})
        assert r.status_code == 503
        assert r.json()["error"] == "incomplete_result"
        assert r.json()["missing_shards"] == ["s2"]
        assert "Retry-After" in r.headers
        r = c.post("/v1/search", json={"q": "x", "allow_degraded": True})
        assert r.status_code == 200
        assert r.json()["result"] == "degraded"
        assert r.json()["missing_shards"] == ["s2"]
        assert r.headers["X-Plumbline-Result"] == "degraded"


def test_silent_data_loss_is_caught_by_count_verification():
    cluster = FakeCluster()
    with client_for(cluster) as c:
        wait_ready(c)
        cluster.faults["s0"] = Fault.LOST_HALF
        time.sleep(0.3)
        r = c.post("/v1/search", json={"q": "x"})
        assert r.status_code == 503
        assert "s0" in r.json()["missing_shards"]


def test_overload_is_refused_with_429_and_retry_after():
    cluster = FakeCluster()

    class SlowEmbedder(FakeEmbedder):
        def embed(self, texts, is_query):
            time.sleep(0.2)
            return super().embed(texts, is_query)

    app_settings = dict(max_concurrency=1, max_queue=1, max_wait_s=0.05, embed_threads=1)
    with client_for(cluster, embedder=SlowEmbedder(FP), **app_settings) as c:
        wait_ready(c)
        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(6) as pool:
            rs = list(pool.map(lambda _: c.post("/v1/search", json={"q": "x"}), range(6)))
        codes = sorted(r.status_code for r in rs)
        assert 200 in codes and 429 in codes
        for r in rs:
            if r.status_code == 429:
                assert int(r.headers["Retry-After"]) >= 1
                assert r.json()["error"] == "overloaded"


def test_query_text_is_not_logged(caplog):
    cluster = FakeCluster()
    secret = "very specific query text 12345"
    with caplog.at_level(logging.DEBUG):
        with client_for(cluster) as c:
            wait_ready(c)
            c.post("/v1/search", json={"q": secret})
            cluster.faults["s1"] = Fault.DOWN
            c.post("/v1/search", json={"q": secret})
    assert secret not in caplog.text


def test_unknown_index_version_is_not_ready():
    cluster = FakeCluster()
    with client_for(cluster, index_version="nope-mzzzzzzzzzzzz") as c:
        time.sleep(0.2)
        assert c.get("/readyz").status_code == 503
        assert c.post("/v1/search", json={"q": "x"}).status_code == 503


def test_admission_unit():
    from plumbline.admission import Admission, Rejected

    async def go():
        adm = Admission(max_concurrency=1, max_queue=1, max_wait_s=0.05)
        rejected = 0

        async def one():
            nonlocal rejected
            try:
                async with adm.slot():
                    await asyncio.sleep(0.1)
            except Rejected:
                rejected += 1

        await asyncio.gather(*(one() for _ in range(4)))
        return rejected, adm.waiting, adm.active

    rejected, waiting, active = asyncio.run(go())
    assert rejected == 3 and waiting == 0 and active == 0
