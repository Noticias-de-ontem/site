import json
from datetime import date

from editorial_selection import (
    SELECTION_CRITERIA_PROMPT,
    classify_story_phase,
    deduplicate_exact_stories,
    editorial_signals,
    historical_day_records,
    real_recent_publications,
)


def test_shadow_comparison_rejects_a_reason_cut_at_the_old_limit():
    import pregenerator as p

    row = {"slot": 1, "selected_option": 0, "reason": "palavra " * 37 + "cortado",
           "fact": "A fonte confirma o facto documentado."}
    row["reason"] = row["reason"].ljust(300, "x")
    option = {"title": "A ocorrência tem maior alcance", "summary": "A fonte confirma o facto documentado."}
    assert not p._valid_shadow_comparison({"recommendations": [row]}, {1: [option]})
    row["reason"] = "A ocorrência tem maior alcance público documentado."
    assert p._valid_shadow_comparison({"recommendations": [row]}, {1: [option]})


def test_exact_duplicates_are_removed_even_when_archive_dates_differ():
    rows = [
        {"title": "Decisão concreta com impacto público", "source_published_at": "2020-03-12"},
        {"title": "Decisão concreta com impacto público", "source_published_at": "2020-03-13"},
        {"title": "Outra decisão concreta com impacto público", "source_published_at": "2020-03-13"},
    ]
    result = deduplicate_exact_stories(rows)
    assert [row["title"] for row in result] == [
        "Decisão concreta com impacto público",
        "Outra decisão concreta com impacto público",
    ]


def test_archive_duplicate_identity_is_independent_of_calendar_date():
    rows = [
        {"title": "Primeira formulação do acontecimento", "duplicate_key": "central-fact",
         "source_published_at": "1998-03-12"},
        {"title": "Formulação revista do acontecimento", "duplicate_key": "central-fact",
         "source_published_at": "2018-03-13"},
    ]
    assert [row["title"] for row in deduplicate_exact_stories(rows)] == [
        "Primeira formulação do acontecimento",
    ]


def test_historical_day_keeps_every_earlier_year_without_a_year_window():
    target = date(2027, 3, 12)
    rows = [
        {"title": "A", "source_published_at": "1996-03-12"},
        {"title": "B", "source_published_at": "2008-03-12"},
        {"title": "C", "source_published_at": "2027-03-12"},
        {"title": "D", "source_published_at": "2008-03-13"},
    ]
    assert [row["title"] for row in historical_day_records(rows, target)] == ["A", "B"]


def test_story_phase_distinguishes_beginning_continuation_and_outcome():
    assert classify_story_phase({"title": "Processo começa com nova medida"}) == "beginning"
    assert classify_story_phase({"title": "Autoridade anunciou o início da mudança"}) == "beginning"
    assert classify_story_phase({"title": "Processo continua sem acordo"}) == "continuation"
    assert classify_story_phase({"title": "Parlamento aprovou a medida"}) == "outcome"


def test_selection_signals_are_generic_and_include_collective_surprise_nostalgia():
    criteria = " ".join(SELECTION_CRITERIA_PROMPT.split())
    signals = editorial_signals({
        "title": "Medida inédita afeta milhares de famílias e fica na memória coletiva",
        "summary": "A decisão teve impacto em serviços públicos.",
    })
    assert signals["collective_impact"] > 0
    assert signals["factual_surprise"] > 0
    assert signals["nostalgia"] > 0
    assert all(name not in SELECTION_CRITERIA_PROMPT for name in ("Apollo", "Nvidia", "example.org"))
    assert "collective impact" in SELECTION_CRITERIA_PROMPT
    assert "factual surprise" in SELECTION_CRITERIA_PROMPT
    assert "Nostalgia" in SELECTION_CRITERIA_PROMPT
    assert "continuation" in SELECTION_CRITERIA_PROMPT
    assert "presentation limitation" in criteria
    assert "Separate historical significance from current editorial interest" in criteria
    assert "substantially higher threshold" in criteria
    assert "strong, specific connection to Portugal" in criteria
    assert all(term not in criteria.casefold()
               for term in ("schools closed", "blackout", "covid", "march 12", "april 28"))


