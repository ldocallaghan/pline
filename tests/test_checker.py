"""The promotion gate passes a canary only on complete answers that meet the
recall thresholds against exact ground truth."""

import asyncio

import httpx

from plumbline.checker import Settings, run_gate
from plumbline.recall import ProbeQuery

QUERIES = [
    ProbeQuery(f"p{i}", f"query {i}", list(range(i, i + 15)), [1.0 - 0.01 * j for j in range(15)]) for i in range(40)
]
BY_TEXT = {q.text: q for q in QUERIES}


class FakeGT:
    def __init__(self, status="ready"):
        self.status = status

    async def get(self, version):
        return (self.status, QUERIES) if version == "v1" else None

    async def any_queries(self):
        return QUERIES


def api(behaviour: str):
    def handler(request: httpx.Request) -> httpx.Response:
        import json

        assert request.headers.get("x-plumbline-traffic") == "gate"
        q = BY_TEXT.get(json.loads(request.content)["q"])
        ids = q.gt_ids[:10] if q else list(range(10))
        if behaviour == "drop_best":
            ids = q.gt_ids[1:11] if q else ids
        if behaviour == "one_bad_query" and q and q.qid == "p7":
            ids = q.gt_ids[:7] + [999, 998, 997]
        if behaviour == "mismatch":
            return httpx.Response(409, json={"error": "model_index_mismatch"})
        result = "degraded" if behaviour == "degraded" else "complete"
        return httpx.Response(
            200, json={"result": result, "index": {"version": "v1"}, "hits": [{"id": i} for i in ids]}
        )

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def gate(behaviour: str, status: str = "ready"):
    async def go():
        async with api(behaviour) as http:
            return await run_gate(Settings(), FakeGT(status), http, "http://canary", None, 1)

    return asyncio.run(go())


def test_good_canary_passes():
    ok, report = gate("good")
    assert ok, report
    assert report["recall"]["mean"] == 1.0


def test_canary_that_drops_the_best_hit_fails():
    ok, report = gate("drop_best")
    assert not ok
    assert report["recall"]["mean"] < 0.97


def test_one_query_below_threshold_fails_even_with_high_mean():
    ok, report = gate("one_bad_query")
    assert report["recall"]["mean"] >= 0.97
    assert report["recall"]["below_threshold"] == 1
    assert not ok


def test_degraded_answers_fail_the_gate():
    ok, report = gate("degraded")
    assert not ok


def test_mismatch_fails_the_gate():
    ok, report = gate("mismatch")
    assert not ok


def test_unregistered_index_fails_the_gate():
    ok, report = gate("good", status="failed")
    assert not ok
