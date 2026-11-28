"""Download a pinned embedding model and check every file against its sha256.

Models are pinned to a repository revision. The file hashes below were read
from the model hub API at that revision. A download that does not match is
deleted and the script fails.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import urllib.request

MODELS: dict[str, dict] = {
    # Apache-2.0. Mean pooling, L2 normalised, 384 dimensions.
    "minilm-l6-v2": {
        "repo": "sentence-transformers/all-MiniLM-L6-v2",
        "revision": "1110a243fdf4706b3f48f1d95db1a4f5529b4d41",
        "licence": "Apache-2.0",
        "pooling": "mean",
        "max_tokens": 256,
        "query_prefix": "",
        "files": {},
    },
    # MIT. CLS pooling, L2 normalised, 384 dimensions.
    "bge-small-en-v1.5": {
        "repo": "BAAI/bge-small-en-v1.5",
        "revision": "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a",
        "licence": "MIT",
        "pooling": "cls",
        "max_tokens": 256,
        "query_prefix": "Represent this sentence for searching relevant passages: ",
        "files": {},
    },
}

# Files fetched for every model: path in the repository -> local name.
FILES = {
    "onnx/model.onnx": "model.onnx",
    "tokenizer.json": "tokenizer.json",
}

HASHES_PATH = os.path.join(os.path.dirname(__file__), "model_hashes.json")


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("name", choices=sorted(MODELS))
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    spec = MODELS[args.name]
    with open(HASHES_PATH) as fh:
        expected = json.load(fh)[args.name]
    dest = os.path.join(args.out, args.name)
    os.makedirs(dest, exist_ok=True)
    for remote, local in FILES.items():
        path = os.path.join(dest, local)
        if not (os.path.exists(path) and sha256(path) == expected[remote]):
            url = f"https://huggingface.co/{spec['repo']}/resolve/{spec['revision']}/{remote}"
            print("fetching", url, flush=True)
            urllib.request.urlretrieve(url, path + ".part")
            os.replace(path + ".part", path)
        got = sha256(path)
        if got != expected[remote]:
            os.remove(path)
            print(f"hash mismatch for {remote}: {got}", file=sys.stderr)
            return 1
    manifest = {
        "name": args.name,
        "repo": spec["repo"],
        "revision": spec["revision"],
        "licence": spec["licence"],
        "pooling": spec["pooling"],
        "max_tokens": spec["max_tokens"],
        "query_prefix": spec["query_prefix"],
        "normalise": True,
    }
    with open(os.path.join(dest, "manifest.json"), "w") as fh:
        json.dump(manifest, fh, indent=2, sort_keys=True)
    print("ok", dest)
    return 0


if __name__ == "__main__":
    sys.exit(main())