def test_documented_national_scope_sets_a_high_collective_impact_floor():
    signals = editorial_signals({
        "title": "Mudança anunciada para todas as instituições do país",
        "summary": "A decisão abrange todo o território e afeta o sistema público.",
    })
    assert signals["collective_impact"] >= 75
    assert "Calibrate collective_impact_score" in SELECTION_CRITERIA_PROMPT
    assert "breadth of reach from the duration of its effects" in SELECTION_CRITERIA_PROMPT


def test_global_selection_uses_complete_evidence_when_source_headline_is_clipped(tmp_path, monkeypatch):
    import pregenerator as p

    monkeypatch.chdir(tmp_path)
    options = []
    for index in range(11):
        options.append({
            "title": f"Facto documentado {index}",
            "_source_headline": f"Facto documentado {index}",
            "summary": "A fonte confirma a ocorrência concreta e a consequência pública.",
            "_source_context": "A fonte confirma a ocorrência concreta e a consequência pública.",
            "source_news_date": "2030-01-02",
            "year": "2030",
            "category": "SOCIEDADE",
            "audience_scope": "portugal",
            "audience_interest_score": 80,
            "editorial_tier": "high",
            "story_phase": "standalone",
            "collective_impact_score": 70,
            "factual_surprise_score": 60,
            "nostalgia_score": 20,
            "independent_editorial_review": {"reason": "A fonte confirma o facto."},
        })
    prompts = []

    def provider(prompt, **kwargs):
        prompts.append(prompt)
        return json.dumps({"selected": list(range(10))})

    monkeypatch.setattr(p.nvidia_pool, "chat_json", provider)
    selected = p._choose_global_editorial_candidates(options, date(2031, 1, 2), "pt")
    assert len(selected) == 10
    prompt = prompts[0]
    assert "complete supplied evidence fails" in prompt
    assert "clipped or incomplete source headline" in prompt
    assert "stories whose headline does not establish a fact" not in prompt


def test_profile_preserves_known_historical_occurrences():
    from pathlib import Path

    pt = Path("perfil_editorial_pt.txt").read_text(encoding="utf-8")
    en = Path("perfil_editorial_en.txt").read_text(encoding="utf-8")
    assert "apenas repetir um estado já conhecido" in pt
    assert "ocorrência histórica concluída pode manter interesse" in pt
    assert "merely repeats a known state" in en
    assert "completed historical occurrence may remain interesting" in en


def test_recent_coverage_requires_real_distinct_publications():
    day = date(2027, 3, 12)
    history = [
        {"post_id": "published-1", "date": date(2027, 2, 20), "title": "A", "published": True},
        {"post_id": "published-1", "date": date(2027, 2, 20), "title": "A", "published": True},
        {"post_id": "approved", "date": date(2027, 2, 21), "title": "B", "published": False},
        {"post_id": "published-2", "date": date(2027, 2, 22), "title": "C", "published": True},
        {"post_id": "published-3", "date": date(2027, 2, 23), "title": "D", "published": True},
        {"post_id": "calendar-moved", "date": date(2027, 2, 1),
         "published_at": "2027-02-25T18:00:00+00:00", "title": "F", "published": True},
        {"post_id": "published-outside-window", "date": date(2027, 2, 20),
         "published_at": "2027-02-09T18:00:00+00:00", "title": "G", "published": True},
        {"post_id": "old", "date": date(2027, 1, 1), "title": "E", "published": True},
    ]
    recent = real_recent_publications(history, day)
    assert [row["post_id"] for row in recent] == [
        "published-1", "published-2", "published-3", "calendar-moved",
    ]


