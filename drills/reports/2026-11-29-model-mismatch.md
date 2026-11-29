# Drill: A new model is released to the query path while the index holds the old model's vectors

Run 2026-11-29 18:24:11 UTC on the local cluster. Machine: Intel(R) Xeon(R) Processor @ 2.10GHz, 4 vCPU, 15 GiB RAM, Linux 6.18.44-fc-v880.
Result: all assertions passed.

## What was done

A release commit changed the API image from one built with all-MiniLM-L6-v2 to one built with bge-small-en-v1.5. Both models produce 384-dimension vectors, so a dimension check would pass. The index version was left unchanged, so it still holds vectors from the old model.

## Timeline

| Time (UTC) | Offset | Event |
|---|---|---|
| 18:24:41 | +30 s | Built and pushed localhost:5001/plumbline-api:0.1.4-bge-small-en-v1.5 |
| 18:24:42 | +31 s | Release commit 9e137ff pushed to the branch the cluster follows |
| 18:26:03 | +112 s | Flagger started the canary analysis (Progressing) |
| 18:26:46 | +155 s | Alert PlumblineModelIndexMismatch firing |
| 18:27:32 | +201 s | Canary finished: Failed |
| 18:27:33 | +202 s | Branch reset to 45b1a15 |
| 18:28:39 | +269 s | Flux applied the revert; the API deployment matches the primary again |

## What the monitoring showed

- PlumblineModelIndexMismatch: firing at +155 s.
- Already firing before the drill: PodCrashLooping.

## Measurements

- primary image before: localhost:5001/plumbline-api:0.1.4-minilm-l6-v2
- canary phase: Failed
- minutes from push to rollback: 2.9
- canary conditions: ['Canary analysis failed, Deployment scaled to zero.']
- Flagger events: ['Promotion completed! Scaling down plumbline-api.plumbline', 'Halt plumbline-api.plumbline advancement pre-rollout check recall-gate failed {"pass":false,"index_version":"20261129a-me3dc6cb60a80","queries":500,"recall":{"n":499,"mean":0.9994,"min":0.9,"below_threshold":0},"problems":{"429:overloaded":1},"versions_seen":["","20261129a-me3dc6cb60a80"],"thresholds":{"mean":0.97,"per_query":0.8}}', 'Halt plumbline-api.plumbline advancement pre-rollout check recall-gate failed {"pass":false,"index_version":"20261129a-me3dc6cb60a80","queries":500,"recall":{"n":499,"mean":0.9992,"min":0.9,"below_threshold":0},"problems":{"429:overloaded":1},"versions_seen":["","20261129a-me3dc6cb60a80"],"thresholds":{"mean":0.97,"per_query":0.8}}', 'New revision detected! Scaling up plumbline-api.plumbline', 'Starting canary analysis for plumbline-api.plumbline', 'Halt plumbline-api.plumbline advancement pre-rollout check recall-gate failed {"pass":false,"reason":"canary answered 409 model_index_mismatch"}', 'Rolling back plumbline-api.plumbline failed checks threshold reached 2', 'Canary failed! Scaling down plumbline-api.plumbline']
- user traffic:
  - requests: 2787
  - by_outcome: {'200 complete': 2723, '429 overloaded': 64}
  - complete: 2723
  - degraded: 0
  - error_ratio: 0.0
  - complete_scored: 2723
  - complete_recall_mean: 0.9991
  - complete_recall_min: 0.9
  - complete_below_threshold: 0
  - degraded_recall_mean: None
  - complete_p50_ms: 41.1
  - complete_p95_ms: 74.2
  - complete_p99_ms: 120.5

## Assertions

| Assertion | Result | Detail |
|---|---|---|
| steady state before the fault | pass | 299 requests, error ratio 0.0, recall mean 0.9993 |
| every complete answer meets the per-query recall threshold | pass | 2723 complete answers scored, 0 below 0.8, minimum 0.9 |
| every degraded answer names its missing shards | pass | 0 degraded answers |
| the bad release was rolled back | pass | Failed |
| the primary kept the old image | pass | localhost:5001/plumbline-api:0.1.4-minilm-l6-v2 |
| users saw no errors (error ratio at most 1%) | pass | 0.0 |
| rollback reason matches the fault | pass | recall-gate |

## What was changed afterwards

No change to the service was needed: the recall gate received 409 `model_index_mismatch` from the canary before any user traffic reached it, and Flagger rolled the release back after two failed checks.

Changes to the drill itself: after a failed release the branch is reset, and the reset spec equals the last promoted one, so Flagger starts no new analysis and the canary stays `Failed` until the next release. The first version of the drill waited for `Succeeded` and timed out; it now waits until Flux has applied the reset.

Not done yet: the correct path for a model change, end to end. That path is to build a new index with the new model (`MODEL=bge-small-en-v1.5 scripts/index.sh <build id>`), let the load job register it, and change the image tag and `PLUMBLINE_INDEX_VERSION` in one commit. Embedding 300,000 passages with bge-small-en-v1.5 on the local machine was estimated at about three times the 3 hours the first model took, so it was left for later.
