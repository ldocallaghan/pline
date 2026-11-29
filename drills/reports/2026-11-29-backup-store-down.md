# Drill: The backup store is unreachable

Run 2026-11-29 16:08:49 UTC on the local cluster. Machine: Intel(R) Xeon(R) Processor @ 2.10GHz, 4 vCPU, 15 GiB RAM, Linux 6.18.44-fc-v880.
Result: all assertions passed.

## What was done

Packets to and from the backup store's pod were dropped on every node with iptables, so the store could not be reached. A backup run was started during the outage. The rules were then removed and a second backup run started.

## Timeline

| Time (UTC) | Offset | Event |
|---|---|---|
| 16:09:23 | +34 s | Backup store cut off: packets to and from 10.244.3.20 dropped on every node |
| 16:09:39 | +50 s | Backup job during the outage failed after 16 s |
| 16:09:49 | +60 s | Alert BackupFailed firing |
| 16:09:49 | +60 s | BackupFailed alert firing |
| 16:09:54 | +65 s | Packet drop rules removed |
| 16:10:39 | +110 s | Backup job after the fix succeeded in 45 s |
| 16:10:49 | +120 s | BackupFailed alert cleared |

## What the monitoring showed

- BackupFailed: firing at +60 s.

## Measurements

- backup during the outage: {"error": "EndpointConnectionError", "detail": "Could not connect to the endpoint URL: \"http://s3.backup-store:8333/plumbline-backups/dev2-me3dc6cb60a80/20261129T160926Z/shard-s0.npy\""}
- during the outage:
  - requests: 265
  - by_outcome: {'200 complete': 265}
  - complete: 265
  - degraded: 0
  - error_ratio: 0.0
  - complete_scored: 265
  - complete_recall_mean: 0.9977
  - complete_recall_min: 0.8
  - complete_below_threshold: 0
  - degraded_recall_mean: None
  - complete_p50_ms: 61.7
  - complete_p95_ms: 181.6
  - complete_p99_ms: 251.9
- whole drill:
  - requests: 1203
  - by_outcome: {'200 complete': 1203}
  - complete: 1203
  - degraded: 0
  - error_ratio: 0.0
  - complete_scored: 1203
  - complete_recall_mean: 0.9987
  - complete_recall_min: 0.8
  - complete_below_threshold: 0
  - degraded_recall_mean: None
  - complete_p50_ms: 66.2
  - complete_p95_ms: 189.9
  - complete_p99_ms: 285.4
- time from fix to a good backup (s): 55.6

## Assertions

| Assertion | Result | Detail |
|---|---|---|
| steady state before the fault | pass | 298 requests, error ratio 0.0, recall mean 0.9987 |
| every complete answer meets the per-query recall threshold | pass | 1203 complete answers scored, 0 below 0.8, minimum 0.8 |
| every degraded answer names its missing shards | pass | 0 degraded answers |
| the backup during the outage failed and said so | pass |  |
| BackupFailed fired | pass |  |
| search was unaffected (error ratio 0) | pass |  |
| the backup after the fix succeeded | pass | {"prefix": "dev2-me3dc6cb60a80/20261129T160957Z", "index_version": "dev2-me3dc6cb60a80", "points": 90000, "finished_at": "2026-11-29T16:10:33Z", "took_s": 37.4} |
| BackupFailed cleared after the good backup | pass |  |

## What was changed afterwards

Not yet written.
