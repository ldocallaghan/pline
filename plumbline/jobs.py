"""Batch jobs: index load, backup, restore and restore verification.

    python -m plumbline.jobs load-index --version <index_version>
    python -m plumbline.jobs backup
    python -m plumbline.jobs restore [--prefix <backup prefix>]
    python -m plumbline.jobs restore-verify

Each job pushes its result to the Prometheus Pushgateway when
PLUMBLINE_PUSHGATEWAY is set, so alerts can fire on failed or stale runs.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
import sys
import time

import numpy as np

from plumbline.index import (
    ArtefactStore,
    IndexManifest,
    read_manifest,
    write_manifest,
    write_shard,
)
from plumbline.loader import check_replicas, load_artefact
from plumbline.qdrant import SyncQdrant
from plumbline.secrets import read_secret

log = logging.getLogger("plumbline.jobs")


def env(name: str, default: str | None = None) -> str:
    val = os.environ.get(name, default)
    if val is None:
        raise SystemExit(f"{name} is not set")
    return val


def s3_client():
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3",
        endpoint_url=env("PLUMBLINE_S3_ENDPOINT"),
        region_name=os.environ.get("PLUMBLINE_S3_REGION", "us-east-1"),
        config=Config(
            s3={"addressing_style": "path"},
            retries={"max_attempts": 3, "mode": "standard"},
            connect_timeout=5,
            read_timeout=60,
        ),
    )


def push(job: str, values: dict[str, float]) -> None:
    gateway = os.environ.get("PLUMBLINE_PUSHGATEWAY")
    if not gateway:
        log.info("metrics %s %s", job, values)
        return
    from prometheus_client import CollectorRegistry, Gauge, pushadd_to_gateway

    reg = CollectorRegistry()
    for name, value in values.items():
        Gauge(name, name, registry=reg).set(value)
    try:
        # pushadd replaces only the metrics named in this push, so a failure
        # push keeps the last success timestamp.
        pushadd_to_gateway(gateway, job=job, registry=reg, timeout=10)
    except Exception as exc:  # noqa: BLE001
        log.error("pushgateway unreachable: %s", exc)


def peers(name: str = "PLUMBLINE_QDRANT_PEERS") -> list[str]:
    """Each Qdrant peer's own address, for per-replica checks."""
    return [p for p in os.environ.get(name, "").split(",") if p]


def thresholds() -> tuple[float, float]:
    return (
        float(os.environ.get("PLUMBLINE_RECALL_MEAN_MIN", "0.97")),
        float(os.environ.get("PLUMBLINE_RECALL_QUERY_MIN", "0.8")),
    )


def recall_ok(recall: dict) -> bool:
    mean_min, _ = thresholds()
    return recall["n"] > 0 and recall["mean"] >= mean_min and recall["below_threshold"] == 0


def now_iso() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# ------------------------------------------------------------------ jobs


def cmd_load_index(args) -> int:
    q = SyncQdrant(env("PLUMBLINE_QDRANT_URL"), read_secret("PLUMBLINE_QDRANT_API_KEY"))
    if args.dir:
        store = ArtefactStore(os.path.join(args.dir, args.version))
    else:
        store = ArtefactStore(args.version, s3=s3_client(), bucket=env("PLUMBLINE_ARTEFACT_BUCKET"))
    q.ensure_registry(replication_factor=int(os.environ.get("PLUMBLINE_REGISTRY_REPLICAS", "3")))
    existing = q.get_registry_entry(args.version)
    if existing and existing.get("status") == "ready" and not args.force:
        log.info("index %s is already registered", args.version)
        return 0
    _, per_query_min = thresholds()
    manifest, report = load_artefact(
        q, store, per_query_threshold=per_query_min, drop_existing=args.force, peers=peers()
    )
    log.info("load report %s", json.dumps(report.to_json()))
    probe = json.loads(store.get("probe.json"))
    manifest.probe = {**manifest.probe, "recall_at_load": report.recall}
    if not recall_ok(report.recall):
        log.error("probe recall below threshold; index not registered: %s", report.recall)
        q.put_manifest(manifest, probe, status="failed")
        return 2
    q.put_manifest(manifest, probe, status="ready")
    print(json.dumps({"index_version": manifest.index_version, **report.to_json()}))
    return 0


