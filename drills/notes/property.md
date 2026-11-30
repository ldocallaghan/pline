Run of 29 November: the property held. 7,015 answers marked complete were scored against exact ground truth and none was below the 0.8 threshold. The 9 answers marked degraded had a mean recall of 0.578, so marking them degraded was correct.

Run of 30 November, on release 0.1.6 with the same seed: the property held. 6,879 answers marked complete were scored and none was below 0.8. 66 answers were marked degraded, with a mean recall of 0.958, and 55 strict requests were refused with 503. The check of every replica's count left out no shard key during the run. Most shard keys were left out because the per-request count call failed: Prometheus counted 273 such failures from 03:14 to 03:31 UTC, which covers the whole run, and none from 19:48 to 20:05 UTC on 29 November, which covers the whole of that run. The cause of the extra count failures is not yet known.

With two replicas per shard key, a fault on one peer rarely leaves a shard key with no replica, so most faults produced no degraded answers at all. Degraded and incomplete answers came mostly from the steps that stacked a second fault on another peer, and from frozen peers that held connections open until the 500 ms shard timeout.

Change to consider: more sequences and more stacked faults would test the checks harder.

Correction made after review: this note first said that the unit-level property test covered silent data loss. Its in-memory cluster held one copy of each shard key, so no test had two replicas that differ, and that case was not covered (see DESIGN.md, "A short replica next to a whole one"). The in-memory cluster now has two replicas per shard key, and the property test includes a fault where one replica is short and its twin whole.
