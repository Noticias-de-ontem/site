from datetime import date

import pregenerator as p
from historical_relevance import SCORE_KEYS, normalize_relevance


def relevance(value):
    return {**dict.fromkeys(SCORE_KEYS, value), "justification": "Avaliação documentada da ocorrência."}


def test_conflicting_scores_are_reassessed_without_inventing_a_result(monkeypatch):
    sources = [{"title": "Fonte verificável", "source_published_at": "2020-03-12"}]
    rows = [{"idx": 0, "eligible": True, "audience_scope": "portugal", "audience_interest_score": 85,
             "fact": "Facto documentado.", "relevance": relevance(0)}]
    monkeypatch.setattr(p, "_source_evidence_text", lambda source: "Evidência original.")

    def decide(pool, stage, day, lang, prompt, records, valid, size, **kwargs):
        assert stage == "analysis_relevance" and day == date(2027, 3, 12)
        assert records[0]["excerpt"] == "Evidência original."
        assert valid({"relevance": relevance(50)}) and not valid({"relevance": {}})
        assert not valid({"relevance": relevance(True)})
        assert not valid({"relevance": relevance("50")})
        return [{"idx": 0, "relevance": relevance(20)}]

    monkeypatch.setattr(p, "decisions", decide)
    p._review_inconsistent_relevance(rows, sources, "pt", date(2027, 3, 12))
    assert normalize_relevance(rows[0]["relevance"])["weighted_score"] == 20
    assert not p._eligible_for_independent_review(rows[0])


def test_consistent_or_weak_scores_do_not_trigger_review(monkeypatch):
    monkeypatch.setattr(p, "decisions", lambda *a, **k: (_ for _ in ()).throw(AssertionError()))
    rows = [{"eligible": True, "audience_scope": "portugal", "audience_interest_score": 85,
             "relevance": relevance(65)},
            {"eligible": True, "audience_scope": "portugal", "audience_interest_score": 40,
             "relevance": relevance(0)}, {"eligible": False}]
    p._review_inconsistent_relevance(rows, [], "pt", date(2027, 3, 12))
