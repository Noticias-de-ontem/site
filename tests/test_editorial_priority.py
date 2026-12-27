from datetime import date

import editorial_steps as steps


def test_priority_refines_every_source_before_reserve_cutoff(monkeypatch):
    candidates = [
        {"url": "https://example.org/a", "title": "Primeiro", "_triage_score": 5},
        {"url": "https://example.org/b", "title": "Segundo", "_triage_score": 4},
        {"url": "https://example.org/c", "title": "Terceiro", "_triage_score": 2},
    ]

    def decisions(pool, stage, day, lang, instruction, records, valid, size, **kwargs):
        assert stage == "triage_priority" and len(records) == 3
        assert valid({"priority_score": 100}) and not valid({"priority_score": 101})
        assert records[1]["source_excerpt"] == "Segundo verificável"
        return [{"idx": 0, "priority_score": 72}, {"idx": 1, "priority_score": 94},
                {"idx": 2, "priority_score": 99}]

    monkeypatch.setattr(steps, "decisions", decisions)
    result = steps.refine_triage_priority(None, candidates, "pt", date(2027, 3, 12), "Perfil",
                                         evidence_fn=lambda item: item["title"] + " verificável")
    assert [item["title"] for item in result] == ["Terceiro", "Segundo", "Primeiro"]
    assert [item["_editorial_priority_score"] for item in result] == [99, 94, 72]


def test_priority_still_reviews_a_source_with_low_coarse_score(monkeypatch):
    calls = []

    def decisions(pool, stage, day, lang, instruction, records, valid, size, **kwargs):
        calls.append((stage, records))
        return [{"idx": 0, "priority_score": 88}]

    monkeypatch.setattr(steps, "decisions", decisions)
    candidates = [{"title": "Reserva", "_triage_score": 2}]
    result = steps.refine_triage_priority(None, candidates, "pt", date(2027, 3, 12), "Perfil",
                                          evidence_fn=lambda item: "evidência própria")
    assert len(calls) == 1
    assert calls[0][0] == "triage_priority"
    assert calls[0][1][0]["source_excerpt"] == "evidência própria"
    assert result[0]["_editorial_priority_score"] == 88


def test_priority_reuses_title_pass_result_without_another_provider_call(monkeypatch):
    def unexpected(*args, **kwargs):
        raise AssertionError("priority was already assessed during title triage")

    monkeypatch.setattr(steps, "decisions", unexpected)
    candidates = [
        {"url": "https://example.org/a", "title": "Mais forte", "_triage_score": 4,
         "_editorial_priority_score": 91},
        {"url": "https://example.org/b", "title": "Menos forte", "_triage_score": 5,
         "_editorial_priority_score": 53},
    ]
    result = steps.refine_triage_priority(None, candidates, "pt", date(2027, 3, 12), "Perfil",
                                          evidence_fn=lambda item: item["title"])
    assert [item["title"] for item in result] == ["Mais forte", "Menos forte"]
