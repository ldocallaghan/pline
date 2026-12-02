# Design

This file records each decision, its reason and its cost. Measured numbers come from the files named next to them.

## What the service does

Plumbline answers `POST /v1/search {"q": "...", "k": 10}` over 300,000 arXiv computer science abstracts. The API embeds the query with a small model on CPU, searches a replicated Qdrant cluster, and returns the passages together with:

- the fingerprint of the model that embedded the query;
- the index version it searched and the model fingerprint recorded for that index;
- whether the result is `complete` or `degraded`, and which shard keys are missing.

## Cluster layout

**Local cluster.** kind with one control plane node and three workers. One command, `scripts/up.sh`, creates the cluster, a local image registry and a local git server, installs Flux, and lets Flux apply everything under `deploy/`.

**Real cluster (written and validated; nothing applied yet).** Three Hetzner Cloud servers running k3s, defined in `infra/hetzner`. One edge node has public addresses and runs the k3s server. Two data nodes have no public address at all; they reach the internet through NAT on the edge node.

| Decision | Reason | Cost |
|---|---|---|
| Three nodes | Qdrant's consensus needs a majority of peers, and two replicas of each shard key must sit on different nodes. Three is the smallest count that tolerates the loss of one node. | Three servers' rent. |
| Data nodes without public addresses | The database, dashboards and admin interfaces cannot be reached from the internet because nothing on those nodes has a public address. It also saves two IPv4 charges. | All egress from the data nodes depends on the edge node. If the edge node is lost, the data nodes cannot pull new images until it returns. |
| k3s on the real cluster, kind locally | k3s runs the control plane in one process on a 4 GB server. kind runs real Kubernetes nodes in containers on a laptop. | The two distributions differ in small ways (storage class, load balancer). The manifests keep those differences in the overlays. |
| Monitoring and Envoy on the control plane node | Losing a worker must not take alerting or a gateway pod with it (both found in the node loss drill). On the real cluster this is the edge node; if it is lost, the public endpoint goes too, and the outside probe records that. | Prometheus, Alertmanager and kube-state-metrics compete with the k3s server for the edge node's memory. |
| Gateway retries and passive ejection | A search has no side effects, so a request whose connection failed is retried on another pod, and a pod that refuses connections is taken out of rotation for 30 seconds. Answers from the API, 503 and 429 included, do not count against a pod. | Up to two extra attempts per request when a pod is lost. |
| OpenTofu | Terraform has been under the Business Source Licence since version 1.6, which is not an open-source licence. OpenTofu is MPL-2.0 and reads the same configuration language. It also encrypts state and plan files, which matters here because the state holds the k3s join token. | A smaller provider ecosystem than Terraform. The two providers used here (hcloud, random) are published for both. |

## Replication and consistency

The index is one Qdrant collection with **custom sharding**: six shard keys (`s0` to `s5`), one shard each, **replication factor 2**, placed across three Qdrant peers. A point's shard key is its id modulo six.

The API queries **each shard key separately**, in parallel, and merges the results itself. This is the central design choice.

