# Drill: A bad API release is deployed

Run 2026-11-29 18:58:46 UTC on the local cluster. Machine: Intel(R) Xeon(R) Processor @ 2.10GHz, 4 vCPU, 15 GiB RAM, Linux 6.18.44-fc-v880.
Result: one or more assertions failed.

## What was done

Two bad releases were pushed one after the other, each as a commit that changed the API image tag on the branch the cluster follows. Release A carries a merge bug (drills/patches/bad-ranking.patch): it drops each answer's best passage, and every answer is still marked complete. Release B adds 250 ms to every search (drills/patches/slow.patch). Both images were built straight from the patched source, without CI, to test the promotion checks on their own.

## Timeline

| Time (UTC) | Offset | Event |
|---|---|---|
| 18:59:19 | +33 s | Built and pushed localhost:5001/plumbline-api:0.1.4-bad-ranking |
| 18:59:20 | +34 s | Release commit 8574411 pushed to the branch the cluster follows |
| 19:00:35 | +109 s | Flagger started the canary analysis (Progressing) |
| 19:02:34 | +228 s | Canary finished: Failed |
| 19:02:35 | +229 s | Branch reset to e665610 |
| 19:03:42 | +296 s | Flux applied the revert; the API deployment matches the primary again |
| 19:03:52 | +306 s | Release A finished; starting release B |
| 19:04:24 | +338 s | Built and pushed localhost:5001/plumbline-api:0.1.4-slow |
| 19:04:26 | +340 s | Release commit 0852ddd pushed to the branch the cluster follows |
| 19:05:35 | +409 s | Flagger started the canary analysis (Progressing) |
| 19:10:05 | +679 s | Canary finished: Failed |
| 19:10:06 | +680 s | Branch reset to e665610 |
| 19:11:13 | +747 s | Flux applied the revert; the API deployment matches the primary again |

## What the monitoring showed

- No alert fired.
- Already firing before the drill: PlumblineOverloaded.

## Measurements

- release A:
  - primary image before: localhost:5001/plumbline-api:0.1.4-minilm-l6-v2
  - canary phase: Failed
  - minutes from push to rollback: 3.3
  - canary conditions: ['Canary analysis failed, Deployment scaled to zero.']
  - Flagger events: ['New revision detected! Scaling up plumbline-api.plumbline', 'Starting canary analysis for plumbline-api.plumbline', 'Halt plumbline-api.plumbline advancement pre-rollout check recall-gate failed {"pass":false,"reason":"canary answered 409 model_index_mismatch"}', 'Rolling back plumbline-api.plumbline failed checks threshold reached 2', 'Canary failed! Scaling down plumbline-api.plumbline', 'Halt plumbline-api.plumbline advancement pre-rollout check recall-gate failed {"pass":false,"index_version":"20261129a-me3dc6cb60a80","queries":500,"recall":{"n":500,"mean":0.8992,"min":0.7,"below_threshold":1},"problems":{},"versions_seen":["20261129a-me3dc6cb60a80"],"thresholds":{"mean":0.97,"per_query":0.8}}', 'Halt plumbline-api.plumbline advancement pre-rollout check recall-gate failed {"pass":false,"index_version":"20261129a-me3dc6cb60a80","queries":500,"recall":{"n":500,"mean":0.8994,"min":0.8,"below_threshold":0},"problems":{},"versions_seen":["20261129a-me3dc6cb60a80"],"thresholds":{"mean":0.97,"per_query":0.8}}']
  - user traffic: {'requests': 3061, 'by_outcome': {'200 complete': 2824, '429 overloaded': 237}, 'complete': 2824, 'degraded': 0, 'error_ratio': 0.0, 'complete_scored': 2824, 'complete_recall_mean': 0.9987, 'complete_recall_min': 0.8, 'complete_below_threshold': 0, 'degraded_recall_mean': None, 'complete_p50_ms': 61.0, 'complete_p95_ms': 142.5, 'complete_p99_ms': 196.6}
