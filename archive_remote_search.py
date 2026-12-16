"""Incremental, read-only lexical search over the public archive-news index.

The Dataset Viewer search service is often unavailable while a dataset index is
being built. This module downloads the small verified-news Parquet partitions
directly instead. A DuckDB catalogue is updated one partition at a time, so a
failed download never removes the previous catalogue contents.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from archive_news_index import (
    INDEX_DATE_PROVENANCE,
    canonical_article_url,
    clean,
    verified_index_date,
)


DEFAULT_DATASET = "MaNmAxImO/arquivo-pt-news-index"
DEFAULT_REVISION = "main"
DEFAULT_MAX_DOWNLOAD_WORKERS = 12
DEFAULT_SYNC_SECONDS = 300.0
DEFAULT_CACHE_TTL_SECONDS = 900.0
_SYNC_LOCK = threading.RLock()
_LAST_SYNC: dict[str, float] = {}
_STOPWORDS = {
    "para", "pela", "pelo", "como", "mais", "menos", "sobre", "entre",
    "apos", "contra", "durante", "antes", "depois", "este", "esta",
    "isso", "essa", "esse", "quando", "tambem", "muito", "desde",
    "portugal", "portugues", "portuguesa", "noticia", "noticias",
}


def _decode(value: Any, fallback: Any) -> Any:
    if value is None or value == "":
        return fallback
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8", "replace")
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (TypeError, ValueError, UnicodeError):
            return fallback
    return value


def _capture_stamp(value: Any) -> str:
    raw = str(value or "").strip()
    compact = raw.replace("-", "").replace(":", "").replace("T", "").replace(" ", "")
    if len(compact) >= 14 and compact[:14].isdigit():
        return compact[:14]
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).strftime("%Y%m%d%H%M%S")
    except (TypeError, ValueError, OverflowError):
        return ""


def _normalise_article(row: dict[str, Any]) -> dict[str, Any] | None:
    """Validate a dataset row and return the project's factual payload shape."""
    evidence = clean(row.get("date_evidence") or row.get("source_date_evidence") or "")
    capture = _capture_stamp(row.get("archive_capture_at") or row.get("capture_at"))
    published = verified_index_date(
        row.get("source_published_at") or row.get("published_at"),
        evidence,
        capture,
    )
    if not published:
        return None
    url = clean(row.get("url") or row.get("canonical_url") or "")
    title = clean(row.get("title") or "")
    summary = clean(row.get("summary") or row.get("ai_summary") or row.get("global_context") or "")
    if not url or not title or not summary:
        return None
    return {
        "url": url,
        "source_url": clean(row.get("source_url") or url),
        "global_context": clean(row.get("global_context") or summary),
        "archive_capture_at": capture,
        "archive_capture_date": capture[:8],
        "source_profile": clean(row.get("source_profile") or ""),
        "title": title,
        "ai_summary": summary,
        "summary": summary,
        "year": published[:4],
        "source_date_status": "metadata_available",
        "source_date_verified": True,
        "source_date_verification": INDEX_DATE_PROVENANCE,
        "published": False,
        "source_date_evidence": evidence,
        "source_published_at": published,
        "canonical_url": clean(row.get("canonical_url") or canonical_article_url(url)),
        "people_candidates": _decode(row.get("people_candidates"), []),
        "institution_candidates": _decode(row.get("institution_candidates"), []),
        "topic_terms": _decode(row.get("topic_terms"), []),
        "duplicate_key": clean(row.get("duplicate_key") or ""),
        "content_mode": clean(row.get("content_mode") or "news_story"),
    }


def _fold_tokens(value: Any) -> set[str]:
    text = unicodedata.normalize("NFKD", str(value or "").casefold())
    text = "".join(char for char in text if not unicodedata.combining(char))
    return {
        token for token in re.findall(r"[a-z0-9]{4,}", text)
        if token not in _STOPWORDS
    }


def _query_text(query: Any) -> str:
    if isinstance(query, dict):
        query = " ".join(str(query.get(key) or "")
                         for key in ("title", "summary", "trigger", "event_name"))
    return clean(query)[:500]


def _signature(sibling: Any) -> str:
    values = []
    for key in ("lfs", "blob_id", "sha256", "size"):
        value = getattr(sibling, key, None)
        if isinstance(sibling, dict):
            value = sibling.get(key, value)
        if isinstance(value, dict):
            value = value.get("sha256") or value.get("oid") or value.get("size")
        else:
            value = getattr(value, "sha256", None) or getattr(value, "oid", None) or value
        values.append(str(value or ""))
    value = "|".join(values)
    return value if value.strip("|") else hashlib.sha256(repr(sibling).encode()).hexdigest()


