The property held: 7,015 answers marked complete were scored against exact ground truth and none was below the 0.8 threshold. The 9 answers marked degraded had a mean recall of 0.578, so marking them degraded was correct.

With two replicas per shard key, a fault on one peer rarely leaves a shard key with no replica, so most faults produced no degraded answers at all. Degraded and incomplete answers came mostly from the steps that stacked a second fault on another peer, and from frozen peers that held connections open until the 500 ms shard timeout.

Change to consider: more sequences and more stacked faults would test the checks harder.

Correction made after review: this note first said that the unit-level property test covered silent data loss. Its in-memory cluster held one copy of each shard key, so no test had two replicas that differ, and that case was not covered (see DESIGN.md, "A short replica next to a whole one"). The in-memory cluster now has two replicas per shard key, and the property test includes a fault where one replica is short and its twin whole.