| Decision | Reason | Cost |
|---|---|---|
| One request per shard key | When every replica of a shard is down, Qdrant fails the whole query (tested on v1.20.2: "2 of 2 read operations failed"). That is safe but gives no partial answer. Querying shard keys one by one tells the API exactly which shard keys answered, so it can return a result marked degraded, or refuse with 503, and name what is missing. | Six HTTP calls per search where Qdrant would make the fan-out internally. |
| The list of shard keys comes from the index manifest | A shard key that has disappeared from the cluster still counts as missing. Qdrant's own view of the cluster cannot hide it. | The manifest must be correct; it is checked at load time. |
| An exact count per shard key with every query | A shard key whose points are missing from every replica answers queries without error. Counting the points in each shard key beside each query, and comparing with the manifest, catches this on the request that would have been wrong. A background check every 5 seconds also marks shard keys whose counts fail. | Six more calls per search. The count runs in parallel with the query, so it adds load on Qdrant and no latency. Measured cost: see `loadtest/RESULTS.md`. |
| A check of every replica's own count, every second | The query and the count for one shard key can be answered by different replicas. If one replica lost points on disk and its twin is whole, the count can come from the whole one and the hits from the short one, so the per-request count does not see the loss. Each Qdrant peer reports the point count of every replica it holds (`/collections/<name>/cluster`); the API reads all peers every second and marks a shard key when any Active replica differs from the manifest. The load, restore and backup jobs make the same check and refuse to go on. | Three small requests a second per API pod. While a replica is damaged, every strict search is refused (every search needs every shard key); degraded answers are still served. The repair is in RUNBOOK.md. |
| Writes use `write_consistency_factor: 1` | The index is written once, by the load job, and never changed. Reads do not depend on write quorum. | A replica that missed a write would differ from its peer. The load job checks exact counts on every shard key before it registers the index. |
| HNSW with m=32, ef_construct=256, search ef=256 | The first build used m=16 and ef=128. One probe query of 200 scored recall 0.7, so the load job refused to register the index. Measured on that index: ef 64 and 128 left that query at 0.7; ef 256 gave 0.8; ef 512 gave 0.9. The rebuilt graph with m=32 and ef=256 passed with no query below 0.8. | A larger graph in memory and slower builds. Search at ef=256 costs more CPU per query than ef=128. |

### A short replica next to a whole one

The drills did not find this case; a review did. It was reproduced on Qdrant 1.20.2 with `tests/integration/divergent_replica.py`: three peers, six shard keys of 1,000 points, two replicas each. One replica of shard key `s2` lost one of its two segments on disk and its write-ahead log was emptied. After the peer restarted, Qdrant reported both replicas as Active, one with 500 points and one with 1,000, and the collection as green.

- Before the replica check, entering through the peer that holds no `s2` replica: 380 of 2,000 searches were answered complete; 112 of them missed at least one true neighbour, 8 were below the 0.8 recall threshold and the worst scored 0.6.
- Asking Qdrant for read consistency did not help. Of 200 searches of `s2` through that peer, 111 returned a wrong top 10 with the default setting, 120 with `majority` and 107 with `all`.
- With the replica check: 0 of 2,000 answered complete through any of the three peers, all refused with 503.
- After the repair in RUNBOOK.md (drop the short replica, copy the whole one back, 3 seconds): 2,000 of 2,000 complete and correct.

The outputs are in `docs/divergent-replica/`.

What remains: damage on disk becomes visible when a peer loads its segments at start. Between that moment and the next replica check, at most a second later, a search can still be answered from the short replica and marked complete. A peer that the API cannot reach is not checked; a damaged replica there would matter only if other peers can reach it while the API cannot.

## Model and index versions

An **index version** is `<build id>-m<first 12 hex characters of the model fingerprint>`, for example `20261129a-me3dc6cb60a80`. The collection is named `arxiv-<index version>`. A registry collection in Qdrant stores each index's manifest: full model fingerprint, shard keys, exact count per shard key, HNSW settings, corpus details and the probe set's exact neighbours.

The **model fingerprint** is a sha256 over the ONNX weights' hash, the tokenizer's hash, the pooling, the normalisation, the truncation length and the query prefix. Two embedders with the same fingerprint map the same text to the same vector.

At start-up each API pod reads the manifest for its configured index version and compares:

1. the index version's short fingerprint with its own;
2. the manifest's full fingerprint with its own;
3. the vector dimension.

If any differ, the pod stays ready but answers every search with **409 `model_index_mismatch`**, naming both fingerprints. It never sends a query to that index.

| Decision | Reason | Cost |
|---|---|---|
| The model is part of the API image | A model change is a release, so it goes through the same canary and checks as code. | An image per model (about 220 MB compressed). |
| The fingerprint is in the collection name | A collection built by one model cannot be mistaken for another model's collection, even if the registry is lost. | Long collection names. |
| Refuse with 409 and stay ready | The error reaches the canary analysis and the recall gate as a failure, so Flagger rolls back. A pod that was simply not ready would look like a slow start. | None measured. |
| Both test models have 384 dimensions | It shows that a dimension check alone does not catch a model change. | None. |

