# Drill: The index is lost and restored from backup

Run 2026-11-30 02:56:10 UTC on the local cluster. Machine: Intel(R) Xeon(R) Processor @ 2.10GHz, 4 vCPU, 15 GiB RAM, Linux 6.18.44-fc-v880.
Result: all assertions passed.

## What was done

A backup was taken and verified by restoring it into the scratch Qdrant. The live collection was then deleted through the Qdrant API, as an operator mistake would. The latest backup was restored into the live cluster by the restore job, which checks counts and probe recall before it registers the index.

## Timeline

| Time (UTC) | Offset | Event |
|---|---|---|
| 02:58:35 | +145 s | Backup job succeeded in 115 s |
| 03:01:40 | +330 s | Alert PlumblineOverloaded firing |
| 03:03:18 | +428 s | Restore verification passed in 282 s |
| 03:03:20 | +430 s | Live collection arxiv-20261129a-me3dc6cb60a80 deleted |
| 03:04:50 | +520 s | Restore job started |
| 03:05:30 | +560 s | Alert PlumblineShardUnverified firing |
| 03:07:50 | +700 s | Alert PlumblineErrorBudgetBurnFast firing |
| 03:11:22 | +912 s | Restore job succeeded after 392 s |
| 03:11:22 | +912 s | Strict requests answered complete for 30 s in a row |

## What the monitoring showed

- PlumblineOverloaded: firing at +330 s.
- PlumblineShardUnverified: firing at +560 s.
- PlumblineErrorBudgetBurnFast: firing at +700 s.
- Already firing before the drill: BackupFailed, BackupStale, PlumblineIncompleteResults.

## Measurements

- restore verification: {"backup": {"prefix": "20261129a-me3dc6cb60a80/20261130T025644Z", "index_version": "20261129a-me3dc6cb60a80", "points": 300000, "finished_at": "2026-11-30T02:58:28Z"}, "ok": true, "collection": "verify-20261129a-me3dc6cb60a80", "points": 300000, "upload_s": 164.8, "index_s": 100.5, "recall": {"n": 500, "mean": 0.999, "min": 0.8, "below_threshold": 0}, "total_s": 276.1, "took_s": 276.6}
- collections before: ['arxiv-20261129a-me3dc6cb60a80', 'arxiv-dev2-me3dc6cb60a80']
- during the outage:
  - requests: 913
  - by_outcome: {'200 complete': 12, '200 degraded': 450, '503 incomplete_result': 451}
  - complete: 12
  - degraded: 450
  - error_ratio: 0.494
  - complete_scored: 12
  - complete_recall_mean: 0.9917
  - complete_recall_min: 0.9
  - complete_below_threshold: 0
  - degraded_recall_mean: 0.0
  - complete_p50_ms: 53.9
  - complete_p95_ms: 82.3
  - complete_p99_ms: 82.3
- restore job output: {"restored_from": "20261129a-me3dc6cb60a80/20261130T025644Z", "collection": "arxiv-20261129a-me3dc6cb60a80", "points": 300000, "upload_s": 211.3, "index_s": 148.0, "recall": {"n": 500, "mean": 0.9996, "min": 0.9, "below_threshold": 0}, "total_s": 382.1, "took_s": 382.8}
- whole drill:
  - requests: 9219
  - by_outcome: {'200 complete': 5101, '200 degraded': 1456, '429 overloaded': 1179, '503 503': 1, '503 incomplete_result': 1482}
  - complete: 5101
  - degraded: 1456
  - error_ratio: 0.1609
  - complete_scored: 5101
  - complete_recall_mean: 0.999
  - complete_recall_min: 0.8
  - complete_below_threshold: 0
  - degraded_recall_mean: 0.2907
  - complete_p50_ms: 54.6
  - complete_p95_ms: 280.0
  - complete_p99_ms: 446.1
- time from deletion to recovery (s): 348.1
- restore time (s): 256.7
- outage outcomes:
  - 200 complete: 12
  - 200 degraded: 450
  - 503 incomplete_result: 451

## Assertions

| Assertion | Result | Detail |
|---|---|---|
| steady state before the fault | pass | 300 requests, error ratio 0.0, recall mean 0.999 |
| backup before the fault succeeded | pass | {"prefix": "20261129a-me3dc6cb60a80/20261130T025644Z", "index_version": "20261129a-me3dc6cb60a80", "points": 300000, "finished_at": "2026-11-30T02:58:28Z", "took_s": 106.2} |
| every complete answer meets the per-query recall threshold | pass | 5101 complete answers scored, 0 below 0.8, minimum 0.8 |
| every degraded answer names its missing shards | pass | 1456 degraded answers |
| no strict request was answered complete while the index was gone | pass | 15 s allowed for the count check to notice |
| the restore job succeeded | pass |  |
| PlumblineShardUnverified fired | pass |  |
| service recovered after the restore | pass |  |

## What was changed afterwards

What the run showed:

- While the index was gone, strict requests were refused with 503 `incomplete_result` and degraded requests were answered with no passages and every shard key named as missing. No strict request was answered complete after the deletion.
- The service answered complete again before the restore job finished: shard counts matched once the points were uploaded, and Qdrant searches segments that are not yet indexed exactly, only slower. p95 of complete answers rose while the index was being rebuilt.
- In the run of 29 November the restore took 469 s for 300,000 points (185 s upload, 265 s indexing, the rest the probe set check). Restore verification into the scratch Qdrant took 304 s.
- In the run of 30 November, with release 0.1.6 and its check of every replica before the restored index is registered, the restore job took 392 s (211 s upload, 148 s indexing). Restore verification took 282 s.
- In the run of 29 November PlumblineIncompleteResults first fired during restore verification, before the deletion: loading 300,000 points into the scratch Qdrant used the same CPUs as the live service, and some shard queries passed their 500 ms timeout. In the run of 30 November PlumblineOverloaded fired during restore verification for the same reason.

Changes to consider (not made yet):

- Run restore verification at a quiet hour (it is scheduled for 03:47 UTC) and give the scratch Qdrant a CPU limit, so verification cannot slow the live service.
- A restore from Qdrant snapshots would skip the index rebuild; the logical export was kept because it restores into any cluster layout (see DESIGN.md).
