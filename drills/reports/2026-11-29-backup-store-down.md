# Drill: The backup store is unreachable

Run 2026-11-29 18:55:18 UTC on the local cluster. Machine: Intel(R) Xeon(R) Processor @ 2.10GHz, 4 vCPU, 15 GiB RAM, Linux 6.18.44-fc-v880.
Result: all assertions passed.

## What was done

Packets to and from the backup store's pod were dropped on every node with iptables, so the store could not be reached. A backup run was started during the outage. The rules were then removed and a second backup run started.

## Timeline

| Time (UTC) | Offset | Event |
|---|---|---|
| 18:55:51 | +33 s | Backup store cut off: packets to and from 10.244.3.34 dropped on every node |
| 18:56:14 | +56 s | Backup job during the outage failed after 22 s |
| 18:56:18 | +60 s | Alert BackupFailed firing |
| 18:56:18 | +60 s | Alert PlumblineOverloaded firing |
| 18:56:19 | +61 s | BackupFailed alert firing |
| 18:56:21 | +63 s | Packet drop rules removed |
| 18:58:29 | +191 s | Backup job after the fix succeeded in 128 s |
| 18:58:29 | +191 s | BackupFailed alert cleared |

## What the monitoring showed

- PlumblineOverloaded: firing at +60 s.
- BackupFailed: firing at +60 s.
- Already firing before the drill: PlumblineIncompleteResults.

## Measurements

- backup during the outage: {"error": "EndpointConnectionError", "detail": "Could not connect to the endpoint URL: \"http://s3.backup-store:8333/plumbline-backups/20261129a-me3dc6cb60a80/20261129T185554Z/shard-s0.npy\""}
- during the outage:
  - requests: 276
  - by_outcome: {'200 complete': 268, '429 overloaded': 8}
  - complete: 268
  - degraded: 0
  - error_ratio: 0.0
  - complete_scored: 268
  - complete_recall_mean: 0.9996
  - complete_recall_min: 0.9
  - complete_below_threshold: 0
  - degraded_recall_mean: None
  - complete_p50_ms: 56.5
  - complete_p95_ms: 106.0
  - complete_p99_ms: 138.4
- whole drill:
  - requests: 1912
  - by_outcome: {'200 complete': 1783, '429 overloaded': 129}
  - complete: 1783
  - degraded: 0
  - error_ratio: 0.0
  - complete_scored: 1783
  - complete_recall_mean: 0.9988
  - complete_recall_min: 0.8
  - complete_below_threshold: 0
  - degraded_recall_mean: None
  - complete_p50_ms: 64.5
  - complete_p95_ms: 125.9
  - complete_p99_ms: 166.8
- time from fix to a good backup (s): 128.1

## Assertions

| Assertion | Result | Detail |
|---|---|---|
| steady state before the fault | pass | 300 requests, error ratio 0.0, recall mean 0.9993 |
| every complete answer meets the per-query recall threshold | pass | 1783 complete answers scored, 0 below 0.8, minimum 0.8 |
| every degraded answer names its missing shards | pass | 0 degraded answers |
| the backup during the outage failed and said so | pass |  |
| BackupFailed fired | pass |  |
| search was unaffected (error ratio 0) | pass |  |
| the backup after the fix succeeded | pass | {"prefix": "20261129a-me3dc6cb60a80/20261129T185624Z", "index_version": "20261129a-me3dc6cb60a80", "points": 300000, "finished_at": "2026-11-29T18:58:25Z", "took_s": 121.3} |
| BackupFailed cleared after the good backup | pass |  |

## What was changed afterwards

The first version of this drill applied a network policy that denied all ingress in the backup store's namespace. The backup job still succeeded: Kubernetes network policies only add permissions, and an existing policy already allowed the Plumbline namespaces. The drill now drops packets to and from the store's pod on every node with iptables, which is how a network fault behaves.

No change to the service was needed. The backup job failed within seconds and said why, the BackupFailed alert fired, search was unaffected, and the next run after the store returned succeeded and cleared the alert.