## Promotion checks

A deploy is a commit to the branch the cluster follows. Flux applies it. Any change to the API's pod template (image, model, index version, settings) starts a Flagger canary through the Gateway API:

1. **Recall gate, before any user traffic.** Flagger calls the checker's `/gate/recall`. The checker sends every probe query to the canary Service directly and scores each answer against exact ground truth for the index version the canary names. It passes only if every answer is 200 and complete, every answer names the same registered index version, mean recall@10 is at least 0.97, and no query is below 0.8.
2. **Traffic steps.** 25% then 50% of user traffic goes to the canary. At each 30 second step Flagger checks, over the last minute of canary traffic: error ratio (5xx, 409 and incomplete) at most 1%, and p95 latency of complete answers at most 150 ms. A sample of 50 probe queries runs against the canary at each step.
3. Two failed checks roll the canary back. No person is involved.

The gate's own requests carry a header and are labelled `traffic="gate"` in the metrics. The latency and error checks and the service objectives count user traffic only. Without this, the gate's burst of queries counted as user latency and rolled back a good release (see "Operating history" below).

A new index goes through the same path: `scripts/index.sh` builds it, loads it with a Job that registers it only after its exact counts and probe recall pass, and then a commit changes `PLUMBLINE_INDEX_VERSION`.

| Decision | Reason | Cost |
|---|---|---|
| The gate stays within admission limits | It sends one query at a time and retries 429 answers after their Retry-After time; Flagger waits up to 300 seconds for it. A gate that sent 4 at a time failed a good release on its own refusals, and one that sent 2 at a time stopped a slow release by running out of time before the latency check could. | The gate takes longer on each release. |
| Gate before traffic | A release that returns wrong passages with status 200 looks healthy to error and latency checks. Only recall against ground truth catches it. | 18 seconds per release for 500 queries at 4 at a time (measured on the promotion of index 20261129a); one at a time takes longer. |
| Exact ground truth by brute force | Recall is measured against the true nearest neighbours, so the measure does not depend on the system it measures. | Ground truth must be recomputed for each index build. It takes seconds at this size. |
| Ties at the boundary | A returned passage counts if it is in the exact top 10, or in the next 5 with a score within 1e-5 of the 10th. Scores reported by the service are never used, so a service that returns wrong passages with made-up scores cannot pass. | Five extra neighbours stored per probe query. |

## Overload behaviour

Each API pod admits 1 search at a time. One more may wait, for at most 25 ms. Anything beyond that is refused at once with **429** and a `Retry-After` value of 1 to 5 seconds. The gateway adds a limit of 400 requests a second per Envoy replica to stop floods; it sits above the service's capacity so that admission control decides which requests to refuse.

These limits came from load tests on the local machine (`loadtest/RESULTS.md`). The first limits (4 in flight and 8 queued per pod) let admitted requests reach p95 490 ms once the CPU was saturated; 2 and 2 gave about 200 ms; 1 and 1 kept p95 at or below 133 ms up to 100 requests a second offered, with throughput at 28 complete answers a second.

| Decision | Reason | Cost |
|---|---|---|
| Refuse early, with a short queue | Accepted requests keep to the latency target because little work waits for CPU. | At 70% of capacity, 3.9% of requests were refused because bursts found both slots taken. An adaptive limit that follows measured latency would refuse fewer; it is not built yet. |
| No CPU limit on API pods | CPU throttling adds latency in bursts, and admission control already bounds the work a pod takes on. | A pod can use spare CPU on its node, so capacity measured on an idle node can be higher than on a busy one. |

Measured capacity and the overload drill: `loadtest/RESULTS.md` and `drills/reports/*-overload.md`.

## Backup and restore

