The admission limits were changed before this drill, after load tests showed that admitted requests became slow once the CPU was saturated (`loadtest/RESULTS.md`): from 4 searches in flight and 8 queued per pod, to 1 in flight and 1 queued with a 25 ms wait.

What the run showed: at three times capacity, 71% of requests were refused at once with 429 and a Retry-After header, admitted requests kept p95 at 122 ms, and the service answered normally as soon as the load stopped.

Weakness that remains: the limits are fixed numbers tuned to this machine. Below capacity they also refuse some bursts (3.9% at 70% of capacity). An adaptive limit that follows measured latency would carry over to other machines; it is not built yet.