def test_shadow_comparison_compares_both_slots_together_and_caches(tmp_path, monkeypatch):
    import pregenerator as p

    monkeypatch.chdir(tmp_path)
    slot_options = {
        slot: [
            {
                "title": (f"Inauguração do viaduto central {index}" if slot == 1
                          else f"Reforma do código civil {index}"),
                "summary": f"A fonte documenta a consequência factual {slot}-{index}.",
                "year": str(2000 + index),
                "article_url": f"https://news.invalid/{slot}/{index}",
                "story_phase": "beginning" if index == 0 else "continuation",
            }
            for index in range(5)
        ]
        for slot in (1, 2)
    }
    calls = []

    def provider(prompt, **kwargs):
        calls.append(prompt)
        assert "Reassess phase and reach from the source and verified fact" in prompt
        assert "without implying that it remains active" in prompt
        assert "Compare every supplied option from both slots as one editorial set" in prompt
        assert "describe distinct events" in prompt
        return json.dumps({
            "recommendations": [
                {"slot": slot, "selected_option": selected,
                 "reason": "A ocorrência tem consequência mais clara que as alternativas.",
                 "fact": f"A fonte documenta a consequência factual {slot}-{selected}."}
                for slot, selected in ((1, 4), (2, 2))
            ],
        })

    monkeypatch.setattr(p.nvidia_pool, "chat_json", provider)
    result = p.compare_shadow_recommendations(slot_options, date(2027, 3, 12))
    assert result[1]["selected_option"] == 4
    assert result[2]["selected_option"] == 2
    assert result[1]["approved"] is False
    assert result[1]["human_approval_required"] is True
    assert result[1]["comparison_algorithm_version"] == "comparative-selection-v5"
    assert result[1]["factual_justification"]
    assert len(result[1]["compared_options"]) == 10
    from scripts.audit_editorial_day import shadow_recommendation_issue
    for slot in (1, 2):
        assert shadow_recommendation_issue(result[slot], slot_options[slot], date(2027, 3, 12), slot=slot) is None
    duplicate = dict(result[1], compared_options=result[1]["compared_options"] + [result[1]["compared_options"][0]])
    assert shadow_recommendation_issue(duplicate, slot_options[1], date(2027, 3, 12), slot=1) == "invalid_comparative_scope"
    missing = dict(result[1], compared_options=result[1]["compared_options"][1:])
    assert shadow_recommendation_issue(missing, slot_options[1], date(2027, 3, 12), slot=1) == "invalid_comparative_scope"
    assert len(calls) == 1

    cached = p.compare_shadow_recommendations(slot_options, date(2027, 3, 12))
    assert cached[1]["selected_option"] == 4
    assert len(calls) == 1


def test_joint_shadow_comparison_rejects_duplicate_event_across_slots():
    import pregenerator as p

    event = {
        "title": "Decisão nacional altera o funcionamento das escolas",
        "summary": "A decisão suspende as aulas presenciais em todo o país.",
        "article_url": "https://news.invalid/escolas",
    }
    options = {1: [event], 2: [{**event, "title": "Governo suspende aulas em todas as escolas"}]}
    payload = {"recommendations": [
        {"slot": 1, "selected_option": 0, "reason": "A decisão muda a rotina nacional.",
         "fact": "A decisão suspende as aulas presenciais em todo o país."},
        {"slot": 2, "selected_option": 0, "reason": "A decisão muda a rotina nacional.",
         "fact": "A decisão suspende as aulas presenciais em todo o país."},
    ]}

    assert not p._valid_shadow_comparison(payload, options)


def test_shadow_comparison_failure_is_pending_without_local_fallback(tmp_path, monkeypatch):
    import pregenerator as p

    monkeypatch.chdir(tmp_path)
    options = {slot: [{"title": f"Opção {slot}-{idx}", "summary": "Facto documentado pela fonte."}
                     for idx in range(5)] for slot in (1, 2)}

    def unavailable(*args, **kwargs):
        raise RuntimeError("quota")

    monkeypatch.setattr(p.nvidia_pool, "chat_json", unavailable)
    assert p.compare_shadow_recommendations(options, date(2027, 3, 13)) is None
    assert p.shadow_recommendation(options[1]) is None


