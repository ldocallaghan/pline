# Drill: Property test: random fault sequences

Run 2026-11-30 16:26:14 UTC on the local cluster. Machine: Intel(R) Xeon(R) Processor @ 2.10GHz, 4 vCPU, 15 GiB RAM, Linux 6.18.44-fc-v880.
Result: all assertions passed.

## What was done

4 sequences of 3 faults, seed 1. Each step picks a fault (crash, freeze, partition or full disk) and a Qdrant peer at random, holds it for 45 to 75 seconds, heals it, and waits for every Qdrant pod to be ready. Some steps stack a second fault on another peer before healing the first, so two peers can be faulty at once. Traffic ran at 8 requests a second through the gateway; half allowed degraded answers. Property: every 200 answer meets the per-query recall threshold of 0.8 against exact ground truth, or is marked degraded.

## Timeline

| Time (UTC) | Offset | Event |
|---|---|---|
| 16:26:15 | +0 s | sequence 1 step 1: freeze on qdrant-2 (plumbline-worker3) |
| 16:27:23 | +68 s | sequence 1 step 1: healed |
| 16:27:25 | +70 s | sequence 1 step 2: partition on qdrant-0 (plumbline-worker2) |
| 16:28:25 | +131 s | sequence 1 step 2: healed |
| 16:28:41 | +147 s | sequence 1 step 3: disk-full on qdrant-0 (plumbline-worker2) |
| 16:28:58 | +163 s | sequence 1 step 3: also crash on qdrant-2 (plumbline-worker3) |
| 16:29:49 | +215 s | Alert QdrantDiskFull firing |
| 16:30:06 | +231 s | sequence 1 step 3: healed |
| 16:30:06 | +232 s | sequence 2 step 1: crash on qdrant-2 (plumbline-worker3) |
| 16:31:13 | +298 s | sequence 2 step 1: healed |
| 16:31:13 | +299 s | sequence 2 step 2: freeze on qdrant-2 (plumbline-worker3) |
| 16:32:25 | +371 s | sequence 2 step 2: healed |
| 16:32:25 | +371 s | sequence 2 step 3: crash on qdrant-0 (plumbline-worker2) |
| 16:32:51 | +397 s | sequence 2 step 3: also partition on qdrant-1 (plumbline-worker) |
| 16:33:50 | +456 s | sequence 2 step 3: healed |
| 16:34:06 | +471 s | sequence 3 step 1: freeze on qdrant-1 (plumbline-worker) |
| 16:35:07 | +532 s | sequence 3 step 1: healed |
| 16:35:07 | +533 s | sequence 3 step 2: disk-full on qdrant-1 (plumbline-worker) |
| 16:36:02 | +588 s | sequence 3 step 2: healed |
| 16:36:03 | +588 s | sequence 3 step 3: freeze on qdrant-1 (plumbline-worker) |
| 16:37:16 | +661 s | sequence 3 step 3: healed |
| 16:37:16 | +662 s | sequence 4 step 1: disk-full on qdrant-2 (plumbline-worker3) |
| 16:38:04 | +710 s | sequence 4 step 1: healed |
| 16:38:06 | +712 s | sequence 4 step 2: partition on qdrant-0 (plumbline-worker2) |
| 16:39:20 | +785 s | Alert QdrantNodeDown firing |
| 16:39:20 | +786 s | sequence 4 step 2: healed |
| 16:39:41 | +806 s | sequence 4 step 3: disk-full on qdrant-2 (plumbline-worker3) |
| 16:40:46 | +872 s | sequence 4 step 3: healed |

## What the monitoring showed

- QdrantDiskFull: firing at +215 s.
- QdrantNodeDown: firing at +785 s.
- Already firing before the drill: PlumblineIncompleteResults, PodCrashLooping, RestoreVerifyFailed.

## Measurements

- faults applied:
  - crash: 3
  - freeze: 4
  - partition: 3
  - disk-full: 4
- traffic:
  - requests: 7253
  - by_outcome: {'200 complete': 6992, '200 degraded': 43, '429 overloaded': 168, '503 incomplete_result': 50}
  - complete: 6992
  - degraded: 43
  - error_ratio: 0.0069
  - complete_scored: 6992
  - complete_recall_mean: 0.9991
  - complete_recall_min: 0.8
  - complete_below_threshold: 0
  - degraded_recall_mean: 0.8744
  - complete_p50_ms: 38.0
  - complete_p95_ms: 63.4
  - complete_p99_ms: 83.7

## Assertions

