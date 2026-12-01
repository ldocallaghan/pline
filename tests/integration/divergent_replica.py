"""Damaged replica on real Qdrant: the two replicas of a shard key differ.

    .venv/bin/python -m tests.integration.divergent_replica [--qdrant-image IMAGE]

Needs Docker. Steps:

1. Start three Qdrant peers in containers, with storage on host directories.
2. Create a collection with the repository's client code: six shard keys of
   1,000 points, two replicas each, and register its manifest.
3. Stop one peer that holds a replica of shard key s2, delete one segment
   directory and empty the write-ahead log of that replica, and start it again.
   Qdrant then reports both replicas as Active with different point counts.
4. Run the API's search code against each peer in turn and score 2,000
   answers against exact nearest neighbours.

Passes when no answer marked complete misses the per-query recall threshold.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time

import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)

from plumbline.api import Settings, State  # noqa: E402
from plumbline.index import IndexManifest, collection_name, index_version  # noqa: E402
from plumbline.qdrant import AsyncQdrant, SyncQdrant  # noqa: E402
from plumbline.recall import ProbeQuery, recall_at_k  # noqa: E402
from tests.fakes import FakeEmbedder  # noqa: E402

FP = "sha256:" + "d" * 64
N_SHARDS = 6
PER_SHARD = 1000
DIM = 16
QUERIES = 2000
THRESHOLD = 0.8
NET = "plumbline-divtest"


def sh(*args: str, check: bool = True) -> str:
    res = subprocess.run(args, capture_output=True, text=True)
    if check and res.returncode != 0:
        raise RuntimeError(f"{' '.join(args)}: {res.stderr.strip()[:400]}")
    return res.stdout.strip()


def ip_of(name: str) -> str:
    template = '{{(index .NetworkSettings.Networks "' + NET + '").IPAddress}}'
    return sh("docker", "inspect", "-f", template, name)


def wait_ready(url: str, timeout: float = 90) -> None:
    import urllib.request

    start = time.time()
    while time.time() - start < timeout:
        try:
            with urllib.request.urlopen(url + "/readyz", timeout=2) as r:
                if r.status == 200:
                    return
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1)
    raise TimeoutError(url)


def start_peer(i: int, image: str, base: str) -> None:
    store = os.path.join(base, f"q{i}")
    os.makedirs(store, exist_ok=True)
    os.chmod(store, 0o777)
    args = ["./entrypoint.sh", "--uri", f"http://q{i}:6335"]
    if i > 0:
        args = ["./entrypoint.sh", "--bootstrap", "http://q0:6335", "--uri", f"http://q{i}:6335"]
    sh(
        "docker",
        "run",
        "-d",
        "--name",
        f"q{i}",
        "--hostname",
        f"q{i}",
        "--network",
        NET,
        "-e",
        "QDRANT__CLUSTER__ENABLED=true",
        "-e",
        "QDRANT__TELEMETRY_DISABLED=true",
        "-v",
        f"{store}:/qdrant/storage",
        image,
        *args,
    )


def remove_in_storage(image: str, peer: str, store: str, paths: list[str]) -> None:
    """Delete paths under a stopped peer's storage directory.

    Qdrant writes its storage as the image's user, which the user running
    this test need not be, so the deletion runs in a container of the same
    image with the peer's storage mounted."""
    inside = ["/qdrant/storage/" + os.path.relpath(p, store) for p in paths]
    sh("docker", "run", "--rm", "--volumes-from", peer, "--entrypoint", "rm", image, "-rf", "--", *inside)


def cleanup() -> None:
    for i in range(3):
        sh("docker", "rm", "-f", f"q{i}", check=False)
    sh("docker", "network", "rm", NET, check=False)


