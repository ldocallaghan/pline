# Runbook

One entry per alert. Each alert's `runbook_url` points at its heading here.

Commands assume `kubectl` points at the cluster. On the local cluster, Grafana is at http://localhost:3000, Prometheus at http://localhost:9090 and Alertmanager at http://localhost:9093. On the real cluster, reach them with `kubectl -n monitoring port-forward svc/grafana 3000` and the same for the others.

Useful views:

- Grafana, "Plumbline service": objectives, traffic, correctness, capacity, releases.
- Grafana, "Plumbline data and platform": Qdrant, backups, nodes, firing alerts.
- `kubectl -n plumbline get canary,pods -o wide`
- `curl -s localhost:8080/v1/info | jq` (local) shows the model, index and any unverified shard keys.

## PlumblineErrorBudgetBurnFast

**Meaning.** Over both the last hour and the last five minutes, more than 7.2% of counted requests failed. Counted requests are all user requests except 429 refusals. Failures are 5xx answers, 409 mismatches and 503 incomplete results. At this rate the 30-day budget of 0.5% is gone in about two days.

**First checks.**

1. Grafana "Plumbline service", panel "Requests by status code". Note which code is rising.
2. 503 with `incomplete_result`: go to [PlumblineIncompleteResults](#plumblineincompleteresults).
3. 409: go to [PlumblineModelIndexMismatch](#plumblinemodelindexmismatch).
4. 500 or 502: `kubectl -n plumbline logs deploy/plumbline-api-primary --tail=100` and `kubectl -n plumbline get pods`.
5. Check for a release in progress: `kubectl -n plumbline get canary plumbline-api`.

**Actions.** If a release started the errors and Flagger has not rolled it back, revert the release commit and push. If Qdrant is the cause, follow the Qdrant entries below.

## PlumblineErrorBudgetBurnSlow

**Meaning.** Over six hours and over the last 30 minutes, more than 3% of counted requests failed. The budget lasts about five days at this rate.

**First checks.** As for [PlumblineErrorBudgetBurnFast](#plumblineerrorbudgetburnfast). A slow burn often comes from one pod or one shard key: check "Shard keys left out of results" and the per-pod error rate with `sum by (pod, code) (rate(plumbline_requests_total{traffic="user"}[30m]))`.

**Actions.** Restart a single faulty pod with `kubectl -n plumbline delete pod <pod>`. Open an incident report if the burn lasts more than a day.

## PlumblineLatencyHigh

**Meaning.** p95 latency of complete user searches has been above 150 ms for 10 minutes.

**First checks.**

1. "Embedding p95" and "Per shard query p95" on the service dashboard. The slower of the two is the cause.
2. Node CPU on the data dashboard. A busy node slows every pod on it.
3. `kubectl top pods -n plumbline` if metrics-server is installed, or the "API pod CPU" panel.

**Actions.** If embedding is slow, the API pods are short of CPU: add a replica in `deploy/apps/plumbline/base/api.yaml` and push. If shard queries are slow, check Qdrant CPU and memory, and whether an optimiser is running (`/collections/<name>` reports `optimizer_status`).

## PlumblineOverloaded

**Meaning.** More than 5% of user searches were refused with 429 for 10 minutes. Admission control is working; demand is above capacity.

**First checks.** "Admission" panel: active, waiting and rejected. "Requests by result": is the load from one source? The gateway rate limit stops floods above 400 requests a second per Envoy replica.

**Actions.** If the demand is genuine, add API replicas. The measured capacity per pod is in `loadtest/RESULTS.md`. If one client causes it, block or limit that client at the gateway.

## PlumblineCompleteResultBelowRecall

**Meaning.** The in-cluster prober received an answer marked complete whose recall@10 against exact ground truth was below 0.8. This breaks the service's main promise. It is the most serious alert.

**First checks.**

1. `kubectl -n plumbline logs deploy/plumbline-checker | grep "below recall threshold"` gives the probe query id.
2. Which pod answered? Compare the time with `plumbline_build_info` and canary state.
3. Did the index change? `curl -s localhost:8080/v1/info | jq .index`.

**Actions.** If a release is in progress, revert it. If not, take the case to Qdrant: run the probe set against the index directly (`plumbline.loader.probe_recall`) to see whether the index or the API is at fault. Write an incident report in every case.

## PlumblineProbeRecallLow

**Meaning.** Mean recall@10 of complete probe answers over 15 minutes is below 0.97.

**First checks.** As for [PlumblineCompleteResultBelowRecall](#plumblinecompleteresultbelowrecall). Also check that `PLUMBLINE_SEARCH_EF` was not lowered in a recent commit.

**Actions.** Revert the change that lowered recall. If no change is found, rebuild the index from its artefact with `scripts/index.sh` and a new build id, and promote it.

## PlumblineModelIndexMismatch

**Meaning.** An API pod's model fingerprint differs from the model fingerprint of the index it is configured to serve. The pod refuses every search with 409.

**First checks.** `curl -s localhost:8080/v1/info | jq '.model, .index.model_fingerprint'` and `kubectl -n plumbline get canary plumbline-api`. A canary pod with a new model and an old index version triggers this during analysis, and Flagger rolls it back.

**Actions.** A model change needs a new index built with that model. Build and load it with `MODEL=<model> scripts/index.sh <build id>`, then change the image tag and `PLUMBLINE_INDEX_VERSION` together in one commit. See `drills/reports/*-model-mismatch.md`.

## PlumblineShardUnverified

**Meaning.** For two minutes, an exact count of one shard key did not match the index manifest, a count failed, or one replica of the shard key holds a different number of points from the manifest (reason starting `replica:`). Answers that need this shard key are refused or marked degraded.

**First checks.**

1. `curl -s localhost:8080/v1/info | jq .unverified_shards` names the shard key and the reason.
2. `kubectl -n plumbline get pods -l app=qdrant -o wide`. A missing peer means a replica is down.
3. Each peer's view of its own replicas, with their point counts:

```
for i in 0 1 2; do
  kubectl -n plumbline exec deploy/plumbline-checker -- python -c "
from plumbline.qdrant import _SyncHTTP
from plumbline.secrets import read_secret
q = _SyncHTTP('http://qdrant-$i.qdrant-headless.plumbline.svc:6333', {'api-key': read_secret('PLUMBLINE_QDRANT_API_KEY')}, 10)
print('qdrant-$i', q.get('/collections/<collection>/cluster').text)"
done
```

**Actions.** If a peer is down, see [QdrantNodeDown](#qdrantnodedown).

If the reason starts with `replica:`, one replica is short and its twin is whole. Repair it from the whole one: note the `shard_id` and the `peer_id` of the short replica (step 3), and the `peer_id` of a peer whose replica of the same shard has the right count. Then, through any peer:

```
POST /collections/<collection>/cluster {"drop_replica": {"shard_id": <id>, "peer_id": <short peer>}}
POST /collections/<collection>/cluster {"replicate_shard": {"shard_id": <id>, "from_peer_id": <whole peer>, "to_peer_id": <short peer>}}
```

Wait until the new replica is Active with the right count; the shard key is verified again within a second. `tests/integration/divergent_replica.py` runs these steps against real Qdrant (3 seconds for 1,000 points).

If the counts differ on every replica, the data changed: restore the index from backup (see [Restoring the index](#restoring-the-index)).

## PlumblineIncompleteResults

**Meaning.** For three minutes, some user searches were answered 503 `incomplete_result` or marked degraded.

**First checks.** "Shard keys left out of results" shows which shard keys and why (`error`, `short`, `count`, `not yet verified`, `verification stale`).

**Actions.** Follow [PlumblineShardUnverified](#plumblineshardunverified) or [QdrantNodeDown](#qdrantnodedown).

## PlumblineProberSilent

**Meaning.** The in-cluster prober sent no requests for five minutes. Recall is not being measured inside the cluster.

**First checks.** `kubectl -n plumbline get pods -l app=plumbline-checker` and its logs.

**Actions.** Restart the checker pod. The outside probe and the status page do not depend on it.

## PlumblineCanaryFailed

**Meaning.** Flagger rolled back a release because the recall gate or a metric check failed. Users stayed on the previous release.

**First checks.** `kubectl -n plumbline describe canary plumbline-api` lists the events, including which check failed and its value. `kubectl -n plumbline logs deploy/plumbline-checker | grep gate` shows the gate's report.

**Actions.** Fix the release, or revert the commit so the branch matches what runs. The alert clears when the next canary succeeds.

## QdrantNodeDown

**Meaning.** A Qdrant pod has not answered metric scrapes for one minute. Each shard key has two replicas on different nodes, so one lost peer leaves every shard key available.

**First checks.** `kubectl -n plumbline get pods -l app=qdrant -o wide` and `kubectl get nodes`. If the node is down, see [KubeNodeNotReady](#kubenodenotready).

**Actions.** A pod that crashes: read `kubectl -n plumbline logs qdrant-N --previous`. Disk full: see [QdrantDiskFull](#qdrantdiskfull). When the peer returns, Qdrant brings its replicas up to date on its own; watch `PlumblineShardUnverified` clear.

## QdrantPodsMissing

**Meaning.** Fewer than three Qdrant pods are up for two minutes. With two peers down, some shard keys have no replica left.

**First checks and actions.** As for [QdrantNodeDown](#qdrantnodedown). Do not delete PersistentVolumeClaims.

## QdrantDiskFilling

**Meaning.** A Qdrant data disk has less than 20% free.

**First checks.** Disk panel on the data dashboard. `kubectl -n plumbline exec qdrant-N -- du -sh /qdrant/storage/*` shows which collection uses the space. Old collections from earlier index versions are the usual cause.

**Actions.** Delete collections of index versions that are no longer served and are not needed for rollback. Keep the current and the previous one. On the real cluster, grow the disk by moving to a larger server type.

## QdrantDiskFull

**Meaning.** A Qdrant data disk has less than 5% free. Writes on that node fail. Reads continue.

**First checks.** As for [QdrantDiskFilling](#qdrantdiskfilling). Look for files that do not belong in the data directory.

**Actions.** Free space first, then check that the pod is ready and that `PlumblineShardUnverified` is not firing. Do not load a new index until the disk has room for it. See `drills/reports/*-disk-full.md`.

## BackupFailed

**Meaning.** The last backup run failed after the last successful one.

**First checks.** `kubectl -n plumbline get jobs -l app=plumbline-backup` and the failed job's logs. Common causes: the backup store is unreachable, its credentials changed, or the live collection's counts do not match the manifest.

**Actions.** Fix the cause and run a backup by hand: `kubectl -n plumbline create job backup-manual-$(date +%s) --from=cronjob/backup`. See `drills/reports/*-backup-store-down.md`.

## BackupStale

**Meaning.** No backup has succeeded in seven hours. Backups run every six hours.

**First checks and actions.** As for [BackupFailed](#backupfailed). Also check that the CronJob is not suspended: `kubectl -n plumbline get cronjob backup`.

## RestoreVerifyFailed

**Meaning.** The last restore verification failed: the latest backup could not be loaded into the scratch Qdrant, or its probe recall was below the thresholds. Until a verified restore succeeds, the latest backup does not count as a backup.

**First checks.** `kubectl -n plumbline-scratch logs job/<latest restore-verify job>`.

**Actions.** If the backup is damaged, take a new backup and verify it: `kubectl -n plumbline create job backup-manual-$(date +%s) --from=cronjob/backup`, then `kubectl -n plumbline-scratch create job verify-manual-$(date +%s) --from=cronjob/restore-verify`.

## RestoreVerifyStale

**Meaning.** No backup has been restored and checked in 26 hours. Verification runs daily.

**Actions.** As for [RestoreVerifyFailed](#restoreverifyfailed).

## KubeNodeNotReady

**Meaning.** A node has not been ready for one minute.

**First checks.** `kubectl get nodes` and `kubectl describe node <node>`. On the local cluster, `docker ps -a` shows whether the node container is running. On the real cluster, check the server in the Hetzner console.

**Actions.** Restart or replace the node. Qdrant on that node returns with its data when the node returns; a replaced node needs its Qdrant replicas copied from the other peers (see `drills/reports/*-node-loss.md`).

On the local cluster, a Qdrant pod that stays in `Init` after a node restart has a failing `disk-check` container: the node's Qdrant disk is not mounted. Check with `docker exec <node> mountpoint /mnt/plumbline-qdrant` and `docker exec <node> systemctl status plumbline-qdrant-disk`. Mount it with `docker exec <node> systemctl start plumbline-qdrant-disk`; the pod then starts on its own. Do not load or restore an index while a disk is missing, because the data would be written to the node's own file system.

## PodCrashLooping

**Meaning.** A pod in a Plumbline or platform namespace restarted more than three times in 15 minutes.

**First checks.** `kubectl -n <namespace> describe pod <pod>` and `kubectl -n <namespace> logs <pod> --previous`.

**Actions.** Out of memory: raise the memory limit in the manifest. Configuration error: revert the last commit that touched it.

## FluxReconcileFailing

**Meaning.** A Flux Kustomization or GitRepository has not been ready for 10 minutes. The cluster does not match the repository, and objects that depend on the failing one are held back.

**First checks.** `kubectl -n flux-system get gitrepositories,kustomizations` and the failing object's status message.

**Actions.** Fix the manifest error in the repository and push. A source error on the local cluster usually means the local git server is down: `docker ps --filter name=plumbline-git`.

## Restoring the index

Used after data loss. The restore job loads the latest backup into the live cluster, checks counts and probe recall, and registers the index again.

```
kubectl -n plumbline delete job restore --ignore-not-found
kubectl -n plumbline create job restore --from=cronjob/backup --dry-run=client -o yaml \
  | sed 's/- backup$/- restore/' | kubectl apply -f -
kubectl -n plumbline logs -f job/restore
```

The drill in `drills/reports/*-index-restore.md` measured how long this takes.
