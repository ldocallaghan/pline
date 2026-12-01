"""Scripted drills against the local cluster.

    .venv/bin/python -m drills.run <drill>

Drills: node-loss, bad-release, model-mismatch, disk-full, index-restore,
overload, backup-store-down. Each writes drills/reports/<date>-<drill>.md
and .json. Exit status 0 means every assertion passed.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time

from drills.lib import (
    ROOT,
    AlertWatcher,
    Drill,
    Traffic,
    all_qdrant_ready,
    common_checks,
    kjson,
    kubectl,
    now,
    qdrant_pods,
    sh,
    steady_state,
    wait_for,
)

LOCAL_KUSTOMIZATION = "deploy/apps/plumbline/local/kustomization.yaml"


# ------------------------------------------------------------------ helpers


def reconcile() -> None:
    stamp = str(time.time())
    kubectl(
        "-n",
        "flux-system",
        "annotate",
        "--overwrite",
        "gitrepository/plumbline",
        f"reconcile.fluxcd.io/requestedAt={stamp}",
    )
    kubectl(
        "-n",
        "flux-system",
        "annotate",
        "--overwrite",
        "kustomization/plumbline",
        f"reconcile.fluxcd.io/requestedAt={stamp}",
    )


def push_release(change: dict[str, str], message: str) -> str:
    """Make a release commit in a scratch worktree and push it to main on the
    local git server. The current branch is not touched."""
    tmp = tempfile.mkdtemp(prefix="drill-")
    sh("git", "-C", ROOT, "worktree", "add", "--detach", tmp, "HEAD")
    try:
        for path, (old, new) in change.items():
            full = os.path.join(tmp, path)
            text = open(full).read()
            if old not in text:
                raise RuntimeError(f"{old!r} not in {path}")
            open(full, "w").write(text.replace(old, new))
        sh("git", "-C", tmp, "commit", "-qam", message)
        sha = sh("git", "-C", tmp, "rev-parse", "--short", "HEAD").strip()
        sh("git", "-C", tmp, "push", "-q", "--force", "http://127.0.0.1:23232/plumbline.git", "HEAD:main", check=False)
    finally:
        sh("git", "-C", ROOT, "worktree", "remove", "--force", tmp)
    reconcile()
    return sha


def push_head() -> str:
    sh("git", "-C", ROOT, "push", "-q", "--force", "http://127.0.0.1:23232/plumbline.git", "HEAD:main", check=False)
    reconcile()
    return sh("git", "-C", ROOT, "rev-parse", "--short", "HEAD").strip()


def canary() -> dict:
    return kjson("-n", "plumbline", "get", "canary", "plumbline-api").get("status", {})


def primary_image() -> str:
    d = kjson("-n", "plumbline", "get", "deploy", "plumbline-api-primary")
    return d["spec"]["template"]["spec"]["containers"][0]["image"]


def current_tag(name: str) -> str:
    text = open(os.path.join(ROOT, LOCAL_KUSTOMIZATION)).read().split("\n")
    for i, line in enumerate(text):
        if line.strip() == f"- name: {name}":
            for nxt in text[i + 1 : i + 4]:
                if "newTag:" in nxt:
                    return nxt.split(":", 1)[1].strip()
    raise RuntimeError(f"no tag for {name}")


def build_variant(tag: str, patch: str | None, model: str = "minilm-l6-v2") -> str:
    """Build an API image from the current tree, with an optional patch
    applied in a scratch copy. Returns the image reference."""
    image = f"localhost:5001/plumbline-api:{tag}"
    tmp = tempfile.mkdtemp(prefix="build-")
    sh("git", "-C", ROOT, "worktree", "add", "--detach", tmp, "HEAD")
    try:
        if patch:
            sh("git", "-C", tmp, "apply", os.path.join(ROOT, "drills", "patches", patch))
        os.makedirs(os.path.join(tmp, "data", "models"), exist_ok=True)
        for m in os.listdir(os.path.join(ROOT, "data", "models")):
            os.symlink(os.path.join(ROOT, "data", "models", m), os.path.join(tmp, "data", "models", m))
        args = ["docker", "build", "-q", "--target", "api", "--build-arg", f"MODEL={model}", "-t", image]
        # PROXY_CA_BUNDLE names the proxy's CA certificate file; with it unset, no proxy settings are passed.
        ca_bundle = os.environ.get("PROXY_CA_BUNDLE")
        if os.environ.get("HTTPS_PROXY") and ca_bundle and os.path.exists(os.path.join(ROOT, ".out", "pip.conf")):
            args += [
                "--network",
                "host",
                "--secret",
                f"id=aptconf,src={ROOT}/.out/apt.conf",
                "--secret",
                f"id=pipconf,src={ROOT}/.out/pip.conf",
                "--secret",
                f"id=ca,src={ca_bundle}",
            ]
        # Build context with model files copied (symlinks are not followed).
        ctx = tempfile.mkdtemp(prefix="ctx-")
        sh(
            "cp",
            "-r",
            os.path.join(tmp, "plumbline"),
            os.path.join(tmp, "requirements.lock"),
            os.path.join(tmp, "Dockerfile"),
            os.path.join(tmp, ".dockerignore"),
            ctx,
        )
        os.makedirs(os.path.join(ctx, "data", "models"))
        sh("cp", "-r", os.path.join(ROOT, "data", "models", model), os.path.join(ctx, "data", "models", model))
        sh(*args, ctx, timeout=1800)
        sh("rm", "-rf", ctx)
        sh("docker", "push", "-q", image)
    finally:
        sh("git", "-C", ROOT, "worktree", "remove", "--force", tmp)
    return image


def wait_canary(phases: set[str], timeout: float) -> str:
    phase = ""

    def done() -> bool:
        nonlocal phase
        phase = canary().get("phase", "")
        return phase in phases

    wait_for(done, timeout, interval=3, what=f"canary phase in {phases}")
    return phase


def node_of(pod: str) -> str:
    return kjson("-n", "plumbline", "get", "pod", pod)["spec"]["nodeName"]


def qdrant_exec(code: str) -> str:
    """Run Python against Qdrant from inside the checker pod, which holds
    the API key and is allowed through the network policy."""
    wrapper = (
        "import os\n"
        "from plumbline.qdrant import _SyncHTTP\n"
        "from plumbline.secrets import read_secret\n"
        "q = _SyncHTTP(os.environ['PLUMBLINE_QDRANT_URL'], {'api-key': read_secret('PLUMBLINE_QDRANT_API_KEY')}, 60)\n"
        + code
    )
    return kubectl("-n", "plumbline", "exec", "deploy/plumbline-checker", "--", "python", "-c", wrapper)


def run_job(ns: str, cronjob: str, name: str, timeout: float = 1800) -> tuple[bool, float, str]:
    kubectl("-n", ns, "delete", "job", name, "--ignore-not-found")
    kubectl("-n", ns, "create", "job", name, f"--from=cronjob/{cronjob}")
    start = now()

    def finished() -> bool:
        st = kjson("-n", ns, "get", "job", name).get("status", {})
        return bool(st.get("succeeded") or st.get("failed"))

    wait_for(finished, timeout, interval=3, what=f"job {name}")
    ok = bool(kjson("-n", ns, "get", "job", name).get("status", {}).get("succeeded"))
    logs = kubectl("-n", ns, "logs", f"job/{name}", "--tail=5", check=False)
    return ok, now() - start, logs


def recovered_after(traffic: Traffic, t: float, timeout: float = 900, hold: float = 30) -> float | None:
    try:
        wait_for(lambda: traffic.recovered_at(t, hold) is not None, timeout, interval=5, what="recovery")
    except TimeoutError:
        return None
    return traffic.recovered_at(t, hold)


# ------------------------------------------------------------------ drills


def drill_node_loss() -> Drill:
    d = Drill(
        "node-loss",
        "A node is lost",
        "A worker node running a Qdrant peer and an API pod was killed with `docker kill`, which stops it at once with no "
        "shutdown. After four minutes it was started again. Traffic at 10 requests a second ran through the gateway "
        "the whole time; half of the requests allowed degraded answers.",
    )
    alerts = AlertWatcher().start()
    traffic = Traffic(rate=10).start()
    steady_state(d, traffic)
    api_nodes = {
        p["spec"]["nodeName"]
        for p in kjson("-n", "plumbline", "get", "pods", "-l", "app=plumbline-api-primary")["items"]
    }
    qnodes = qdrant_pods()
    candidates = [n for n in qnodes.values() if n in api_nodes] or list(qnodes.values())
    node = sorted(candidates)[0]
    d.metrics["node"] = node
    t_fault = now()
    sh("docker", "kill", node)
    d.event(f"Node {node} killed")
    time.sleep(240)
    s_fault = Traffic.summary(traffic.window(t_fault, now()))
    d.metrics["during the fault"] = s_fault
    t_back = now()
    sh("docker", "start", node)
    d.event(f"Node {node} started again")

    # The node mounts its Qdrant disk at boot. An earlier version of this
    # drill mounted it by hand here, which hid a node that does not.
    def disk_mounted() -> bool:
        res = subprocess.run(["docker", "exec", node, "mountpoint", "-q", "/mnt/plumbline-qdrant"], capture_output=True)
        return res.returncode == 0

    mounted = wait_for(disk_mounted, 120, interval=2, what="Qdrant disk mounted at boot")
    d.event(f"Qdrant disk mounted by the node at boot ({mounted:.0f} s after the node started)")
    took = wait_for(all_qdrant_ready, 900, interval=5, what="all qdrant pods ready")
    d.event(f"All Qdrant pods ready ({took:.0f} s after the node started)")
    rec = recovered_after(traffic, t_back)
    if rec:
        d.event("Strict requests answered complete for 30 s in a row")
    time.sleep(30)
    traffic.stop()
    alerts.stop()
    s = common_checks(d, traffic)
    d.metrics["whole drill"] = s
    d.metrics["time to recover after the node returned (s)"] = round(rec - t_back, 1) if rec else None
    d.check(
        "service stayed available while the node was down (error ratio at most 5%)",
        s_fault["error_ratio"] is not None and s_fault["error_ratio"] <= 0.05,
        f"error ratio {s_fault['error_ratio']} over {s_fault['requests']} requests",
    )
    d.check("KubeNodeNotReady fired", "KubeNodeNotReady" in alerts.first_firing, "")
    d.check("QdrantNodeDown fired", "QdrantNodeDown" in alerts.first_firing, "")
    d.check("service recovered within 15 minutes of the node returning", rec is not None, "")
    return d, alerts


def _release_drill(d: Drill, change_tag: str, image_builder, expect_reason: str):
    alerts = AlertWatcher().start()
    traffic = Traffic(rate=10, degraded_share=0.0).start()
    steady_state(d, traffic)
    before = primary_image()
    d.metrics["primary image before"] = before
    image = image_builder()
    d.event(f"Built and pushed {image}")
    old_tag = current_tag("plumbline-api")
    t_push = now()
    sha = push_release(
        {LOCAL_KUSTOMIZATION: (f"newTag: {old_tag}", f"newTag: {change_tag}")},
        f"Release plumbline-api {change_tag}",
    )
    d.event(f"Release commit {sha} pushed to the branch the cluster follows")
    phase = wait_canary({"Progressing"}, 600)
    d.event(f"Flagger started the canary analysis ({phase})")
    phase = wait_canary({"Failed", "Succeeded"}, 1200)
    t_end = now()
    d.event(f"Canary finished: {phase}")
    st = canary()
    d.metrics["canary phase"] = phase
    d.metrics["minutes from push to rollback"] = round((t_end - t_push) / 60, 1)
    d.metrics["canary conditions"] = [c.get("message") for c in st.get("conditions", [])]
    events = kubectl("-n", "plumbline", "get", "events", "--field-selector", "involvedObject.kind=Canary", "-o", "json")
    msgs = [e["message"] for e in json.loads(events)["items"] if e.get("lastTimestamp") or e.get("eventTime")]
    d.metrics["Flagger events"] = msgs[-8:]
    after = primary_image()
    # Put the branch back the way it was. Flagger sees the original spec and
    # promotes it after a normal analysis.
    sha = push_head()
    d.event(f"Branch reset to {sha}")
    # The reverted spec equals the last promoted one, so Flagger starts no new
    # analysis; the canary stays Failed until the next release. Wait until
    # Flux has applied the revert.
    wait_for(
        lambda: (
            kjson("-n", "plumbline", "get", "deploy", "plumbline-api")["spec"]["template"]["spec"]["containers"][0][
                "image"
            ]
            == before
        ),
        600,
        interval=5,
        what="revert applied",
    )
    d.event("Flux applied the revert; the API deployment matches the primary again")
    time.sleep(10)
    traffic.stop()
    alerts.stop()
    s = common_checks(d, traffic)
    d.metrics["user traffic"] = s
    d.check("the bad release was rolled back", phase == "Failed", phase)
    d.check("the primary kept the old image", after == before, after)
    d.check("users saw no errors (error ratio at most 1%)", (s["error_ratio"] or 0) <= 0.01, f"{s['error_ratio']}")
    d.check("rollback reason matches the fault", any(expect_reason in m for m in msgs), expect_reason)
    return d, alerts


def drill_bad_release() -> Drill:
    d = Drill(
        "bad-release",
        "A bad API release is deployed",
        "Two bad releases were pushed one after the other, each as a commit that changed the API image tag on the "
        "branch the cluster follows. Release A carries a merge bug (drills/patches/bad-ranking.patch): it drops "
        "each answer's best passage, and every answer is still marked complete. Release B adds 150 ms to every "
        "search (drills/patches/slow.patch). Both images were built straight from the patched source, without CI, "
        "to test the promotion checks on their own.",
    )
    version = current_tag("plumbline-tools")
    tag_a = f"{version}-bad-ranking"
    tag_b = f"{version}-slow"
    _release_drill(d, tag_a, lambda: build_variant(tag_a, "bad-ranking.patch"), "recall-gate")
    d.event("Release A finished; starting release B")
    d2 = Drill("bad-release-b", "", "")
    d2.start = d.start
    _, alerts = _release_drill(d2, tag_b, lambda: build_variant(tag_b, "slow.patch"), "latency-p95")
    d.events += d2.events
    d.checks += [type(c)(f"release B: {c.name}", c.passed, c.detail) for c in d2.checks]
    d.metrics = {"release A": dict(d.metrics), "release B": d2.metrics}
    return d, alerts


def drill_model_mismatch() -> Drill:
    d = Drill(
        "model-mismatch",
        "A new model is released to the query path while the index holds the old model's vectors",
        "A release commit changed the API image from one built with all-MiniLM-L6-v2 to one built with "
        "bge-small-en-v1.5. Both models produce 384-dimension vectors, so a dimension check would pass. The index "
        "version was left unchanged, so it still holds vectors from the old model.",
    )
    old = current_tag("plumbline-api")
    new = old.replace("minilm-l6-v2", "bge-small-en-v1.5")
    return _release_drill(d, new, lambda: f"localhost:5001/plumbline-api:{new}", "recall-gate")


def drill_disk_full() -> Drill:
    d = Drill(
        "disk-full",
        "A database node's disk fills",
        "The 3 GiB Qdrant disk on one worker was filled to the last byte with `fallocate`, as a runaway file would. "
        "During the fault a write was attempted against a collection replicated to every node. The file was then "
        "removed.",
    )
    alerts = AlertWatcher().start()
    traffic = Traffic(rate=10).start()
    steady_state(d, traffic)
    pods = qdrant_pods()
    pod = sorted(pods)[1]
    node = pods[pod]
    d.metrics["node"] = node
    sh(
        "docker",
        "exec",
        node,
        "sh",
        "-c",
        "fallocate -l $(( $(df --output=avail -B1 /mnt/plumbline-qdrant | tail -1) )) /mnt/plumbline-qdrant/drill-fill || true",
    )
    free = sh("docker", "exec", node, "df", "-B1", "--output=avail", "/mnt/plumbline-qdrant").split()[-1]
    t_fault = now()
    d.event(f"Qdrant disk on {node} filled; {free} bytes free")
    time.sleep(60)
    write = qdrant_exec(
        "import json\n"
        "r = q.put('/collections/plumbline_writecheck', json={'vectors': {'size': 1, 'distance': 'Dot'}, 'replication_factor': 3})\n"
        "r2 = q.put('/collections/plumbline_writecheck/points?wait=true', json={'points': [{'id': 1, 'vector': [1.0]}]})\n"
        "r3 = q.get('/collections/plumbline_writecheck/cluster')\n"
        "states = []\n"
        "if r3.status_code == 200:\n"
        "    c = r3.json()['result']\n"
        "    states = [s['state'] for s in c.get('local_shards', [])] + [s['state'] for s in c.get('remote_shards', [])]\n"
        "print(json.dumps({'create': r.status_code, 'upsert': r2.status_code, 'replica_states': states}))\n"
    ).strip()
    d.event(f"Write attempt during the fault: {write}")
    d.metrics["write during the fault"] = write
    time.sleep(120)
    d.metrics["during the fault"] = Traffic.summary(traffic.window(t_fault, now()))
    restarts = {
        p["metadata"]["name"]: p["status"]["containerStatuses"][0]["restartCount"]
        for p in kjson("-n", "plumbline", "get", "pods", "-l", "app=qdrant")["items"]
    }
    d.metrics["Qdrant restarts during the fault"] = restarts
    t_fix = now()
    sh("docker", "exec", node, "rm", "-f", "/mnt/plumbline-qdrant/drill-fill")
    d.event("Fill file removed")
    took = wait_for(all_qdrant_ready, 900, interval=5, what="all qdrant pods ready")
    d.event(f"All Qdrant pods ready ({took:.0f} s after the fix)")
    rec = recovered_after(traffic, t_fix)
    qdrant_exec("q.delete('/collections/plumbline_writecheck')\n")
    time.sleep(20)
    traffic.stop()
    alerts.stop()
    s = common_checks(d, traffic)
    d.metrics["whole drill"] = s
    d.metrics["time to recover after the fix (s)"] = round(rec - t_fix, 1) if rec else None
    d.check("QdrantDiskFull fired", "QdrantDiskFull" in alerts.first_firing, "")
    d.check(
        "service stayed available while the disk was full (error ratio at most 5%)",
        (d.metrics["during the fault"]["error_ratio"] or 0) <= 0.05,
        str(d.metrics["during the fault"]["error_ratio"]),
    )
    d.check("service recovered within 15 minutes of the fix", rec is not None, "")
    return d, alerts


def drill_index_restore() -> Drill:
    d = Drill(
        "index-restore",
        "The index is lost and restored from backup",
        "A backup was taken and verified by restoring it into the scratch Qdrant. The live collection was then "
        "deleted through the Qdrant API, as an operator mistake would. The latest backup was restored into the live "
        "cluster by the restore job, which checks counts and probe recall before it registers the index.",
    )
    alerts = AlertWatcher().start()
    traffic = Traffic(rate=10).start()
    steady_state(d, traffic)
    ok, took, logs = run_job("plumbline", "backup", "drill-backup")
    d.event(f"Backup job {'succeeded' if ok else 'failed'} in {took:.0f} s")
    d.check("backup before the fault succeeded", ok, logs.strip().splitlines()[-1][:200] if logs.strip() else "")
    ok, took, logs = run_job("plumbline-scratch", "restore-verify", "drill-restore-verify", timeout=3600)
    d.event(f"Restore verification {'passed' if ok else 'failed'} in {took:.0f} s")
    d.metrics["restore verification"] = logs.strip().splitlines()[-1][:400] if logs.strip() else ""
    info = json.loads(qdrant_exec("import json\nprint(json.dumps(q.get('/collections').json()))\n"))
    names = [c["name"] for c in info["result"]["collections"] if c["name"].startswith("arxiv-")]
    served = json.loads(sh("curl", "-s", "http://127.0.0.1:8080/v1/info"))["index"]["version"]
    collection = f"arxiv-{served}"
    d.metrics["collections before"] = names
    t_fault = now()
    qdrant_exec(f"print(q.delete('/collections/{collection}').status_code)\n")
    d.event(f"Live collection {collection} deleted")
    time.sleep(90)
    d.metrics["during the outage"] = Traffic.summary(traffic.window(t_fault, now()))
    job = "drill-restore"
    tools_tag = current_tag("plumbline-tools")
    manifest = f"""
