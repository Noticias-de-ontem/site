import editorial_steps as steps


def test_headline_triage_does_not_send_descriptions(monkeypatch, tmp_path):
    from datetime import date

    monkeypatch.chdir(tmp_path)
    received = {}

    def decide(pool, stage, day, lang, instruction, records, *args, **kwargs):
        received.update(stage=stage, instruction=instruction, records=records)
        return [{"idx": 0, "score": 4, "priority_score": 82, "reason": "Decisão concreta"}]

    monkeypatch.setattr(steps, "decisions", decide)
    article = {"title": "Decisão pública confirmada", "source_published_at": "2020-12-21",
               "ai_summary": "Este texto completo só deve ser lido na análise seguinte.",
               "source_profile": "fonte"}
    ranked, deferred = steps.triage(None, [article], "pt", date(2026, 12, 21), "Perfil",
                                    already_prepared=True, headline_only=True)
    assert len(ranked) == 1 and not deferred
    assert received["stage"] == "triage"
    assert received["records"][0]["headline"] == article["title"]
    assert "lead" not in received["records"][0]
    assert "summary" not in received["records"][0]
    assert "ambiguous" in received["instruction"]
    assert "priority_score" in received["instruction"]
    assert "presentation limitation" in received["instruction"]
    assert ranked[0]["_editorial_priority_score"] == 82


def test_capture_url_is_not_used_as_a_headline():
    from publisher import _capture_candidate, score_arquivo_candidate

    pointer = _capture_candidate(
        {"url": "https://publico.pt/noticia/2020/12/21/governo-anuncia-medida-importante",
         "timestamp": "20201221120000", "route_day": "12-21"},
        None, set(), 12, 21)
    assert pointer is not None
    assert pointer["title"] == ""
    assert pointer["snippet"] == ""
    assert score_arquivo_candidate(pointer) == 0
