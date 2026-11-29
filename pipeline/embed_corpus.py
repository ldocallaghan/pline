"""Embed harvested arXiv records as passages.

Reads records.jsonl in file order, drops duplicates and records chosen for
the probe set, and appends float32 vectors to <out>/vectors.f32 with the
matching rows in <out>/rows.jsonl. It can be stopped and started again, and
it waits for more input while the harvest is still running.

The probe set is chosen before embedding: a record is held out when the
sha256 of its arXiv id falls in a fixed bucket. Held-out records never enter
the index. Their titles become probe queries.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from plumbline.embedder import Embedder  # noqa: E402

BLOCK = 2048
BATCH = 64
# 1 in 400 records is held out. 320,000 records give about 800 candidates,
# of which the first 500 form the probe set.
HOLDOUT_MOD = 400


def is_holdout(arxiv_id: str, mod: int = HOLDOUT_MOD) -> bool:
    return int(hashlib.sha256(arxiv_id.encode()).hexdigest()[:8], 16) % mod == 0


def passage_text(rec: dict) -> str:
    return f"{rec['title']}. {rec['abstract']}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--records", required=True)
    ap.add_argument("--state", help="harvest state.json, to know when input is complete")
    ap.add_argument("--model", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--limit", type=int, default=320_000)
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--holdout-mod", type=int, default=HOLDOUT_MOD, help="hold out 1 in N records")
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    emb = Embedder(args.model, threads=args.threads)
    ck_path = os.path.join(args.out, "checkpoint.json")
    ck = {"offset": 0, "rows": 0, "holdout": 0, "fingerprint": emb.fingerprint}
    if os.path.exists(ck_path):
        with open(ck_path) as fh:
            ck = json.load(fh)
        if ck["fingerprint"] != emb.fingerprint:
            print("checkpoint was made with another model", file=sys.stderr)
            return 1

    seen: set[str] = set()
    rows_path = os.path.join(args.out, "rows.jsonl")
    hold_path = os.path.join(args.out, "holdout.jsonl")
    vec_path = os.path.join(args.out, "vectors.f32")
    # Truncate outputs to the checkpoint so a crash between writes is safe.
    for path, keep in ((rows_path, ck["rows"]), (hold_path, ck["holdout"])):
        if os.path.exists(path):
            with open(path) as fh:
                lines = [next(fh) for _ in range(keep)]
            with open(path, "w") as fh:
                fh.writelines(lines)
            for line in lines:
                seen.add(json.loads(line)["id"])
    if os.path.exists(vec_path):
        with open(vec_path, "r+b") as fh:
            fh.truncate(ck["rows"] * emb.dim * 4)

    rows_fh = open(rows_path, "a")
    hold_fh = open(hold_path, "a")
    vec_fh = open(vec_path, "ab")
    started = time.time()
    done_at_start = ck["rows"]
    with open(args.records) as src:
        src.seek(ck["offset"])
        while ck["rows"] < args.limit:
            block: list[dict] = []
            while len(block) < BLOCK:
                pos = src.tell()
                line = src.readline()
                if not line or not line.endswith("\n"):
                    src.seek(pos)
                    break
                rec = json.loads(line)
                if rec["id"] in seen or not rec["abstract"]:
                    continue
                seen.add(rec["id"])
                if is_holdout(rec["id"], args.holdout_mod):
                    hold_fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    ck["holdout"] += 1
                    continue
                block.append(rec)
                if ck["rows"] + len(block) >= args.limit:
                    break
            if not block:
                # Without a harvest state file the input file is complete.
                complete = not args.state
                if args.state and os.path.exists(args.state):
                    with open(args.state) as fh:
                        complete = json.load(fh).get("done", False)
                if complete:
                    break
                time.sleep(20)
                continue
            order = sorted(range(len(block)), key=lambda i: len(passage_text(block[i])))
            vecs = np.zeros((len(block), emb.dim), dtype=np.float32)
            for i in range(0, len(order), BATCH):
                idx = order[i : i + BATCH]
                vecs[idx] = emb.embed([passage_text(block[j]) for j in idx], is_query=False)
            vec_fh.write(vecs.tobytes())
            for rec in block:
                rows_fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            for fh in (vec_fh, rows_fh, hold_fh):
                fh.flush()
                os.fsync(fh.fileno())
            ck["rows"] += len(block)
            ck["offset"] = src.tell()
            with open(ck_path + ".tmp", "w") as fh:
                json.dump(ck, fh)
            os.replace(ck_path + ".tmp", ck_path)
            rate = (ck["rows"] - done_at_start) / (time.time() - started)
            print(f"rows={ck['rows']} holdout={ck['holdout']} rate={rate:.1f}/s", flush=True)
    print("done", ck)
    return 0


if __name__ == "__main__":
    sys.exit(main())