def _remote_partitions(info: Any) -> dict[str, str]:
    siblings = getattr(info, "siblings", None)
    if siblings is None and isinstance(info, dict):
        siblings = info.get("siblings")
    result = {}
    for sibling in siblings or ():
        path = getattr(sibling, "rfilename", None)
        if path is None and isinstance(sibling, dict):
            path = sibling.get("rfilename") or sibling.get("path")
        if isinstance(path, str) and path.startswith("articles/") and path.endswith(".parquet"):
            result[path] = _signature(sibling)
    return result


def _database(root: Path):
    import duckdb

    root.mkdir(parents=True, exist_ok=True)
    path = root / os.getenv("ARQUIVO_REMOTE_CONTEXT_DB_NAME", "archive_remote_context.duckdb")
    db = duckdb.connect(str(path))
    db.execute("SET memory_limit='128MB'")
    db.execute("SET threads=1")
    db.execute("""
        CREATE TABLE IF NOT EXISTS remote_partitions (
            path VARCHAR PRIMARY KEY, signature VARCHAR NOT NULL, refreshed_at DOUBLE NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS remote_articles (
            source_partition VARCHAR NOT NULL, canonical_url VARCHAR NOT NULL,
            source_published_at VARCHAR NOT NULL, title VARCHAR NOT NULL,
            context VARCHAR NOT NULL, payload VARCHAR NOT NULL
        )
    """)
    return db, path


def _read_partition(path: str) -> list[dict[str, Any]]:
    import duckdb

    rows = []
    with duckdb.connect(":memory:") as reader:
        reader.execute("SET memory_limit='128MB'")
        cursor = reader.execute("SELECT * FROM read_parquet(?)", [path])
        names = [item[0] for item in cursor.description]
        required = {"archive_capture_at", "source_published_at", "date_evidence", "title", "summary"}
        if not required.issubset(names) or not ({"url", "canonical_url"} & set(names)):
            raise ValueError("Invalid archive partition schema")
        while values := cursor.fetchmany(256):
            for values_row in values:
                article = _normalise_article(dict(zip(names, values_row)))
                if article:
                    rows.append(article)
    return rows


def _download_partition(downloader: Any, dataset: str, revision: str,
                        filename: str, token: str | None, cache_dir: str | None) -> str:
    kwargs = {
        "repo_id": dataset,
        "filename": filename,
        "repo_type": "dataset",
        "revision": revision,
    }
    if token:
        kwargs["token"] = token
    if cache_dir:
        kwargs["cache_dir"] = cache_dir
    return str(downloader(**kwargs))


