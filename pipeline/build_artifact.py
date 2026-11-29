"""Turn embedded passages into an index artefact with an exact probe set.

Steps:
1. Read the passage vectors and rows written by embed_corpus.py.
2. Embed the first N held-out titles as queries with the same model.
3. Compute exact nearest neighbours for each probe query by brute force.
4. Split the passages over shard keys and write the artefact.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from plumbline.embedder import Embedder  # noqa: E402
from plumbline.index import (  # noqa: E402
    ArtefactStore,
    IndexManifest,
    collection_name,
    index_version,
    npy_bytes,
    shard_key_for,
    write_manifest,
    write_shard,
)

K = 10
EXTRA = 5


def exact_topk(corpus: np.ndarray, queries: np.ndarray, n: int, chunk: int = 50_000):
    best_s = np.full((len(queries), 0), -np.inf, dtype=np.float32)
    best_i = np.zeros((len(queries), 0), dtype=np.int64)
    for start in range(0, len(corpus), chunk):
        s = queries @ corpus[start : start + chunk].T
        idx = np.argpartition(-s, min(n, s.shape[1] - 1), axis=1)[:, :n]
        cand_s = np.take_along_axis(s, idx, axis=1)
        best_s = np.concatenate([best_s, cand_s], axis=1)
        best_i = np.concatenate([best_i, idx + start], axis=1)
        top = np.argsort(-best_s, axis=1, kind="stable")[:, :n]
        best_s = np.take_along_axis(best_s, top, axis=1)
        best_i = np.take_along_axis(best_i, top, axis=1)
    return best_i, best_s


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--emb", required=True, help="output directory of embed_corpus.py")
    ap.add_argument("--model", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--build-id", required=True)
    ap.add_argument("--probe-size", type=int, default=500)
    ap.add_argument("--shards", type=int, default=6)
    ap.add_argument("--replication-factor", type=int, default=2)
    ap.add_argument("--hnsw-m", type=int, default=32)
    ap.add_argument("--hnsw-ef-construct", type=int, default=256)
    ap.add_argument("--search-ef", type=int, default=int(os.environ.get("SEARCH_EF", "256")))
    ap.add_argument("--limit", type=int, default=0, help="use only the first N passages")
    args = ap.parse_args()

    emb = Embedder(args.model, threads=4)
    with open(os.path.join(args.emb, "checkpoint.json")) as fh:
        ck = json.load(fh)
    if ck["fingerprint"] != emb.fingerprint:
        print("embeddings were made with another model", file=sys.stderr)
        return 1
    n = ck["rows"] if not args.limit else min(args.limit, ck["rows"])
    vectors = np.fromfile(os.path.join(args.emb, "vectors.f32"), dtype=np.float32, count=n * emb.dim).reshape(
        n, emb.dim
    )
    rows = []
    with open(os.path.join(args.emb, "rows.jsonl")) as fh:
        for _, line in zip(range(n), fh, strict=False):
            rows.append(json.loads(line))
    holdout = []
    with open(os.path.join(args.emb, "holdout.jsonl")) as fh:
        for line in fh:
            holdout.append(json.loads(line))
    if len(holdout) < args.probe_size:
        print(f"only {len(holdout)} held-out records", file=sys.stderr)
        return 1
    holdout = holdout[: args.probe_size]

    qtexts = [r["title"] for r in holdout]
    qvecs = np.concatenate([emb.embed(qtexts[i : i + 32], is_query=True) for i in range(0, len(qtexts), 32)])
    gt_i, gt_s = exact_topk(vectors, qvecs, K + EXTRA)

    version = index_version(args.build_id, emb.fingerprint)
    store = ArtefactStore(os.path.join(args.out, version))
    probe = {
        "index_version": version,
        "k": K,
        "extra": EXTRA,
        "queries": [
            {
                "qid": f"p{i:04d}",
                "text": qtexts[i],
                "source_arxiv_id": holdout[i]["id"],
                "gt_ids": [int(x) for x in gt_i[i]],
                "gt_scores": [round(float(x), 7) for x in gt_s[i]],
            }
            for i in range(len(qtexts))
        ],
    }
    checksums = {
        "probe.json": store.put("probe.json", json.dumps(probe, ensure_ascii=False, indent=1).encode()),
        "probe-vectors.npy": store.put("probe-vectors.npy", npy_bytes(qvecs.astype(np.float32))),
    }

    keys = [f"s{i}" for i in range(args.shards)]
    counts = {}
    for key_index, key in enumerate(keys):
        ids = np.arange(key_index, n, args.shards)
        assert all(shard_key_for(int(i), args.shards) == key for i in ids[:3])
        shard_rows = [
            {
                "id": int(i),
                "arxiv_id": rows[i]["id"],
                "title": rows[i]["title"],
                "abstract": rows[i]["abstract"],
                "categories": rows[i]["categories"],
            }
            for i in ids
        ]
        checksums.update(write_shard(store, key, vectors[ids], shard_rows))
        counts[key] = len(ids)

    corpus_hash = hashlib.sha256("".join(r["id"] + "\n" for r in rows).encode()).hexdigest()
    manifest = IndexManifest(
        index_version=version,
        collection=collection_name(version),
        model_name=emb.name,
        model_fingerprint=emb.fingerprint,
        dim=emb.dim,
        distance="Dot",
        shard_keys=keys,
        shard_counts=counts,
        replication_factor=args.replication_factor,
        hnsw_m=args.hnsw_m,
        hnsw_ef_construct=args.hnsw_ef_construct,
        search_ef=args.search_ef,
        corpus={
            "source": "arXiv metadata via OAI-PMH, set cs",
            "licence": "CC0-1.0",
            "passages": n,
            "id_list_sha256": corpus_hash,
        },
        probe={"queries": len(qtexts), "k": K, "extra": EXTRA, "query_source": "titles of held-out records"},
        built_at=dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    manifest.validate()
    write_manifest(store, manifest, checksums)
    print(json.dumps({"index_version": version, "passages": n, "out": store.root}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
