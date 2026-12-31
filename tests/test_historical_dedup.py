from datetime import date

import pytest

import pregenerator as p


@pytest.fixture(autouse=True)
def isolate_historical_pair_cache(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)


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


def test_semantic_exclusion_persists_candidate_and_matching_publication(monkeypatch):
    candidate = _candidate()
    history = _history()
    exclusion_details = []
    _provider(monkeypatch, lambda record: (True, True))

    result = p._filter_historical_duplicates(
        [candidate], date(2027, 3, 12), "pt", [history],
        exclusion_details=exclusion_details,
    )

    assert result == []
    assert len(exclusion_details) == 1
    assert exclusion_details[0]["kind"] == "same_published_event_and_central_information"
    assert exclusion_details[0]["candidate"]["headline"] == candidate["_source_headline"]
    assert exclusion_details[0]["matched_publications"] == [p._historical_duplicate_payload(history)]
    assert exclusion_details[0]["reason"] == "Comparação factual suficiente entre os registos."


def test_same_event_and_information_are_removed_on_another_calendar_date(monkeypatch):
    calls = _provider(monkeypatch, lambda record: (True, True))
    history = _history()
    history["source_news_date"] = "1980-05-04"
    history["date"] = date(1980, 5, 4)

    assert p._filter_historical_duplicates(
        [_candidate()], date(2027, 3, 12), "pt", [history]
    ) == []
    assert calls[0]["records"][0]["published_history"][0]["source_date"] == "1980-05-04"


def test_legacy_display_title_summary_history_is_included_without_source_date():
    legacy = {
        "post_id": "legacy-published-1",
        "published": True,
        "status": "published",
        "display_title": "Revolta militar desafia o poder no Porto",
        "summary": "Levantamento militar eclode no Porto contra o regime instalado.",
        "source_url": "https://arquivo.pt/wayback/20210316144356/https://example.invalid/story",
        "source_news_date": "",
        "date": "2026-10-31",
    }

    usable = p._published_history_for_semantic_dedup([legacy])
    assert usable == [legacy]
    payload = p._historical_duplicate_payload(usable[0], edition_date="2027-03-12")
    assert payload["headline"] == legacy["display_title"]
    assert payload["headline_kind"] == "display"
    assert payload["evidence_type"] == "legacy_display_title_summary"
    assert payload["source_date"] == ""
    assert payload["source_date_status"] == "missing"


def test_legacy_history_reaches_provider_with_uncertainty_instructions(monkeypatch):
    calls = _provider(monkeypatch, lambda record: (False, False))
    legacy = {
        "post_id": "legacy-published-2",
        "published": True,
        "status": "published",
        "display_title": "Primeira emissão experimental de rádio realizada em Portugal",
        "summary": "Início das transmissões regulares marca o nascimento da rádio no país.",
        "source_url": "https://example.invalid/radio",
        "source_news_date": "",
    }

    candidate = _candidate(title="Rádio inicia transmissões regulares em Portugal")
    assert p._filter_historical_duplicates(
        [candidate], date(2027, 3, 12), "pt", [legacy]
    ) == [candidate]
    history_payload = calls[0]["records"][0]["published_history"][0]
    assert history_payload["evidence_type"] == "legacy_display_title_summary"
    assert history_payload["source_date"] == ""
    assert "never infer a missing source date" in calls[0]["prompt"]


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


def test_incomplete_provider_response_defers_only_affected_candidates(monkeypatch):
    def incomplete(*args, **kwargs):
        return []

    monkeypatch.setattr(p, "decisions", incomplete)
    assert p._filter_historical_duplicates(
        [_candidate()], date(2027, 3, 12), "pt", [_history()]
    ) == []