def sync_catalog(
    root: str | Path,
    *,
    dataset: str = DEFAULT_DATASET,
    revision: str = DEFAULT_REVISION,
    token: str | None = None,
    api: Any = None,
    downloader: Any = None,
    max_workers: int = DEFAULT_MAX_DOWNLOAD_WORKERS,
    max_seconds: float = DEFAULT_SYNC_SECONDS,
    force: bool = False,
) -> Path:
    """Incrementally sync changed verified partitions, preserving old data on failure."""
    root = Path(root)
    database_path = root / os.getenv("ARQUIVO_REMOTE_CONTEXT_DB_NAME", "archive_remote_context.duckdb")
    now = time.monotonic()
    key = str(database_path.resolve())
    with _SYNC_LOCK:
        last_sync = _LAST_SYNC.get(key)
        if not force and last_sync is not None and now - last_sync < DEFAULT_CACHE_TTL_SECONDS:
            return database_path
        _LAST_SYNC[key] = now
    try:
        if api is None:
            from huggingface_hub import HfApi
            api = HfApi(token=token or os.getenv("HF_TOKEN") or None)
        info = api.dataset_info(dataset, revision=revision, files_metadata=True)
        partitions = _remote_partitions(info)
        pinned_revision = getattr(info, "sha", None) or revision
        if not partitions:
            return database_path
        if downloader is None:
            from huggingface_hub import hf_hub_download
            downloader = hf_hub_download
        db, _ = _database(root)
        try:
            known = {
                row[0]: row[1]
                for row in db.execute("SELECT path,signature FROM remote_partitions").fetchall()
            }
            removed = set(known) - set(partitions)
            if removed:
                db.execute("BEGIN")
                try:
                    for filename in removed:
                        db.execute("DELETE FROM remote_articles WHERE source_partition=?", [filename])
                        db.execute("DELETE FROM remote_partitions WHERE path=?", [filename])
                    db.execute("COMMIT")
                except Exception:
                    db.execute("ROLLBACK")
                    raise
            changed = [(path, sig) for path, sig in partitions.items() if known.get(path) != sig]
            if not changed:
                return database_path
            workers = max(1, min(DEFAULT_MAX_DOWNLOAD_WORKERS, int(max_workers)))
            deadline = time.monotonic() + max(1.0, float(max_seconds))
            executor = ThreadPoolExecutor(max_workers=workers)
            futures = {
                executor.submit(_download_partition, downloader, dataset, pinned_revision,
                                filename, token, os.getenv("HF_HUB_CACHE")): (filename, signature)
                for filename, signature in changed
            }
            try:
                for future in as_completed(futures, timeout=max(0.1, float(max_seconds))):
                    if time.monotonic() >= deadline:
                        break
                    filename, signature = futures[future]
                    try:
                        articles = _read_partition(future.result())
                    except Exception:
                        continue
                    db.execute("BEGIN")
                    try:
                        if filename in known:
                            db.execute("DELETE FROM remote_articles WHERE source_partition=?", [filename])
                        if articles:
                            db.executemany(
                                "INSERT INTO remote_articles VALUES (?, ?, ?, ?, ?, ?)",
                                [(filename, article["canonical_url"], article["source_published_at"],
                                  article["title"], article["global_context"] or article["summary"],
                                  json.dumps(article, ensure_ascii=False, separators=(",", ":")))
                                 for article in articles],
                            )
                        db.execute(
                            "INSERT OR REPLACE INTO remote_partitions VALUES (?, ?, ?)",
                            [filename, signature, time.time()],
                        )
                        db.execute("COMMIT")
                    except Exception:
                        db.execute("ROLLBACK")
            except TimeoutError:
                pass
            finally:
                for future in futures:
                    future.cancel()
                executor.shutdown(wait=False, cancel_futures=True)

            return database_path
        finally:
            db.close()
    except Exception:
        return database_path


def search_context(root: str | Path, queries: Iterable[Any], *, per_query: int = 4,
                   sync: bool = True, **sync_kwargs: Any) -> list[dict[str, Any]]:
    """Search all cached historical partitions, syncing changed files first."""
    root = Path(root)
    texts, seen = [], set()
    from itertools import islice
    for query in islice(queries or (), 24):
        text = _query_text(query)
        if text and text.casefold() not in seen:
            texts.append(text)
            seen.add(text.casefold())
    limit = max(1, min(12, int(per_query)))
    if not texts:
        return []
    database_path = sync_catalog(root, **sync_kwargs) if sync else root / os.getenv(
        "ARQUIVO_REMOTE_CONTEXT_DB_NAME", "archive_remote_context.duckdb"
    )
    if not database_path.is_file():
        return []
    try:
        import duckdb
        db = duckdb.connect(str(database_path), read_only=True)
    except Exception:
        return []
    try:
        heaps = [[] for _ in texts]
        query_tokens = [_fold_tokens(text) for text in texts]
        import heapq
        cursor = db.execute(
            "SELECT canonical_url,source_published_at,title,context,payload FROM remote_articles"
        )
        while rows := cursor.fetchmany(512):
            for canonical, published, title, context, payload in rows:
                title_tokens = _fold_tokens(title)
                context_tokens = _fold_tokens(context)
                for index, tokens in enumerate(query_tokens):
                    hits = 2 * len(tokens & title_tokens) + len(tokens & context_tokens)
                    if tokens & title_tokens and hits >= 3:
                        score = hits / max(6, 2 * len(tokens))
                        item = (score, canonical, published, payload)
                        if len(heaps[index]) < limit:
                            heapq.heappush(heaps[index], item)
                        elif item[:3] > heaps[index][0][:3]:
                            heapq.heapreplace(heaps[index], item)
        result, used = [], set()
        for position in range(limit):
            for heap in heaps:
                ordered = sorted(heap, reverse=True)
                if position >= len(ordered):
                    continue
                score, canonical, published, payload = ordered[position]
                key = (canonical, published)
                if key in used:
                    continue
                used.add(key)
                result.append({"similarity": score, "article": json.loads(payload)})
        return result
    except Exception:
        return []
    finally:
        db.close()

