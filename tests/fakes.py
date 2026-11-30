"""In-memory stand-ins for Qdrant and the embedder, with fault injection."""

from __future__ import annotations

import asyncio
import hashlib
import random

import numpy as np

from plumbline.index import IndexManifest, collection_name, index_version, shard_key_for

DIM = 16


class FakeEmbedder:
    def __init__(self, fingerprint: str = "sha256:" + "a" * 64, name: str = "fake"):
        self.fingerprint = fingerprint
        self.name = name
        self.dim = DIM

    def embed(self, texts: list[str], is_query: bool) -> np.ndarray:
        out = []
        for t in texts:
            seed = int(hashlib.sha256(t.encode()).hexdigest()[:8], 16)
            v = np.random.default_rng(seed).standard_normal(DIM).astype(np.float32)
            out.append(v / np.linalg.norm(v))
        return np.stack(out)


class Fault:
    # One of the two replicas lost half its points; the other is whole.
    # Qdrant still reports both as Active.
    REPLICA_LOST_HALF = "replica_lost_half"
    DOWN = "down"  # every replica of the shard key is unreachable
    SLOW = "slow"  # answers after the timeout
    SHORT = "short"  # answers with fewer hits than asked
    LOST_HALF = "lost_half"  # half the points are gone; answers look normal
    EMPTY = "empty"  # replica came back empty; answers look normal
    COUNT_FAIL = "count_fail"  # count requests fail, queries work


class FakeCluster:
    """Exact search over in-memory shards. Faults apply per shard key."""

    def __init__(
        self,
        n_points: int = 600,
        n_shards: int = 3,
        seed: int = 7,
        fingerprint: str = "sha256:" + "a" * 64,
        peers: list[str] | None = None,
    ):
        # With peers set, the fake reports each replica's own count, as each
        # Qdrant peer does from /collections/<name>/cluster.
        self.peers = list(peers or [])
        self.replica_rng = random.Random(seed)
        rng = np.random.default_rng(seed)
        v = rng.standard_normal((n_points, DIM)).astype(np.float32)
        self.vectors = v / np.linalg.norm(v, axis=1, keepdims=True)
        self.keys = [f"s{i}" for i in range(n_shards)]
        self.faults: dict[str, str] = {}
        self.calls = 0
        version = index_version("test", fingerprint)
        counts = {k: 0 for k in self.keys}
        for i in range(n_points):
            counts[shard_key_for(i, n_shards)] += 1
        self.manifest = IndexManifest(
            index_version=version,
            collection=collection_name(version),
            model_name="fake",
            model_fingerprint=fingerprint,
            dim=DIM,
            distance="Dot",
            shard_keys=self.keys,
            shard_counts=counts,
            replication_factor=2,
            hnsw_m=16,
            hnsw_ef_construct=64,
            search_ef=64,
        )

    def _ids(self, key: str, replica: int | None = None) -> np.ndarray:
        """Point ids held by a shard key. Each request is served by one of two
        replicas, chosen at random as Qdrant does."""
        n = len(self.keys)
        ids = np.arange(int(key[1:]), len(self.vectors), n)
        fault = self.faults.get(key)
        if replica is None:
            replica = self.replica_rng.randrange(2)
        if fault == Fault.REPLICA_LOST_HALF:
            return ids[: len(ids) // 2] if replica == 1 else ids
        if fault == Fault.LOST_HALF:
            ids = ids[: len(ids) // 2]
        elif fault == Fault.EMPTY:
            ids = ids[:0]
        return ids

    def exact(self, vector: np.ndarray, k: int) -> list[int]:
        s = self.vectors @ vector
        return [int(i) for i in np.argsort(-s, kind="stable")[:k]]

    async def query_shard(self, collection, shard_key, vector, k, ef, timeout_s):
        self.calls += 1
        if collection != self.manifest.collection:
            raise RuntimeError("no such collection")
        fault = self.faults.get(shard_key)
        if fault == Fault.DOWN:
            raise ConnectionError("shard down")
        if fault == Fault.SLOW:
            await asyncio.sleep(timeout_s)
            raise TimeoutError("timed out")
        ids = self._ids(shard_key)
        q = np.asarray(vector, dtype=np.float32)
        s = self.vectors[ids] @ q
        order = np.argsort(-s, kind="stable")[:k]
        pts = [{"id": int(ids[i]), "score": float(s[i]), "payload": {"arxiv_id": f"x{ids[i]}"}} for i in order]
        if fault == Fault.SHORT:
            pts = pts[: max(0, len(pts) - 3)]
        return pts

    async def count_shard(self, collection, shard_key, timeout_s):
        fault = self.faults.get(shard_key)
        if fault in (Fault.DOWN, Fault.COUNT_FAIL):
            raise ConnectionError("count failed")
        if fault == Fault.SLOW:
            raise TimeoutError("timed out")
        return len(self._ids(shard_key))

    async def replica_counts(self, collection, timeout_s):
        from plumbline.qdrant import Replica

        replicas = []
        for i, key in enumerate(self.keys):
            if self.faults.get(key) == Fault.DOWN:
                continue
            for r in range(2):
                peer = self.peers[(i + r) % len(self.peers)]
                replicas.append(Replica(peer, key, "Active", len(self._ids(key, replica=r))))
        return replicas, []

    async def get_manifest(self, version, timeout_s=5.0):
        if version == self.manifest.index_version:
            return IndexManifest.from_json(self.manifest.to_json())
        return None

    async def close(self):
        return None