def test_shadow_comparison_retries_incomplete_decision_once(tmp_path, monkeypatch):
    import json
    import pregenerator as p

    monkeypatch.chdir(tmp_path)
    options = {slot: [{"title": f"Documento {slot}-{idx}", "summary": "A fonte confirma a decisão pública documentada."}
                     for idx in range(5)] for slot in (1, 2)}
    calls = []

    def provider(prompt, **kwargs):
        calls.append(prompt)
        if len(calls) == 1:
            return json.dumps({"recommendations": [{"slot": 1, "selected_option": 0}]})
        return json.dumps({"recommendations": [
            {"slot": slot, "selected_option": 2, "reason": "A consequência documentada é mais ampla.",
             "fact": "A fonte confirma a decisão pública documentada."}
            for slot in (1, 2)]})

    monkeypatch.setattr(p.nvidia_pool, "chat_json", provider)
    result = p.compare_shadow_recommendations(options, date(2027, 3, 12))
    assert len(calls) == 2 and result[1]["selected_option"] == 2
    assert "Documento 2-4" in calls[0]
    assert "Documento 2-4" in calls[1]
    assert "complete decision for every supplied slot" in calls[1]


def test_single_slot_shadow_comparison_does_not_claim_two_slots(tmp_path, monkeypatch):
    import json
    import pregenerator as p

    monkeypatch.chdir(tmp_path)
    options = {1: [{"title": f"Opção {idx}", "summary": "A fonte documenta a consequência factual."}
                   for idx in range(5)]}

    monkeypatch.setattr(
        p.nvidia_pool, "chat_json",
        lambda prompt, **kwargs: json.dumps({
            "recommendations": [{
                "slot": 1, "selected_option": 0,
                "reason": "A ocorrência tem consequência clara face às alternativas.",
                "fact": "A fonte documenta a consequência factual.",
            }],
        }),
    )
    result = p.compare_shadow_recommendations(options, date(2027, 3, 14))
    recommendation = result[1]
    assert recommendation["comparison_slots"] == [1]
    assert recommendation["comparison_scope"] == "single_slot"
    assert "dois slots" not in recommendation["decision_method"]
    assert "dois slots" not in recommendation["comparison_summary"]
    assert {row["slot"] for row in recommendation["compared_options"]} == {1}


def test_joint_shadow_comparison_keeps_valid_slot_from_partial_response(tmp_path, monkeypatch):
    import json
    import pregenerator as p

    monkeypatch.chdir(tmp_path)
    slots = {
        slot: [{"title": f"Opção {slot}-{index}",
                "summary": f"A fonte documenta a consequência factual {slot}-{index}.",
                "article_url": f"https://example.org/{slot}/{index}"}
               for index in range(5)]
        for slot in (1, 2)
    }
    calls = []

    def provider(prompt, **kwargs):
        calls.append(prompt)
        return json.dumps({"recommendations": [{
            "slot": 1, "selected_option": 2,
            "reason": "A ocorrência tem consequência clara face às alternativas.",
            "fact": "A fonte documenta a consequência factual 1-2.",
        }]})

    monkeypatch.setattr(p.nvidia_pool, "chat_json", provider)
    result = p.compare_shadow_recommendations(slots, date(2027, 3, 12))
    assert set(result) == {1}
    assert result[1]["selected_option"] == 2
    assert result[1]["comparison_scope"] == "two_slots"
    cached = p.compare_shadow_recommendations(slots, date(2027, 3, 12))
    assert cached[1]["selected_option"] == result[1]["selected_option"]
    assert len(calls) == 1
