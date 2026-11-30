import asyncio

import numpy as np
import pytest

from plumbline.search import Hit, ShardedSearcher, ShardVerifier, merge
from tests.fakes import FakeCluster, Fault


def run(coro):
    return asyncio.run(coro)


def make(cluster: FakeCluster, timeout_s: float = 0.05, max_age_s: float = 60):
    verifier = ShardVerifier(cluster, cluster.manifest, max_age_s=max_age_s)
    searcher = ShardedSearcher(cluster, cluster.manifest, verifier, ef=64, shard_timeout_s=timeout_s)
    return verifier, searcher


def test_merge_orders_by_score_and_dedupes():
    a = [Hit(1, 0.9, {}), Hit(2, 0.5, {})]
    b = [Hit(3, 0.7, {}), Hit(1, 0.8, {})]
    out = merge([a, b], 3)
    assert [h.point_id for h in out] == [1, 3, 2]
    assert out[0].score == 0.9


def test_complete_when_all_shards_answer_and_counts_match():
    c = FakeCluster()
    verifier, searcher = make(c)

    async def go():
        await verifier.check_once()
        q = c.vectors[5]
        out = await searcher.search(q.tolist(), 10)
        return q, out

    q, out = run(go())
    assert out.complete
    assert [h.point_id for h in out.hits] == c.exact(q, 10)


def test_not_verified_yet_is_not_complete():
    c = FakeCluster()
    _, searcher = make(c)
    out = run(searcher.search(c.vectors[0].tolist(), 10))
    assert not out.complete
    assert set(out.missing) == set(c.keys)


@pytest.mark.parametrize("fault", [Fault.DOWN, Fault.SLOW, Fault.SHORT, Fault.LOST_HALF, Fault.EMPTY, Fault.COUNT_FAIL])
def test_each_fault_marks_the_shard_missing(fault):
    c = FakeCluster()
    verifier, searcher = make(c)

    async def go():
        await verifier.check_once()
        c.faults["s1"] = fault
        await verifier.check_once()
        return await searcher.search(c.vectors[3].tolist(), 10)

    out = run(go())
    assert not out.complete
    assert "s1" in out.missing


def test_stale_verification_is_not_complete():
    c = FakeCluster()
    verifier, searcher = make(c, max_age_s=0.0)

    async def go():
        await verifier.check_once()
        await asyncio.sleep(0.01)
        return await searcher.search(c.vectors[0].tolist(), 10)

    out = run(go())
    assert not out.complete
    assert all(r == "verification stale" for r in out.reasons.values())


def test_degraded_result_still_has_hits_from_healthy_shards():
    c = FakeCluster()
    verifier, searcher = make(c)

    async def go():
        await verifier.check_once()
        c.faults["s0"] = Fault.DOWN
        return await searcher.search(c.vectors[9].tolist(), 10)

    out = run(go())
    assert not out.complete and out.missing == ["s0"]
    assert len(out.hits) == 10
    assert all(h.point_id % 3 != 0 for h in out.hits)
    assert np.all(np.diff([h.score for h in out.hits]) <= 0)


def test_count_on_each_request_catches_a_loss_the_background_check_has_not_seen():
    """The background check last saw every shard key whole. Then s1 loses
    half its points, and its queries still look normal. Only the count made
    beside the query can see it."""
    c = FakeCluster()
    verifier = ShardVerifier(c, c.manifest, max_age_s=60)
    searcher = ShardedSearcher(c, c.manifest, verifier, ef=64, shard_timeout_s=0.05, count_each_request=True)

    async def go():
        await verifier.check_once()
        c.faults["s1"] = Fault.LOST_HALF
        return await searcher.search(c.vectors[3].tolist(), 10)

    out = run(go())
    assert not out.complete
    assert out.missing == ["s1"]
    assert out.reasons["s1"].startswith("count: ")
