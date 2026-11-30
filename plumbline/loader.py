"""Load an artefact into Qdrant and check it against the probe set.

Used by the index build (load a new index), by restore (load a backup into
the live cluster) and by restore verification (load the latest backup into a
scratch Qdrant). An index is registered only after its exact counts and its
probe recall have been checked.
"""

from __future__ import annotations

import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import numpy as np

from plumbline.index import ArtefactStore, IndexManifest, npy_load, read_manifest, read_shard
from plumbline.qdrant import SyncQdrant
from plumbline.recall import load_probe, recall_at_k, summarise
from plumbline.search import Hit, merge

log = logging.getLogger("plumbline.loader")

UPSERT_BATCH = 256


@dataclass
class LoadReport:
    collection: str
    points: int
    upload_s: float
    index_s: float
    recall: dict
    total_s: float

    def to_json(self) -> dict:
        return self.__dict__.copy()


def probe_recall(
    q: SyncQdrant, manifest: IndexManifest, collection: str, store: ArtefactStore, k: int, per_query_threshold: float
) -> dict:
    probe = json.loads(store.get("probe.json"))
    queries = load_probe(probe)
    vectors = npy_load(store.get("probe-vectors.npy"))
    if len(vectors) != len(queries):
        raise ValueError("probe vectors and queries differ in length")

    def run(i: int) -> float:
        per_shard = []
        for key in manifest.shard_keys:
            pts = q.query(collection, key, vectors[i].tolist(), k, manifest.search_ef)
            per_shard.append([Hit(int(p["id"]), float(p["score"]), {}) for p in pts])
        merged = merge(per_shard, k)
        return recall_at_k([h.point_id for h in merged], queries[i], k)

    with ThreadPoolExecutor(max_workers=8) as pool:
        values = list(pool.map(run, range(len(queries))))
    return summarise(values, per_query_threshold).to_json()


def check_replicas(
    q: SyncQdrant, manifest: IndexManifest, collection: str, peers: list[str], replication_factor: int
) -> None:
    """Every shard key must have `replication_factor` Active replicas, each
    holding exactly the manifest's number of points. A count through the
    Service reads one replica only, so it cannot see a short twin."""
    if not peers:
        return
    by_key: dict[str, list[int | None]] = {k: [] for k in manifest.shard_keys}
    for r in q.replica_counts(collection, peers):
        if r.shard_key in by_key and r.state == "Active":
            by_key[r.shard_key].append(r.points_count)
    for key, counts in by_key.items():
        expected = manifest.shard_counts[key]
        if len(counts) != replication_factor or any(c != expected for c in counts):
            raise RuntimeError(f"shard {key}: replica counts {counts}, expected {replication_factor} of {expected}")


def load_artefact(
    q: SyncQdrant,
    store: ArtefactStore,
    collection: str | None = None,
    replication_factor: int | None = None,
    per_query_threshold: float = 0.8,
    drop_existing: bool = False,
    peers: list[str] | None = None,
) -> tuple[IndexManifest, LoadReport]:
    t0 = time.monotonic()
    manifest, checksums = read_manifest(store)
    target = collection or manifest.collection
    if q.collection_exists(target):
        if not drop_existing:
            raise RuntimeError(f"collection {target} already exists")
        q.delete_collection(target)
    target_manifest = IndexManifest.from_json(manifest.to_json())
    target_manifest.collection = target
    q.create_collection(target_manifest, replication_factor=replication_factor)

    for key in manifest.shard_keys:
        vectors, rows = read_shard(store, key, checksums)
        if len(rows) != manifest.shard_counts[key]:
            raise ValueError(f"shard {key} has {len(rows)} rows, manifest says {manifest.shard_counts[key]}")
        for i in range(0, len(rows), UPSERT_BATCH):
            chunk = rows[i : i + UPSERT_BATCH]
            ids = [int(r["id"]) for r in chunk]
            payloads = [{k: v for k, v in r.items() if k != "id"} for r in chunk]
            q.upsert(target, key, ids, np.asarray(vectors[i : i + UPSERT_BATCH]), payloads)
        log.info("shard %s: %d points uploaded", key, len(rows))
    upload_s = time.monotonic() - t0

    q.enable_indexing(target)
    # Give the optimiser a moment to pick up the change before polling.
    time.sleep(3)
    index_s = q.wait_green(target)

    for key in manifest.shard_keys:
        n = q.count(target, key)
        if n != manifest.shard_counts[key]:
            raise RuntimeError(f"shard {key}: count {n} != {manifest.shard_counts[key]}")
    check_replicas(q, manifest, target, peers or [], replication_factor or manifest.replication_factor)

    k = int(manifest.probe.get("k", 10))
    recall = probe_recall(q, manifest, target, store, k, per_query_threshold)
    report = LoadReport(
        collection=target,
        points=manifest.total_points,
        upload_s=round(upload_s, 1),
        index_s=round(index_s, 1),
        recall=recall,
        total_s=round(time.monotonic() - t0, 1),
    )
    return manifest, report
