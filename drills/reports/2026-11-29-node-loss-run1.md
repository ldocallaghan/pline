# Drill: A node is lost

Run 2026-11-29 16:10:56 UTC on the local cluster. Machine: Intel(R) Xeon(R) Processor @ 2.10GHz, 4 vCPU, 15 GiB RAM, Linux 6.18.44-fc-v880.
Result: one or more assertions failed.

## What was done

A worker node running a Qdrant peer and an API pod was killed with `docker kill`, which stops it at once with no shutdown. After four minutes it was started again. Traffic at 10 requests a second ran through the gateway the whole time; half of the requests allowed degraded answers.

## Timeline

| Time (UTC) | Offset | Event |
|---|---|---|
| 16:11:27 | +31 s | Node plumbline-worker2 killed |
| 16:15:27 | +272 s | Node plumbline-worker2 started again |
| 16:15:27 | +272 s | Qdrant disk mounted again on the node |
| 16:15:54 | +298 s | All Qdrant pods ready (26 s after the node started) |
| 16:16:09 | +313 s | Strict requests answered complete for 30 s in a row |

## What the monitoring showed

- No alert fired.

## Measurements

- node: plumbline-worker2
- during the fault:
  - requests: 2410
  - by_outcome: {'200 complete': 2151, '200 degraded': 1, '503 503': 258}
  - complete: 2151
  - degraded: 1
  - error_ratio: 0.1071
  - complete_scored: 2151
  - complete_recall_mean: 0.9986
  - complete_recall_min: 0.8
  - complete_below_threshold: 0
  - degraded_recall_mean: 0.1
  - complete_p50_ms: 51.2
  - complete_p95_ms: 87.4
  - complete_p99_ms: 128.7
- whole drill:
  - requests: 3431
  - by_outcome: {'200 complete': 3157, '200 degraded': 3, '429 overloaded': 9, '503 503': 258, '503 incomplete_result': 4}
  - complete: 3157
  - degraded: 3
  - error_ratio: 0.0764
  - complete_scored: 3157
  - complete_recall_mean: 0.9987
  - complete_recall_min: 0.8
  - complete_below_threshold: 0
  - degraded_recall_mean: 0.4333
  - complete_p50_ms: 52.4
  - complete_p95_ms: 107.2
  - complete_p99_ms: 222.2
- time to recover after the node returned (s): 6.8

## Assertions

| Assertion | Result | Detail |
|---|---|---|
| steady state before the fault | pass | 299 requests, error ratio 0.0, recall mean 0.9987 |
| every complete answer meets the per-query recall threshold | pass | 3157 complete answers scored, 0 below 0.8, minimum 0.8 |
| every degraded answer names its missing shards | pass | 3 degraded answers |
| service stayed available while the node was down (error ratio at most 5%) | fail | error ratio 0.1071 over 2410 requests |
| KubeNodeNotReady fired | fail |  |
| QdrantNodeDown fired | fail |  |
| service recovered within 15 minutes of the node returning | pass |  |

## What was changed afterwards

Not yet written.