apiVersion: batch/v1
kind: Job
metadata:
  name: {job}
  namespace: plumbline
spec:
  backoffLimit: 0
  template:
    metadata:
      labels:
        app: plumbline-restore
    spec:
      restartPolicy: Never
      serviceAccountName: plumbline-jobs
      automountServiceAccountToken: false
      securityContext: {{runAsNonRoot: true, runAsUser: 10001}}
      containers:
        - name: restore
          image: localhost:5001/plumbline-tools:{tools_tag}
          args: [plumbline.jobs, restore]
          envFrom:
            - configMapRef: {{name: plumbline-storage}}
          env:
            - name: PLUMBLINE_QDRANT_URL
              value: http://qdrant.plumbline:6333
            - name: PLUMBLINE_QDRANT_API_KEY_FILE
              value: /var/run/secrets/plumbline/qdrant/api-key
            - name: AWS_SHARED_CREDENTIALS_FILE
              value: /var/run/secrets/plumbline/s3/credentials
            - name: PLUMBLINE_QDRANT_PEERS
              value: http://qdrant-0.qdrant-headless.plumbline.svc:6333,http://qdrant-1.qdrant-headless.plumbline.svc:6333,http://qdrant-2.qdrant-headless.plumbline.svc:6333
          volumeMounts:
            - {{name: qdrant-key, mountPath: /var/run/secrets/plumbline/qdrant, readOnly: true}}
            - {{name: s3, mountPath: /var/run/secrets/plumbline/s3, readOnly: true}}
          resources:
            requests: {{cpu: 500m, memory: 1Gi}}
            limits: {{memory: 3Gi}}
      volumes:
        - {{name: qdrant-key, secret: {{secretName: qdrant-api-key}}}}
        - {{name: s3, secret: {{secretName: plumbline-s3-credentials}}}}
