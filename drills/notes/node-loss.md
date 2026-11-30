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

Run 4 (`2026-11-30-node-loss.md`, release 0.1.6 with the check of every replica's count): all assertions passed. Earlier runs mounted the node's Qdrant disk by hand after starting the node, which hid a node that does not mount it at boot (see "Operating history" in DESIGN.md). This run checks instead that the node mounts it: it was mounted 2 s after the node started, and all Qdrant pods were ready 36 s after. While the node was down, 44 of 2,409 requests (1.8%) failed: 8 got no answer, 1 was a bare 503 from Envoy and 35 were refused with 503 `incomplete_result`. 30 answers that allowed it were marked degraded, and 175 were refused with 429. No complete answer was below the recall threshold.
