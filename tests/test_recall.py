from plumbline.recall import ProbeQuery, recall_at_k, relevant_set, summarise


def q():
    return ProbeQuery(
        qid="p1",
        text="t",
        gt_ids=list(range(15)),
        gt_scores=[1.0 - 0.01 * i for i in range(9)] + [0.5, 0.5, 0.49999, 0.4, 0.3, 0.2],
    )


def test_relevant_set_includes_ties_at_the_boundary():
    assert relevant_set(q(), 10) == set(range(12))


def test_recall_counts_tied_alternatives():
    assert recall_at_k([0, 1, 2, 3, 4, 5, 6, 7, 8, 10], q(), 10) == 1.0
    assert recall_at_k([0, 1, 2, 3, 4, 5, 6, 7, 8, 11], q(), 10) == 1.0


def test_recall_ignores_ids_outside_the_tie_window():
    assert recall_at_k([0, 1, 2, 3, 4, 5, 6, 7, 8, 12], q(), 10) == 0.9


def test_duplicates_count_once():
    assert recall_at_k([0] * 10, q(), 10) == 0.1


def test_summary():
    s = summarise([1.0, 0.9, 0.7], 0.8)
    assert s.below_threshold == 1 and s.min == 0.7 and abs(s.mean - 0.8666) < 1e-3
