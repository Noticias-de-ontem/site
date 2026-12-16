from datetime import date
from unittest.mock import patch

import pregenerator as p


DAY = date(2026, 12, 16)


def articles(count):
    history = [
        {"pool_index": i, "title": f"Projeto ferroviário Atlântico {i}",
         "context": "Ligação ferroviária Atlântico", "original_date": "2020-12-16"}
        for i in range(count)
    ]
    current = [
        {"current_index": i, "title": f"Projeto ferroviário Atlântico {i}",
         "summary": "Ligação ferroviária Atlântico", "source_published_or_seen_date": "2026-12-16"}
        for i in range(count)
    ]
    return history, current


def test_context_batches_only_send_specific_pairs_and_keep_distinct_events():
    history, current = articles(12)
    history.append({"pool_index": 12, "title": "Cultura regional", "context": "Espetáculo musical"})
    calls = []

    def decide(pool, stage, day, lang, prompt, records, valid, size, **kwargs):
        assert stage == "suggestions_context" and day == DAY
        assert size == 6 and len(records) <= size
        assert all("Cultura regional" not in row["historical_title"] for row in records)
        calls.append(records)
        rows = []
        for i, record in enumerate(records):
            row = {"idx": i, "supported": True, "event_name": record["historical_title"],
                   "phase": "decisão", "reason": "A ligação consta dos dois registos.", "_model": "google:test"}
            assert valid(row)
            rows.append(row)
        return rows

    with patch.object(p, "decisions", side_effect=decide):
        result = p._contextual_match_batches(DAY, "pt", history, current)
    assert len(result) == 3
    assert len({row["pool_index"] for row in result}) == 3
    assert len({row["current_index"] for row in result}) == 3
    assert all(row["model"] == "google:test" for row in result)
    assert len(calls) == 1


def test_context_batches_continue_after_rejections():
    history, current = articles(2)
    calls = []

    def decide(pool, stage, day, lang, prompt, records, valid, size, **kwargs):
        calls.append(records)
        return [{"idx": i, "supported": False, "reason": "Ligação insuficiente."}
                for i in range(len(records))]

    with patch.object(p, "decisions", side_effect=decide):
        assert p._contextual_match_batches(DAY, "pt", history, current) == []
    assert len(calls) == 2


def test_context_batches_skip_unrelated_records():
    history = [{"pool_index": 0, "title": "Teatro regional", "context": "Peça musical"}]
    current = [{"current_index": 0, "title": "Frota ferroviária", "summary": "Linhas elétricas"}]
    with patch.object(p, "decisions") as decide:
        assert p._contextual_match_batches(DAY, "pt", history, current) == []
    decide.assert_not_called()


def test_context_batches_defer_unresolved_pairs_without_losing_valid_results():
    history, current = articles(8)

    def decide(pool, stage, day, lang, prompt, records, valid, size, **kwargs):
        assert kwargs["defer_provider_failure"] is True
        kwargs["unresolved_indices"].append(1)
        return [{"idx": 0, "supported": True, "event_name": "Projeto ferroviário Atlântico 0",
                 "phase": "decisão", "reason": "Ligação documentada.", "_model": "google:test"}]

    with patch.object(p, "decisions", side_effect=decide) as mocked:
        assert len(p._contextual_match_batches(DAY, "pt", history, current)) == 1
    assert mocked.call_count == 1


def test_context_batches_resume_beyond_per_run_budget(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("EDITORIAL_RUNTIME_ENABLED", "1")
    history, current = articles(8)
    evaluated = set()

    def decide(pool, stage, day, lang, prompt, records, valid, size, **kwargs):
        for record in records:
            pair = (record["historical_title"], record["current_title"])
            assert pair not in evaluated
            evaluated.add(pair)
        return [{"idx": i, "supported": False, "reason": "Ligação insuficiente."}
                for i in range(len(records))]

    with patch.object(p, "decisions", side_effect=decide) as mocked:
        assert p._contextual_match_batches(DAY, "pt", history, current) == []
        assert mocked.call_count == 2
        assert p._contextual_match_batches(DAY, "pt", history, current) == []
        assert mocked.call_count > 2


def test_contextual_audit_uses_separate_model_and_rejects_unsupported():
    pairs = [({"title": "História", "trigger": "Descrição", "relevance_reason": "Ligação proposta",
               "event_phase": "decisão", "context_match_model": "google:one"},
              {"title": "Atualidade", "summary": "Descrição atual"})]

    def decide(pool, stage, day, lang, prompt, records, valid, size, **kwargs):
        assert stage == "conditional_audit"
        assert kwargs["independent"] is True
        assert records[0]["_analysis_model"] == "google:one"
        return [{"idx": 0, "supported": False, "same_event": False, "direct_link": False,
                 "reason": "Sem prova suficiente."}]

    with patch.object(p, "decisions", side_effect=decide):
        assert p._audit_contextual_pairs(pairs, DAY, "pt") == []


def test_contextual_audit_requires_verbatim_evidence_in_both_records():
    pairs = [({"title": "Acordo Aurora aprovado", "trigger": "O Acordo Aurora foi aprovado pelo parlamento.",
               "relevance_reason": "Ligação proposta", "event_phase": "decisão"},
              {"title": "Revisão do Acordo Aurora", "summary": "A revisão do Acordo Aurora entrou em debate."})]
    answer = {"idx": 0, "same_event": False, "direct_link": True, "supported": True,
              "reason": "A revisão do acordo aprovado entrou em debate.", "event_anchor": "Acordo Aurora",
              "anchor_kind": "measure", "historical_quote": "O Acordo Aurora foi aprovado pelo parlamento.",
              "current_quote": "A revisão do Acordo Aurora entrou em debate."}
    with patch.object(p, "decisions", return_value=[answer]):
        suggestions = p._audit_contextual_pairs(pairs, DAY, "pt")
        assert len(suggestions) == 1
        evidence = suggestions[0]["context_evidence"]
        assert evidence["event_anchor"] == "Acordo Aurora"
        assert evidence["current_quote"] == answer["current_quote"]
        normalized = p.normalize_pending_post({"date": str(DAY), "external_suggestions": [
            dict(suggestions[0], suggestion_type="contextual")]})
        assert normalized["external_suggestions"][0]["context_evidence"] == evidence
    with patch.object(p, "decisions", return_value=[dict(answer, current_quote="O Acordo Aurora foi revogado.")]):
        assert p._audit_contextual_pairs(pairs, DAY, "pt") == []


def test_international_anniversary_needs_independent_exceptional_review():
    candidates = [{"title": f"Registo {i}", "historical_date": "2020-12-16"} for i in range(3)]

    def decide(pool, stage, day, lang, prompt, records, valid, size, **kwargs):
        assert kwargs["independent"] is True
        if stage == "anniversary_audit":
            return [{"idx": i, "source_match": True, "audience_scope": "portugal" if i < 2 else "international",
                     "interest": 80 if i < 2 else 65, "reason": "Relevância documentada."}
                    for i in range(len(records))]
        assert stage == "anniversary_reconsider"
        return [{"idx": 0, "exceptional": True, "reason": "Impacto internacional excecional."}]

    with patch.object(p, "decisions", side_effect=decide):
        assert len(p._audit_anniversary_suggestions(candidates, DAY, "pt")) == 3
