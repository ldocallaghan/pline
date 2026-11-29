// Load test scenarios for the search API.
//
//   SCENARIO=steady   RATE=<req/s> DURATION=<e.g. 3m>
//   SCENARIO=ramp     MAX_RATE=<req/s> DURATION=<per stage>
//   SCENARIO=overload RATE=<req/s> DURATION=<e.g. 3m>
//
// Queries are the probe set titles, so every answer can be checked against
// exact ground truth afterwards if needed. Results are written as JSON to
// /results/<scenario>-<time>.json.
import http from "k6/http";
import { check } from "k6";
import { Counter, Trend } from "k6/metrics";

const TARGET = __ENV.TARGET || "http://127.0.0.1:8080";
const SCENARIO = __ENV.SCENARIO || "steady";
const RATE = parseInt(__ENV.RATE || "20");
const MAX_RATE = parseInt(__ENV.MAX_RATE || "200");
const DURATION = __ENV.DURATION || "3m";
const queries = JSON.parse(open(__ENV.QUERIES || "/queries.json"));

const completeLatency = new Trend("complete_latency", true);
const refusedLatency = new Trend("refused_latency", true);
const complete = new Counter("result_complete");
const degraded = new Counter("result_degraded");
const refused = new Counter("result_429");
const unavailable = new Counter("result_503");
const errors = new Counter("result_error");
const retryAfterMissing = new Counter("retry_after_missing");

function scenarios() {
  if (SCENARIO === "ramp") {
    const stages = [];
    for (let r = Math.max(10, MAX_RATE / 10); r <= MAX_RATE; r += MAX_RATE / 10) {
      stages.push({ target: Math.round(r), duration: "20s" });
      stages.push({ target: Math.round(r), duration: DURATION });
    }
    return {
      ramp: {
        executor: "ramping-arrival-rate",
        startRate: 5,
        timeUnit: "1s",
        preAllocatedVUs: 50,
        maxVUs: 400,
        stages: stages,
      },
    };
  }
  return {
    [SCENARIO]: {
      executor: "constant-arrival-rate",
      rate: RATE,
      timeUnit: "1s",
      duration: DURATION,
      preAllocatedVUs: Math.min(400, RATE * 2),
      maxVUs: 600,
    },
  };
}

export const options = {
  scenarios: scenarios(),
  summaryTrendStats: ["avg", "min", "med", "p(90)", "p(95)", "p(99)", "max", "count"],
  discardResponseBodies: false,
};

export default function () {
  const q = queries[Math.floor(Math.random() * queries.length)];
  const res = http.post(`${TARGET}/v1/search`, JSON.stringify({ q: q, k: 10 }), {
    headers: { "Content-Type": "application/json" },
    timeout: "10s",
  });
  if (res.status === 200) {
    const body = res.json();
    if (body.result === "complete") {
      complete.add(1);
      completeLatency.add(res.timings.duration);
    } else {
      degraded.add(1);
    }
  } else if (res.status === 429) {
    refused.add(1);
    refusedLatency.add(res.timings.duration);
    if (!res.headers["Retry-After"]) retryAfterMissing.add(1);
  } else if (res.status === 503) {
    unavailable.add(1);
  } else {
    errors.add(1);
  }
  check(res, { "status is 200 or 429": (r) => r.status === 200 || r.status === 429 });
}

export function handleSummary(data) {
  const stamp = new Date().toISOString().replace(/[:.]/g, "-");
  const out = {
    scenario: SCENARIO,
    rate: SCENARIO === "ramp" ? MAX_RATE : RATE,
    duration: DURATION,
    target: TARGET,
    machine: __ENV.MACHINE || "unknown",
    metrics: data.metrics,
  };
  return {
    [`/results/${SCENARIO}-${stamp}.json`]: JSON.stringify(out, null, 1),
    stdout: JSON.stringify(
      {
        scenario: SCENARIO,
        rate: out.rate,
        complete: (data.metrics.result_complete || { values: { count: 0 } }).values.count,
        degraded: (data.metrics.result_degraded || { values: { count: 0 } }).values.count,
        refused_429: (data.metrics.result_429 || { values: { count: 0 } }).values.count,
        unavailable_503: (data.metrics.result_503 || { values: { count: 0 } }).values.count,
        errors: (data.metrics.result_error || { values: { count: 0 } }).values.count,
        complete_latency_ms: data.metrics.complete_latency ? data.metrics.complete_latency.values : null,
        achieved_rps: data.metrics.http_reqs.values.rate,
      },
      null,
      1,
    ) + "\n",
  };
}
