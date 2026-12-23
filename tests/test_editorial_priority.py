from datetime import date

import editorial_steps as steps


def test_priority_refines_all_strong_sources_without_dropping_reserves(monkeypatch):
    candidates = [
        {"url": "https://example.org/a", "title": "Primeiro", "_triage_score": 5},
        {"url": "https://example.org/b", "title": "Segundo", "_triage_score": 4},
        {"url": "https://example.org/c", "title": "Terceiro", "_triage_score": 2},
    ]

    def decisions(pool, stage, day, lang, instruction, records, valid, size):
        assert stage == "triage_priority" and len(records) == 2
        assert valid({"priority_score": 100}) and not valid({"priority_score": 101})
        assert records[1]["source_excerpt"] == "Segundo verificável"
        return [{"idx": 0, "priority_score": 72}, {"idx": 1, "priority_score": 94}]

    monkeypatch.setattr(steps, "decisions", decisions)
    result = steps.refine_triage_priority(None, candidates, "pt", date(2027, 3, 12), "Perfil",
                                         evidence_fn=lambda item: item["title"] + " verificável")
    assert [item["title"] for item in result] == ["Segundo", "Primeiro", "Terceiro"]
    assert "_editorial_priority_score" not in result[-1]


def test_priority_without_strong_sources_does_not_call_provider(monkeypatch):
    monkeypatch.setattr(steps, "decisions", lambda *args: (_ for _ in ()).throw(AssertionError()))
    candidates = [{"title": "Reserva", "_triage_score": 3}]
    assert steps.refine_triage_priority(None, candidates, "pt", date(2027, 3, 12), "Perfil",
                                        evidence_fn=lambda item: "") == candidates