"""
    kubectl("-n", "plumbline", "delete", "job", job, "--ignore-not-found")
    t_restore = now()
    kubectl("apply", "-f", "-", input=manifest)
    d.event("Restore job started")
    wait_for(
        lambda: bool(
            kjson("-n", "plumbline", "get", "job", job).get("status", {}).get("succeeded")
            or kjson("-n", "plumbline", "get", "job", job).get("status", {}).get("failed")
        ),
        3600,
        interval=5,
        what="restore job",
    )
    rlogs = kubectl("-n", "plumbline", "logs", f"job/{job}", "--tail=3", check=False)
    rok = bool(kjson("-n", "plumbline", "get", "job", job).get("status", {}).get("succeeded"))
    d.event(f"Restore job {'succeeded' if rok else 'failed'} after {now() - t_restore:.0f} s")
    d.metrics["restore job output"] = rlogs.strip().splitlines()[-1][:400] if rlogs.strip() else ""
    rec = recovered_after(traffic, t_restore, timeout=600)
    if rec:
        d.event("Strict requests answered complete for 30 s in a row")
    time.sleep(10)
    traffic.stop()
    alerts.stop()
    s = common_checks(d, traffic)
    d.metrics["whole drill"] = s
    d.metrics["time from deletion to recovery (s)"] = round(rec - t_fault, 1) if rec else None
    d.metrics["restore time (s)"] = round(rec - t_restore, 1) if rec else None
    out = d.metrics["during the outage"]
    d.check(
        "no strict request was answered complete while the index was gone",
        all(not (o.status == 200 and o.result == "complete") for o in traffic.window(t_fault + 15, t_restore)),
        "15 s allowed for the count check to notice",
    )
    d.check("the restore job succeeded", rok, "")
    d.check("PlumblineShardUnverified fired", "PlumblineShardUnverified" in alerts.first_firing, "")
    d.check("service recovered after the restore", rec is not None, "")
    d.metrics["outage outcomes"] = out["by_outcome"]
    return d, alerts


def drill_overload() -> Drill:
    capacity = float(os.environ.get("CAPACITY_RPS", "0"))
    if capacity <= 0:
        raise SystemExit("set CAPACITY_RPS to the measured capacity (see loadtest/RESULTS.md)")
    rate = int(round(3 * capacity))
    d = Drill(
        "overload",
        "Request rate rises to three times capacity",
        f"k6 sent {rate} requests a second for three minutes, three times the measured capacity of {capacity:.0f} "
        "requests a second (loadtest/RESULTS.md). The drill's own traffic ran beside it at 5 requests a second.",
    )
    alerts = AlertWatcher().start()
    traffic = Traffic(rate=5, degraded_share=0.0).start()
    steady_state(d, traffic)
    t0 = now()
    d.event(f"k6 started at {rate} requests a second")
    out = subprocess.run(
        [os.path.join(ROOT, "loadtest", "run.sh"), "overload", str(rate), "3m"],
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    d.event("k6 finished")
    k6 = json.loads(out.stdout[out.stdout.index("{") :]) if "{" in out.stdout else {"error": out.stderr[-500:]}
    d.metrics["k6"] = k6
    s_during = Traffic.summary(traffic.window(t0, now()))
    d.metrics["drill traffic during overload"] = s_during
    t_end = now()
    rec = recovered_after(traffic, t_end, timeout=300, hold=20)
    traffic.stop()
    alerts.stop()
    d.metrics["drill traffic, whole run"] = common_checks(d, traffic)
    lat = k6.get("complete_latency_ms") or {}
    total = sum(k6.get(k, 0) for k in ("complete", "degraded", "refused_429", "unavailable_503", "errors"))
    d.metrics["time to recover after the load stopped (s)"] = round(rec - t_end, 1) if rec else None
    d.check(
        "excess requests were refused with 429", k6.get("refused_429", 0) > 0, f"{k6.get('refused_429')} of {total}"
    )
    d.check(
        "accepted requests kept p95 at or below 150 ms", (lat.get("p(95)") or 1e9) <= 150, f"p95 {lat.get('p(95)')} ms"
    )
    d.check(
        "server errors and incomplete results at most 1% of requests",
        total > 0 and (k6.get("errors", 0) + k6.get("unavailable_503", 0)) / total <= 0.01,
        f"{k6.get('errors')} errors, {k6.get('unavailable_503')} 503 of {total}",
    )
    d.check(
        "every 429 carried Retry-After", all(o.retry_after for o in traffic.obs if o.status == 429), "drill traffic"
    )
    d.check("service recovered after the load stopped", rec is not None, "")
    return d, alerts


def drill_backup_store_down() -> Drill:
    d = Drill(
        "backup-store-down",
        "The backup store is unreachable",
        "Packets to and from the backup store's pod were dropped on every node with iptables, so the store could "
        "not be reached. A backup run was started during the outage. The rules were then removed and a second "
        "backup run started.",
    )
    alerts = AlertWatcher().start()
    traffic = Traffic(rate=10).start()
    steady_state(d, traffic)
    ip = kjson("-n", "backup-store", "get", "pods", "-l", "app=seaweedfs")["items"][0]["status"]["podIP"]
    nodes = sh("kind", "get", "nodes", "--name", "plumbline").split()

    def drop(action: str) -> None:
        for n in nodes:
            for chain in ("FORWARD", "OUTPUT", "INPUT"):
                for flag in ("-d", "-s"):
                    sh("docker", "exec", n, "iptables", action, chain, flag, ip, "-j", "DROP", check=action == "-I")

    drop("-I")
    t_fault = now()
    d.event(f"Backup store cut off: packets to and from {ip} dropped on every node")
    ok, took, logs = run_job("plumbline", "backup", "drill-backup-down", timeout=1200)
    d.event(f"Backup job during the outage {'succeeded' if ok else 'failed'} after {took:.0f} s")
    d.metrics["backup during the outage"] = logs.strip().splitlines()[-1][:300] if logs.strip() else ""
    wait_for(lambda: "BackupFailed" in alerts.first_firing, 300, interval=5, what="BackupFailed alert")
    d.event("BackupFailed alert firing")
    d.metrics["during the outage"] = Traffic.summary(traffic.window(t_fault, now()))
    drop("-D")
    t_fix = now()
    d.event("Packet drop rules removed")
    ok2, took2, logs2 = run_job("plumbline", "backup", "drill-backup-up", timeout=1800)
    d.event(f"Backup job after the fix {'succeeded' if ok2 else 'failed'} in {took2:.0f} s")
    cleared = None
    try:
        wait_for(lambda: "BackupFailed" not in alerts.firing_now(), 300, interval=5, what="BackupFailed to clear")
        cleared = now()
        d.event("BackupFailed alert cleared")
    except TimeoutError:
        pass
    traffic.stop()
    alerts.stop()
    s = common_checks(d, traffic)
    d.metrics["whole drill"] = s
    d.metrics["time from fix to a good backup (s)"] = round(took2 + (now() - t_fix - took2), 1)
    d.check("the backup during the outage failed and said so", not ok, "")
    d.check("BackupFailed fired", "BackupFailed" in alerts.first_firing, "")
    d.check("search was unaffected (error ratio 0)", (d.metrics["during the outage"]["error_ratio"] or 0) == 0, "")
    d.check("the backup after the fix succeeded", ok2, logs2.strip().splitlines()[-1][:200] if logs2.strip() else "")
    d.check("BackupFailed cleared after the good backup", cleared is not None, "")
    return d, alerts


DRILLS = {
    "node-loss": drill_node_loss,
    "bad-release": drill_bad_release,
    "model-mismatch": drill_model_mismatch,
    "disk-full": drill_disk_full,
    "index-restore": drill_index_restore,
    "overload": drill_overload,
    "backup-store-down": drill_backup_store_down,
}


def main() -> int:
    name = sys.argv[1]
    d, alerts = DRILLS[name]()
    d.write(alerts)
    print("PASSED" if d.passed else "FAILED")
    return 0 if d.passed else 1


if __name__ == "__main__":
    sys.exit(main())
