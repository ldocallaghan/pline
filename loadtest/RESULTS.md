# Load test results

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
