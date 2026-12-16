import json
from pathlib import Path
from unittest.mock import Mock

import duckdb

import archive_remote_search as remote


def write_partition(path: Path, title: str, *, published="2016-12-16"):
    with duckdb.connect(":memory:") as db:
        db.execute("""
            CREATE TABLE articles (
                url VARCHAR, canonical_url VARCHAR, source_url VARCHAR,
                archive_capture_at VARCHAR, source_published_at VARCHAR,
                date_evidence VARCHAR, title VARCHAR, summary VARCHAR,
                global_context VARCHAR, source_profile VARCHAR,
                content_mode VARCHAR, topic_terms VARCHAR,
                people_candidates VARCHAR, institution_candidates VARCHAR,
                duplicate_key VARCHAR
            )
        """)
        db.execute("INSERT INTO articles VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", [
            "https://publico.pt/a", "https://publico.pt/a", "https://publico.pt/a",
            "20161217120000", published, "meta:article:published_time", title,
            "A decisão teve impacto concreto no serviço público.", "A decisão teve impacto concreto.",
            "publico.pt", "news_story", "[]", "[]", "[]", "a",
        ])
        db.execute("COPY articles TO ? (FORMAT PARQUET)", [str(path)])


def info_for(path, digest):
    sibling = {"rfilename": path, "lfs": {"sha256": digest}}
    return Mock(siblings=[sibling], sha="pinned-revision")


def test_first_sync_validates_and_searches_all_downloaded_partitions(tmp_path):
    parquet = tmp_path / "part.parquet"
    write_partition(parquet, "Parlamento aprova uma medida nacional")
    api = Mock()
    api.dataset_info.return_value = info_for(
        "articles/calendar_day=12-16/year=2016.parquet", "one"
    )
    downloader = Mock(return_value=str(parquet))

    result = remote.search_context(
        tmp_path / "catalogue",
        ["medida nacional"],
        api=api,
        downloader=downloader,
        force=True,
    )

    assert len(result) == 1
    article = result[0]["article"]
    assert article["source_date_verified"] is True
    assert article["source_date_verification"] == "archive_news_index_v7"
    assert downloader.call_count == 1
    assert downloader.call_args.kwargs["revision"] == "pinned-revision"
    assert result[0]["similarity"] > 0


def test_changed_partition_replaces_old_rows_transactionally(tmp_path):
    old_file = tmp_path / "old.parquet"
    new_file = tmp_path / "new.parquet"
    write_partition(old_file, "Medida antiga aprovada")
    write_partition(new_file, "Medida nova aprovada")
    api = Mock()
    api.dataset_info.return_value = info_for(
        "articles/calendar_day=12-16/year=2016.parquet", "old"
    )
    downloader = Mock(return_value=str(old_file))
    root = tmp_path / "catalogue"
    remote.sync_catalog(root, api=api, downloader=downloader, force=True)

    api.dataset_info.return_value = info_for(
        "articles/calendar_day=12-16/year=2016.parquet", "new"
    )
    downloader.return_value = str(new_file)
    remote.sync_catalog(root, api=api, downloader=downloader, force=True)
    assert remote.search_context(root, ["nova aprovada"], sync=False)
    assert remote.search_context(root, ["antiga aprovada"], sync=False) == []


def test_network_failure_keeps_existing_catalogue(tmp_path):
    parquet = tmp_path / "part.parquet"
    write_partition(parquet, "Medida preservada")
    api = Mock()
    api.dataset_info.return_value = info_for(
        "articles/calendar_day=12-16/year=2016.parquet", "one"
    )
    root = tmp_path / "catalogue"
    remote.sync_catalog(root, api=api, downloader=Mock(return_value=str(parquet)), force=True)

    api.dataset_info.side_effect = TimeoutError("offline")
    remote.sync_catalog(root, api=api, downloader=Mock(side_effect=AssertionError), force=True)
    assert remote.search_context(root, ["medida preservada"], sync=False)


def test_invalid_publication_date_is_not_inserted(tmp_path):
    parquet = tmp_path / "part.parquet"
    write_partition(parquet, "Invalid date", published="2020-12-20")
    api = Mock()
    api.dataset_info.return_value = info_for(
        "articles/calendar_day=12-16/year=2016.parquet", "one"
    )
    root = tmp_path / "catalogue"
    remote.sync_catalog(root, api=api, downloader=Mock(return_value=str(parquet)), force=True)
    assert remote.search_context(root, ["invalid date"], sync=False) == []


def test_invalid_replacement_does_not_remove_previous_partition(tmp_path):
    parquet = tmp_path / "part.parquet"
    broken = tmp_path / "broken.parquet"
    write_partition(parquet, "Medida preservada")
    with duckdb.connect() as db:
        db.execute("COPY (SELECT 1 AS wrong_column) TO ? (FORMAT PARQUET)", [str(broken)])
    api = Mock()
    path = "articles/calendar_day=12-16/year=2016.parquet"
    api.dataset_info.return_value = info_for(path, "old")
    root = tmp_path / "catalogue"
    remote.sync_catalog(root, api=api, downloader=Mock(return_value=str(parquet)), force=True)
    api.dataset_info.return_value = info_for(path, "new")
    remote.sync_catalog(root, api=api, downloader=Mock(return_value=str(broken)), force=True)
    assert remote.search_context(root, ["medida preservada"], sync=False)