async def run_api(manifest: IndexManifest, entry: str, peers: list[str], vectors: np.ndarray, seed: int) -> dict:
    emb = FakeEmbedder(FP)
    settings = Settings(
        index_version=manifest.index_version,
        qdrant_url=entry,
        qdrant_peers=peers,
        verify_interval_s=1,
        verify_max_age_s=10,
        shard_timeout_s=2,
        max_concurrency=8,
        max_queue=8,
        max_wait_s=5,
    )
    client = AsyncQdrant(entry, peers=peers)
    state = State(settings, emb, client)
    await state.load_manifest()
    await asyncio.sleep(3)
    rng = random.Random(seed)
    out = {"complete": 0, "refused": 0, "degraded": 0, "below": 0, "worst": 1.0}
    for _ in range(QUERIES):
        text = f"q{rng.randrange(10**9)}"
        v = emb.embed([text], True)[0]
        s = vectors @ v
        order = sorted(range(len(s)), key=lambda i: (-s[i], i))[:15]
        gt = ProbeQuery("q", text, order, [float(s[i]) for i in order])
        outcome = await state.searcher.search(v.tolist(), 10)
        if not outcome.complete:
            out["refused"] += 1
            continue
        out["complete"] += 1
        r = recall_at_k([h.point_id for h in outcome.hits], gt, 10)
        out["worst"] = min(out["worst"], r)
        # Shards this small are searched exactly, so any missing neighbour
        # means lost points.
        if r < 1.0:
            out["missing_a_neighbour"] = out.get("missing_a_neighbour", 0) + 1
            if r < THRESHOLD:
                out["below"] += 1
    for t in state.tasks:
        t.cancel()
    await client.close()
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--qdrant-image", default="docker.io/qdrant/qdrant:v1.20.2-unprivileged")
    ap.add_argument("--keep", action="store_true")
    ap.add_argument(
        "--no-replica-check", action="store_true", help="run the API without peer addresses, as before the fix"
    )
    ap.add_argument("--no-repair", action="store_true", help="leave the damaged replica in place (with --keep)")
    ap.add_argument(
        "--consistency-check", action="store_true", help="also query s2 with each Qdrant read consistency setting"
    )
    args = ap.parse_args()
    base = tempfile.mkdtemp(prefix="divtest-")
    cleanup()
    sh("docker", "network", "create", NET)
    try:
        start_peer(0, args.qdrant_image, base)
        time.sleep(3)
        for i in (1, 2):
            start_peer(i, args.qdrant_image, base)
        urls = {f"q{i}": f"http://{ip_of(f'q{i}')}:6333" for i in range(3)}
        for u in urls.values():
            wait_ready(u)
        time.sleep(3)

        rng = np.random.default_rng(3)
        n = N_SHARDS * PER_SHARD
        vectors = rng.standard_normal((n, DIM)).astype(np.float32)
        vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
        version = index_version("divtest", FP)
        keys = [f"s{i}" for i in range(N_SHARDS)]
        m = IndexManifest(
            index_version=version,
            collection=collection_name(version),
            model_name="fake",
            model_fingerprint=FP,
            dim=DIM,
            distance="Dot",
            shard_keys=keys,
            shard_counts={k: PER_SHARD for k in keys},
            replication_factor=2,
            hnsw_m=16,
            hnsw_ef_construct=64,
            search_ef=64,
        )
        q = SyncQdrant(urls["q0"])
        q.ensure_registry(replication_factor=3)
        q.create_collection(m)

        # Each shard key is written in two halves. Indexing stays off, so
        # Qdrant keeps them in two appendable segments, and losing one segment
        # loses about half of a replica.
        def write(half: int) -> None:
            for i, key in enumerate(keys):
                ids = list(range(i, n, N_SHARDS))
                ids = ids[: len(ids) // 2] if half == 0 else ids[len(ids) // 2 :]
                q.upsert(m.collection, key, ids, vectors[ids], [{"arxiv_id": str(x)} for x in ids])

        write(0)
        write(1)
        time.sleep(3)
        q.wait_green(m.collection, timeout_s=300)
        q.put_manifest(m, {"queries": []}, status="ready")

        # Find the peers holding s2 and the one that does not.
        holders = {}
        for name, u in urls.items():
            info = SyncQdrant(u).cluster_info(m.collection)
            for s in info.get("local_shards", []):
                if s.get("shard_key") == "s2":
                    holders[name] = s["shard_id"]
        damaged = sorted(holders)[0]
        clean_entry = next(nm for nm in urls if nm not in holders)
        shard_dir = os.path.join(base, damaged, "collections", m.collection, str(holders[damaged]))
        sh("docker", "stop", damaged)
        segs = sorted(os.listdir(os.path.join(shard_dir, "segments")))

        def size(d: str) -> int:
            # Blocks in use: segment files are preallocated and sparse.
            return sum(os.stat(os.path.join(r, f)).st_blocks for r, _, fs in os.walk(d) for f in fs)

        by_size = sorted(segs, key=lambda d: size(os.path.join(shard_dir, "segments", d)))
        print(
            "segments of the damaged replica:", [(d[:8], size(os.path.join(shard_dir, "segments", d))) for d in by_size]
        )
        # Remove the largest segment, so the replica loses part of its points.
        # Empty the write-ahead log, so the lost segment cannot be replayed.
        # Qdrant needs the directory itself to start.
        wal = os.path.join(shard_dir, "wal")
        doomed = [os.path.join(shard_dir, "segments", by_size[-1])] + [os.path.join(wal, f) for f in os.listdir(wal)]
        remove_in_storage(args.qdrant_image, damaged, os.path.join(base, damaged), doomed)
        sh("docker", "start", damaged)
        urls[damaged] = f"http://{ip_of(damaged)}:6333"
        wait_ready(urls[damaged])
        time.sleep(5)

        for name, u in urls.items():
            info = SyncQdrant(u).cluster_info(m.collection)
            local = [
                (s["shard_key"], s.get("points_count"), s["state"])
                for s in info.get("local_shards", [])
                if s.get("shard_key") == "s2"
            ]
            print(f"peer {name}: s2 local replicas {local}")

        if args.consistency_check:
            # Does Qdrant's read consistency hide the short replica? Query s2
            # directly through the peer without an s2 replica and compare the
            # top 10 with the exact top 10 of the whole shard.
            s2 = np.arange(2, n, N_SHARDS)
            entry_q = SyncQdrant(urls[clean_entry])
            for cons in (None, "majority", "all"):
                crng = np.random.default_rng(5)
                wrong = 0
                for _ in range(200):
                    v = crng.standard_normal(DIM).astype(np.float32)
                    v /= np.linalg.norm(v)
                    exact = set(s2[np.argsort(-(vectors[s2] @ v))[:10]].tolist())
                    body = {"query": v.tolist(), "limit": 10, "shard_key": "s2"}
                    if cons:
                        body["consistency"] = cons
                    got = {
                        p["id"]
                        for p in entry_q._http.post(f"/collections/{m.collection}/points/query", json=body).json()[
                            "result"
                        ]["points"]
                    }
                    wrong += got != exact
                print(f"read consistency {cons or 'default'}: {wrong} of 200 searches of s2 returned a wrong top 10")

        peers = [] if args.no_replica_check else list(urls.values())
        failed = False
        for label, entry in (
            ("peer without an s2 replica", clean_entry),
            ("damaged peer", damaged),
            ("other holder", sorted(holders)[1]),
        ):
            res = asyncio.run(run_api(m, urls[entry], peers, vectors, seed=7))
            print(f"through the {label} ({entry}): {res}")
            if res["below"] or res.get("missing_a_neighbour"):
                failed = True
        if args.no_repair:
            print("FAILED: partial answers were marked complete" if failed else "PASSED")
            return 1 if failed else 0
        # Repair as RUNBOOK.md describes: drop the damaged replica and copy
        # the healthy one to the same peer, then check answers are complete.
        healthy = sorted(holders)[1] if sorted(holders)[0] == damaged else sorted(holders)[0]
        dmg_info = SyncQdrant(urls[damaged]).cluster_info(m.collection)
        ok_info = SyncQdrant(urls[healthy]).cluster_info(m.collection)
        shard_id = holders[damaged]
        t0 = time.time()
        q2 = SyncQdrant(urls[healthy])
        q2._http.post(
            f"/collections/{m.collection}/cluster",
            json={"drop_replica": {"shard_id": shard_id, "peer_id": dmg_info["peer_id"]}},
        )
        time.sleep(2)
        q2._http.post(
            f"/collections/{m.collection}/cluster",
            json={
                "replicate_shard": {
                    "shard_id": shard_id,
                    "from_peer_id": ok_info["peer_id"],
                    "to_peer_id": dmg_info["peer_id"],
                }
            },
        )
        for _ in range(120):
            info = SyncQdrant(urls[damaged]).cluster_info(m.collection)
            local = [x for x in info.get("local_shards", []) if x.get("shard_key") == "s2"]
            if local and local[0]["state"] == "Active" and local[0].get("points_count") == PER_SHARD:
                break
            time.sleep(1)
        print(f"replica repaired in {time.time() - t0:.0f} s: {local}")
        res = asyncio.run(run_api(m, urls[clean_entry], peers, vectors, seed=8))
        print(f"after the repair, through {clean_entry}: {res}")
        if peers and (res["complete"] != QUERIES or res.get("missing_a_neighbour")):
            failed = True
        print("FAILED: partial answers were marked complete" if failed else "PASSED")
        return 1 if failed else 0
    finally:
        if not args.keep:
            cleanup()
            shutil.rmtree(base, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
