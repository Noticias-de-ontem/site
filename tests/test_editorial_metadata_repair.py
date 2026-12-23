from datetime import date

import pregenerator as p


def test_repairs_only_damaged_selected_rationales_without_changing_scores(monkeypatch):
    options = [{"source_headline": "Decisão pública", "summary": "A medida foi aprovada.",
                "relevance": {"weighted_score": 75, "justification": "Justificação íntegra."},
                "independent_editorial_review": {"interest": 80, "reason": "Razão danificada邻"}}]
    calls = []

    def repair(pool, stage, day, lang, instruction, records, valid, size, **kwargs):
        calls.append((stage, records[0]["field"]))
        row = {"idx": 0, "reason": "A medida tem efeitos públicos documentados."}
        assert valid(row)
        assert not valid({"idx": 0, "reason": "Razão danificada邻"})
        return [row]

    monkeypatch.setattr(p, "decisions", repair)
    assert p.repair_selected_metadata(options, "pt", date(2027, 1, 15))
    assert calls == [("audit_metadata_repair", "independent_editorial_review")]
    assert options[0]["relevance"]["weighted_score"] == 75
    assert options[0]["independent_editorial_review"]["interest"] == 80
    assert options[0]["current_relevance_rationale"] == "A medida tem efeitos públicos documentados."
    assert p.repair_selected_metadata(options, "pt", date(2027, 1, 15))
    assert len(calls) == 1


def test_failed_repair_does_not_change_any_rationale(monkeypatch):
    options = [{"relevance": {"justification": "Texto邻"},
                "independent_editorial_review": {"reason": "Outro邻"}}]
    results = iter(([{"reason": "Razão baseada na fonte."}], []))
    monkeypatch.setattr(p, "decisions", lambda *args, **kwargs: next(results))
    assert not p.repair_selected_metadata(options, "pt", date(2027, 1, 15))
    assert options[0]["relevance"]["justification"] == "Texto邻"
