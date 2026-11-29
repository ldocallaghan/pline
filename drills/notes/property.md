The property held: 7,015 answers marked complete were scored against exact ground truth and none was below the 0.8 threshold. The 9 answers marked degraded had a mean recall of 0.578, so marking them degraded was correct.

With two replicas per shard key, a fault on one peer rarely leaves a shard key with no replica, so most faults produced no degraded answers at all. Degraded and incomplete answers came mostly from the steps that stacked a second fault on another peer, and from frozen peers that held connections open until the 500 ms shard timeout.

Change to consider: more sequences, more stacked faults and a fault that silently empties a replica would test the count checks harder; the unit-level property test covers silent data loss with an in-memory cluster.