def cmd_backup(args) -> int:
    start = time.time()
    job = "plumbline_backup"
    try:
        q = SyncQdrant(env("PLUMBLINE_QDRANT_URL"), read_secret("PLUMBLINE_QDRANT_API_KEY"), timeout_s=120)
        version = env("PLUMBLINE_INDEX_VERSION")
        entry = q.get_registry_entry(version)
        if not entry:
            raise RuntimeError(f"index {version} is not in the registry")
        manifest = IndexManifest.from_json(entry["manifest"])
        # A backup of a damaged replica would carry the damage forward.
        check_replicas(q, manifest, manifest.collection, peers(), manifest.replication_factor)
        s3 = s3_client()
        bucket = env("PLUMBLINE_BACKUP_BUCKET")
        stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
        prefix = f"{version}/{stamp}"
        store = ArtefactStore(prefix, s3=s3, bucket=bucket)
        checksums: dict[str, str] = {}
        total_bytes = 0
        for key in manifest.shard_keys:
            ids: list[int] = []
            vecs: list[list[float]] = []
            rows: list[dict] = []
            for page in q.scroll(manifest.collection, key):
                for p in page:
                    ids.append(int(p["id"]))
                    vecs.append(p["vector"])
                    rows.append({"id": int(p["id"]), **(p.get("payload") or {})})
            if len(rows) != manifest.shard_counts[key]:
                raise RuntimeError(
                    f"shard {key}: exported {len(rows)} points, manifest says {manifest.shard_counts[key]}"
                )
            order = np.argsort(np.array(ids))
            arr = np.asarray(vecs, dtype=np.float32)[order]
            rows = [rows[i] for i in order]
            checksums.update(write_shard(store, key, arr, rows))
            total_bytes += arr.nbytes
            log.info("shard %s: %d points exported", key, len(rows))
        probe = entry.get("probe")
        art = ArtefactStore(version, s3=s3, bucket=env("PLUMBLINE_ARTEFACT_BUCKET"))
        checksums["probe.json"] = store.put("probe.json", json.dumps(probe, ensure_ascii=False).encode())
        checksums["probe-vectors.npy"] = store.put("probe-vectors.npy", art.get("probe-vectors.npy"))
        write_manifest(store, manifest, checksums)
        pointer = {
            "prefix": prefix,
            "index_version": version,
            "points": manifest.total_points,
            "finished_at": now_iso(),
        }
        s3.put_object(Bucket=bucket, Key="latest.json", Body=json.dumps(pointer).encode())
        took = time.time() - start
        push(
            job,
            {
                "plumbline_backup_last_success_timestamp_seconds": time.time(),
                "plumbline_backup_duration_seconds": took,
                "plumbline_backup_vector_bytes": total_bytes,
                "plumbline_backup_points": manifest.total_points,
            },
        )
        print(json.dumps({**pointer, "took_s": round(took, 1)}))
        return 0
    except Exception as exc:  # noqa: BLE001
        log.exception("backup failed")
        push(job, {"plumbline_backup_last_failure_timestamp_seconds": time.time()})
        print(json.dumps({"error": type(exc).__name__, "detail": str(exc)[:300]}))
        return 1


def _latest_store():
    s3 = s3_client()
    bucket = env("PLUMBLINE_BACKUP_BUCKET")
    pointer = json.loads(s3.get_object(Bucket=bucket, Key="latest.json")["Body"].read())
    return ArtefactStore(pointer["prefix"], s3=s3, bucket=bucket), pointer