def test_unresolved_history_chunk_removes_only_affected_finalists(monkeypatch):
    candidates = [_candidate(title=f"Finalista {index}") for index in range(5)]

    def partial(pool, stage, day, lang, prompt, records, valid, size, **kwargs):
        # With one history row, the first chunk covers candidates 0–3 and the
        # second covers candidate 4. Leave only the second chunk unresolved.
        kwargs["unresolved_indices"].append(1)
        record = records[0]
        comparisons = [{
            "candidate_idx": item["candidate_idx"],
            "same_event": False,
            "same_central_information": False,
            "matches": [],
            "reason": "A ocorrência e a informação central são distintas.",
        } for item in record["finalists"]]
        return [{"idx": 0, "comparisons": comparisons}]

    monkeypatch.setattr(p, "decisions", partial)
    assert p._filter_historical_duplicates(
        candidates, date(2027, 3, 12), "pt", [_history()]
    ) == candidates[:4]


def test_large_pool_is_split_into_bounded_finalist_and_history_groups(monkeypatch):
    monkeypatch.setenv("EDITORIAL_ISOLATED_HISTORICAL_DEDUP_BROAD", "1")
    monkeypatch.setenv("PREGENERATOR_HISTORICAL_DEDUP_CHUNK", "8")
    calls = _provider(monkeypatch, lambda record: (False, False))
    candidates = [_candidate(title=f"Finalista {i}") for i in range(25)]
    history = [_history(title=f"Histórico {i}", year=str(1980 + i)) for i in range(50)]
    result = p._filter_historical_duplicates(candidates, date(2027, 3, 12), "pt", history)
    assert result == candidates
    assert len(calls) == 1
    records = calls[0]["records"]
    assert len(records) == 49  # ceil(25 / 4) * ceil(50 / 8)
    assert all(len(record["finalists"]) <= 4 for record in records)
    assert all(len(record["published_history"]) <= 8 for record in records)


def test_historical_dedup_uses_two_group_batches_without_dropping_pairs(monkeypatch):
    monkeypatch.setenv("EDITORIAL_ISOLATED_HISTORICAL_DEDUP_BROAD", "1")
    monkeypatch.setenv("PREGENERATOR_HISTORICAL_DEDUP_CHUNK", "8")
    calls = []

    def decide(pool, stage, day, lang, prompt, records, valid, size, **kwargs):
        calls.append((size, records))
        rows = []
        for idx, record in enumerate(records):
            rows.append({
                "idx": idx,
                "comparisons": [
                    {"candidate_idx": finalist["candidate_idx"],
                     "same_event": False, "same_central_information": False,
                     "matches": [], "reason": "A informação central é distinta."}
                    for finalist in record["finalists"]
                ],
            })
        return rows

    monkeypatch.delenv("PREGENERATOR_HISTORICAL_DEDUP_BATCH_SIZE", raising=False)
    monkeypatch.setattr(p, "decisions", decide)
    candidates = [_candidate(title=f"Finalista {index}") for index in range(5)]
    history = [_history(title=f"Histórico {index}", year=str(1980 + index))
               for index in range(8)]

    assert p._filter_historical_duplicates(candidates, date(2027, 3, 12), "pt", history) == candidates

    assert len(calls) == 1
    size, records = calls[0]
    assert size == 2
    assert all(len(record["finalists"]) <= 4 and len(record["published_history"]) <= 8
               for record in records)
    pairs = set()
    for record in records:
        for local_index, finalist in enumerate(record["finalists"]):
            candidate_idx = record["candidate_indices"][local_index]
            assert finalist["candidate_idx"] == local_index
            for history_idx in record["history_indices"]:
                pair = (candidate_idx, history_idx)
                assert pair not in pairs
                pairs.add(pair)
    assert pairs == {(candidate_idx, history_idx)
                     for candidate_idx in range(5) for history_idx in range(8)}


