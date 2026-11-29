Run 1 (`2026-11-29-bad-release-run1.md`): both bad releases were rolled back and users saw no errors. Release A (drops the best passage of every answer, still marked complete) failed the recall gate with mean recall 0.899 before any user traffic reached it. Release B added 250 ms to every search. It was also stopped by the recall gate, by the gate's 120 second time limit: 500 probe queries at that speed could not finish in time. The drill expected the latency check to stop it, so that assertion failed, although the rollback was correct.

Change after run 1: release B adds 150 ms, so that the gate finishes and the latency check on user traffic is exercised.

Run 2 (`2026-11-29-bad-release-run2.md`): release A was again stopped by the recall gate. Release B (150 ms added) was again stopped by the gate's time limit. The gate sent two queries at a time; when both reached the same canary pod, which admits one search, the second got 429 and waited a second before retrying. That made the gate's duration depend on how the Service spread its requests.

Change after run 2: the gate sends one query at a time, and Flagger waits up to 300 seconds for it (`deploy/apps/plumbline/base/checker.yaml`, `api.yaml`).

Run 3 (`2026-11-29-bad-release.md`): all assertions passed. Release A failed the recall gate (mean recall 0.899) and never received user traffic. Release B passed the gate, received 25% of user traffic, and was rolled back after two latency checks (p95 456 ms and 477 ms against the 150 ms limit). For about a minute a quarter of users received slow, correct answers; none received an error or a wrong answer marked complete.
