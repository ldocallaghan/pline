"""Harvest arXiv abstracts over OAI-PMH.

arXiv metadata, abstracts included, is published under CC0 1.0.
The arXiv API terms ask for at most one request every three seconds on a
single connection. This script keeps to that, and it can be stopped and
started again: it stores the resumption token after every page.

Output: one JSON line per record in <out>/records.jsonl with the fields
id, title, abstract, categories, datestamp.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

BASE = "https://oaipmh.arxiv.org/oai"
NS = {
    "oai": "http://www.openarchives.org/OAI/2.0/",
    "arxiv": "http://arxiv.org/OAI/arXiv/",
}
MIN_INTERVAL_S = 3.5
USER_AGENT = "plumbline-harvester/1.0"


def fetch(params: dict[str, str]) -> bytes:
    url = BASE + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(8):
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                return resp.read()
        except urllib.error.HTTPError as err:
            if err.code == 503:
                wait = int(err.headers.get("Retry-After", "30"))
                time.sleep(max(wait, 10))
                continue
            raise
        except (urllib.error.URLError, OSError, http.client.HTTPException):
            # Connection resets and timeouts: wait and try again.
            time.sleep(15 * (attempt + 1))
    raise RuntimeError(f"giving up on {url}")


def clean(text: str | None) -> str:
    return " ".join((text or "").split())


def parse(page: bytes) -> tuple[list[dict], str | None]:
    root = ET.fromstring(page)
    records = []
    for rec in root.iterfind(".//oai:record", NS):
        header = rec.find("oai:header", NS)
        if header is not None and header.get("status") == "deleted":
            continue
        meta = rec.find(".//arxiv:arXiv", NS)
        if meta is None:
            continue
        records.append(
            {
                "id": clean(meta.findtext("arxiv:id", namespaces=NS)),
                "title": clean(meta.findtext("arxiv:title", namespaces=NS)),
                "abstract": clean(meta.findtext("arxiv:abstract", namespaces=NS)),
                "categories": clean(meta.findtext("arxiv:categories", namespaces=NS)),
                "datestamp": clean(header.findtext("oai:datestamp", namespaces=NS)) if header is not None else "",
            }
        )
    token_el = root.find(".//oai:resumptionToken", NS)
    token = token_el.text.strip() if token_el is not None and token_el.text else None
    return records, token


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--set", default="cs")
    ap.add_argument("--limit", type=int, default=400_000)
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    state_path = os.path.join(args.out, "state.json")
    rec_path = os.path.join(args.out, "records.jsonl")
    state = {"token": None, "count": 0, "done": False}
    if os.path.exists(state_path):
        with open(state_path) as fh:
            state = json.load(fh)
    if state["done"]:
        print("already complete", state["count"])
        return 0

    last = 0.0
    with open(rec_path, "a") as out:
        while state["count"] < args.limit:
            delay = MIN_INTERVAL_S - (time.monotonic() - last)
            if delay > 0:
                time.sleep(delay)
            last = time.monotonic()
            if state["token"]:
                params = {"verb": "ListRecords", "resumptionToken": state["token"]}
            else:
                params = {"verb": "ListRecords", "metadataPrefix": "arXiv", "set": args.set}
            records, token = parse(fetch(params))
            for r in records:
                if r["abstract"]:
                    out.write(json.dumps(r, ensure_ascii=False) + "\n")
                    state["count"] += 1
            out.flush()
            state["token"] = token
            if not token:
                state["done"] = True
            with open(state_path + ".tmp", "w") as fh:
                json.dump(state, fh)
            os.replace(state_path + ".tmp", state_path)
            print(f"records={state['count']}", flush=True)
            if not token:
                break
    state["done"] = True
    with open(state_path, "w") as fh:
        json.dump(state, fh)
    return 0


if __name__ == "__main__":
    sys.exit(main())