| Assertion | Result | Detail |
|---|---|---|
| service recovered after the last fault | pass |  |
| every complete answer meets the per-query recall threshold | pass | 6992 complete answers scored, 0 below 0.8, minimum 0.8 |
| every degraded answer names its missing shards | pass | 43 degraded answers |
| the property held: no 200 answer was marked complete below the recall threshold | pass | 6992 complete answers scored, 43 degraded |
| faults produced degraded or refused answers (the test exercised the rule) | pass |  |

## What was changed afterwards

Run of 29 November: the property held. 7,015 answers marked complete were scored against exact ground truth and none was below the 0.8 threshold. The 9 answers marked degraded had a mean recall of 0.578, so marking them degraded was correct.

Run of 30 November, on release 0.1.6 with the same seed: the property held. 6,879 answers marked complete were scored and none was below 0.8. 66 answers were marked degraded, with a mean recall of 0.958, and 55 strict requests were refused with 503. The check of every replica's count left out no shard key during the run. Most shard keys were left out because the last background count had failed. The background check counts every shard key every 5 seconds, and when a count fails it records the reason `count failed`. A count made beside a query that fails is recorded as `error`. The metric `plumbline_shard_failures_total` rose by 273 with reason `count failed` and by 48 with reason `error` from 03:14 to 03:31 UTC, which covers the whole run. From 19:48 to 20:05 UTC on 29 November, which covers the whole of that run, it rose by 0 with reason `count failed` and by 79 with reason `error`. Each step of the metric is one shard key left out of one answer, so 273 is the number of times a shard key was left out. Release 0.1.6 did not record how many background counts failed.

Six runs of 30 November, on release 0.1.7 with the same seed, to find the cause. Release 0.1.7 counts failed background counts by exception class (`plumbline_verify_count_failures_total`) and times each round of the background check (`plumbline_verify_round_duration_seconds`). Three runs were as deployed. Three ran with `PLUMBLINE_QDRANT_PEERS` empty on the API pods, which turns the replica check off. The two kinds alternated, and each run started on new API pods. The property held in all six: no answer marked complete was below 0.8. The counts below are summed over both API pods from Prometheus samples taken during each run.

| Run | Replica check | Failed background counts | Rounds over 1 s | Steps with reason `count failed` | Report |
|---|---|---|---|---|---|
| 1 | on | 11 | 122 | 422 | `2026-11-30-property-run1-check-on.md` |
| 2 | off | 9 | 7 | 234 | `2026-11-30-property-run2-check-off.md` |
| 3 | on | 9 | 120 | 373 | `2026-11-30-property-run3-check-on.md` |
| 4 | off | 13 | 4 | 414 | `2026-11-30-property-run4-check-off.md` |
| 5 | on | 0 | 123 | 0 | `2026-11-30-property-run5-check-on.md` |
| 6 | off | 11 | 4 | 331 | `2026-11-30-property-run6-check-off.md` |

- Every failed background count was a `TimeoutError`: the count gave up after its 2 s timeout. All 53 happened while a Qdrant peer was partitioned or frozen: 23 during a crash stacked with a partition, 22 during a partition and 8 during a freeze. None happened during a crash alone or a full disk.
- The replica check does not raise the number of failed counts: 20 over the three runs with it, 33 over the three runs without it. The number varies from run to run on the same seed. Run 5, with the check on, had no failed count and no step with reason `count failed`, like the run of 29 November. The 273 steps of the earlier run of 30 November and the 0 of 29 November both fall within this spread.
- The replica check lengthens the time a key stays out after a failed count. Each round of the background check also reads every peer's replica counts, and a partitioned or frozen peer holds the round until its 2 s timeout. The round applies its results only when it ends, so a key whose count has recovered stays out until then. With the check on, 120 to 123 rounds per run took over 1 s; with it off, 4 to 7. Each failed count left its key out of about 40 answers with the check on (795 steps for 20 failed counts) and about 30 with it off (979 steps for 33).

With two replicas per shard key, a fault on one peer rarely leaves a shard key with no replica, so most faults produced no degraded answers at all. Degraded and incomplete answers came mostly from the steps that stacked a second fault on another peer, and from frozen peers that held connections open until the 500 ms shard timeout.

Change to consider: more sequences and more stacked faults would test the checks harder.

Correction made after review: this note first said that the unit-level property test covered silent data loss. Its in-memory cluster held one copy of each shard key, so no test had two replicas that differ, and that case was not covered (see DESIGN.md, "A short replica next to a whole one"). The in-memory cluster now has two replicas per shard key, and the property test includes a fault where one replica is short and its twin whole.
