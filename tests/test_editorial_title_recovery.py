from datetime import date

import pregenerator as p


DAY = date(2027, 4, 28)


def _page():
    return {
        "url": "https://example.test/noticia/2025/04/28/apagao-no-pais",
        "source_url": "https://arquivo.pt/wayback/20250428120000/https://example.test/noticia/2025/04/28/apagao-no-pais",
        "canonical_url": "https://example.test/noticia/2025/04/28/apagao-no-pais",
        "title": "Apagão deixa várias regiões sem eletricidade",
        "summary": "Uma falha na rede elétrica interrompeu o fornecimento em várias regiões.",
        "global_context": "Uma falha na rede elétrica interrompeu o fornecimento em várias regiões.",
        "archive_capture_at": "20250428120000",
        "archive_capture_date": "2025-04-28",
        "source_published_at": "2025-04-28",
        "source_date_evidence": "meta:article:published_time",
        "publication_evidence": [("2025-04-28", "meta:article:published_time")],
        "source_platform": "arquivo.pt",
        "source_access_method": "archive",
        "source_profile": "example.test",
        "domain": "example.test",
        "duplicate_key": "apagao-no-pais",
        "content_mode": "news_story",
    }


def test_url_only_source_recovers_headline_and_verified_date(monkeypatch):
    calls = []

    def fetch(article):
        calls.append(article)
        return _page(), ""

    monkeypatch.setattr("publisher.fetch_archive_page", fetch)
    source = {
        "title": "https://example.test/noticia/2025/04/28/apagao-no-pais",
        "title_source": "url",
        "url": "https://example.test/noticia/2025/04/28/apagao-no-pais",
        "archive_capture_at": "20250428120000",
        "source_platform": "arquivo.pt",
        "year": "2025",
    }
    recovered, reason = p._recover_url_only_source(source, DAY, {"limit": 2})

    assert reason == "recovered_archive"
    assert recovered["title"] == _page()["title"]
    assert recovered["title_source"] == "recovered_archive"
    assert p._source_publication_date_matches(recovered, DAY) == "2025-04-28"
    assert calls == [{
        "url": source["url"], "timestamp": source["archive_capture_at"], "domain": ""
    }]


def test_url_slug_is_not_accepted_without_capture_reference(monkeypatch):
    def fail(_article):
        raise AssertionError("no replay should be attempted without a capture reference")

    monkeypatch.setattr("publisher.fetch_archive_page", fail)
    source = {
        "title": "https://example.test/noticia/2025/04/28/apagao-no-pais",
        "title_source": "url",
        "url": "https://example.test/noticia/2025/04/28/apagao-no-pais",
        "source_platform": "arquivo.pt",
        "source_published_at": "2025-04-28",
        "source_date_evidence": "meta:article:published_time",
        "year": "2025",
    }
    recovered, reason = p._recover_url_only_source(source, DAY, {"limit": 2})

    assert recovered["title"] == source["title"]
    assert reason == "missing_capture_reference"


def test_recovery_replays_original_url_when_input_is_archive_reference(monkeypatch):
    calls = []

    def fetch(article):
        calls.append(article)
        return _page(), ""

    monkeypatch.setattr("publisher.fetch_archive_page", fetch)
    original = "https://example.test/noticia/2025/04/28/apagao-no-pais"
    source = {
        "title": original,
        "title_source": "url",
        "url": f"https://arquivo.pt/wayback/20250428120000/{original}",
        "archive_capture_at": "20250428120000",
        "source_platform": "arquivo.pt",
        "source_access_method": "archive",
        "year": "2025",
    }

    recovered, reason = p._recover_url_only_source(source, DAY, {"limit": 2})

    assert reason == "recovered_archive"
    assert recovered["title"] == _page()["title"]
    assert calls == [{"url": original, "timestamp": "20250428120000", "domain": ""}]


def test_title_recovery_is_bounded_and_records_limit():
    source = {
        "title": "https://example.test/noticia/2025/04/28/apagao-no-pais",
        "title_source": "url",
        "url": "https://example.test/noticia/2025/04/28/apagao-no-pais",
        "archive_capture_at": "20250428120000",
    }
    state = {"limit": 0}
    recovered, reason = p._recover_url_only_source(source, DAY, state)

    assert recovered == source
    assert reason == "recovery_limit"
    assert state["skipped_limit"] == 1