A backup is an export of the live collection through Qdrant's scroll API, written to the object store in the same format as an index artefact: vectors as `.npy`, payloads as gzipped JSON lines, the probe set, and a manifest with sha256 checksums. A `latest.json` pointer is written last.

A scheduled job restores the latest backup into a scratch Qdrant in its own namespace, checks exact counts and probe recall, records the time taken and pushes the result to Prometheus. **A backup counts only after this check passes.** Alerts fire when the last verified restore is more than 26 hours old or the last one failed.

| Decision | Reason | Cost |
|---|---|---|
| A logical export of the points | Qdrant snapshots in distributed mode are per shard and per node, and restoring them needs the same shard layout. The logical export restores into any Qdrant, including a single scratch peer, and the restore uses the same code as an index load. | The index graph is rebuilt on restore, which is slower than loading a snapshot. Measured time: `drills/reports/*-index-restore.md`. |
| Backups every 6 hours, verification daily | The index changes only when a new version is loaded, so backups protect against loss of the store. There are no recent writes to lose between backups. | Storage for several copies: the 300,000 passage artefact is 584 MB. |
| Off-cluster store | A backup in the same cluster is lost with the cluster. Locally, SeaweedFS stands in for it in its own namespace; on the real cluster the store is Hetzner Object Storage. | One more service to pay for. |

## What the probe can and cannot see

There are two probes.

**The in-cluster prober** (part of the checker) sends 4 probe queries a second through the gateway and scores every answer. It feeds the recall alerts.

**The outside probe** (`probe/probe.py`) is built to run on GitHub's runners every five minutes, send 20 probe queries to the public API, and append one record per run to the `status` branch. It is not running yet: the public API does not exist, and the schedule in `.github/workflows/probe.yml` is commented out until it does. The status page is built from these records alone and served by GitHub Pages, so it works when the cluster is down.

The outside probe sees what a user sees: DNS, TLS, the network path, the gateway, the API and Qdrant together. It cannot see:

- which component failed (a 503 looks the same whether a shard key or the API is at fault);
- anything between runs (a fault shorter than five minutes can fall between two runs);
- queries other than the probe set (recall is measured on 500 fixed queries; user queries are not scored);
- its own gaps: GitHub may start scheduled runs late or skip them. The page draws hours with no runs as gaps and reports probe coverage as a percentage.

## Service level objectives

Set from the load test and drill measurements. The values in the alert rules and on the status page are:

- **Availability:** 99.5% of user requests over 30 days answered without a server error, a model mismatch or an incomplete result. 429 refusals are counted separately.
- **Latency:** p95 of complete answers at or below 150 ms, at the request rate in `loadtest/RESULTS.md`.
- **Recall:** mean recall@10 on the probe set at or above 0.97 over 15 minutes, and no answer marked complete below 0.8.

## Privacy

The query travels in the request body, so it is not in any URL or access log. The service does not log query text (a test checks this). It sets no cookies. The status page loads no scripts, fonts or images from elsewhere.

## Operating history

