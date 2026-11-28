"""Recall against exact nearest neighbours.

Each probe query stores its exact top K+E neighbours with their scores,
computed by brute force. A returned id counts as relevant when it is in the
exact top K, or when it is in the extended list with a score within TIE_TOL
of the K-th exact score. The second case covers ties and float rounding at
the boundary. Scores reported by the service are never used, so a service
that returns wrong passages with made-up scores cannot pass.
"""

from __future__ import annotations

from dataclasses import dataclass

TIE_TOL = 1e-5


@dataclass(frozen=True)
class ProbeQuery:
    qid: str
    text: str
    gt_ids: list[int]
    gt_scores: list[float]


def relevant_set(q: ProbeQuery, k: int) -> set[int]:
    if len(q.gt_ids) < k:
        raise ValueError(f"probe query {q.qid} has fewer than {k} neighbours")
    kth = q.gt_scores[k - 1]
    rel = set(q.gt_ids[:k])
    for pid, score in zip(q.gt_ids[k:], q.gt_scores[k:], strict=True):
        if score >= kth - TIE_TOL:
            rel.add(pid)
    return rel


def recall_at_k(returned: list[int], q: ProbeQuery, k: int) -> float:
    rel = relevant_set(q, k)
    seen: set[int] = set()
    hits = 0
    for pid in returned[:k]:
        if pid in seen:
            continue
        seen.add(pid)
        if pid in rel:
            hits += 1
    return hits / k


def load_probe(data: dict) -> list[ProbeQuery]:
    return [
        ProbeQuery(qid=q["qid"], text=q["text"], gt_ids=[int(x) for x in q["gt_ids"]], gt_scores=list(q["gt_scores"]))
        for q in data["queries"]
    ]


@dataclass
class RecallSummary:
    n: int
    mean: float
    min: float
    below_threshold: int

    def to_json(self) -> dict:
        return {
            "n": self.n,
            "mean": round(self.mean, 4),
            "min": round(self.min, 4),
            "below_threshold": self.below_threshold,
        }


def summarise(values: list[float], per_query_threshold: float) -> RecallSummary:
    if not values:
        return RecallSummary(0, 0.0, 0.0, 0)
    return RecallSummary(
        n=len(values),
        mean=sum(values) / len(values),
        min=min(values),
        below_threshold=sum(1 for v in values if v < per_query_threshold),
    )
