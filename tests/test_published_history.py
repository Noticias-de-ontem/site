import json
import sys

from published_history import (
    LEDGER_PROVENANCE,
    QUEUE_PROVENANCE,
    append_published_record,
    load_published_history,
    make_publication_record,
    merge_ledger_documents,
    persist_published_queue,
    read_ledger,
    read_published_history,
    write_ledger,
)


def _legacy_post(post_id="pt_2026-12-20_1"):
    return {
        "id": post_id,
        "date": "2026-12-20",
        "slot": 1,
        "lang": "pt",
        "status": "published",
        "published_at": "2026-12-20T10:00:00+00:00",
        "selected_option": 0,
        "options": [{
            "year": "1984",
            "title": "Título mostrado na publicação",
            "summary": "Resumo guardado no histórico antigo.",
            "article_url": "https://arquivo.pt/wayback/19841220120000/https://example.test/a",
        }],
    }


def test_queue_history_keeps_legacy_source_provenance_separate(tmp_path):
    queue = tmp_path / "pending_posts.json"
    ledger = tmp_path / "published_history.json"
    queue.write_text(json.dumps([_legacy_post()]), encoding="utf-8")

    rows = read_published_history(ledger, queue)

    assert len(rows) == 1
    row = rows[0]
    assert row["provenance"] == QUEUE_PROVENANCE
    assert row["provenance_sources"] == [QUEUE_PROVENANCE]
    assert row["display_title"] == "Título mostrado na publicação"
    assert row["summary"] == "Resumo guardado no histórico antigo."
    assert row["source_url"].startswith("https://arquivo.pt/wayback/")
    assert row["source_headline"] == ""
    assert row["source_news_date"] == ""
    # Neither the post date nor option year is allowed to become source date.
    assert row["source_date"] == ""


def test_append_is_idempotent_and_merges_platforms(tmp_path):
    path = tmp_path / "published_history.json"
    base = make_publication_record(
        {"id": "pt_2026-12-20_1", "lang": "pt", "date": "2026-12-20"},
        {"title": "Display", "summary": "Fact", "article_url": "https://example.test/a"},
        locale="pt", edition_date="2026-12-20", slot=1, platform="instagram",
        result={"id": "ig-1", "permalink": "https://instagram.test/ig-1"},
        published_at="2026-12-20T10:00:00Z",
    )
    duplicate = make_publication_record(
        {"id": "pt_2026-12-20_1", "lang": "pt", "date": "2026-12-20"},
        {"title": "Display", "summary": "Fact", "article_url": "https://example.test/a"},
        locale="pt", edition_date="2026-12-20", slot=1, platform="facebook",
        result={"id": "fb-1", "permalink": "https://facebook.test/fb-1"},
        published_at="2026-12-20T10:01:00Z",
    )

    append_published_record(base, path)
    append_published_record(duplicate, path)
    append_published_record(duplicate, path)

    rows = read_ledger(path)
    assert len(rows) == 1
    assert rows[0]["provenance"] == LEDGER_PROVENANCE
    assert rows[0]["platforms"] == {
        "facebook": {"id": "fb-1", "url": "https://facebook.test/fb-1"},
        "instagram": {"id": "ig-1", "url": "https://instagram.test/ig-1"},
    }


def test_durable_ledger_wins_duplicate_queue_row_but_tracks_both_sources(tmp_path):
    queue = tmp_path / "pending_posts.json"
    ledger = tmp_path / "published_history.json"
    queue.write_text(json.dumps([_legacy_post()]), encoding="utf-8")
    append_published_record(
        make_publication_record(
            _legacy_post(),
            _legacy_post()["options"][0],
            locale="pt", edition_date="2026-12-20", slot=1,
            platform="instagram", result={"id": "ig-1"},
            published_at="2026-12-20T10:00:00Z",
        ),
        ledger,
    )

    rows = read_published_history(ledger, queue)

    assert len(rows) == 1
    assert rows[0]["provenance"] == LEDGER_PROVENANCE
    assert rows[0]["provenance_sources"] == [LEDGER_PROVENANCE, QUEUE_PROVENANCE]


