"""In-memory stand-ins for the sync Qdrant client and S3, and a small
artefact builder, for tests of the load, backup and restore jobs."""

from __future__ import annotations

import io
import json
import os

import numpy as np

from plumbline.index import (
    ArtefactStore,
    IndexManifest,
    collection_name,
    index_version,
    npy_bytes,
    write_manifest,
    write_shard,
)
from plumbline.qdrant import Replica

FP = "sha256:" + "e" * 64
DIM = 8
N_SHARDS = 3


def build_artefact(root: str, n: int = 90, queries: int = 12, seed: int = 4) -> tuple[IndexManifest, np.ndarray]:
    rng = np.random.default_rng(seed)
    vectors = rng.standard_normal((n, DIM)).astype(np.float32)
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    version = index_version("t1", FP)
    store = ArtefactStore(os.path.join(root, version))
    keys = [f"s{i}" for i in range(N_SHARDS)]
    checksums: dict[str, str] = {}
    counts = {}
    for i, key in enumerate(keys):
        ids = np.arange(i, n, N_SHARDS)
        rows = [{"id": int(j), "arxiv_id": f"x{j}", "title": f"t{j}", "abstract": "", "categories": ""} for j in ids]
        checksums.update(write_shard(store, key, vectors[ids], rows))
        counts[key] = len(ids)
    qv = rng.standard_normal((queries, DIM)).astype(np.float32)
    qv /= np.linalg.norm(qv, axis=1, keepdims=True)
    probe = {"index_version": version, "k": 10, "extra": 5, "queries": []}
    for i, v in enumerate(qv):
        s = vectors @ v
        order = sorted(range(n), key=lambda j: (-s[j], j))[:15]
        probe["queries"].append(
            {"qid": f"p{i}", "text": f"q{i}", "gt_ids": order, "gt_scores": [float(s[j]) for j in order]}
        )
    checksums["probe.json"] = store.put("probe.json", json.dumps(probe).encode())
    checksums["probe-vectors.npy"] = store.put("probe-vectors.npy", npy_bytes(qv))
    m = IndexManifest(
        index_version=version,
        collection=collection_name(version),
        model_name="fake",
        model_fingerprint=FP,
        dim=DIM,
        distance="Dot",
        shard_keys=keys,
        shard_counts=counts,
        replication_factor=2,
        hnsw_m=16,
        hnsw_ef_construct=64,
        search_ef=64,
        probe={"k": 10},
    )
    write_manifest(store, m, checksums)
    return m, vectors


class FakeSyncQdrant:
    """Exact search over in-memory collections with two replicas per shard
    key. Faults: drop_on_upsert loses points on write to every replica;
    short_replica makes the second replica of a shard key hold half its
    points; wrong_search returns the worst matches; scroll_short drops the
    last page of a scroll."""

    def __init__(self, url: str = "", api_key: str | None = None, timeout_s: float = 60.0):
        self.cols: dict[str, dict] = {}
        self.registry: dict[str, dict] = {}
        self.drop_on_upsert = False
        self.short_replica: str | None = None
        self.wrong_search = False
        self.scroll_short = False

    # collections
    def collection_exists(self, name: str) -> bool:
        return name in self.cols

    def delete_collection(self, name: str) -> None:
        self.cols.pop(name, None)

    def create_collection(self, m: IndexManifest, replication_factor: int | None = None) -> None:
        self.cols[m.collection] = {
            "rf": replication_factor or m.replication_factor,
            "shards": {k: {} for k in m.shard_keys},
        }

    def enable_indexing(self, collection: str) -> None:
        return None

    def wait_green(self, collection: str, timeout_s: float = 0) -> float:
        return 0.0

    def upsert(self, collection, shard_key, ids, vectors, payloads) -> None:
        shard = self.cols[collection]["shards"][shard_key]
        for i, v, p in zip(ids, vectors, payloads, strict=True):
            if self.drop_on_upsert and int(i) % 7 == 0:
                continue
            shard[int(i)] = (np.asarray(v, dtype=np.float32), p)

    def count(self, collection: str, shard_key: str) -> int:
        return len(self.cols[collection]["shards"][shard_key])

    def query(self, collection, shard_key, vector, k, ef):
        shard = self.cols[collection]["shards"][shard_key]
        q = np.asarray(vector, dtype=np.float32)
        scored = sorted(((float(v @ q), i) for i, (v, _) in shard.items()), reverse=not self.wrong_search)
        return [{"id": i, "score": s} for s, i in scored[:k]]

    def replica_counts(self, collection: str, peers: list[str]) -> list[Replica]:
        out = []
        col = self.cols[collection]
        for key, shard in col["shards"].items():
            for r in range(col["rf"]):
                n = len(shard)
                if r == 1 and key == self.short_replica:
                    n //= 2
                out.append(Replica(peers[r % len(peers)], key, "Active", n))
        return out

    def scroll(self, collection: str, shard_key: str, batch: int = 2000):
        items = sorted(self.cols[collection]["shards"][shard_key].items())
        pages = [items[i : i + 10] for i in range(0, len(items), 10)]
        if self.scroll_short:
            pages = pages[:-1]
        for page in pages:
            yield [{"id": i, "vector": v.tolist(), "payload": p} for i, (v, p) in page]

    # registry
    def ensure_registry(self, replication_factor: int) -> None:
        return None

    def put_manifest(self, manifest: IndexManifest, probe: dict, status: str) -> None:
        self.registry[manifest.index_version] = {"manifest": manifest.to_json(), "probe": probe, "status": status}

    def get_registry_entry(self, version: str) -> dict | None:
        return self.registry.get(version)


class FakeS3:
    def __init__(self):
        self.objects: dict[tuple[str, str], bytes] = {}
        self.fail = False

    def put_object(self, Bucket, Key, Body):  # noqa: N803
        if self.fail:
            raise ConnectionError("store unreachable")
        self.objects[(Bucket, Key)] = Body if isinstance(Body, bytes) else Body.encode()

    def get_object(self, Bucket, Key):  # noqa: N803
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)])}

    def head_object(self, Bucket, Key):  # noqa: N803
        if (Bucket, Key) not in self.objects:
            raise KeyError(Key)
