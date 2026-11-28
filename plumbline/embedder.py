"""Text embedding with an ONNX model on CPU.

The fingerprint identifies the whole embedding function: the model weights,
the tokenizer, the pooling, the normalisation, the truncation length and the
query prefix. Two embedders with the same fingerprint map the same text to
the same vector. An index records the fingerprint of the embedder that built
it, and the API compares the two before it searches.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass

import numpy as np


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass(frozen=True)
class ModelSpec:
    name: str
    pooling: str
    max_tokens: int
    query_prefix: str
    normalise: bool
    model_sha256: str
    tokenizer_sha256: str

    def fingerprint(self) -> str:
        body = {
            "model_sha256": self.model_sha256,
            "tokenizer_sha256": self.tokenizer_sha256,
            "pooling": self.pooling,
            "max_tokens": self.max_tokens,
            "query_prefix": self.query_prefix,
            "normalise": self.normalise,
        }
        canon = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
        return "sha256:" + hashlib.sha256(canon).hexdigest()


def load_spec(model_dir: str) -> ModelSpec:
    with open(os.path.join(model_dir, "manifest.json")) as fh:
        man = json.load(fh)
    return ModelSpec(
        name=man["name"],
        pooling=man["pooling"],
        max_tokens=int(man["max_tokens"]),
        query_prefix=man.get("query_prefix", ""),
        normalise=bool(man.get("normalise", True)),
        model_sha256=_sha256_file(os.path.join(model_dir, "model.onnx")),
        tokenizer_sha256=_sha256_file(os.path.join(model_dir, "tokenizer.json")),
    )


def short_fingerprint(fp: str) -> str:
    """First 12 hex characters, used in collection names."""
    return fp.split(":", 1)[-1][:12]


class Embedder:
    def __init__(self, model_dir: str, threads: int = 1):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.spec = load_spec(model_dir)
        self.fingerprint = self.spec.fingerprint()
        self.name = self.spec.name
        tok = Tokenizer.from_file(os.path.join(model_dir, "tokenizer.json"))
        tok.enable_truncation(max_length=self.spec.max_tokens)
        tok.enable_padding(pad_id=0, pad_token="[PAD]")
        self._tok = tok
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = threads
        opts.inter_op_num_threads = 1
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self._sess = ort.InferenceSession(
            os.path.join(model_dir, "model.onnx"), sess_options=opts, providers=["CPUExecutionProvider"]
        )
        self._inputs = {i.name for i in self._sess.get_inputs()}
        self.dim = int(self._sess.get_outputs()[0].shape[-1])

    def embed(self, texts: list[str], is_query: bool) -> np.ndarray:
        if is_query and self.spec.query_prefix:
            texts = [self.spec.query_prefix + t for t in texts]
        enc = self._tok.encode_batch(texts)
        ids = np.array([e.ids for e in enc], dtype=np.int64)
        mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
        feed = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in self._inputs:
            feed["token_type_ids"] = np.zeros_like(ids)
        hidden = self._sess.run(None, feed)[0]
        if self.spec.pooling == "cls":
            pooled = hidden[:, 0, :]
        elif self.spec.pooling == "mean":
            m = mask[:, :, None].astype(np.float32)
            pooled = (hidden * m).sum(axis=1) / np.clip(m.sum(axis=1), 1e-9, None)
        else:
            raise ValueError(f"unknown pooling {self.spec.pooling}")
        pooled = pooled.astype(np.float32)
        if self.spec.normalise:
            pooled /= np.clip(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-12, None)
        return pooled