def test_queue_migration_is_append_only_and_filters_unpublished(tmp_path):
    queue = tmp_path / "pending_posts.json"
    ledger = tmp_path / "published_history.json"
    unpublished = _legacy_post("pt_2026-12-20_2")
    unpublished["status"] = "approved"
    queue.write_text(json.dumps([_legacy_post(), unpublished]), encoding="utf-8")

    rows = persist_published_queue(queue, ledger)

    assert len(rows) == 1
    assert rows[0]["post_id"] == "pt_2026-12-20_1"
    assert rows[0]["provenance"] == LEDGER_PROVENANCE
    assert rows[0]["provenance_sources"] == [LEDGER_PROVENANCE, QUEUE_PROVENANCE]
    document = json.loads(ledger.read_text(encoding="utf-8"))
    assert document["schema_version"] == 1
    assert len(document["records"]) == 1


def test_three_way_merge_unions_concurrent_append_only_records(tmp_path):
    first = make_publication_record(
        {"id": "pt_2026-12-20_1", "lang": "pt", "date": "2026-12-20"},
        {"title": "First", "summary": "One"},
        locale="pt", edition_date="2026-12-20", slot=1,
    )
    second = make_publication_record(
        {"id": "en_2026-12-20_1", "lang": "en", "date": "2026-12-20"},
        {"title": "Second", "summary": "Two"},
        locale="en", edition_date="2026-12-20", slot=1,
    )

    merged = merge_ledger_documents(
        {"schema_version": 1, "records": []},
        {"schema_version": 1, "records": [first]},
        {"schema_version": 1, "records": [second]},
    )

    assert {row["post_id"] for row in merged["records"]} == {
        "pt_2026-12-20_1", "en_2026-12-20_1",
    }


def test_reader_accepts_explicit_ledger_and_queue_paths(tmp_path):
    queue = tmp_path / "pending_posts.json"
    ledger = tmp_path / "published_history.json"
    queue.write_text(json.dumps([_legacy_post()]), encoding="utf-8")

    rows = read_published_history(ledger, queue)

    assert len(rows) == 1
    assert rows[0]["provenance"] == QUEUE_PROVENANCE


def test_moved_post_uses_edition_identity_from_post_id():
    moved = _legacy_post("pt_2026-10-31_2")
    moved["date"] = "2026-01-31"

    rows = load_published_history([moved], lang="pt")

    assert rows[0]["edition_date"] == "2026-10-31"
    assert rows[0]["date"] == "2026-10-31"
    assert rows[0]["calendar_date"] == "2026-01-31"
    assert rows[0]["source_news_date"] == ""


def test_history_filter_is_global_and_counts_pt_en_mirror_once(tmp_path, monkeypatch):
    ledger = tmp_path / "published_history.json"
    monkeypatch.chdir(tmp_path)
    pt = make_publication_record(
        {"id": "pt_2026-12-20_1", "lang": "pt", "date": "2026-12-20"},
        {"title": "Início de uma mudança nacional", "summary": "A medida altera os serviços.",
         "article_url": "https://example.test/noticia-123?lang=pt"},
        locale="pt", edition_date="2026-12-20", slot=1,
    )
    en = make_publication_record(
        {"id": "en_2026-12-20_1", "lang": "en", "date": "2026-12-20"},
        {"title": "Start of a nationwide change", "summary": "The measure changes services.",
         "article_url": "https://example.test/noticia-123?lang=pt"},
        locale="en", edition_date="2026-12-20", slot=1,
    )
    write_ledger([pt, en], ledger)

    assert {row["locale"] for row in load_published_history([], lang="pt", path=ledger)} == {"pt", "en"}
    assert {row["locale"] for row in load_published_history([], lang="en", path=ledger)} == {"pt", "en"}
    from pregenerator import build_selected_history
    assert len(build_selected_history([], lang="pt")) == 1


def test_cleanup_migrates_published_rows_before_deleting_them(tmp_path, monkeypatch):
    from scripts import limpar_posts_antigos

    post = _legacy_post()
    post["options"][0]["article_url"] = "https://example.test/not-preserved"
    queue = tmp_path / "pending_posts.json"
    ledger = tmp_path / "published_history.json"
    queue.write_text(json.dumps([post]), encoding="utf-8")
    monkeypatch.setattr(
        sys, "argv",
        ["limpar_posts_antigos.py", "--aplicar", "--pending", str(queue), "--history", str(ledger)],
    )

    limpar_posts_antigos.main()

    assert json.loads(queue.read_text(encoding="utf-8")) == []
    rows = read_ledger(ledger)
    assert len(rows) == 1
    assert rows[0]["post_id"] == post["id"]
