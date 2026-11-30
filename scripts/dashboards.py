"""Generate the Grafana dashboards as JSON.

    python scripts/dashboards.py

Writes deploy/platform/monitoring/dashboards/*.json.
"""

from __future__ import annotations

import json
import os

OUT = os.path.join(os.path.dirname(__file__), "..", "deploy", "platform", "monitoring", "dashboards")
DS = {"type": "prometheus", "uid": "prometheus"}


class Board:
    def __init__(self, uid: str, title: str):
        self.uid = uid
        self.title = title
        self.panels: list[dict] = []
        self.y = 0
        self.x = 0
        self.row_h = 0

    def _place(self, w: int, h: int) -> dict:
        if self.x + w > 24:
            self.x = 0
            self.y += self.row_h
            self.row_h = 0
        pos = {"x": self.x, "y": self.y, "w": w, "h": h}
        self.x += w
        self.row_h = max(self.row_h, h)
        return pos

    def row(self, title: str) -> None:
        if self.x:
            self.x = 0
            self.y += self.row_h
            self.row_h = 0
        self.panels.append(
            {
                "type": "row",
                "title": title,
                "id": len(self.panels) + 1,
                "collapsed": False,
                "gridPos": {"x": 0, "y": self.y, "w": 24, "h": 1},
                "panels": [],
            }
        )
        self.y += 1

    def ts(self, title, targets, unit="short", w=12, h=8, desc="", thresholds=None, minv=None, maxv=None, stack=False):
        fc = {
            "defaults": {
                "unit": unit,
                "custom": {
                    "lineWidth": 2,
                    "fillOpacity": 10,
                    "spanNulls": False,
                    "stacking": {"mode": "normal" if stack else "none"},
                },
            },
            "overrides": [],
        }
        if minv is not None:
            fc["defaults"]["min"] = minv
        if maxv is not None:
            fc["defaults"]["max"] = maxv
        if thresholds:
            fc["defaults"]["thresholds"] = {
                "mode": "absolute",
                "steps": [{"color": "green", "value": None}] + [{"color": c, "value": v} for v, c in thresholds],
            }
            fc["defaults"]["custom"]["thresholdsStyle"] = {"mode": "line"}
        self.panels.append(
            {
                "type": "timeseries",
                "title": title,
                "description": desc,
                "id": len(self.panels) + 1,
                "datasource": DS,
                "gridPos": self._place(w, h),
                "fieldConfig": fc,
                "options": {"legend": {"displayMode": "list", "placement": "bottom"}, "tooltip": {"mode": "multi"}},
                "targets": [
                    {"datasource": DS, "expr": e, "legendFormat": lg, "refId": chr(65 + i)}
                    for i, (e, lg) in enumerate(targets)
                ],
            }
        )

    def stat(self, title, expr, unit="short", w=4, h=4, desc="", thresholds=None, legend="", decimals=None):
        fc = {"defaults": {"unit": unit}, "overrides": []}
        if decimals is not None:
            fc["defaults"]["decimals"] = decimals
        # A stat with no limit of its own is drawn in the text colour. Grafana's
        # default turns any value above 80 red.
        steps = thresholds or [{"color": "text", "value": None}]
        fc["defaults"]["thresholds"] = {"mode": "absolute", "steps": steps}
        self.panels.append(
            {
                "type": "stat",
                "title": title,
                "description": desc,
                "id": len(self.panels) + 1,
                "datasource": DS,
                "gridPos": self._place(w, h),
                "fieldConfig": fc,
                "options": {
                    "reduceOptions": {"calcs": ["lastNotNull"]},
                    "colorMode": "value",
                    "graphMode": "none",
                    "textMode": "auto",
                },
                "targets": [{"datasource": DS, "expr": expr, "legendFormat": legend, "refId": "A", "instant": True}],
            }
        )

    def table(self, title, expr, w=12, h=5, desc=""):
        self.panels.append(
            {
                "type": "table",
                "title": title,
                "description": desc,
                "id": len(self.panels) + 1,
                "datasource": DS,
                "gridPos": self._place(w, h),
                "targets": [{"datasource": DS, "expr": expr, "refId": "A", "instant": True, "format": "table"}],
                "transformations": [
                    {"id": "organize", "options": {"excludeByName": {"Time": True, "Value": True, "__name__": True}}}
                ],
            }
        )

    def json(self) -> dict:
        return {
            "uid": self.uid,
            "title": self.title,
            "editable": False,
            "schemaVersion": 39,
            "time": {"from": "now-1h", "to": "now"},
            "refresh": "10s",
            "timezone": "utc",
            "tags": ["plumbline"],
            "panels": self.panels,
        }


RED = "red"
GREEN = "green"
AMBER = "orange"


