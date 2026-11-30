"""Two replicas of a shard key that differ.

Qdrant can answer the query and the count for one shard key from different
replicas. If one replica lost points and its twin is whole, a full count can
come with hits from the short replica. Only a check of every replica's own
count catches that. The same case on real Qdrant 1.20.2 is in
tests/integration/divergent_replica.py.
"""

import asyncio

from plumbline.recall import ProbeQuery, recall_at_k
from plumbline.search import ShardedSearcher, ShardVerifier
from tests.fakes import FakeCluster, Fault

PEERS = ["http://q0:6333", "http://q1:6333", "http://q2:6333"]


def run(cluster: FakeCluster, queries: int = 200) -> tuple[int, int, float]:
    async def go():
        verifier = ShardVerifier(cluster, cluster.manifest, max_age_s=60)
        searcher = ShardedSearcher(
            cluster, cluster.manifest, verifier, ef=64, shard_timeout_s=0.1, count_each_request=True
        )
        await verifier.check_once()
        complete = wrong = 0
        worst = 1.0
        for i in range(queries):
            v = cluster.vectors[i % len(cluster.vectors)] * -1 + 0.01 * i
            out = await searcher.search(v.tolist(), 10)
            if not out.complete:
                continue
            complete += 1
            s = cluster.vectors @ v
            order = sorted(range(len(s)), key=lambda j: (-s[j], j))[:15]
            r = recall_at_k(
                [h.point_id for h in out.hits], ProbeQuery("q", "", order, [float(s[j]) for j in order]), 10
            )
            if r < 1.0:
                wrong += 1
                worst = min(worst, r)
        return complete, wrong, worst

    return asyncio.run(go())


def test_a_short_replica_marks_its_shard_key_and_no_wrong_answer_is_complete():
    cluster = FakeCluster(peers=PEERS)
    cluster.faults["s1"] = Fault.REPLICA_LOST_HALF
    complete, wrong, _ = run(cluster)
    assert wrong == 0
    assert complete == 0  # every search needs s1, so every strict search is refused


def test_without_the_replica_check_the_short_replica_goes_unseen():
    # Documents the fault the replica check exists for: with only the
    # request count, wrong answers are marked complete.
    cluster = FakeCluster(peers=[])
    cluster.faults["s1"] = Fault.REPLICA_LOST_HALF
    complete, wrong, worst = run(cluster)
    assert complete > 0 and wrong > 0 and worst < 0.8


def test_healthy_replicas_answer_complete():
    complete, wrong, _ = run(FakeCluster(peers=PEERS))
    assert complete == 200 and wrong == 0
