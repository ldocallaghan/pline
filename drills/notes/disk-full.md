What the runs showed: reads were not affected. Every answer during the fault was complete (or refused with 429 by admission control), and QdrantDiskFull fired about 75 seconds after the disk filled, QdrantDiskFilling soon after.

The write attempt during the fault did not give a clear answer. In the debug run on the provisional index, creating a collection replicated to all three peers returned 500 and the upsert returned 200; in the recorded run the create returned 200 and the upsert 404. Qdrant does not report clearly which peer failed. Since the index is written only by the load job, which checks exact counts on every shard key before it registers an index, a write that half fails cannot reach users.

The first recorded run failed its steady state check because an image build on the same machine slowed one shard query past its timeout; the run was repeated with nothing else running.

Change to consider: the load job should check free disk space on every Qdrant peer before it starts, and refuse to load an index that would not fit.