def service() -> Board:
    b = Board("plumbline-service", "Plumbline service")
    b.row("Objectives")
    b.stat(
        "Availability, 1h",
        "1 - plumbline:error_ratio:rate1h",
        unit="percentunit",
        decimals=3,
        desc="Share of counted requests (all except 429) answered without a server error, mismatch or incomplete result. Objective 99.5% over 30 days.",
        thresholds=[{"color": RED, "value": None}, {"color": AMBER, "value": 0.99}, {"color": GREEN, "value": 0.995}],
    )
    b.stat(
        "p95 latency, complete, 5m",
        "plumbline:latency_complete:p95_5m",
        unit="s",
        desc="Objective: p95 at or below 150 ms at the stated request rate.",
        thresholds=[{"color": GREEN, "value": None}, {"color": AMBER, "value": 0.12}, {"color": RED, "value": 0.15}],
    )
    b.stat(
        "Probe recall@10, 15m",
        "plumbline:probe_recall:mean15m",
        unit="percentunit",
        decimals=3,
        desc="Mean recall@10 of complete responses to probe queries, against exact nearest neighbours. Objective at least 0.97.",
        thresholds=[{"color": RED, "value": None}, {"color": GREEN, "value": 0.97}],
    )
    b.stat(
        "Complete responses below recall, 24h",
        "sum(increase(plumbline_probe_complete_below_threshold_total[24h]))",
        desc="Responses marked complete that missed the per-query recall threshold. Must be 0.",
        thresholds=[{"color": GREEN, "value": None}, {"color": RED, "value": 1}],
        decimals=0,
    )
    b.stat(
        "Refused with 429, 5m",
        "plumbline:refused_ratio:rate5m",
        unit="percentunit",
        decimals=2,
        thresholds=[{"color": GREEN, "value": None}, {"color": AMBER, "value": 0.01}, {"color": RED, "value": 0.05}],
    )
    b.stat(
        "Model and index match",
        'min(plumbline_model_index_match{app=~"plumbline-api|plumbline-api-primary"})',
        desc="1 when every pod's model fingerprint equals its index's model fingerprint.",
        thresholds=[{"color": RED, "value": None}, {"color": GREEN, "value": 1}],
    )
    b.row("Traffic")
    b.ts(
        "Requests by result",
        [('sum by (result) (rate(plumbline_requests_total{traffic="user"}[1m]))', "{{result}}")],
        unit="reqps",
        stack=True,
    )
    b.ts(
        "Requests by status code",
        [('sum by (code) (rate(plumbline_requests_total{traffic="user"}[1m]))', "{{code}}")],
        unit="reqps",
        stack=True,
    )
    b.ts(
        "Latency of complete searches",
        [
            (
                'histogram_quantile(0.5, sum by (le) (rate(plumbline_request_duration_seconds_bucket{traffic="user", result="complete"}[1m])))',
                "p50",
            ),
            (
                'histogram_quantile(0.95, sum by (le) (rate(plumbline_request_duration_seconds_bucket{traffic="user", result="complete"}[1m])))',
                "p95",
            ),
            (
                'histogram_quantile(0.99, sum by (le) (rate(plumbline_request_duration_seconds_bucket{traffic="user", result="complete"}[1m])))',
                "p99",
            ),
        ],
        unit="s",
        thresholds=[(0.15, RED)],
    )
    b.ts(
        "Error ratio against budget",
        [("plumbline:error_ratio:rate5m", "5m"), ("plumbline:error_ratio:rate1h", "1h")],
        unit="percentunit",
        thresholds=[(0.005, AMBER), (0.072, RED)],
        desc="Amber line: the 0.5% budget. Red line: the fast burn threshold (14.4 times).",
    )
    b.row("Correctness")
    b.ts(
        "Probe recall@10",
        [
            (
                "sum(rate(plumbline_probe_recall_sum_total[5m])) / sum(rate(plumbline_probe_recall_count_total[5m]))",
                "complete responses",
            ),
            (
                "sum(rate(plumbline_probe_degraded_recall_sum_total[5m])) / sum(rate(plumbline_probe_degraded_count_total[5m]))",
                "degraded responses",
            ),
        ],
        unit="percentunit",
        minv=0,
        maxv=1,
        thresholds=[(0.97, AMBER)],
    )
    b.ts(
        "Prober outcomes",
        [("sum by (outcome) (rate(plumbline_probe_requests_total[1m]))", "{{outcome}}")],
        unit="reqps",
        stack=True,
    )
    b.ts("Shard keys verified", [("min by (shard) (plumbline_shard_verified)", "{{shard}}")], minv=0, maxv=1)
    b.ts(
        "Shard keys left out of results",
        [("sum by (shard, reason) (rate(plumbline_shard_failures_total[1m]))", "{{shard}} {{reason}}")],
        unit="reqps",
    )
    b.row("Capacity")
    b.ts(
        "Admission",
        [
            ("sum(plumbline_admission_active)", "active"),
            ("sum(plumbline_admission_waiting)", "waiting"),
            ("sum by (reason) (rate(plumbline_admission_rejected_total[1m]))", "rejected {{reason}}/s"),
        ],
    )
    b.ts(
        "API pod CPU",
        [
            (
                'sum by (pod) (rate(container_cpu_usage_seconds_total{namespace="plumbline", pod=~"plumbline-api.*", container!=""}[1m]))',
                "{{pod}}",
            )
        ],
        unit="short",
    )
    b.ts(
        "Per shard query p95",
        [
            (
                "histogram_quantile(0.95, sum by (le, shard) (rate(plumbline_shard_query_duration_seconds_bucket[1m])))",
                "{{shard}}",
            )
        ],
        unit="s",
    )
    b.ts(
        "Embedding p95",
        [("histogram_quantile(0.95, sum by (le) (rate(plumbline_embed_duration_seconds_bucket[1m])))", "p95")],
        unit="s",
    )
    b.row("Releases")
    b.table(
        "Serving model and index",
        "max by (app, model_name, model_fingerprint, index_version) (plumbline_build_info)",
        w=16,
    )
    b.stat(
        "Canary status",
        'max(flagger_canary_status{exported_namespace="plumbline"})',
        desc="0 running, 1 succeeded, 2 failed.",
        w=4,
    )
    b.stat("Canary weight", 'max(flagger_canary_weight{exported_namespace="plumbline"})', unit="percent", w=4)
    b.ts(
        "Canary weight over time",
        [('max by (name) (flagger_canary_weight{exported_namespace="plumbline"})', "{{name}}")],
        unit="percent",
        w=24,
        h=6,
    )
    return b


