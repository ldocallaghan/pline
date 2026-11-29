# Load test results

All runs went through the gateway on the local cluster: kind, one control plane node and three workers, on one machine (the machine line under the table). k6 ran on the same machine, so the service shares its 4 vCPUs with the load generator, Qdrant, Envoy and monitoring. The numbers describe this machine; the real cluster needs its own runs.

Index: `20261129a-me3dc6cb60a80` (300,000 passages, six shard keys, two replicas each). API: two pods. Queries: the 500 probe titles, picked at random.

## Runs

| Run | Admission per pod | What happened |
|---|---|---|
| `ramp-…17-26-40` | 4 in flight, queue 8, wait 100 ms | Complete answers levelled off at 29 to 35 a second with the nodes' CPU 93% to 97% busy. Admitted requests took p50 about 300 ms and p95 about 490 ms, and 40 answers were 503 incomplete. Rule 4 failed. |
| `ramp-…17-39-33` | 2 in flight, queue 2, wait 50 ms | The same throughput. p95 of admitted requests about 200 ms under overload. Still above the 150 ms target. |
| `ramp-…18-03-35` | 1 in flight, queue 1, wait 25 ms | Throughput levelled off at 28 to 29 complete answers a second. p95 of admitted requests stayed between 65 and 133 ms at every step up to 100 requests a second offered; the rest were refused with 429. |
| `steady-…18-07-00` | 1 in flight, queue 1, wait 25 ms | 20 requests a second for 3 minutes: 96.1% complete, 3.9% refused with 429, p95 76 ms, p99 103 ms. |
| `overload-…18-54-53` | 1 in flight, queue 1, wait 25 ms | The overload drill: 84 requests a second (three times capacity) for 3 minutes. 70.6% refused with 429; p95 of admitted requests 122 ms. Report: `drills/reports/2026-11-29-overload.md`. |

Per-step numbers for the ramp and steady runs, read from Prometheus at 30 second steps (complete answers per second, 429s per second, p50 and p95 of complete answers measured in the API, node CPU busy), are in `results/*.steps.txt`. One ramp run was stopped part way, because it ran against settings that a failed canary had left in place; its result was discarded.

## Capacity

On this machine: **28 complete answers a second** with two API pods, at p95 at or below 133 ms. At 20 requests a second (70% of capacity) p95 is 76 ms. The capacity used by the overload drill is 28.

Once the CPU is saturated, latency follows the number of searches in flight: Qdrant, Envoy and the API share the same CPUs, so a request that waits for CPU anywhere is slower. Lowering the number in flight kept admitted requests within the target.

## Weaknesses found

- With one search in flight and one queued per pod, 3.9% of requests were refused at 70% of capacity, because bursts find both slots taken. A deeper queue would refuse fewer and raise latency under overload. An adaptive limit that follows measured latency would do both; it is not built yet.
- The limits are tuned to this machine. The real cluster needs its own ramp before its objectives are stated.

<!-- generated table: change loadtest/summarise.py and run it again -->

Machine: Intel(R) Xeon(R) Processor @ 2.10GHz, 4 vCPU, 15 GiB RAM, Linux 6.18.44-fc-v880. k6 ran on the same machine as the cluster.

| Run | Scenario | Offered req/s | Sent req/s | Complete req/s | Requests | Complete | Degraded | 429 | 503 | Other errors | p50 ms | p95 ms | p99 ms |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `overload-2026-11-29T18-54-53-119Z` | overload | 84 | 84.0 | 24.7 | 15120 | 4440 | 0 | 10679 | 1 | 0 | 83 | 122 | 151 |
| `ramp-2026-11-29T17-26-40-253Z` | ramp | 150 | 79.6 | 28.7 | 39799 | 14356 | 0 | 25403 | 40 | 0 | 307 | 494 | 590 |
| `ramp-2026-11-29T17-39-33-679Z` | ramp | 100 | 53.1 | 26.5 | 26549 | 13256 | 0 | 13292 | 1 | 0 | 139 | 214 | 260 |
| `ramp-2026-11-29T18-03-35-574Z` | ramp | 100 | 53.1 | 23.9 | 26550 | 11946 | 0 | 14604 | 0 | 0 | 70 | 109 | 132 |
| `steady-2026-11-29T18-07-00-021Z` | steady | 20 | 20.0 | 19.2 | 3601 | 3459 | 0 | 142 | 0 | 0 | 45 | 76 | 103 |

Latency columns are for complete answers only, measured by k6 from the host through the gateway.
