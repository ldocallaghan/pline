"""The index load, restore and backup jobs, and the checks they make before
they register, accept or record anything."""

import json
import os

import pytest

from plumbline import jobs
from plumbline.checker import Settings as CheckerSettings
from plumbline.checker import run_gate
from plumbline.index import ArtefactStore
from plumbline.loader import check_replicas, load_artefact
from plumbline.recall import ProbeQuery, recall_at_k
from tests.jobfakes import FakeS3, FakeSyncQdrant, build_artefact

PEERS = ["http://q0:6333", "http://q1:6333", "http://q2:6333"]


@pytest.fixture
def artefact(tmp_path):
    m, vectors = build_artefact(str(tmp_path))
    return tmp_path, m


def store_of(root, m):
    return ArtefactStore(os.path.join(str(root), m.index_version))


# ------------------------------------------------------------- loader


def test_load_registers_counts_and_recall(artefact):
    root, m = artefact
    q = FakeSyncQdrant()
    manifest, report = load_artefact(q, store_of(root, m), peers=PEERS)
    assert report.points == 90
    assert report.recall["mean"] == 1.0 and report.recall["below_threshold"] == 0


def test_load_refuses_when_points_are_lost_on_write(artefact):
    root, m = artefact
    q = FakeSyncQdrant()
    q.drop_on_upsert = True
    # The count check on its own, with no peers for the replica check.
    with pytest.raises(RuntimeError, match=r"count \d+ != "):
        load_artefact(q, store_of(root, m), peers=None)
    with pytest.raises(RuntimeError, match="count"):
        load_artefact(q, store_of(root, m), peers=PEERS, drop_existing=True)


def test_load_refuses_a_corrupted_artefact(artefact):
    root, m = artefact
    path = os.path.join(str(root), m.index_version, "shard-s1.jsonl.gz")
    with open(path, "ab") as fh:
        fh.write(b"x")
    with pytest.raises(ValueError, match="checksum"):
        load_artefact(FakeSyncQdrant(), store_of(root, m), peers=PEERS)


def test_load_refuses_a_short_replica(artefact):
    root, m = artefact
    q = FakeSyncQdrant()
    q.short_replica = "s2"
    with pytest.raises(RuntimeError, match="replica counts"):
        load_artefact(q, store_of(root, m), peers=PEERS)


def test_check_replicas_needs_every_replica(artefact):
    root, m = artefact
    q = FakeSyncQdrant()
    load_artefact(q, store_of(root, m), peers=PEERS)
    q.cols[m.collection]["rf"] = 1
    with pytest.raises(RuntimeError, match="expected 2"):
        check_replicas(q, m, m.collection, PEERS, 2)


# ------------------------------------------------------------- jobs


@pytest.fixture
def env(monkeypatch):
    q = FakeSyncQdrant()
    s3 = FakeS3()
    monkeypatch.setattr(jobs, "SyncQdrant", lambda *a, **k: q)
    monkeypatch.setattr(jobs, "s3_client", lambda: s3)
    pushed: list[dict] = []
    monkeypatch.setattr(jobs, "push", lambda job, values: pushed.append(values))
    monkeypatch.setenv("PLUMBLINE_QDRANT_URL", "http://qdrant:6333")
    monkeypatch.setenv("PLUMBLINE_QDRANT_PEERS", ",".join(PEERS))
    monkeypatch.setenv("PLUMBLINE_ARTEFACT_BUCKET", "art")
    monkeypatch.setenv("PLUMBLINE_BACKUP_BUCKET", "bak")
    return q, s3, pushed


def test_load_index_marks_ready_only_when_recall_passes(artefact, env):
    root, m = artefact
    q, _, _ = env
    assert jobs.main(["load-index", "--version", m.index_version, "--dir", str(root)]) == 0
    assert q.registry[m.index_version]["status"] == "ready"


def test_load_index_marks_failed_when_recall_is_low(artefact, env):
    root, m = artefact
    q, _, _ = env
    q.wrong_search = True
    assert jobs.main(["load-index", "--version", m.index_version, "--dir", str(root)]) == 2
    assert q.registry[m.index_version]["status"] == "failed"


