"""A backup counts only when it has been restored and checked."""

import types

from plumbline import jobs
from plumbline.loader import LoadReport


class FakeStore:
    root = "v1/20261128T000000Z"


def run_verify(monkeypatch, recall: dict) -> list[dict]:
    pushed: list[dict] = []
    monkeypatch.setenv("PLUMBLINE_SCRATCH_QDRANT_URL", "http://scratch")
    monkeypatch.setattr(jobs, "push", lambda job, values: pushed.append(values))
    monkeypatch.setattr(
        jobs, "_latest_store", lambda: (FakeStore(), {"prefix": FakeStore.root, "finished_at": "2026-11-28T00:00:00Z"})
    )
    monkeypatch.setattr(jobs, "read_manifest", lambda store: (types.SimpleNamespace(index_version="v1"), {}))
    monkeypatch.setattr(
        jobs,
        "load_artefact",
        lambda *a, **k: (None, LoadReport("verify-v1", 100, 1.0, 1.0, recall, 2.0)),
    )

    class Q:
        def __init__(self, *a, **k):
            pass

        def collection_exists(self, name):
            return False

    monkeypatch.setattr(jobs, "SyncQdrant", Q)
    rc = jobs.main(["restore-verify"])
    return rc, pushed


def test_restore_verify_success_records_success(monkeypatch):
    rc, pushed = run_verify(monkeypatch, {"n": 500, "mean": 0.999, "min": 0.9, "below_threshold": 0})
    assert rc == 0
    assert "plumbline_restore_last_success_timestamp_seconds" in pushed[-1]


def test_restore_verify_with_low_recall_is_not_a_success(monkeypatch):
    rc, pushed = run_verify(monkeypatch, {"n": 500, "mean": 0.999, "min": 0.5, "below_threshold": 1})
    assert rc != 0
    assert "plumbline_restore_last_success_timestamp_seconds" not in pushed[-1]
    assert "plumbline_restore_last_failure_timestamp_seconds" in pushed[-1]


def test_recall_ok_thresholds():
    assert jobs.recall_ok({"n": 10, "mean": 0.98, "below_threshold": 0})
    assert not jobs.recall_ok({"n": 10, "mean": 0.96, "below_threshold": 0})
    assert not jobs.recall_ok({"n": 10, "mean": 0.99, "below_threshold": 1})
    assert not jobs.recall_ok({"n": 0, "mean": 0.0, "below_threshold": 0})
