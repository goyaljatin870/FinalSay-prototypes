"""Run in backend with python -m pytest -s <path>. Offline semantic benchmark integrity check."""
from collections import Counter
import pytest
from finalsay.eval import corpus_regression as bench
from finalsay.models_iface.semantic_model import SemanticComparisonModel, SemanticModelUnavailable


def test_unavailable_semantic_cannot_pass(monkeypatch):
    counters = Counter()
    def unavailable_rank(*args, **kwargs):
        counters["ranking_unavailable"] += 1
        raise SemanticModelUnavailable("Simulated unavailable weights")
    def unavailable_predict(*args, **kwargs):
        counters["classification_unavailable"] += 1
        raise SemanticModelUnavailable("Simulated unavailable weights")
    monkeypatch.setattr(SemanticComparisonModel, "rank_candidates", unavailable_rank)
    monkeypatch.setattr(SemanticComparisonModel, "classify_with_evidence", unavailable_predict)
    try:
        summary = bench.run_corpus_regression(per_institution=1, seed=42, model_mode="semantic")
    except SemanticModelUnavailable:
        return
    failures = bench.evaluate_gates(summary)
    print(counters, "reported fallbacks", summary.model_fallback_count, "gate failures", failures)
    assert failures, "Missing semantic inference must fail the semantic benchmark"