def data() -> Board:
    b = Board("plumbline-data", "Plumbline data and platform")
    b.row("Qdrant")
    b.ts("Qdrant pods up", [('up{job="qdrant"}', "{{pod}}")], minv=0, maxv=1)
    b.ts(
        "Qdrant disk free",
        [
            (
                'node_filesystem_avail_bytes{mountpoint=~"/mnt/plumbline-qdrant|/var/lib/kubelet/.*hcloud.*"} / node_filesystem_size_bytes',
                "{{node}}",
            )
        ],
        unit="percentunit",
        minv=0,
        maxv=1,
        thresholds=[(0.2, AMBER)],
    )
    b.ts(
        "Qdrant memory",
        [
            (
                'sum by (pod) (container_memory_working_set_bytes{namespace="plumbline", pod=~"qdrant-.*", container!=""})',
                "{{pod}}",
            )
        ],
        unit="bytes",
    )
    b.ts(
        "Qdrant CPU",
        [
            (
                'sum by (pod) (rate(container_cpu_usage_seconds_total{namespace="plumbline", pod=~"qdrant-.*", container!=""}[1m]))',
                "{{pod}}",
            )
        ],
    )
    b.row("Backups")
    b.stat(
        "Last backup age",
        "time() - plumbline_backup_last_success_timestamp_seconds",
        unit="s",
        thresholds=[{"color": GREEN, "value": None}, {"color": RED, "value": 25200}],
    )
    b.stat("Last backup duration", "plumbline_backup_duration_seconds", unit="s")
    b.stat(
        "Last verified restore age",
        "time() - plumbline_restore_last_success_timestamp_seconds",
        unit="s",
        thresholds=[{"color": GREEN, "value": None}, {"color": RED, "value": 93600}],
    )
    b.stat("Last restore duration", "plumbline_restore_duration_seconds", unit="s")
    b.stat(
        "Restored recall@10",
        "plumbline_restore_recall_mean",
        unit="percentunit",
        decimals=3,
        thresholds=[{"color": RED, "value": None}, {"color": GREEN, "value": 0.97}],
    )
    b.stat(
        "Backup failed after last success",
        "plumbline_backup_last_failure_timestamp_seconds > bool (plumbline_backup_last_success_timestamp_seconds or vector(0))",
        thresholds=[{"color": GREEN, "value": None}, {"color": RED, "value": 1}],
    )
    b.row("Cluster")
    b.ts("Node ready", [('kube_node_status_condition{condition="Ready",status="true"}', "{{node}}")], minv=0, maxv=1)
    b.ts("Firing alerts", [('sum by (alertname) (ALERTS{alertstate="firing"})', "{{alertname}}")], stack=True)
    b.ts(
        "Container restarts, 15m",
        [
            (
                "sum by (namespace, pod) (increase(kube_pod_container_status_restarts_total[15m])) > 0",
                "{{namespace}}/{{pod}}",
            )
        ],
    )
    b.ts(
        "Node CPU busy",
        [('1 - avg by (node) (rate(node_cpu_seconds_total{mode="idle"}[1m]))', "{{node}}")],
        unit="percentunit",
    )
    return b


def main() -> None:
    os.makedirs(OUT, exist_ok=True)
    for board in (service(), data()):
        with open(os.path.join(OUT, f"{board.uid}.json"), "w") as fh:
            json.dump(board.json(), fh, indent=1, sort_keys=True)
            fh.write("\n")
        print("wrote", board.uid)


if __name__ == "__main__":
    main()
