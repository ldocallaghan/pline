"""Property-style test over random fault sequences.

For many seeded random sequences of faults applied to an in-memory cluster,
every response with status 200 must either meet the per-query recall
threshold against exact ground truth, or be marked degraded.

The cluster-level version of this test runs against the local Kubernetes
cluster with real faults: see drills/property.py.
"""

import random
import time

from fastapi.testclient import TestClient

from plumbline.api import Settings, create_app
from plumbline.recall import ProbeQuery, recall_at_k
from tests.fakes import FakeCluster, FakeEmbedder, Fault

FP = "sha256:" + "a" * 64
FAULTS = [Fault.DOWN, Fault.SLOW, Fault.SHORT, Fault.LOST_HALF, Fault.EMPTY, Fault.COUNT_FAIL, Fault.REPLICA_LOST_HALF]
FAULT_P = 0.2
SEQUENCES = 25
STEPS = 6
QUERIES_PER_STEP = 8
THRESHOLD = 0.8


def exact_probe(cluster: FakeCluster, emb: FakeEmbedder, text: str) -> ProbeQuery:
    v = emb.embed([text], True)[0]
    s = cluster.vectors @ v
    order = list(map(int, sorted(range(len(s)), key=lambda i: (-s[i], i))[:15]))
    return ProbeQuery("q", text, order, [float(s[i]) for i in order])


def test_every_200_meets_recall_or_is_degraded():
    emb = FakeEmbedder(FP)
    checked = complete = degraded = refused = 0
    for seq in range(SEQUENCES):
        rng = random.Random(seq)
        cluster = FakeCluster(seed=seq, peers=["http://q0:6333", "http://q1:6333", "http://q2:6333"])
        settings = Settings(
            index_version=cluster.manifest.index_version,
            # The background verifier runs once at start and then rarely, so
            # faults must be caught on the request path.
            verify_interval_s=30,
            verify_max_age_s=60,
            replica_check_interval_s=0.02,
            shard_timeout_s=0.03,
            max_concurrency=4,
            max_queue=8,
            max_wait_s=1,
        )
        with TestClient(create_app(settings, embedder=emb, client=cluster)) as c:
            deadline = time.time() + 5
            while c.get("/readyz").status_code != 200 and time.time() < deadline:
                time.sleep(0.01)
            for _ in range(STEPS):
                cluster.faults = {k: rng.choice(FAULTS) for k in cluster.keys if rng.random() < FAULT_P}
                # Half the time, query before the background count check can
                # have seen the fault: the per-request count must catch it.
                # A short replica with a whole twin is invisible to any count
                # through the Service; only the per-replica check sees it, so
                # the property is asserted once that check has run.
                if rng.random() < 0.5 or Fault.REPLICA_LOST_HALF in cluster.faults.values():
                    time.sleep(0.1)
                for _ in range(QUERIES_PER_STEP):
                    text = f"query {rng.randrange(10**9)}"
                    r = c.post("/v1/search", json={"q": text, "k": 10, "allow_degraded": rng.random() < 0.5})
                    if r.status_code != 200:
                        assert r.status_code in (429, 503)
                        refused += 1
                        continue
                    body = r.json()
                    rec = recall_at_k([h["id"] for h in body["hits"]], exact_probe(cluster, emb, text), 10)
                    checked += 1
                    if body["result"] == "complete":
                        complete += 1
                        assert rec >= THRESHOLD, (seq, cluster.faults, rec)
                    else:
                        assert body["result"] == "degraded"
                        assert body["missing_shards"]
                        degraded += 1
    assert complete > 50 and degraded > 50 and refused > 20, (complete, degraded, refused)
