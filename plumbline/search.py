"""Sharded search with an explicit completeness decision.

The index is split into shard keys. Each search queries every shard key the
manifest lists, in parallel, and merges the results. A result is complete
only when:

1. every shard key in the manifest answered this request without error and
   within its timeout, with as many hits as it should have; and
2. a recent exact count of every shard key matched the manifest.

The list of shard keys comes from the manifest, never from Qdrant, so a shard
key that has disappeared from the cluster still counts as missing.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Protocol

from plumbline import metrics
from plumbline.index import IndexManifest


class ShardClient(Protocol):
    async def query_shard(
        self, collection: str, shard_key: str, vector: list[float], k: int, ef: int, timeout_s: float
    ) -> list[dict]: ...

    async def count_shard(self, collection: str, shard_key: str, timeout_s: float) -> int: ...


@dataclass
class Hit:
    point_id: int
    score: float
    payload: dict


@dataclass
class SearchOutcome:
    hits: list[Hit]
    complete: bool
    missing: list[str] = field(default_factory=list)
    reasons: dict[str, str] = field(default_factory=dict)
    shard_latency_s: dict[str, float] = field(default_factory=dict)


def merge(per_shard: list[list[Hit]], k: int) -> list[Hit]:
    best: dict[int, Hit] = {}
    for hits in per_shard:
        for h in hits:
            cur = best.get(h.point_id)
            if cur is None or h.score > cur.score:
                best[h.point_id] = h
    ordered = sorted(best.values(), key=lambda h: (-h.score, h.point_id))
    return ordered[:k]


class ShardVerifier:
    """Checks exact point counts against the manifest: per shard key through
    the Service, and per replica on each Qdrant peer."""

    def __init__(self, client: ShardClient, manifest: IndexManifest, max_age_s: float, timeout_s: float = 2.0):
        self._client = client
        self._m = manifest
        self.max_age_s = max_age_s
        self._timeout = timeout_s
        self._last_ok: dict[str, float] = {}
        self._last_bad: dict[str, str] = {}
        self._replica_bad: dict[str, str] = {}

    async def check_once(self) -> None:
        """Count every shard key and read every replica's own count, then
        update the state in one step, so a search never sees a shard key as
        verified between the two reads."""

        async def count(key: str) -> tuple[str, str | None]:
            try:
                n = await self._client.count_shard(self._m.collection, key, self._timeout)
            except Exception as exc:  # noqa: BLE001
                name = type(exc).__name__
                label = name if name in metrics.VERIFY_COUNT_EXCEPTIONS else "other"
                metrics.VERIFY_COUNT_FAILURES.labels(label).inc()
                return key, f"count failed: {name}"
            expected = self._m.shard_counts[key]
            return key, None if n == expected else f"count: {n} != {expected}"

        started = time.monotonic()
        results = await asyncio.gather(*(count(k) for k in self._m.shard_keys), self._replica_problems())
        metrics.VERIFY_ROUND.observe(time.monotonic() - started)
        bad = {key: reason for key, reason in results[:-1] if reason is not None}
        now = time.monotonic()
        for key in self._m.shard_keys:
            if key in bad:
                self._last_bad[key] = bad[key]
                self._last_ok.pop(key, None)
            else:
                self._last_ok[key] = now
                self._last_bad.pop(key, None)
        self._replica_bad = results[-1]

    async def check_replicas_once(self) -> None:
        """The per-replica part alone. It runs more often than the full check
        because it is the only check that sees a short replica whose twin is
        whole."""
        self._replica_bad = await self._replica_problems()

    async def _replica_problems(self) -> dict[str, str]:
        """Compare every serving replica's own point count with the manifest.

        The query and the count for a shard key can be answered by different
        replicas. If one replica has lost points, a full count from its twin
        would hide the loss. Each peer reports the replicas it holds, so this
        reads every peer it can reach and reports a shard key when any Active
        replica differs from the manifest. A peer that cannot be reached is
        skipped: its replicas are checked when it answers again.
        """
        replica_counts = getattr(self._client, "replica_counts", None)
        if replica_counts is None or not getattr(self._client, "peers", None):
            return {}
        try:
            replicas, _unreachable = await replica_counts(self._m.collection, self._timeout)
        except Exception:  # noqa: BLE001
            return {}
        problems: dict[str, str] = {}
        for r in replicas:
            if r.shard_key not in self._m.shard_counts or r.state != "Active":
                continue
            expected = self._m.shard_counts[r.shard_key]
            if r.points_count != expected:
                problems[r.shard_key] = f"replica: {r.points_count} != {expected} on {r.peer}"
        return problems

    def unverified(self) -> dict[str, str]:
        now = time.monotonic()
        out: dict[str, str] = {}
        for key in self._m.shard_keys:
            if key in self._replica_bad:
                out[key] = self._replica_bad[key]
            elif key in self._last_bad:
                out[key] = self._last_bad[key]
            elif key not in self._last_ok:
                out[key] = "not yet verified"
            elif now - self._last_ok[key] > self.max_age_s:
                out[key] = "verification stale"
        return out

    async def run(self, interval_s: float) -> None:
        while True:
            await self.check_once()
            await asyncio.sleep(interval_s)


class ShardedSearcher:
    def __init__(
        self,
        client: ShardClient,
        manifest: IndexManifest,
        verifier: ShardVerifier,
        ef: int,
        shard_timeout_s: float,
        count_each_request: bool = False,
    ):
        self._client = client
        self._m = manifest
        self._verifier = verifier
        self._ef = ef
        self._timeout = shard_timeout_s
        self._count_each = count_each_request

    async def _one(self, key: str, vector: list[float], k: int) -> tuple[str, list[Hit] | None, str, float]:
        start = time.monotonic()
        try:
            query = self._client.query_shard(self._m.collection, key, vector, k, self._ef, self._timeout)
            if self._count_each:
                # The count runs beside the query, so it adds load on Qdrant
                # but no latency. It closes the window between background
                # verifications.
                pts, n = await asyncio.gather(query, self._client.count_shard(self._m.collection, key, self._timeout))
                if n != self._m.shard_counts[key]:
                    return key, None, f"count: {n} != {self._m.shard_counts[key]}", time.monotonic() - start
            else:
                pts = await query
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            return key, None, f"error: {type(exc).__name__}", time.monotonic() - start
        hits = [Hit(int(p["id"]), float(p["score"]), p.get("payload") or {}) for p in pts]
        expected = min(k, self._m.shard_counts[key])
        if len(hits) < expected:
            return key, None, f"short: {len(hits)} of {expected}", time.monotonic() - start
        return key, hits, "", time.monotonic() - start

    async def search(self, vector: list[float], k: int) -> SearchOutcome:
        results = await asyncio.gather(*(self._one(key, vector, k) for key in self._m.shard_keys))
        missing: list[str] = []
        reasons: dict[str, str] = {}
        ok: list[list[Hit]] = []
        lat: dict[str, float] = {}
        for key, hits, reason, took in results:
            lat[key] = took
            if hits is None:
                missing.append(key)
                reasons[key] = reason
            else:
                ok.append(hits)
        for key, reason in self._verifier.unverified().items():
            if key not in reasons:
                missing.append(key)
                reasons[key] = reason
        return SearchOutcome(
            hits=merge(ok, k),
            complete=not missing,
            missing=sorted(missing),
            reasons=reasons,
            shard_latency_s=lat,
        )
