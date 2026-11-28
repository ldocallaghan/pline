"""Index manifests, the index registry, and the index artefact format.

An index version names one immutable Qdrant collection. Its name carries the
short fingerprint of the model that embedded the passages, so a collection
built by one model cannot be mistaken for one built by another.

An artefact is a directory (or an object store prefix) holding everything
needed to load an index into an empty Qdrant cluster:

    manifest.json           the IndexManifest
    shard-<key>.npy         float32 vectors, one row per point
    shard-<key>.jsonl.gz    one JSON object per point, same order
    probe.json              probe queries and exact nearest neighbours
    probe-vectors.npy       the probe queries embedded by the same model

Backups use the same format, so a restore and a fresh load run the same code.
"""

from __future__ import annotations

import dataclasses
import gzip
import hashlib
import io
import json
import uuid
from dataclasses import dataclass, field

import numpy as np

from plumbline.embedder import short_fingerprint

REGISTRY_COLLECTION = "plumbline_registry"
REGISTRY_NAMESPACE = uuid.UUID("6f0d3c1e-6a43-4c0e-9d0e-3c5d2d7a8b11")


def index_version(build_id: str, model_fingerprint: str) -> str:
    return f"{build_id}-m{short_fingerprint(model_fingerprint)}"


def collection_name(version: str) -> str:
    return f"arxiv-{version}"


def fingerprint_in_version(version: str) -> str:
    """The short model fingerprint encoded in an index version."""
    tail = version.rsplit("-m", 1)
    return tail[1] if len(tail) == 2 else ""


@dataclass
class IndexManifest:
    index_version: str
    collection: str
    model_name: str
    model_fingerprint: str
    dim: int
    distance: str
    shard_keys: list[str]
    shard_counts: dict[str, int]
    replication_factor: int
    hnsw_m: int
    hnsw_ef_construct: int
    search_ef: int
    corpus: dict = field(default_factory=dict)
    probe: dict = field(default_factory=dict)
    built_at: str = ""

    def to_json(self) -> dict:
        return dataclasses.asdict(self)

    @classmethod
    def from_json(cls, data: dict) -> IndexManifest:
        names = {f.name for f in dataclasses.fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in names})

    def validate(self) -> None:
        if self.collection != collection_name(self.index_version):
            raise ValueError("collection name does not match index version")
        if fingerprint_in_version(self.index_version) != short_fingerprint(self.model_fingerprint):
            raise ValueError("index version does not carry the model fingerprint")
        if sorted(self.shard_counts) != sorted(self.shard_keys):
            raise ValueError("shard counts do not cover the shard keys")

    @property
    def total_points(self) -> int:
        return sum(self.shard_counts.values())


def registry_point_id(version: str) -> str:
    return str(uuid.uuid5(REGISTRY_NAMESPACE, version))


def shard_key_for(point_id: int, n_shards: int) -> str:
    return f"s{point_id % n_shards}"


# ---------------------------------------------------------------- artefacts


class ArtefactStore:
    """Read and write artefact files in a local directory or an S3 prefix."""

    def __init__(self, root: str, s3=None, bucket: str | None = None):
        self.root = root.rstrip("/")
        self.s3 = s3
        self.bucket = bucket

    def _key(self, name: str) -> str:
        return f"{self.root}/{name}"

    def put(self, name: str, data: bytes) -> str:
        if self.s3 is not None:
            self.s3.put_object(Bucket=self.bucket, Key=self._key(name), Body=data)
        else:
            import os

            os.makedirs(self.root, exist_ok=True)
            with open(self._key(name), "wb") as fh:
                fh.write(data)
        return hashlib.sha256(data).hexdigest()

    def get(self, name: str) -> bytes:
        if self.s3 is not None:
            return self.s3.get_object(Bucket=self.bucket, Key=self._key(name))["Body"].read()
        with open(self._key(name), "rb") as fh:
            return fh.read()

    def exists(self, name: str) -> bool:
        if self.s3 is None:
            import os

            return os.path.exists(self._key(name))
        from botocore.exceptions import ClientError

        try:
            self.s3.head_object(Bucket=self.bucket, Key=self._key(name))
            return True
        except ClientError:
            return False


def npy_bytes(arr: np.ndarray) -> bytes:
    buf = io.BytesIO()
    np.save(buf, arr, allow_pickle=False)
    return buf.getvalue()


def npy_load(data: bytes) -> np.ndarray:
    return np.load(io.BytesIO(data), allow_pickle=False)


def jsonl_gz_bytes(rows: list[dict]) -> bytes:
    raw = "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows).encode()
    return gzip.compress(raw, mtime=0)


def jsonl_gz_load(data: bytes) -> list[dict]:
    return [json.loads(line) for line in gzip.decompress(data).decode().splitlines() if line]


def write_shard(store: ArtefactStore, key: str, vectors: np.ndarray, rows: list[dict]) -> dict:
    if len(vectors) != len(rows):
        raise ValueError("vector and row counts differ")
    return {
        f"shard-{key}.npy": store.put(f"shard-{key}.npy", npy_bytes(vectors.astype(np.float32))),
        f"shard-{key}.jsonl.gz": store.put(f"shard-{key}.jsonl.gz", jsonl_gz_bytes(rows)),
    }


def read_shard(store: ArtefactStore, key: str, checksums: dict | None) -> tuple[np.ndarray, list[dict]]:
    vec_raw = store.get(f"shard-{key}.npy")
    row_raw = store.get(f"shard-{key}.jsonl.gz")
    if checksums:
        for name, raw in ((f"shard-{key}.npy", vec_raw), (f"shard-{key}.jsonl.gz", row_raw)):
            if hashlib.sha256(raw).hexdigest() != checksums.get(name):
                raise ValueError(f"checksum mismatch for {name}")
    vectors = npy_load(vec_raw)
    rows = jsonl_gz_load(row_raw)
    if len(vectors) != len(rows):
        raise ValueError(f"shard {key}: {len(vectors)} vectors but {len(rows)} rows")
    return vectors, rows


def write_manifest(store: ArtefactStore, manifest: IndexManifest, checksums: dict) -> None:
    body = {"manifest": manifest.to_json(), "checksums": checksums}
    store.put("manifest.json", json.dumps(body, indent=2, sort_keys=True).encode())


def read_manifest(store: ArtefactStore) -> tuple[IndexManifest, dict]:
    body = json.loads(store.get("manifest.json"))
    manifest = IndexManifest.from_json(body["manifest"])
    manifest.validate()
    return manifest, body.get("checksums", {})
