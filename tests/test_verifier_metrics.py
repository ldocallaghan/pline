"""Metrics of the background check: failed counts by exception class, and
the duration of each round."""

import asyncio

import pytest
from prometheus_client import REGISTRY

from plumbline import search
from plumbline.qdrant import QdrantError, TransportError
from plumbline.search import ShardVerifier
from tests.fakes import FakeCluster, Fault

PEERS = ["http://q0:6333", "http://q1:6333", "http://q2:6333"]


def failures(label):
    return REGISTRY.get_sample_value("plumbline_verify_count_failures_total", {"exception": label}) or 0.0


def rounds():
    return (
        REGISTRY.get_sample_value("plumbline_verify_round_duration_seconds_count") or 0.0,
        REGISTRY.get_sample_value("plumbline_verify_round_duration_seconds_sum") or 0.0,
    )


def bucket(le):
    return REGISTRY.get_sample_value("plumbline_verify_round_duration_seconds_bucket", {"le": le}) or 0.0


@pytest.mark.parametrize(
    "exc, label",
    [
        (TimeoutError("timed out"), "TimeoutError"),
        (TransportError("reset"), "TransportError"),
        (QdrantError("HTTP 500"), "QdrantError"),
        (ConnectionError("refused"), "other"),
        (KeyError("count"), "other"),
    ],
)
def test_each_failed_count_is_counted_by_its_class(exc, label):
    c = FakeCluster()
    original = c.count_shard

    async def count_shard(collection, shard_key, timeout_s):
        if shard_key == "s1":
            raise exc
        return await original(collection, shard_key, timeout_s)

    c.count_shard = count_shard
    v = ShardVerifier(c, c.manifest, max_age_s=60)
    before = {name: failures(name) for name in ("TimeoutError", "TransportError", "QdrantError", "other")}
    asyncio.run(v.check_once())
    after = {name: failures(name) for name in before}
    assert after[label] - before[label] == 1
    assert sum(after.values()) - sum(before.values()) == 1
    assert v.unverified()["s1"] == f"count failed: {type(exc).__name__}"


def test_a_round_with_no_failed_count_counts_none():
    c = FakeCluster()
    v = ShardVerifier(c, c.manifest, max_age_s=60)
    before = sum(failures(n) for n in ("TimeoutError", "TransportError", "QdrantError", "other"))
    asyncio.run(v.check_once())
    assert sum(failures(n) for n in ("TimeoutError", "TransportError", "QdrantError", "other")) == before


def test_count_fault_of_the_fake_is_counted_as_other():
    c = FakeCluster()
    c.faults["s0"] = Fault.COUNT_FAIL
    v = ShardVerifier(c, c.manifest, max_age_s=60)
    before = failures("other")
    asyncio.run(v.check_once())
    assert failures("other") - before == 1


def test_round_duration_includes_the_wait_for_every_peer(monkeypatch):
    """A clock that moves only when a peer's replica counts are read: a peer
    that takes 2 s makes the round 2 s long."""
    clock = {"t": 1000.0}
    monkeypatch.setattr(search.time, "monotonic", lambda: clock["t"])
    c = FakeCluster(peers=PEERS)
    original = c.replica_counts

    async def slow_replica_counts(collection, timeout_s):
        clock["t"] += 2.0
        return await original(collection, timeout_s)

    c.replica_counts = slow_replica_counts
    v = ShardVerifier(c, c.manifest, max_age_s=60)
    n0, s0 = rounds()
    in_2s, in_1_5s = bucket("2.0"), bucket("1.5")
    asyncio.run(v.check_once())
    n1, s1 = rounds()
    assert n1 - n0 == 1
    assert s1 - s0 == pytest.approx(2.0)
    assert bucket("2.0") - in_2s == 1 and bucket("1.5") - in_1_5s == 0


def test_round_duration_without_peers(monkeypatch):
    clock = {"t": 50.0}
    monkeypatch.setattr(search.time, "monotonic", lambda: clock["t"])
    c = FakeCluster()
    v = ShardVerifier(c, c.manifest, max_age_s=60)
    n0, s0 = rounds()
    asyncio.run(v.check_once())
    n1, s1 = rounds()
    assert n1 - n0 == 1 and s1 - s0 == 0.0