- **Index dev1 refused by its own load check.** One probe query scored 0.7 at ef=128. Settings were changed (see "Replication and consistency") and dev2 passed.
- **First canary stuck in initialisation.** The first commit named an index version that was never built. Flagger copied that spec into the primary, which could never become ready. Fix: `scripts/up.sh` now loads the index named in git before the API needs it. The stuck canary was deleted and initialised again.
- **Gateway unreachable from the host.** Envoy Gateway's Service used `externalTrafficPolicy: Local`, and the kind node that maps the host port runs no Envoy pod. Changed to `Cluster` on the local cluster.
- **Good releases 0.1.1 and 0.1.2 rolled back on latency.** For 0.1.1 the recall gate's burst counted as user latency (688 ms p95). For 0.1.2 the host was saturated by the corpus embedding job (load average 17 on 4 CPUs), and every pod, the primary included, was slow (215 ms canary p95, 237 ms overall). Fixes: gate traffic labelled and filtered; latency measured again on an idle host.
- **Checker reported a model mismatch.** The checker imported the API's metrics module, which registered the API's gauges with a value of 0. It now defines its own constants.
- **Flux held every app change back for about 20 minutes.** Changing the Pushgateway from a rolling update to Recreate failed server-side validation, and everything that depends on monitoring waited. The alert meant to catch this counted controller errors, which Flux does not raise for a failed apply, so it did not fire. Fixes: a rolling update with no surge for the Pushgateway, and an alert on Flux objects that stay not ready (kube-state-metrics custom resource metrics).
- **Node loss drill, run 1, failed two assertions.** 10.7% of requests failed while a node was down, all bare 503s from Envoy sending to the lost API pod; and no alert fired because Prometheus ran on the lost node. Fixes: gateway retries on connection failure, passive ejection of failing pods, monitoring on the control plane node. See `drills/notes/node-loss.md`.
- **A failed canary kept two idle pods.** Flagger scaled the canary to zero; Flux set it back to the manifest's `replicas: 2`. Fix: the replica count moved to a HorizontalPodAutoscaler that Flagger reads.
- **The local backup store ran out of memory** during a 584 MB artefact upload (OOMKilled at 1 GiB). Fixes: a 2 GiB limit and two upload parts in flight.
- **Admission limits were too loose for shared CPU**, and then the gate tripped the tighter limits. See "Overload behaviour".
- **Node loss drill, run 2,** failed again at 11.8%: the lost worker also ran one of the two Envoy pods. Fix: Envoy runs on the control plane node. Run 3 passed with 1.5%.
- **Bad release drill, runs 1 and 2:** the slow release was stopped by the recall gate's time limit before the latency check ran. Fix: the gate sends one query at a time and has 300 seconds. Run 3 stopped it on latency.
- **The canary failure alert could never fire.** Prometheus moves a scraped metric's own `namespace` label to `exported_namespace`, and the alert filtered on `namespace`. Found on a dashboard screenshot. Fix: filter on `exported_namespace`.
- **Shard failure reasons carried counts in a metric label**, so the label had no bound. Fix: the label keeps only the reason's class.
- **Two MPL-2.0 libraries in the image.** httpx needs certifi, and tokenizers pulls in tqdm through its optional model-hub client. The service now uses aiohttp and the standard library, and installs a full lock file without optional chains.
- **Qdrant started with no data after the host restarted.** The host running the local cluster was off from about 20:20 UTC on 29 November to 01:17 UTC on 30 November, so the probe has no runs for that period and the status page shows it as a gap. When the kind nodes started again, nothing mounted the disk image that holds Qdrant's data. All three peers started on empty directories and formed a new cluster with no collections. The API stayed not ready and refused searches with 503, the backup job refused to run, and BackupFailed, BackupStale and both error budget alerts fired. The disk images were intact. Qdrant was stopped, the disks mounted and Qdrant started again. On that start the liveness probe stopped each Qdrant pod once while it loaded its collections. Complete answers resumed at 02:19 UTC, and the next probe run scored recall 1.0 on 20 of 20 queries. Fixes: a systemd unit on each node mounts the disk before the kubelet starts; Qdrant on the local cluster does not start unless a marker file on the disk is present; a startup probe gives Qdrant 5 minutes to load before the liveness probe applies.

## What was left out

- **Authentication on the API.** The API is public and read-only. Abuse is limited by rate limits only.
- **Writes and updates to the index.** Indexes are immutable; a new corpus means a new index version.
- **Autoscaling.** Replica counts are fixed in the manifests. Capacity changes are commits.
- **A second region.** One location; the loss of the location is the loss of the service until it is rebuilt from the repository and the backup store.
- **Alert delivery.** Alertmanager groups alerts but sends them nowhere yet. A receiver chosen by the operator comes with the real cluster.
- **The correct model change, end to end.** The model change drill shows the mismatch refused and rolled back. A full index with the second model has not been built yet, because embedding 300,000 passages with it takes about three times as long as with the first model on the local machine.
