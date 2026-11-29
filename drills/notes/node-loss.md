The first run of this drill (report `2026-11-29-node-loss-run1.md`, on the provisional 90,000 passage index) failed two of its assertions:

- 10.7% of requests failed while the node was down. Every failure was a bare 503 from Envoy: the gateway kept sending requests to the API pod on the lost node until Kubernetes withdrew its endpoint. Qdrant lost no shard key; one answer was degraded and none was incomplete.
- No alert fired. Prometheus ran on the node that was killed.

Changes made after run 1:

- The gateway retries a request on another pod when the connection fails, is reset before the request is sent, or the stream is refused (`retry` in the BackendTrafficPolicy, `deploy/apps/plumbline/base/api.yaml`). A search has no side effects, so the retry is safe.
- The gateway takes a pod out of rotation for 30 seconds after two failed connections (passive health check). Status codes from the API do not count, because they are answers.
- Prometheus, Alertmanager, kube-state-metrics and the Pushgateway run on the control plane node (`nodeSelector` in `deploy/platform/monitoring`). On the real cluster that is the edge node; losing it takes the public endpoint with it, which the outside probe records.
