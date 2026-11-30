from prometheus_client import Counter, Gauge, Histogram

LATENCY_BUCKETS = (0.005, 0.01, 0.02, 0.03, 0.05, 0.075, 0.1, 0.15, 0.2, 0.3, 0.5, 0.75, 1.0, 2.0, 5.0)

REQUESTS = Counter(
    "plumbline_requests_total",
    "Search requests by HTTP status code, result and traffic source (user or gate).",
    ["code", "result", "traffic"],
)
LATENCY = Histogram(
    "plumbline_request_duration_seconds",
    "Search request duration by result and traffic source.",
    ["result", "traffic"],
    buckets=LATENCY_BUCKETS,
)
EMBED_LATENCY = Histogram("plumbline_embed_duration_seconds", "Query embedding duration.", buckets=LATENCY_BUCKETS)
SHARD_LATENCY = Histogram(
    "plumbline_shard_query_duration_seconds",
    "Per shard key query duration.",
    ["shard"],
    buckets=LATENCY_BUCKETS,
)
SHARD_FAILURES = Counter(
    "plumbline_shard_failures_total",
    "Shard keys left out of a result, by reason.",
    ["shard", "reason"],
)
ADMISSION_ACTIVE = Gauge("plumbline_admission_active", "Searches in progress.")
ADMISSION_WAITING = Gauge("plumbline_admission_waiting", "Searches waiting for a slot.")
ADMISSION_REJECTED = Counter("plumbline_admission_rejected_total", "Searches refused with 429.", ["reason"])
BUILD_INFO = Gauge(
    "plumbline_build_info",
    "Model and index this pod serves.",
    ["version", "model_name", "model_fingerprint", "index_version"],
)
MODEL_INDEX_MATCH = Gauge(
    "plumbline_model_index_match",
    "1 when the index was built by this pod's model, 0 when not, -1 when unknown.",
)
# The background check. The exception label keeps a fixed set of classes so
# its values stay bounded; anything else is "other".
VERIFY_COUNT_EXCEPTIONS = ("TimeoutError", "TransportError", "QdrantError")
VERIFY_COUNT_FAILURES = Counter(
    "plumbline_verify_count_failures_total",
    "Background counts of a shard key that failed, by exception class.",
    ["exception"],
)
VERIFY_ROUND = Histogram(
    "plumbline_verify_round_duration_seconds",
    "Duration of one background check round: every shard key's count and every peer's replica counts.",
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 10.0),
)
SHARD_VERIFIED = Gauge(
    "plumbline_shard_verified", "1 when the shard key count matched the manifest recently.", ["shard"]
)
