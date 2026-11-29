# Drill: The index is lost and restored from backup

Run 2026-11-29 18:34:09 UTC on the local cluster. Machine: Intel(R) Xeon(R) Processor @ 2.10GHz, 4 vCPU, 15 GiB RAM, Linux 6.18.44-fc-v880.
Result: all assertions passed.

## What was done

A backup was taken and verified by restoring it into the scratch Qdrant. The live collection was then deleted through the Qdrant API, as an operator mistake would. The latest backup was restored into the live cluster by the restore job, which checks counts and probe recall before it registers the index.

## Timeline

| Time (UTC) | Offset | Event |
|---|---|---|
| 18:36:29 | +140 s | Backup job succeeded in 109 s |
| 18:38:40 | +270 s | Alert PlumblineIncompleteResults firing |
| 18:41:40 | +451 s | Restore verification passed in 311 s |
| 18:41:42 | +453 s | Live collection arxiv-20261129a-me3dc6cb60a80 deleted |
| 18:43:12 | +543 s | Restore job started |
| 18:44:00 | +590 s | Alert PlumblineShardUnverified firing |
| 18:51:11 | +1022 s | Restore job succeeded after 479 s |
| 18:51:11 | +1022 s | Strict requests answered complete for 30 s in a row |

## What the monitoring showed

- PlumblineIncompleteResults: firing at +270 s.
- PlumblineShardUnverified: firing at +590 s.

## Measurements

- restore verification: {"backup": {"prefix": "20261129a-me3dc6cb60a80/20261129T183442Z", "index_version": "20261129a-me3dc6cb60a80", "points": 300000, "finished_at": "2026-11-29T18:36:25Z"}, "ok": true, "collection": "verify-20261129a-me3dc6cb60a80", "points": 300000, "upload_s": 161.6, "index_s": 128.8, "recall": {"n": 500, "mean": 0.9994, "min": 0.9, "below_threshold": 0}, "total_s": 303.2, "took_s": 303.9}
- collections before: ['arxiv-20261129a-me3dc6cb60a80', 'arxiv-dev2-me3dc6cb60a80']
- during the outage:
  - requests: 911
  - by_outcome: {'200 complete': 9, '200 degraded': 462, '503 incomplete_result': 440}
  - complete: 9
  - degraded: 462
  - error_ratio: 0.483
  - complete_scored: 9
  - complete_recall_mean: 1.0
  - complete_recall_min: 1.0
  - complete_below_threshold: 0
  - degraded_recall_mean: 0.0
  - complete_p50_ms: 56.7
  - complete_p95_ms: 82.0
  - complete_p99_ms: 82.0
- restore job output: {"restored_from": "20261129a-me3dc6cb60a80/20261129T183442Z", "collection": "arxiv-20261129a-me3dc6cb60a80", "points": 300000, "upload_s": 185.0, "index_s": 264.5, "recall": {"n": 500, "mean": 0.9992, "min": 0.9, "below_threshold": 0}, "total_s": 468.8, "took_s": 469.4}
- whole drill:
  - requests: 10318
  - by_outcome: {'200 complete': 5513, '200 degraded': 1346, '429 overloaded': 2109, '503 incomplete_result': 1350}
  - complete: 5513
  - degraded: 1346
  - error_ratio: 0.1308
  - complete_scored: 5513
  - complete_recall_mean: 0.9994
  - complete_recall_min: 0.9
  - complete_below_threshold: 0
  - degraded_recall_mean: 0.2827
  - complete_p50_ms: 63.9
  - complete_p95_ms: 389.0
  - complete_p99_ms: 537.2
- time from deletion to recovery (s): 480.6
- restore time (s): 389.3
- outage outcomes:
  - 200 complete: 9
  - 200 degraded: 462
  - 503 incomplete_result: 440

## Assertions

| Assertion | Result | Detail |
|---|---|---|
| steady state before the fault | pass | 300 requests, error ratio 0.0, recall mean 0.9993 |
| backup before the fault succeeded | pass | {"prefix": "20261129a-me3dc6cb60a80/20261129T183442Z", "index_version": "20261129a-me3dc6cb60a80", "points": 300000, "finished_at": "2026-11-29T18:36:25Z", "took_s": 103.5} |
| every complete answer meets the per-query recall threshold | pass | 5513 complete answers scored, 0 below 0.8, minimum 0.9 |
| every degraded answer names its missing shards | pass | 1346 degraded answers |
| no strict request was answered complete while the index was gone | pass | 15 s allowed for the count check to notice |
| the restore job succeeded | pass |  |
| PlumblineShardUnverified fired | pass |  |
| service recovered after the restore | pass |  |

## What was changed afterwards

What the run showed:

- While the index was gone, strict requests were refused with 503 `incomplete_result` and degraded requests were answered with no passages and every shard key named as missing. No strict request was answered complete after the deletion.
- The service answered complete again before the restore job finished: shard counts matched once the points were uploaded, and Qdrant searches segments that are not yet indexed exactly, only slower. p95 of complete answers rose while the index was being rebuilt.
- The restore took 469 s for 300,000 points (185 s upload, 265 s indexing, the rest the probe set check). Restore verification into the scratch Qdrant took 304 s.
- PlumblineIncompleteResults first fired during restore verification, before the deletion: loading 300,000 points into the scratch Qdrant used the same CPUs as the live service, and some shard queries passed their 500 ms timeout.

Changes to consider (not made in milestone 1):

- Run restore verification at a quiet hour (it is scheduled for 03:47 UTC) and give the scratch Qdrant a CPU limit, so verification cannot slow the live service.
- A restore from Qdrant snapshots would skip the index rebuild; the logical export was kept because it restores into any cluster layout (see DESIGN.md).
