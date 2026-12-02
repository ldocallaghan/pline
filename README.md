# Plumbline

A semantic search API over 300,000 arXiv computer science abstracts, run as a service with its operating record in public.

Each answer says which model embedded the query, which index version it searched, and whether the result is complete. The service refuses a query when the index was built by a different model. It marks a result complete only when every shard key answered and every replica's point count matched the index manifest at the last check, at most a second earlier. The one case it cannot rule out within that second is described in DESIGN.md. A fixed set of 500 probe queries with exact nearest neighbours measures recall, from inside the cluster and from outside it.

- Design and the reason for each decision: [DESIGN.md](DESIGN.md)
- One runbook entry per alert: [RUNBOOK.md](RUNBOOK.md)
- Drill reports: [drills/reports](drills/reports), with failed runs kept
- Load test results: [loadtest/RESULTS.md](loadtest/RESULTS.md)
- Versions and licences: [docs/versions.md](docs/versions.md)

## Live links

Not live yet. The public API, the status page and the cost page come with the real cluster.

## API

```
curl -s -X POST http://localhost:8080/v1/search \
  -H 'Content-Type: application/json' \
  -d '{"q": "graph neural networks for molecules", "k": 2}'
```

A response recorded from the local cluster on 29 November 2026 (abstracts shortened here):

```
{
  "result": "complete",
  "missing_shards": [],
  "model": {
    "name": "minilm-l6-v2",
    "fingerprint": "sha256:e3dc6cb60a802be9499f6daecce58112892111952974b8c1ae154a3592b73654"
  },
  "index": {
    "version": "20261129a-me3dc6cb60a80",
    "model_fingerprint": "sha256:e3dc6cb60a802be9499f6daecce58112892111952974b8c1ae154a3592b73654"
  },
  "took_ms": 42.51,
  "hits": [
    {
      "id": 239388,
      "score": 0.794292,
      "arxiv_id": "2002.09518",
      "url": "https://arxiv.org/abs/2002.09518",
      "title": "Memory-Based Graph Networks",
      "abstract": "Graph neural networks (GNNs) are a class of deep models that operate o..."
    },
    {
      "id": 208932,
      "score": 0.778189,
      "arxiv_id": "1909.00259",
      "url": "https://arxiv.org/abs/1909.00259",
      "title": "Gated Graph Recursive Neural Networks for Molecular Property Prediction",
      "abstract": "Molecule property prediction is a fundamental problem for computer-aid..."
    }
  ]
}
```

| Status | Meaning |
|---|---|
| 200, `result: complete` | Every shard key answered and its point count matched the index manifest. |
| 200, `result: degraded` | Only with `"allow_degraded": true`. Some shard keys are missing; `missing_shards` names them. |
| 503 `incomplete_result` | Some shard keys could not be searched, and the request did not allow a degraded answer. |
| 409 `model_index_mismatch` | The pod's model differs from the model that built its index. |
| 429 `overloaded` | Admission control refused the request. Retry after the `Retry-After` seconds. |

`GET /v1/info` returns the model, the index manifest and any shard keys that failed their last count check.

## Run it locally

Needs Docker, Python 3.13, about 10 GB of free memory and 45 GB of disk. On a machine with 4 vCPU and 15 GiB of RAM the running cluster used 8.1 GB of memory, and Docker volumes, images and data took about 42 GB. Linux or macOS.

```
scripts/up.sh
```

This installs pinned tools into `.tools/bin` (checksums verified), starts a local image registry and a local git server, creates a kind cluster with one control plane node and three workers, mirrors every image, generates secrets (never written to the repository), installs Flux, and pushes this repository to the local git server. Flux applies everything under `deploy/`. If an index artefact for the configured index version exists under `data/artefacts`, it is loaded.

Then:

| What | Where |
|---|---|
| API, through the gateway | http://localhost:8080 |
| Grafana | http://localhost:3000 (anonymous read access) |
| Prometheus | http://localhost:9090 |
| Alertmanager | http://localhost:9093 |

### Build the index

```
.venv/bin/python pipeline/harvest.py --out data/arxiv --limit 400000      # about 1 hour, at arXiv's rate limit
.venv/bin/python pipeline/fetch_model.py minilm-l6-v2 --out data/models
.venv/bin/python pipeline/embed_corpus.py --records data/arxiv/records.jsonl --state data/arxiv/state.json \
  --model data/models/minilm-l6-v2 --out data/emb/minilm-l6-v2 --limit 320000
scripts/index.sh <build id> 300000
```

`scripts/index.sh` writes the artefact, computes exact ground truth for the probe set, uploads the artefact, and loads it with a Job that registers the index only if its exact counts and probe recall pass. To serve it, set `PLUMBLINE_INDEX_VERSION` in `deploy/apps/plumbline/base/api.yaml` and `jobs.yaml`, commit, and run `scripts/push-local.sh`. Flagger promotes it after the checks.

### Deploy a change

A deploy is a commit that reaches the branch the cluster follows. On the local cluster:

```
git commit ...
scripts/push-local.sh
kubectl -n plumbline get canary plumbline-api -w
```

## Run the drills

Each drill is a script with assertions. It runs traffic through the gateway, scores every answer against exact ground truth, watches alerts, and writes a report to `drills/reports/`.

```
.venv/bin/python -m drills.run node-loss
.venv/bin/python -m drills.run bad-release
.venv/bin/python -m drills.run model-mismatch
.venv/bin/python -m drills.run disk-full
.venv/bin/python -m drills.run index-restore
CAPACITY_RPS=<measured> .venv/bin/python -m drills.run overload
.venv/bin/python -m drills.run backup-store-down
.venv/bin/python -m drills.property      # random fault sequences
```

## Tests and checks

```
scripts/lint.sh                              # ruff, kubeconform, kube-linter, tofu validate, tflint
.venv/bin/python -m pytest                   # unit and property tests
.venv/bin/python tests/rule_removal.py       # remove each correctness rule; a test must fail
.tools/bin/gitleaks git --config .gitleaks.toml --log-opts="--all" .
scripts/ci-integration.sh                    # throwaway cluster, fixture index, smoke checks
```

## Load tests

```
loadtest/run.sh ramp 200 40s
loadtest/run.sh steady 40 3m
```

## Real cluster

`infra/hetzner` holds the OpenTofu configuration for three servers on Hetzner Cloud. Nothing has been applied. See DESIGN.md for the layout.

## Licence

Apache License 2.0. The corpus is arXiv metadata under CC0 1.0. Passages link back to their arXiv abstract pages.
