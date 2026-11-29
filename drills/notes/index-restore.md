What the run showed:

- While the index was gone, strict requests were refused with 503 `incomplete_result` and degraded requests were answered with no passages and every shard key named as missing. No strict request was answered complete after the deletion.
- The service answered complete again before the restore job finished: shard counts matched once the points were uploaded, and Qdrant searches segments that are not yet indexed exactly, only slower. p95 of complete answers rose while the index was being rebuilt.
- The restore took 469 s for 300,000 points (185 s upload, 265 s indexing, the rest the probe set check). Restore verification into the scratch Qdrant took 304 s.
- PlumblineIncompleteResults first fired during restore verification, before the deletion: loading 300,000 points into the scratch Qdrant used the same CPUs as the live service, and some shard queries passed their 500 ms timeout.

Changes to consider (not made in milestone 1):

- Run restore verification at a quiet hour (it is scheduled for 03:47 UTC) and give the scratch Qdrant a CPU limit, so verification cannot slow the live service.
- A restore from Qdrant snapshots would skip the index rebuild; the logical export was kept because it restores into any cluster layout (see DESIGN.md).