- release B:
  - primary image before: localhost:5001/plumbline-api:0.1.4-minilm-l6-v2
  - canary phase: Failed
  - minutes from push to rollback: 5.7
  - canary conditions: ['Canary analysis failed, Deployment scaled to zero.']
  - Flagger events: ['New revision detected! Scaling up plumbline-api.plumbline', 'Starting canary analysis for plumbline-api.plumbline', 'Halt plumbline-api.plumbline advancement pre-rollout check recall-gate failed {"pass":false,"reason":"canary answered 409 model_index_mismatch"}', 'Rolling back plumbline-api.plumbline failed checks threshold reached 2', 'Canary failed! Scaling down plumbline-api.plumbline', 'Halt plumbline-api.plumbline advancement pre-rollout check recall-gate failed {"pass":false,"index_version":"20261129a-me3dc6cb60a80","queries":500,"recall":{"n":500,"mean":0.8992,"min":0.7,"below_threshold":1},"problems":{},"versions_seen":["20261129a-me3dc6cb60a80"],"thresholds":{"mean":0.97,"per_query":0.8}}', 'Halt plumbline-api.plumbline advancement pre-rollout check recall-gate failed {"pass":false,"index_version":"20261129a-me3dc6cb60a80","queries":500,"recall":{"n":500,"mean":0.8994,"min":0.8,"below_threshold":0},"problems":{},"versions_seen":["20261129a-me3dc6cb60a80"],"thresholds":{"mean":0.97,"per_query":0.8}}', 'Halt plumbline-api.plumbline advancement pre-rollout check recall-gate failed POST http://plumbline-checker.plumbline:8080/gate/recall giving up after 1 attempt(s): Post "http://plumbline-checker.plumbline:8080/gate/recall": context deadline exceeded (Client.Timeout exceeded while awaiting headers)']
  - user traffic: {'requests': 4507, 'by_outcome': {'200 complete': 4316, '429 overloaded': 191}, 'complete': 4316, 'degraded': 0, 'error_ratio': 0.0, 'complete_scored': 4316, 'complete_recall_mean': 0.9987, 'complete_recall_min': 0.8, 'complete_below_threshold': 0, 'degraded_recall_mean': None, 'complete_p50_ms': 53.6, 'complete_p95_ms': 104.3, 'complete_p99_ms': 156.5}

## Assertions

| Assertion | Result | Detail |
|---|---|---|
| steady state before the fault | pass | 300 requests, error ratio 0.0, recall mean 0.9993 |
| every complete answer meets the per-query recall threshold | pass | 2824 complete answers scored, 0 below 0.8, minimum 0.8 |
| every degraded answer names its missing shards | pass | 0 degraded answers |
| the bad release was rolled back | pass | Failed |
| the primary kept the old image | pass | localhost:5001/plumbline-api:0.1.4-minilm-l6-v2 |
| users saw no errors (error ratio at most 1%) | pass | 0.0 |
| rollback reason matches the fault | pass | recall-gate |
| release B: steady state before the fault | pass | 299 requests, error ratio 0.0, recall mean 0.9993 |
| release B: every complete answer meets the per-query recall threshold | pass | 4316 complete answers scored, 0 below 0.8, minimum 0.8 |
| release B: every degraded answer names its missing shards | pass | 0 degraded answers |
| release B: the bad release was rolled back | pass | Failed |
| release B: the primary kept the old image | pass | localhost:5001/plumbline-api:0.1.4-minilm-l6-v2 |
| release B: users saw no errors (error ratio at most 1%) | pass | 0.0 |
| release B: rollback reason matches the fault | fail | latency-p95 |

## What was changed afterwards

Run 1 (`2026-11-29-bad-release-run1.md`): both bad releases were rolled back and users saw no errors. Release A (drops the best passage of every answer, still marked complete) failed the recall gate with mean recall 0.899 before any user traffic reached it. Release B added 250 ms to every search. It was also stopped by the recall gate, by the gate's 120 second time limit: 500 probe queries at that speed could not finish in time. The drill expected the latency check to stop it, so that assertion failed, although the rollback was correct.

Change after run 1: release B adds 150 ms, so that the gate finishes and the latency check on user traffic is exercised.

Run 2 (`2026-11-29-bad-release-run2.md`): release A was again stopped by the recall gate. Release B (150 ms added) was again stopped by the gate's time limit. The gate sent two queries at a time; when both reached the same canary pod, which admits one search, the second got 429 and waited a second before retrying. That made the gate's duration depend on how the Service spread its requests.

Change after run 2: the gate sends one query at a time, and Flagger waits up to 300 seconds for it (`deploy/apps/plumbline/base/checker.yaml`, `api.yaml`).

Run 3 (`2026-11-29-bad-release.md`): all assertions passed. Release A failed the recall gate (mean recall 0.899) and never received user traffic. Release B passed the gate, received 25% of user traffic, and was rolled back after two latency checks (p95 456 ms and 477 ms against the 150 ms limit). For about a minute a quarter of users received slow, correct answers; none received an error or a wrong answer marked complete.
