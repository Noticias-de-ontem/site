import json
from datetime import date

import pytest

from editorial_steps import _trace_isolated_decisions, decisions


def test_trace_requires_isolated_mode(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("EDITORIAL_DIAGNOSTIC_TRACE_QUERY", "noticia")
    monkeypatch.delenv("EDITORIAL_ISOLATED_TEST_BYPASS_PAUSE", raising=False)
    _trace_isolated_decisions("triage", date(2027, 3, 12), [{"headline": "Notícia pública"}],
                              {0: {"score": 4}})
    assert not (tmp_path / "editorial_runs").exists()


def test_trace_matches_folded_headlines_without_changing_decisions(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("EDITORIAL_DIAGNOSTIC_TRACE_QUERY", "noticia")
    monkeypatch.setenv("EDITORIAL_ISOLATED_TEST_BYPASS_PAUSE", "1")
    results = {0: {"idx": 0, "score": 4}, 1: {"idx": 1, "score": 2}}
    _trace_isolated_decisions("triage", date(2027, 3, 12),
                              [{"headline": "Notícia pública", "excerpt": "Prova da fonte."},
                               {"headline": "Outro título"}], results)
    path = tmp_path / "editorial_runs/2027-03-12-isolated-trace.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert rows == [{"stage": "triage", "headline": "Notícia pública", "evidence": {"excerpt": "Prova da fonte."},
                     "decision": {"score": 4}}]
    assert results[0] == {"idx": 0, "score": 4}


def test_cache_only_diagnostic_never_calls_a_provider(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("EDITORIAL_DIAGNOSTIC_CACHE_ONLY", "1")
    with pytest.raises(RuntimeError, match="decisões ausentes"):
        decisions(None, "triage", date(2029, 1, 2), "pt", "Regras", [{"headline": "Título"}],
                  lambda row: True, 1)
