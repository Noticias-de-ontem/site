import time
from datetime import date
from threading import Lock
from unittest.mock import patch

import pregenerator as p


DAY = date(2026, 12, 19)


def _candidate(index):
    return {
        "source_type": "wikipedia_onthisday",
        "historical_date": f"{2000 + index:04d}-12-19",
        "title": f"Acontecimento documentado {index}",
        "source_event_text": f"Acontecimento documentado {index}",
        "source_url": f"https://pt.wikipedia.org/wiki/Acontecimento_{index}",
    }


def test_wikipedia_verification_wave_is_bounded_and_keeps_input_order(monkeypatch):
    active = 0
    maximum = 0
    lock = Lock()

    def verify(candidate, date_obj, fetcher=None):
        nonlocal active, maximum
        with lock:
            active += 1
            maximum = max(maximum, active)
        time.sleep(0.03)
        with lock:
            active -= 1
        return {"source_verified": True, "marker": candidate["title"]}

    monkeypatch.setenv("PREGENERATOR_ANNIVERSARY_VERIFY_WORKERS", "3")
    monkeypatch.setenv("PREGENERATOR_ANNIVERSARY_VERIFY_TIMEOUT", "2")
    candidates = [_candidate(index) for index in range(7)]
    with patch.object(p, "_verify_wikipedia_anniversary_source", side_effect=verify):
        results = p._verify_wikipedia_anniversary_sources(candidates, DAY)

    assert [result["marker"] for result in results] == [candidate["title"] for candidate in candidates]
    assert maximum == 3


def test_wikipedia_verification_wave_does_not_wait_for_a_stuck_worker(monkeypatch):
    def verify(candidate, date_obj, fetcher=None):
        time.sleep(3)
        return {"source_verified": True}

    monkeypatch.setenv("PREGENERATOR_ANNIVERSARY_VERIFY_WORKERS", "1")
    monkeypatch.setenv("PREGENERATOR_ANNIVERSARY_VERIFY_TIMEOUT", "1")
    started = time.monotonic()
    with patch.object(p, "_verify_wikipedia_anniversary_source", side_effect=verify):
        results = p._verify_wikipedia_anniversary_sources([_candidate(0)], DAY)
    elapsed = time.monotonic() - started

    assert results == [None]
    assert elapsed < 2.5


def test_ai_verification_wave_returns_deterministic_flags(monkeypatch):
    def verify(candidate, date_obj):
        return candidate["source_url"].endswith("0") or candidate["source_url"].endswith("2")

    monkeypatch.setenv("PREGENERATOR_ANNIVERSARY_VERIFY_WORKERS", "2")
    candidates = [_candidate(index) for index in range(3)]
    with patch.object(p, "_verify_ai_anniversary_source", side_effect=verify):
        assert p._verify_ai_anniversary_sources(candidates, DAY) == [True, False, True]


def test_anniversary_audit_has_a_default_per_edition_budget():
    candidates = [{"title": f"Evento {index}", "historical_date": "2000-12-19"}
                  for index in range(40)]
    audited = []

    def decide(pool, stage, day, lang, prompt, records, valid, size, **kwargs):
        assert stage == "anniversary_audit"
        audited.extend(records)
        return [
            {"idx": index, "source_match": False, "audience_scope": "portugal",
             "interest": 0, "reason": "Não existe prova suficiente."}
            for index in range(len(records))
        ]

    with patch.object(p, "decisions", side_effect=decide):
        assert p._audit_anniversary_suggestions(candidates, DAY, "pt") == []

    assert len(audited) == p._ANNIVERSARY_AUDIT_LIMIT


def test_explicit_anniversary_audit_budget_cannot_exceed_hard_limit():
    candidates = [{"title": f"Evento {index}", "historical_date": "2000-12-19"}
                  for index in range(40)]
    audited = []

    def decide(pool, stage, day, lang, prompt, records, valid, size, **kwargs):
        audited.extend(records)
        return [
            {"idx": index, "source_match": False, "audience_scope": "portugal",
             "interest": 0, "reason": "Não existe prova suficiente."}
            for index in range(len(records))
        ]

    with patch.object(p, "decisions", side_effect=decide):
        p._audit_anniversary_suggestions(candidates, DAY, "pt", max_candidates=100)

    assert len(audited) == p._ANNIVERSARY_AUDIT_LIMIT


def test_anniversary_audit_continues_after_one_cpu_timeout():
    calls = []
    def decide(pool, stage, day, lang, prompt, records, valid, size, **kwargs):
        calls.append(records)
        if len(calls) == 1:
            kwargs["unresolved_indices"].append(0)
            kwargs["timed_out_indices"].append(0)
            return []
        return [{"idx": i, "source_match": True, "audience_scope": "portugal", "interest": 90,
                 "reason": "Interesse documentado."} for i in range(len(records))]
    with patch.object(p, "decisions", side_effect=decide):
        result = p._audit_anniversary_suggestions([_candidate(i) for i in range(6)], DAY, "pt")
    assert len(calls) == 2
    assert len(result) == 3