def test_historical_pair_cache_reuses_unchanged_candidates_after_replacement(monkeypatch):
    monkeypatch.setenv("EDITORIAL_ISOLATED_HISTORICAL_DEDUP_BROAD", "1")
    calls = []

    def decide(pool, stage, day, lang, prompt, records, valid, size, **kwargs):
        calls.append(records)
        rows = []
        for idx, record in enumerate(records):
            rows.append({
                "idx": idx,
                "comparisons": [
                    {"candidate_idx": finalist["candidate_idx"],
                     "same_event": False, "same_central_information": False,
                     "matches": [], "reason": "A informação central é distinta."}
                    for finalist in record["finalists"]
                ],
            })
        return rows

    monkeypatch.setattr(p, "decisions", decide)
    first = [_candidate(title=f"Finalista {index}") for index in range(4)]
    history = [_history(title=f"Histórico {index}", year=str(1980 + index)) for index in range(8)]
    assert p._filter_historical_duplicates(first, date(2027, 3, 12), "pt", history) == first
    assert len(calls) == 1 and len(calls[0]) == 1

    second = [first[2], first[0], first[1], _candidate(title="Finalista substituto")]
    assert p._filter_historical_duplicates(second, date(2027, 3, 12), "pt", history) == second
    assert len(calls) == 2
    assert len(calls[1]) == 1
    assert [item["record"]["headline"] for record in calls[1] for item in record["finalists"]] == [
        "Finalista substituto",
    ]


def test_provider_timeout_defers_only_the_unknown_candidate(monkeypatch):
    from editorial_runtime import ProviderFailure

    def timeout(*args, **kwargs):
        raise ProviderFailure("record_timeout")

    monkeypatch.setattr(p, "decisions", timeout)
    reserve = []
    assert p._filter_historical_duplicates(
        [_candidate()], date(2027, 3, 12), "pt", [_history()], unresolved_options=reserve
    ) == []
    assert len(reserve) == 1 and reserve[0]["title"] == "Finalista reformulado"


@pytest.mark.parametrize("failure_kind", ["record_invalid", "record_timeout"])
def test_pair_failure_recovers_siblings_and_rejects_confirmed_duplicate(monkeypatch, failure_kind):
    from editorial_runtime import ProviderFailure

    candidates = [_candidate("Repetida"), _candidate("Independente")]
    calls = []

    def decide(pool, stage, day, lang, prompt, records, valid, size, **kwargs):
        calls.append(records)
        # The normal compact request groups both finalists.  Force recovery to
        # split that group so one failing pair cannot quarantine its sibling.
        if any(len(record["finalists"]) > 1 for record in records):
            raise ProviderFailure(failure_kind)
        rows = []
        for record in records:
            candidate_index = record["candidate_indices"][0]
            duplicate = candidate_index == 0
            rows.append({"idx": records.index(record), "comparisons": [{
                "candidate_idx": 0,
                "same_event": duplicate,
                "same_central_information": duplicate,
                "matches": record["history_indices"] if duplicate else [],
                "reason": "A ocorrência e a informação central coincidem."
                          if duplicate else
                          "A ocorrência e a informação central são distintas.",
            }]})
        return rows

    monkeypatch.setattr(p, "decisions", decide)
    assert p._filter_historical_duplicates(
        candidates, date(2027, 3, 12), "pt", [_history()]
    ) == [candidates[1]]
    assert len(calls) == 2
    assert all(len(record["finalists"]) == 1 for record in calls[1])


def test_no_published_history_makes_no_provider_call(monkeypatch):
    def unexpected(*args, **kwargs):
        raise AssertionError("historical dedup provider must not run without published history")

    monkeypatch.setattr(p, "decisions", unexpected)
    candidate = _candidate()
    unpublished = _history(published=False, status="approved")
    assert p._filter_historical_duplicates(
        [candidate], date(2027, 3, 12), "pt", [unpublished]
    ) == [candidate]
    unmarked = _history()
    unmarked.pop("published")
    unmarked.pop("status")
    assert p._filter_historical_duplicates(
        [candidate], date(2027, 3, 12), "pt", [unmarked]
    ) == [candidate]