def put_backup(s3, root, m):
    """Copy an artefact into the fake backup bucket as the latest backup."""
    prefix = f"{m.index_version}/20261130T000000Z"
    d = os.path.join(str(root), m.index_version)
    for name in os.listdir(d):
        with open(os.path.join(d, name), "rb") as fh:
            s3.put_object(Bucket="bak", Key=f"{prefix}/{name}", Body=fh.read())
    s3.put_object(
        Bucket="bak",
        Key="latest.json",
        Body=json.dumps({"prefix": prefix, "index_version": m.index_version, "finished_at": "2026-11-30T00:00:00Z"}),
    )


def test_restore_registers_a_good_backup(artefact, env):
    root, m = artefact
    q, s3, _ = env
    put_backup(s3, root, m)
    assert jobs.main(["restore"]) == 0
    assert q.registry[m.index_version]["status"] == "ready"


def test_restore_does_not_register_a_backup_that_fails_the_probe_set(artefact, env):
    root, m = artefact
    q, s3, _ = env
    put_backup(s3, root, m)
    q.wrong_search = True
    assert jobs.main(["restore"]) == 2
    assert m.index_version not in q.registry


def loaded(q, s3, root, m, monkeypatch):
    load_artefact(q, store_of(root, m), peers=PEERS)
    q.put_manifest(m, {"queries": []}, status="ready")
    d = os.path.join(str(root), m.index_version)
    with open(os.path.join(d, "probe-vectors.npy"), "rb") as fh:
        s3.put_object(Bucket="art", Key=f"{m.index_version}/probe-vectors.npy", Body=fh.read())
    monkeypatch.setenv("PLUMBLINE_INDEX_VERSION", m.index_version)


def test_backup_writes_latest_after_a_full_export(artefact, env, monkeypatch):
    root, m = artefact
    q, s3, pushed = env
    loaded(q, s3, root, m, monkeypatch)
    assert jobs.main(["backup"]) == 0
    assert ("bak", "latest.json") in s3.objects
    assert "plumbline_backup_last_success_timestamp_seconds" in pushed[-1]


def test_backup_refuses_an_export_shorter_than_the_manifest(artefact, env, monkeypatch):
    root, m = artefact
    q, s3, pushed = env
    loaded(q, s3, root, m, monkeypatch)
    q.scroll_short = True
    assert jobs.main(["backup"]) == 1
    assert ("bak", "latest.json") not in s3.objects
    assert "plumbline_backup_last_failure_timestamp_seconds" in pushed[-1]


def test_backup_refuses_while_a_replica_is_short(artefact, env, monkeypatch):
    root, m = artefact
    q, s3, pushed = env
    loaded(q, s3, root, m, monkeypatch)
    q.short_replica = "s0"
    assert jobs.main(["backup"]) == 1
    assert ("bak", "latest.json") not in s3.objects


# ------------------------------------------------------------- gate and recall


def test_gate_refuses_answers_from_two_index_versions():
    import asyncio

    queries = [
        ProbeQuery(f"p{i}", f"query {i}", list(range(15)), [1.0 - 0.01 * j for j in range(15)]) for i in range(20)
    ]

    class GT:
        async def get(self, version):
            return ("ready", queries) if version in ("v1", "v2") else None

        async def any_queries(self):
            return queries

    calls = {"n": 0}

    async def post(url, body, headers, timeout):
        calls["n"] += 1
        version = "v1" if calls["n"] % 2 else "v2"
        return 200, {"result": "complete", "index": {"version": version}, "hits": [{"id": i} for i in range(10)]}, {}

    ok, report = asyncio.run(run_gate(CheckerSettings(), GT(), post, "http://canary", None, 1))
    assert not ok
    assert len(report["versions_seen"]) == 2


def test_recall_counts_missing_hits_as_misses():
    q = ProbeQuery("p", "t", list(range(15)), [1.0 - 0.01 * j for j in range(15)])
    assert recall_at_k([0, 1, 2, 3, 4], q, 10) == 0.5
