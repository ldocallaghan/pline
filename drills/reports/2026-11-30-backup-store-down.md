# Drill: The backup store is unreachable

Run 2026-11-30 03:11:32 UTC on the local cluster. Machine: Intel(R) Xeon(R) Processor @ 2.10GHz, 4 vCPU, 15 GiB RAM, Linux 6.18.44-fc-v880.
Result: all assertions passed.

## What was done

Packets to and from the backup store's pod were dropped on every node with iptables, so the store could not be reached. A backup run was started during the outage. The rules were then removed and a second backup run started.

## Timeline

| Time (UTC) | Offset | Event |
|---|---|---|
| 03:12:04 | +32 s | Backup store cut off: packets to and from 10.244.3.7 dropped on every node |
| 03:12:23 | +51 s | Backup job during the outage failed after 19 s |
| 03:12:32 | +60 s | Alert BackupFailed firing |
| 03:12:33 | +61 s | BackupFailed alert firing |
| 03:12:35 | +64 s | Packet drop rules removed |
| 03:14:30 | +179 s | Backup job after the fix succeeded in 115 s |
| 03:14:30 | +179 s | BackupFailed alert cleared |

## What the monitoring showed

- BackupFailed: firing at +60 s.
- Already firing before the drill: PlumblineErrorBudgetBurnFast, PlumblineIncompleteResults.

## Measurements

- backup during the outage: {"error": "EndpointConnectionError", "detail": "Could not connect to the endpoint URL: \"http://s3.backup-store:8333/plumbline-backups/20261129a-me3dc6cb60a80/20261130T031206Z/shard-s0.npy\""}
- during the outage:
  - requests: 290
  - by_outcome: {'200 complete': 286, '429 overloaded': 4}
  - complete: 286
  - degraded: 0
  - error_ratio: 0.0
  - complete_scored: 286
  - complete_recall_mean: 0.9997
  - complete_recall_min: 0.9
  - complete_below_threshold: 0
  - degraded_recall_mean: None
  - complete_p50_ms: 44.4
  - complete_p95_ms: 79.4
  - complete_p99_ms: 97.2
- whole drill:
  - requests: 1785
  - by_outcome: {'200 complete': 1717, '429 overloaded': 68}
  - complete: 1717
  - degraded: 0
  - error_ratio: 0.0
  - complete_scored: 1717
  - complete_recall_mean: 0.9993
  - complete_recall_min: 0.8
  - complete_below_threshold: 0
  - degraded_recall_mean: None
  - complete_p50_ms: 49.8
  - complete_p95_ms: 94.9
  - complete_p99_ms: 122.9
- time from fix to a good backup (s): 115.0

## Assertions

| Assertion | Result | Detail |
|---|---|---|
| steady state before the fault | pass | 300 requests, error ratio 0.0, recall mean 1.0 |
| every complete answer meets the per-query recall threshold | pass | 1717 complete answers scored, 0 below 0.8, minimum 0.8 |
| every degraded answer names its missing shards | pass | 0 degraded answers |
| the backup during the outage failed and said so | pass |  |
| BackupFailed fired | pass |  |
| search was unaffected (error ratio 0) | pass |  |
| the backup after the fix succeeded | pass | {"prefix": "20261129a-me3dc6cb60a80/20261130T031238Z", "index_version": "20261129a-me3dc6cb60a80", "points": 300000, "finished_at": "2026-11-30T03:14:25Z", "took_s": 108.3} |
| BackupFailed cleared after the good backup | pass |  |

## What was changed afterwards

The first version of this drill applied a network policy that denied all ingress in the backup store's namespace. The backup job still succeeded: Kubernetes network policies only add permissions, and an existing policy already allowed the Plumbline namespaces. The drill now drops packets to and from the store's pod on every node with iptables, which is how a network fault behaves.

No change to the service was needed. The backup job failed within seconds and said why, the BackupFailed alert fired, search was unaffected, and the next run after the store returned succeeded and cleared the alert.
