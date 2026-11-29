# Drill: The index is lost and restored from backup

Run 2026-11-29 16:27:53 UTC on the local cluster. Machine: Intel(R) Xeon(R) Processor @ 2.10GHz, 4 vCPU, 15 GiB RAM, Linux 6.18.44-fc-v880.
Result: all assertions passed.

## What was done

A backup was taken and verified by restoring it into the scratch Qdrant. The live collection was then deleted through the Qdrant API, as an operator mistake would. The latest backup was restored into the live cluster by the restore job, which checks counts and probe recall before it registers the index.

## Timeline

| Time (UTC) | Offset | Event |
|---|---|---|
| 16:29:05 | +72 s | Backup job succeeded in 42 s |
| 16:31:00 | +187 s | Restore verification passed in 115 s |
| 16:31:03 | +189 s | Live collection arxiv-dev2-me3dc6cb60a80 deleted |
| 16:32:33 | +280 s | Restore job started |
| 16:33:09 | +316 s | Alert PlumblineShardUnverified firing |
| 16:34:09 | +376 s | Alert PlumblineIncompleteResults firing |
| 16:34:19 | +386 s | Alert PlumblineErrorBudgetBurnFast firing |
| 16:34:57 | +424 s | Restore job succeeded after 144 s |
| 16:35:17 | +444 s | Strict requests answered complete for 30 s in a row |

## What the monitoring showed

- PlumblineShardUnverified: firing at +316 s.
- PlumblineIncompleteResults: firing at +376 s.
- PlumblineErrorBudgetBurnFast: firing at +386 s.

## Measurements

- restore verification: {"backup": {"prefix": "dev2-me3dc6cb60a80/20261129T162826Z", "index_version": "dev2-me3dc6cb60a80", "points": 90000, "finished_at": "2026-11-29T16:29:00Z"}, "ok": true, "collection": "verify-dev2-me3dc6cb60a80", "points": 90000, "upload_s": 56.3, "index_s": 42.3, "recall": {"n": 200, "mean": 1.0, "min": 1.0, "below_threshold": 0}, "total_s": 107.4, "took_s": 107.9}
- collections before: ['arxiv-dev2-me3dc6cb60a80']
- during the outage:
  - requests: 912
  - by_outcome: {'200 complete': 11, '200 degraded': 451, '503 incomplete_result': 450}
  - complete: 11
  - degraded: 451
  - error_ratio: 0.4934
  - complete_scored: 11
  - complete_recall_mean: 0.9818
  - complete_recall_min: 0.8
  - complete_below_threshold: 0
  - degraded_recall_mean: 0.0
  - complete_p50_ms: 50.4
  - complete_p95_ms: 77.8
  - complete_p99_ms: 77.8
- restore job output: {"restored_from": "dev2-me3dc6cb60a80/20261129T162826Z", "collection": "arxiv-dev2-me3dc6cb60a80", "points": 90000, "upload_s": 77.5, "index_s": 42.7, "recall": {"n": 200, "mean": 1.0, "min": 1.0, "below_threshold": 0}, "total_s": 137.1, "took_s": 137.5}
- whole drill:
  - requests: 4540
  - by_outcome: {'200 complete': 2681, '200 degraded': 910, '429 overloaded': 16, '503 incomplete_result': 933}
  - complete: 2681
  - degraded: 910
  - error_ratio: 0.2055
  - complete_scored: 2681
  - complete_recall_mean: 0.9989
  - complete_recall_min: 0.8
  - complete_below_threshold: 0
  - degraded_recall_mean: 0.2162
  - complete_p50_ms: 68.4
  - complete_p95_ms: 442.5
  - complete_p99_ms: 677.5
- time from deletion to recovery (s): 223.8
- restore time (s): 132.5
- outage outcomes:
  - 200 complete: 11
  - 200 degraded: 451
  - 503 incomplete_result: 450

## Assertions

| Assertion | Result | Detail |
|---|---|---|
| steady state before the fault | pass | 300 requests, error ratio 0.0, recall mean 0.9987 |
| backup before the fault succeeded | pass | {"prefix": "dev2-me3dc6cb60a80/20261129T162826Z", "index_version": "dev2-me3dc6cb60a80", "points": 90000, "finished_at": "2026-11-29T16:29:00Z", "took_s": 33.9} |
| every complete answer meets the per-query recall threshold | pass | 2681 complete answers scored, 0 below 0.8, minimum 0.8 |
| every degraded answer names its missing shards | pass | 910 degraded answers |
| no strict request was answered complete while the index was gone | pass | 15 s allowed for the count check to notice |
| the restore job succeeded | pass |  |
| PlumblineShardUnverified fired | pass |  |
| service recovered after the restore | pass |  |

## What was changed afterwards

Not yet written.
