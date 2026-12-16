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
    assert len(result) == 9
    assert len({row["pool_index"] for row in result}) == 9
    assert len({row["current_index"] for row in result}) == 9
    assert all(row["model"] == "google:test" for row in result)
    assert len(calls) >= 2


def test_context_batches_continue_after_rejections():
    history, current = articles(2)
    calls = []

    def decide(pool, stage, day, lang, prompt, records, valid, size, **kwargs):
        calls.append(records)
        if len(calls) == 1:
            return [{"idx": i, "supported": False, "reason": "Ligação insuficiente."}
                    for i in range(len(records))]
        return []

    with patch.object(p, "decisions", side_effect=decide):
        assert p._contextual_match_batches(DAY, "pt", history, current) == []
    assert len(calls) == 1


def test_context_batches_skip_unrelated_records():
    history = [{"pool_index": 0, "title": "Teatro regional", "context": "Peça musical"}]
    current = [{"current_index": 0, "title": "Frota ferroviária", "summary": "Linhas elétricas"}]
    with patch.object(p, "decisions") as decide:
        assert p._contextual_match_batches(DAY, "pt", history, current) == []
    decide.assert_not_called()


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
        assert len(p._audit_contextual_pairs(pairs, DAY, "pt")) == 1
    with patch.object(p, "decisions", return_value=[dict(answer, current_quote="O Acordo Aurora foi revogado.")]):
        assert p._audit_contextual_pairs(pairs, DAY, "pt") == []
