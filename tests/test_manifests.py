"""Checks on the deployment manifests that carry correctness rules."""

import glob
import os

import yaml

ROOT = os.path.join(os.path.dirname(__file__), "..")


def docs(path):
    with open(os.path.join(ROOT, path)) as fh:
        return [d for d in yaml.safe_load_all(fh) if d]


def find(kind, name):
    for path in glob.glob(os.path.join(ROOT, "deploy", "**", "*.yaml"), recursive=True):
        if "vendor" in path:
            continue
        for d in docs(os.path.relpath(path, ROOT)):
            if d.get("kind") == kind and d.get("metadata", {}).get("name") == name:
                return d
    raise AssertionError(f"{kind}/{name} not found")


def test_canary_runs_the_recall_gate_before_traffic():
    c = find("Canary", "plumbline-api")
    hooks = {h["name"]: h for h in c["spec"]["analysis"]["webhooks"]}
    assert hooks["recall-gate"]["type"] == "pre-rollout"
    assert hooks["recall-gate"]["url"].endswith("/gate/recall")
    assert hooks["recall-gate"]["metadata"]["target"].startswith("http://plumbline-api-canary.")
    assert hooks["recall-smoke"]["type"] == "rollout"


def test_canary_checks_errors_and_latency():
    c = find("Canary", "plumbline-api")
    metrics = {m["name"]: m for m in c["spec"]["analysis"]["metrics"]}
    assert metrics["error-ratio"]["thresholdRange"]["max"] <= 1
    assert metrics["latency-p95"]["thresholdRange"]["max"] <= 150
    assert c["spec"]["analysis"]["threshold"] <= 3


def test_api_pins_an_index_version_with_a_model_fingerprint():
    d = find("Deployment", "plumbline-api")
    env = {e["name"]: e.get("value") for e in d["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert "-m" in env["PLUMBLINE_INDEX_VERSION"]
    assert env["PLUMBLINE_COUNT_EACH_REQUEST"] == "true"
    # Every Qdrant peer, for the per-replica count check.
    peers = env["PLUMBLINE_QDRANT_PEERS"].split(",")
    assert len(peers) == 3 and all(".qdrant-headless." in p for p in peers)


def test_backup_job_serves_the_same_index_as_the_api():
    api = find("Deployment", "plumbline-api")
    job = find("CronJob", "backup")
    api_env = {e["name"]: e.get("value") for e in api["spec"]["template"]["spec"]["containers"][0]["env"]}
    job_env = {
        e["name"]: e.get("value")
        for e in job["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]["env"]
    }
    assert api_env["PLUMBLINE_INDEX_VERSION"] == job_env["PLUMBLINE_INDEX_VERSION"]


def test_every_alert_has_a_runbook_entry():
    rules = find("ConfigMap", "prometheus-rules")
    groups = yaml.safe_load(rules["data"]["alerts.yaml"])["groups"]
    with open(os.path.join(ROOT, "RUNBOOK.md")) as fh:
        runbook = fh.read().lower()
    for g in groups:
        for r in g["rules"]:
            anchor = r["annotations"]["runbook_url"].split("#", 1)[1]
            assert f"## {r['alert'].lower()}" in runbook, r["alert"]
            assert anchor == r["alert"].lower(), r["alert"]


def test_code_defaults_match_the_deployed_limits():
    """A process started without the manifests runs with the limits the
    load tests chose."""
    from plumbline.api import Settings as ApiSettings
    from plumbline.checker import Settings as CheckerSettings

    def env_of(name):
        d = find("Deployment", name)
        return {e["name"]: e.get("value") for e in d["spec"]["template"]["spec"]["containers"][0]["env"]}

    api, checker = env_of("plumbline-api"), env_of("plumbline-checker")
    s = ApiSettings()
    assert s.embed_threads == int(api["PLUMBLINE_EMBED_THREADS"])
    assert s.max_concurrency == int(api["PLUMBLINE_MAX_CONCURRENCY"])
    assert s.max_queue == int(api["PLUMBLINE_MAX_QUEUE"])
    assert s.max_wait_s * 1000 == float(api["PLUMBLINE_MAX_WAIT_MS"])
    c = CheckerSettings()
    assert c.probe_rps == float(checker["PLUMBLINE_PROBE_RPS"])
    assert c.gate_concurrency == int(checker["PLUMBLINE_GATE_CONCURRENCY"])
