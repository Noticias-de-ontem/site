from datetime import date

import pregenerator as p


def _candidate(title="Finalista reformulado", summary="A fonte documenta a alteração factual.", year="2024"):
    return {
        "title": title,
        "_source_headline": title,
        "summary": summary,
        "article_url": "https://example.invalid/finalista",
        "source_news_date": f"{year}-03-12",
        "year": year,
    }


def _history(title="Manchete da fonte", summary="A fonte documenta a alteração factual.", year="1980",
             *, published=True, status="published"):
    return {
        "post_id": f"published-{year}",
        "published": published,
        "status": status,
        "source_headline": title,
        "source_url": "https://example.invalid/historico",
        "source_news_date": f"{year}-03-12",
        "summary": summary,
        "date": date(int(year), 3, 12),
        "year": year,
    }


def _provider(monkeypatch, verdict):
    calls = []

    def decide(pool, stage, day, lang, prompt, records, valid, size, **kwargs):
        calls.append({"stage": stage, "prompt": prompt, "records": records})
        rows = []
        for idx, record in enumerate(records):
            comparisons = []
            for candidate in record["finalists"]:
                same_event, same_information = verdict(candidate)
                matches = record["history_indices"] if same_event and same_information else []
                comparisons.append({
                    "candidate_idx": candidate["candidate_idx"],
                    "same_event": same_event,
                    "same_central_information": same_information,
                    "matches": matches,
                    "reason": "Comparação factual suficiente entre os registos.",
                })
            rows.append({
                "idx": idx,
                "comparisons": comparisons,
            })
        return rows

    monkeypatch.setattr(p, "decisions", decide)
    return calls


def test_paraphrase_of_same_event_is_removed(monkeypatch):
    calls = _provider(monkeypatch, lambda record: (True, True))
    result = p._filter_historical_duplicates(
        [_candidate()], date(2027, 3, 12), "pt", [_history()]
    )
    assert result == []
    assert calls and calls[0]["stage"] == "historical_dedup"
    assert calls[0]["records"][0]["published_history"][0]["source_date"] == "1980-03-12"


def test_distinct_update_remains_eligible(monkeypatch):
    _provider(monkeypatch, lambda record: (True, False))
    candidate = _candidate(summary="A nova fase altera o resultado documentado.")
    assert p._filter_historical_duplicates(
        [candidate], date(2027, 3, 12), "pt", [_history()]
    ) == [candidate]


def test_historical_dates_are_preserved_without_a_cutoff():
    source = {
        "_source_headline": "Manchete histórica",
        "article_url": "https://example.invalid/old",
        "source_news_date": "1980-03-12",
        "summary": "Resumo factual da fonte antiga.",
        "year": "1980",
    }
    posts = [{
        "id": "pt_2026-10-23_1",
        "date": "2026-10-23",
        "slot": 1,
        "lang": "pt",
        "status": "published",
        "selected_option": 0,
        "options": [source],
    }]
    history = p.build_selected_history(posts)
    assert len(history) == 1
    assert history[0]["source_headline"] == source["_source_headline"]
    assert history[0]["article_url"] == source["article_url"]
    assert history[0]["source_news_date"] == source["source_news_date"]
    assert history[0]["summary"] == source["summary"]


def test_incomplete_provider_response_blocks_selection(monkeypatch):
    def incomplete(*args, **kwargs):
        return []

    monkeypatch.setattr(p, "decisions", incomplete)
    assert p._filter_historical_duplicates(
        [_candidate()], date(2027, 3, 12), "pt", [_history()]
    ) is None


def test_no_published_history_makes_no_provider_call(monkeypatch):
    def unexpected(*args, **kwargs):
        raise AssertionError("historical dedup provider must not run without published history")

    monkeypatch.setattr(p, "decisions", unexpected)
    candidate = _candidate()
    unpublished = _history(published=False, status="approved")
    assert p._filter_historical_duplicates(
        [candidate], date(2027, 3, 12), "pt", [unpublished]
    ) == [candidate]

