# Versions and licences

Every component is pinned. Versions were the latest stable releases on 28 November 2026, read from each project's release page. Licences were read from each project's LICENSE file at the pinned tag, or from package metadata for Python packages.

Code in this repository is under the Apache License 2.0 (`LICENSE`).

## Service libraries (installed in the images)

All permissive. Installed from `requirements.lock` with `--no-deps`. Two package chains are left out on purpose: `certifi` (MPL-2.0, pulled in by httpx) and `tqdm` (MPL-2.0, pulled in through tokenizers' optional model-hub client). The service makes no HTTPS calls from Python and loads its tokenizer from a local file, so it needs neither.

| Package | Version | Licence |
|---|---|---|
| aiohappyeyeballs | 2.7.1 | Python Software Foundation License |
| aiohttp | 3.14.5 | Apache-2.0 AND MIT |
| aiosignal | 1.4.0 | Apache Software License |
| annotated-doc | 0.0.7 | MIT |
| annotated-types | 0.8.0 | MIT |
| anyio | 4.16.0 | MIT |
| attrs | 26.1.0 | MIT |
| boto3 | 1.44.13 | Apache-2.0 |
| botocore | 1.44.13 | Apache-2.0 |
| click | 8.5.1 | BSD-3-Clause |
| fastapi | 0.165.0 | MIT |
| flatbuffers | 25.12.19 | Apache Software License |
| frozenlist | 1.8.0 | Apache-2.0 |
| h11 | 0.16.0 | MIT License |
| idna | 3.20 | BSD-3-Clause |
| jmespath | 1.1.0 | MIT License |
| multidict | 7.2.1 | Apache-2.0 |
| numpy | 2.5.5 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 |
| onnxruntime | 1.32.0 | MIT License |
| opentelemetry-api | 1.45.2 | Apache-2.0 |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause |
| prometheus_client | 0.26.0 | Apache-2.0 AND BSD-2-Clause |
| propcache | 0.5.4 | Apache-2.0 |
| protobuf | 7.36.2 | 3-Clause BSD License |
| pydantic | 2.14.4 | MIT |
| pydantic_core | 2.50.5 | MIT |
| python-dateutil | 2.9.0.post0 | BSD License; Apache Software License |
| s3transfer | 0.19.3 | Apache Software License |
| six | 1.17.0 | MIT License |
| starlette | 1.10.0 | BSD-3-Clause |
| tokenizers | 0.23.3 | Apache Software License |
| typing-inspection | 0.4.5 | MIT |
| typing_extensions | 4.16.0 | PSF-2.0 |
| urllib3 | 2.8.0 | MIT |
| uvicorn | 0.55.0 | BSD-3-Clause |
| yarl | 1.25.1 | Apache-2.0 |

Base image: `python:3.13-slim`, pinned by digest in `Dockerfile` (Debian packages under their own licences; Python under the PSF licence).

## Test and lint tools (not in the images)

| Package | Version | Licence |
|---|---|---|
| httpx | 0.29.0 | BSD-3-Clause (needed by FastAPI's test client; pulls in certifi, MPL-2.0, in the test environment only) |
| pytest | 9.2.0 | MIT |
| ruff | 0.17.6 | MIT |
| PyYAML | 6.0.4 | MIT |

## Models

| Model | Revision | Licence | Use |
|---|---|---|---|
| sentence-transformers/all-MiniLM-L6-v2 (ONNX) | 1110a243fdf4706b3f48f1d95db1a4f5529b4d41 | Apache-2.0 | Query and passage model |
| BAAI/bge-small-en-v1.5 (ONNX) | 5c38ec7c405ec4b44b94cc5a9bb96e735b38267a | MIT | Second model for the model change drill |

File hashes are in `pipeline/model_hashes.json`; `pipeline/fetch_model.py` refuses files that do not match.

## Data

| Corpus | Licence | Source of the licence |
|---|---|---|
| arXiv metadata, set `cs`, titles and abstracts | CC0 1.0 | arXiv licence page ("A Creative Commons CC0 1.0 Universal Public Domain Dedication will apply to all metadata") and the arXiv API terms of use (descriptive metadata "includes fields such as title, abstract, authors"), both read on 28 November 2026 |

Harvested over OAI-PMH with one request at a time, at most one every 3.5 seconds, as the API terms ask. The service links each passage back to its arXiv abstract page. It does not claim endorsement by arXiv.

## Cluster components (run unmodified)

| Component | Version | Licence | Role |
|---|---|---|---|
| Qdrant | v1.20.2 (`-unprivileged` image) | Apache-2.0 | Vector database |
| Flux | v2.10.1 (source-controller and kustomize-controller v1.10.2) | Apache-2.0 | GitOps |
| Flagger | v1.45.0 | Apache-2.0 | Progressive delivery |
| Envoy Gateway | v1.10.0 | Apache-2.0 | Gateway API implementation |
| Envoy | v1.40.2 (distroless) | Apache-2.0 | Data plane |
| Gateway API CRDs | as shipped by Envoy Gateway v1.10.0 | Apache-2.0 | Routing API |
| Prometheus | v3.16.0 | Apache-2.0 | Metrics and alert rules |
| Alertmanager | v0.35.1 | Apache-2.0 | Alert routing |
| node-exporter | v1.13.1 | Apache-2.0 | Node metrics |
| Pushgateway | v1.11.4 | Apache-2.0 | Batch job metrics |
| kube-state-metrics | v2.20.0 | Apache-2.0 | Kubernetes object metrics |
| Grafana | 13.3.2 | AGPL-3.0 | Dashboards (unmodified) |
| SeaweedFS | 4.55 | Apache-2.0 | Local stand-in for the backup store |
| soft-serve | v0.12.4 | MIT | Local git server the local cluster follows |
| registry (distribution) | 3.1.2 | Apache-2.0 | Local image registry |
| Kubernetes (kind node image) | v1.37.0 | Apache-2.0 | Local cluster |
| k3s | v1.37.2+k3s1 | Apache-2.0 | Real cluster (not yet applied) |

MinIO was not used: its community edition has had no release since October 2025.

## Tools

| Tool | Version | Licence |
|---|---|---|
| kind | v0.33.0 | Apache-2.0 |
| kubectl | v1.37.3 | Apache-2.0 |
| flux CLI | v2.10.1 | Apache-2.0 |
| kubeconform | v0.8.0 | Apache-2.0 |
| kube-linter | v0.8.3 | Apache-2.0 |
| OpenTofu | v1.13.10 | MPL-2.0 |
| tflint | v0.66.0 | MPL-2.0 |
| gitleaks | v8.30.1 | MIT |
| trivy | v0.76.2 | Apache-2.0 |
| k6 | v2.4.0 | AGPL-3.0 (run unmodified) |
| hcloud provider | v1.70.2 | MPL-2.0 |
| random provider | v3.8.1 | MPL-2.0 |
| GitHub Actions: checkout v7, setup-python v7, upload-pages-artifact v5, deploy-pages v5 | | MIT |
