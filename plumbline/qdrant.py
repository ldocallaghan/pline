"""Small Qdrant REST clients.

The API uses the async client on the query path. Jobs (index load, backup,
restore) use the sync client. Both talk to the Qdrant Service, which spreads
requests over every Qdrant node.
"""

from __future__ import annotations

import asyncio
import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

import numpy as np

from plumbline.index import REGISTRY_COLLECTION, IndexManifest, registry_point_id


class QdrantError(Exception):
    pass


@dataclass
class Response:
    status_code: int
    text: str

    def json(self) -> Any:
        return json.loads(self.text)


class TransportError(Exception):
    pass


class _SyncHTTP:
    """Minimal JSON over HTTP with the standard library."""

    def __init__(self, base_url: str, headers: dict[str, str], timeout: float):
        self.base_url = base_url.rstrip("/")
        self.headers = {"Content-Type": "application/json", **headers}
        self.timeout = timeout

    def request(self, method: str, path: str, json_body: Any = None) -> Response:
        data = None if json_body is None else json.dumps(json_body).encode()
        req = urllib.request.Request(self.base_url + path, data=data, method=method, headers=self.headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return Response(resp.status, resp.read().decode())
        except urllib.error.HTTPError as err:
            return Response(err.code, err.read().decode(errors="replace"))
        except (urllib.error.URLError, OSError) as err:
            raise TransportError(str(err)) from err

    def get(self, path: str) -> Response:
        return self.request("GET", path)

    def delete(self, path: str) -> Response:
        return self.request("DELETE", path)

    def post(self, path: str, json: Any = None) -> Response:  # noqa: A002
        return self.request("POST", path, json)

    def put(self, path: str, json: Any = None) -> Response:  # noqa: A002
        return self.request("PUT", path, json)

    def patch(self, path: str, json: Any = None) -> Response:  # noqa: A002
        return self.request("PATCH", path, json)

    def close(self) -> None:
        return None


class _AsyncHTTP:
    """Minimal JSON over HTTP with aiohttp. Created inside the event loop."""

    def __init__(self, base_url: str, headers: dict[str, str], max_connections: int):
        import aiohttp

        self._aiohttp = aiohttp
        self.base_url = base_url.rstrip("/")
        self._session = aiohttp.ClientSession(
            headers=headers, connector=aiohttp.TCPConnector(limit=max_connections, keepalive_timeout=30)
        )

    async def request(self, method: str, path: str, json_body: Any, timeout: float) -> Response:
        try:
            async with self._session.request(
                method,
                self.base_url + path,
                json=json_body,
                timeout=self._aiohttp.ClientTimeout(total=timeout),
            ) as resp:
                return Response(resp.status, await resp.text())
        except self._aiohttp.ClientError as err:
            raise TransportError(str(err)) from err

    async def get(self, path: str, timeout: float) -> Response:
        return await self.request("GET", path, None, timeout)

    async def post(self, path: str, json: Any, timeout: float) -> Response:  # noqa: A002
        return await self.request("POST", path, json, timeout)

    async def aclose(self) -> None:
        await self._session.close()


def _result(resp: Response) -> Any:
    if resp.status_code >= 400:
        try:
            msg = resp.json().get("status", {}).get("error", resp.text)
        except ValueError:
            msg = resp.text
        raise QdrantError(f"HTTP {resp.status_code}: {msg}")
    return resp.json()["result"]


@dataclass
class Replica:
    peer: str
    shard_key: str
    state: str
    points_count: int | None


class AsyncQdrant:
    """Queries go to `url` (the Service in front of every peer). Replica
    checks go to each address in `peers` directly, because each peer reports
    only the replicas it holds."""

    def __init__(self, url: str, api_key: str | None = None, max_connections: int = 64, peers: list[str] | None = None):
        headers = {"api-key": api_key} if api_key else {}
        self._http = _AsyncHTTP(url, headers, max_connections)
        self.peers = list(peers or [])
        self._peer_http = {p: _AsyncHTTP(p, headers, 2) for p in self.peers}

    async def close(self) -> None:
        await self._http.aclose()
        for h in self._peer_http.values():
            await h.aclose()

    async def replica_counts(self, collection: str, timeout_s: float) -> tuple[list[Replica], list[str]]:
        """Every replica of the collection held by a reachable peer, with its
        own point count, and the peers that did not answer."""

        async def one(peer: str) -> list[Replica] | None:
            try:
                resp = await self._peer_http[peer].get(f"/collections/{collection}/cluster", timeout=timeout_s)
                info = _result(resp)
            except Exception:  # noqa: BLE001
                return None
            return [
                Replica(peer, str(s.get("shard_key")), str(s.get("state")), s.get("points_count"))
                for s in info.get("local_shards", [])
            ]

        results = await asyncio.gather(*(one(p) for p in self.peers))
        replicas = [r for res in results if res for r in res]
        unreachable = [p for p, res in zip(self.peers, results, strict=True) if res is None]
        return replicas, unreachable

    async def query_shard(
        self, collection: str, shard_key: str, vector: list[float], k: int, ef: int, timeout_s: float
    ) -> list[dict]:
        body = {
            "query": vector,
            "limit": k,
            "shard_key": shard_key,
            "with_payload": ["arxiv_id", "title", "abstract"],
            "params": {"hnsw_ef": ef, "exact": False},
        }
        resp = await self._http.post(f"/collections/{collection}/points/query", json=body, timeout=timeout_s)
        return _result(resp)["points"]

    async def count_shard(self, collection: str, shard_key: str, timeout_s: float) -> int:
        resp = await self._http.post(
            f"/collections/{collection}/points/count",
            json={"exact": True, "shard_key": shard_key},
            timeout=timeout_s,
        )
        return int(_result(resp)["count"])

    async def get_manifest(self, version: str, timeout_s: float = 5.0) -> IndexManifest | None:
        resp = await self._http.post(
            f"/collections/{REGISTRY_COLLECTION}/points",
            json={"ids": [registry_point_id(version)], "with_payload": True},
            timeout=timeout_s,
        )
        if resp.status_code == 404:
            return None
        pts = _result(resp)
        if not pts:
            return None
        return IndexManifest.from_json(pts[0]["payload"]["manifest"])

    async def collection_info(self, collection: str, timeout_s: float = 5.0) -> dict | None:
        resp = await self._http.get(f"/collections/{collection}", timeout=timeout_s)
        if resp.status_code == 404:
            return None
        return _result(resp)


class SyncQdrant:
    def __init__(self, url: str, api_key: str | None = None, timeout_s: float = 60.0):
        headers = {"api-key": api_key} if api_key else {}
        self._http = _SyncHTTP(url, headers, timeout_s)

    def close(self) -> None:
        self._http.close()

    def cluster_info(self, collection: str) -> dict:
        return _result(self._http.get(f"/collections/{collection}/cluster"))

    def replica_counts(self, collection: str, peers: list[str]) -> list[Replica]:
        """Every replica of the collection held by each peer, with its own
        point count. Raises if a peer does not answer."""
        out: list[Replica] = []
        for peer in peers:
            http = _SyncHTTP(peer, {k: v for k, v in self._http.headers.items() if k == "api-key"}, self._http.timeout)
            info = _result(http.get(f"/collections/{collection}/cluster"))
            out += [
                Replica(peer, str(s.get("shard_key")), str(s.get("state")), s.get("points_count"))
                for s in info.get("local_shards", [])
            ]
        return out

    def collection_exists(self, name: str) -> bool:
        resp = self._http.get(f"/collections/{name}")
        return resp.status_code == 200

    def delete_collection(self, name: str) -> None:
        _result(self._http.delete(f"/collections/{name}"))

    def ensure_registry(self, replication_factor: int) -> None:
        if self.collection_exists(REGISTRY_COLLECTION):
            return
        _result(
            self._http.put(
                f"/collections/{REGISTRY_COLLECTION}",
                json={
                    "vectors": {"size": 1, "distance": "Dot"},
                    "shard_number": 1,
                    "replication_factor": replication_factor,
                    "write_consistency_factor": 1,
                },
            )
        )

    def put_manifest(self, manifest: IndexManifest, probe: dict, status: str) -> None:
        _result(
            self._http.put(
                f"/collections/{REGISTRY_COLLECTION}/points?wait=true",
                json={
                    "points": [
                        {
                            "id": registry_point_id(manifest.index_version),
                            "vector": [1.0],
                            "payload": {"manifest": manifest.to_json(), "probe": probe, "status": status},
                        }
                    ]
                },
            )
        )

    def get_registry_entry(self, version: str) -> dict | None:
        resp = self._http.post(
            f"/collections/{REGISTRY_COLLECTION}/points",
            json={"ids": [registry_point_id(version)], "with_payload": True},
        )
        if resp.status_code == 404:
            return None
        pts = _result(resp)
        return pts[0]["payload"] if pts else None

    def create_collection(self, m: IndexManifest, replication_factor: int | None = None) -> None:
        rf = replication_factor or m.replication_factor
        _result(
            self._http.put(
                f"/collections/{m.collection}",
                json={
                    "vectors": {"size": m.dim, "distance": m.distance, "on_disk": False},
                    "sharding_method": "custom",
                    "shard_number": 1,
                    "replication_factor": rf,
                    "write_consistency_factor": 1,
                    "on_disk_payload": True,
                    "hnsw_config": {"m": m.hnsw_m, "ef_construct": m.hnsw_ef_construct},
                    "optimizers_config": {"indexing_threshold": 0},
                },
            )
        )
        for key in m.shard_keys:
            _result(
                self._http.put(
                    f"/collections/{m.collection}/shards",
                    json={"shard_key": key, "shards_number": 1, "replication_factor": rf},
                )
            )

    def enable_indexing(self, collection: str) -> None:
        _result(
            self._http.patch(
                f"/collections/{collection}",
                json={"optimizers_config": {"indexing_threshold": 10000}},
            )
        )

    def upsert(
        self, collection: str, shard_key: str, ids: list[int], vectors: np.ndarray, payloads: list[dict]
    ) -> None:
        points = [
            {"id": int(i), "vector": v.tolist(), "payload": p} for i, v, p in zip(ids, vectors, payloads, strict=True)
        ]
        for attempt in range(5):
            try:
                _result(
                    self._http.put(
                        f"/collections/{collection}/points?wait=true",
                        json={"points": points, "shard_key": shard_key},
                    )
                )
                return
            except (QdrantError, TransportError):
                if attempt == 4:
                    raise
                time.sleep(2 * (attempt + 1))

    def count(self, collection: str, shard_key: str) -> int:
        return int(
            _result(
                self._http.post(f"/collections/{collection}/points/count", json={"exact": True, "shard_key": shard_key})
            )["count"]
        )

    def wait_green(self, collection: str, timeout_s: float = 3600) -> float:
        start = time.monotonic()
        while time.monotonic() - start < timeout_s:
            info = _result(self._http.get(f"/collections/{collection}"))
            if info["status"] == "green" and info.get("optimizer_status") == "ok":
                return time.monotonic() - start
            time.sleep(2)
        raise QdrantError(f"{collection} not green after {timeout_s}s")

    def scroll(self, collection: str, shard_key: str, batch: int = 2000):
        offset = None
        while True:
            body: dict[str, Any] = {
                "limit": batch,
                "with_payload": True,
                "with_vector": True,
                "shard_key": shard_key,
            }
            if offset is not None:
                body["offset"] = offset
            res = _result(self._http.post(f"/collections/{collection}/points/scroll", json=body))
            yield res["points"]
            offset = res.get("next_page_offset")
            if offset is None:
                return

    def query(self, collection: str, shard_key: str, vector: list[float], k: int, ef: int) -> list[dict]:
        body = {
            "query": vector,
            "limit": k,
            "shard_key": shard_key,
            "params": {"hnsw_ef": ef},
        }
        return _result(self._http.post(f"/collections/{collection}/points/query", json=body))["points"]
