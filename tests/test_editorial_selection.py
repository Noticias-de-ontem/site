from datetime import date

from editorial_selection import (
    SELECTION_CRITERIA_PROMPT,
    classify_story_phase,
    deduplicate_exact_stories,
    editorial_signals,
    historical_day_records,
    real_recent_publications,
)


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
    assert classify_story_phase({"title": "Processo continua sem acordo"}) == "continuation"
    assert classify_story_phase({"title": "Parlamento aprovou a medida"}) == "outcome"


def test_selection_signals_are_generic_and_include_collective_surprise_nostalgia():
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


def test_recent_coverage_requires_real_distinct_publications():
    day = date(2027, 3, 12)
    history = [
        {"post_id": "published-1", "date": date(2027, 2, 20), "title": "A", "published": True},
        {"post_id": "published-1", "date": date(2027, 2, 20), "title": "A", "published": True},
        {"post_id": "approved", "date": date(2027, 2, 21), "title": "B", "published": False},
        {"post_id": "published-2", "date": date(2027, 2, 22), "title": "C", "published": True},
        {"post_id": "published-3", "date": date(2027, 2, 23), "title": "D", "published": True},
        {"post_id": "old", "date": date(2027, 1, 1), "title": "E", "published": True},
    ]
    recent = real_recent_publications(history, day)
    assert [row["post_id"] for row in recent] == ["published-1", "published-2", "published-3"]


def test_shadow_recommendation_compares_all_eligible_options_without_approval():
    from pregenerator import shadow_recommendation

    options = [
        {
            "title": "Facto de interesse limitado", "year": "2010",
            "audience_interest_score": 80, "editorial_tier": "high",
            "collective_impact_score": 35, "factual_surprise_score": 20,
            "nostalgia_score": 10, "story_phase": "continuation",
            "independent_editorial_review": {
                "interest": 80, "source_match": True, "current_relevance": True,
                "edition": "2027-03-12",
            },
        },
        {
            "title": "Facto de impacto coletivo", "year": "2011",
            "audience_interest_score": 80, "editorial_tier": "high",
            "collective_impact_score": 90, "factual_surprise_score": 70,
            "nostalgia_score": 40, "story_phase": "outcome",
            "independent_editorial_review": {
                "interest": 80, "source_match": True, "current_relevance": True,
                "edition": "2027-03-12",
            },
        },
    ]
    recommendation = shadow_recommendation(options)
    assert recommendation["selected_option"] == 1
    assert recommendation["approved"] is False
    assert recommendation["human_approval_required"] is True
    assert recommendation["algorithm_version"] == "independent-interest-v2"
    assert recommendation["comparison_algorithm_version"] == "comparative-selection-v1"
    assert len(recommendation["compared_options"]) == 2
    assert "Comparação" in recommendation["reason"]
