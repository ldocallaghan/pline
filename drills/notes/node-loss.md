The first run of this drill (report `2026-11-29-node-loss-run1.md`, on the provisional 90,000 passage index) failed two of its assertions:

- 10.7% of requests failed while the node was down. Every failure was a bare 503 from Envoy: the gateway kept sending requests to the API pod on the lost node until Kubernetes withdrew its endpoint. Qdrant lost no shard key; one answer was degraded and none was incomplete.
- No alert fired. Prometheus ran on the node that was killed.

Changes made after run 1:

- The gateway retries a request on another pod when the connection fails, is reset before the request is sent, or the stream is refused (`retry` in the BackendTrafficPolicy, `deploy/apps/plumbline/base/api.yaml`). A search has no side effects, so the retry is safe.
- The gateway takes a pod out of rotation for 30 seconds after two failed connections (passive health check). Status codes from the API do not count, because they are answers.
- Prometheus, Alertmanager, kube-state-metrics and the Pushgateway run on the control plane node (`nodeSelector` in `deploy/platform/monitoring`). On the real cluster that is the edge node; losing it takes the public endpoint with it, which the outside probe records.

Run 2 (`2026-11-29-node-loss-run2.md`, on the 300,000 passage index) showed that both changes worked: Envoy returned no bare 503, and KubeNodeNotReady, QdrantNodeDown and QdrantPodsMissing fired. It still failed the availability assertion: 11.8% of requests got no answer at all. The killed worker also ran one of the two Envoy pods, and the node port on the control plane kept sending connections to it until its endpoint was withdrawn.

Change made after run 2: the Envoy pods run on the control plane node (`deploy/platform/gateway-config/gateway.yaml`). On the real cluster that is the edge node, which holds the only public address, so the gateway's location matches where traffic enters.

Run 3 (`2026-11-29-node-loss.md`): all assertions passed. While the node was down, 1.5% of requests failed: 7 got no answer and 29 were refused with 503 `incomplete_result` while Qdrant noticed the lost peer; 20 answers that allowed it were marked degraded. KubeNodeNotReady, QdrantNodeDown and QdrantPodsMissing fired. From the moment the node returned, every strict request was answered complete.

What remains: when a peer is lost, some shard queries that Qdrant still routes to it time out (500 ms) before Qdrant marks the peer dead. The API counts those shard keys as missing, which is correct, but the result is a few seconds of 503s for strict requests.