def test_same_subject_does_not_block_distinct_same_day_reports():
    day = date(2027, 3, 12)
    previous = {
        "date": day, "year": "2020", "source_news_date": "2020-03-12",
        "title": "Município abre biblioteca", "summary": "A biblioteca abriu no centro da cidade.",
        "source_url": "https://example.invalid/biblioteca", "topic": "municipio",
    }
    candidate = {
        "year": "2020", "source_news_date": "2020-03-12",
        "title": "Município aprova nova ponte", "summary": "A ponte vai ligar duas localidades rurais.",
        "source_url": "https://example.invalid/ponte", "topic": "municipio",
    }
    assert not p._history_collides(candidate, [previous], day)
    assert p._history_collides(dict(candidate, source_url=previous["source_url"]), [previous], day)


def test_incomplete_comparison_is_not_cached_and_does_not_block_other_candidates(monkeypatch):
    def inspect_validation(pool, stage, day, lang, prompt, records, valid, size, **kwargs):
        record = records[0]
        malformed = {"comparisons": [{"candidate_idx": 0, "same_event": False,
                                      "same_central_information": False, "matches": [{}],
                                      "reason": "A informação central é distinta."}]}
        assert not valid(malformed)
        row = {"comparisons": [{"candidate_idx": 0, "same_event": True,
                                 "same_central_information": True, "matches": [],
                                 "reason": "A informação central é distinta."}]}
        assert valid(row)
        assert not kwargs["record_valid"](row, record)
        return []

    monkeypatch.setattr(p, "decisions", inspect_validation)
    assert p._filter_historical_duplicates(
        [_candidate("Primeiro"), _candidate("Segundo")], date(2027, 3, 12), "pt", [_history()]
    ) == []


def test_invalid_candidate_pair_only_moves_that_candidate_to_reserve(monkeypatch):
    candidates = [_candidate("Primeiro"), _candidate("Segundo")]

    def partial(pool, stage, day, lang, prompt, records, valid, size, **kwargs):
        return [{"idx": 0, "comparisons": [
            {"candidate_idx": 0, "same_event": False,
             "same_central_information": False, "matches": [],
             "reason": "A ocorrência e a informação central são distintas."},
        ]}]

    monkeypatch.setattr(p, "decisions", partial)
    assert p._filter_historical_duplicates(
        candidates, date(2027, 3, 12), "pt", [_history()]
    ) == candidates[:1]


def test_source_evidence_ignores_account_boilerplate():
    item = {
        "title": "Município inaugura biblioteca",
        "global_context": "Para poder guardar esta notícia deverá efectuar login.",
        "ai_summary": "O município inaugurou uma biblioteca no centro da cidade.",
    }
    assert p._source_evidence_text(item) == item["ai_summary"]


def test_source_evidence_prefers_relevant_article_text():
    item = {
        "title": "Município inaugura biblioteca",
        "global_context": "Notícias e informação disponíveis na página principal.",
        "summary": "A biblioteca municipal abriu ao público esta manhã.",
    }
    assert p._source_evidence_text(item) == item["summary"]


def test_source_evidence_keeps_complementary_article_context():
    item = {"title": "Município inaugura biblioteca municipal",
            "summary": "O município inaugurou a biblioteca municipal.",
            "global_context": "A biblioteca municipal disponibiliza novas salas de leitura para os moradores da região."}
    evidence = p._source_evidence_text(item)
    assert item["summary"] in evidence
    assert item["global_context"] in evidence


def test_identical_headlines_in_different_years_reach_triage(monkeypatch):
    first = {"title": "Município aprova orçamento", "year": "2020",
             "source_published_at": "2020-03-12", "url": "https://example.invalid/a"}
    second = dict(first, year="2021", source_published_at="2021-03-12",
                  url="https://example.invalid/b")
    monkeypatch.setattr(p, "triage", lambda pool, rows, *args, **kwargs: (rows, []))
    rows, _ = p._triage_all_dated_candidates([first, first, second], "pt", date(2027, 3, 12))
    assert rows == [first, second]