def cmd_restore(args) -> int:
    """Restore the latest backup into the live cluster."""
    start = time.time()
    q = SyncQdrant(env("PLUMBLINE_QDRANT_URL"), read_secret("PLUMBLINE_QDRANT_API_KEY"), timeout_s=120)
    store, pointer = _latest_store()
    if args.prefix:
        store = ArtefactStore(args.prefix, s3=store.s3, bucket=store.bucket)
    _, per_query_min = thresholds()
    manifest, report = load_artefact(
        q, store, per_query_threshold=per_query_min, drop_existing=args.force, peers=peers()
    )
    q.ensure_registry(replication_factor=int(os.environ.get("PLUMBLINE_REGISTRY_REPLICAS", "3")))
    probe = json.loads(store.get("probe.json"))
    if not recall_ok(report.recall):
        log.error("restored index fails the probe set: %s", report.recall)
        return 2
    manifest.probe = {**manifest.probe, "recall_at_restore": report.recall}
    q.put_manifest(manifest, probe, status="ready")
    print(json.dumps({"restored_from": store.root, **report.to_json(), "took_s": round(time.time() - start, 1)}))
    return 0


def cmd_restore_verify(args) -> int:
    """Restore the latest backup into the scratch Qdrant and check it."""
    start = time.time()
    job = "plumbline_restore_verify"
    q = None
    target = None
    try:
        q = SyncQdrant(
            env("PLUMBLINE_SCRATCH_QDRANT_URL"), read_secret("PLUMBLINE_SCRATCH_QDRANT_API_KEY"), timeout_s=120
        )
        store, pointer = _latest_store()
        finished = dt.datetime.strptime(pointer["finished_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.UTC)
        age = (dt.datetime.now(dt.UTC) - finished).total_seconds()
        manifest, _ = read_manifest(store)
        target = f"verify-{manifest.index_version}"
        _, per_query_min = thresholds()
        _, report = load_artefact(
            q,
            store,
            collection=target,
            replication_factor=1,
            per_query_threshold=per_query_min,
            drop_existing=True,
            peers=[env("PLUMBLINE_SCRATCH_QDRANT_URL")],
        )
        ok = recall_ok(report.recall)
        took = time.time() - start
        values = {
            "plumbline_restore_duration_seconds": took,
            "plumbline_restore_recall_mean": report.recall["mean"],
            "plumbline_restore_backup_age_seconds": age,
            "plumbline_restore_points": report.points,
        }
        if ok:
            values["plumbline_restore_last_success_timestamp_seconds"] = time.time()
        else:
            values["plumbline_restore_last_failure_timestamp_seconds"] = time.time()
        push(job, values)
        print(json.dumps({"backup": pointer, "ok": ok, **report.to_json(), "took_s": round(took, 1)}))
        return 0 if ok else 2
    except Exception as exc:  # noqa: BLE001
        log.exception("restore verification failed")
        push(job, {"plumbline_restore_last_failure_timestamp_seconds": time.time()})
        print(json.dumps({"error": type(exc).__name__, "detail": str(exc)[:300]}))
        return 1
    finally:
        if q is not None and target and not args.keep:
            try:
                if q.collection_exists(target):
                    q.delete_collection(target)
            except Exception:  # noqa: BLE001
                log.warning("could not delete scratch collection %s", target)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("botocore").setLevel(logging.WARNING)
    ap = argparse.ArgumentParser(prog="plumbline.jobs")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("load-index")
    p.add_argument("--version", required=True)
    p.add_argument("--dir", help="read the artefact from a local directory")
    p.add_argument("--force", action="store_true")
    p.set_defaults(fn=cmd_load_index)
    p = sub.add_parser("backup")
    p.set_defaults(fn=cmd_backup)
    p = sub.add_parser("restore")
    p.add_argument("--prefix")
    p.add_argument("--force", action="store_true", help="replace the collection if it exists")
    p.set_defaults(fn=cmd_restore)
    p = sub.add_parser("restore-verify")
    p.add_argument("--keep", action="store_true")
    p.set_defaults(fn=cmd_restore_verify)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
