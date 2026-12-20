"""Bounded, edition-specific semantic hints for archive-news triage.

This module deliberately keeps editorial relevance out of the durable archive
index.  It reads descriptive vectors that already exist, computes vectors for
the current candidate set only when needed, and returns a scalar hint that is
recalculated for every edition.  A missing model, dataset, or optional
dependency leaves the candidates unchanged so semantic ranking can never make
the daily review unavailable.
"""

from __future__ import annotations

import base64
import os
import sqlite3
from datetime import date
from pathlib import Path
from typing import Iterable


def _canonical_url(value: object) -> str:
    try:
        from archive_news_index import canonical_article_url

        return canonical_article_url(str(value or ""))
    except Exception:
        return str(value or "").strip().casefold()


def _candidate_key(item: dict) -> str | None:
    """Use the same URL/date key as ``archive_semantic_index`` when possible."""
    url = item.get("canonical_url") or item.get("url") or item.get("source_url")
    published = str(item.get("source_published_at") or "")[:10]
    if not url or len(published) != 10:
        return None
    try:
        from archive_semantic_index import _semantic_key

        return _semantic_key(_canonical_url(url), published)
    except Exception:
        return None


def _partition_info(item: dict) -> tuple[str, str] | None:
    published = str(item.get("source_published_at") or "")
    if len(published) < 10 or published[4] != "-" or published[7] != "-":
        return None
    return published[:4], published[5:10]


def _vector(value):
    """Convert a persisted vector into a small float32 array, if valid."""
    try:
        import numpy as np

        if isinstance(value, memoryview):
            value = value.tobytes()
        vector = np.frombuffer(value, dtype=np.int8).astype(np.float32) / 127.0
        if vector.ndim != 1 or vector.size == 0:
            return None
        norm = float(np.linalg.norm(vector))
        if norm <= 1e-8:
            return None
        return vector / norm
    except (TypeError, ValueError, ImportError):
        return None


def _semantic_model_version():
    try:
        from archive_semantic_index import MODEL_VERSION
        return str(MODEL_VERSION)
    except Exception:
        return ""


def encode_semantic_vector_handoff(vector):
    """Encode one loaded E5 vector for durable review-option storage.

    The payload is a bounded signed-int8 base64 string. It is deliberately
    independent of NumPy so the review and weekly preference workflows can
    decode it without downloading the encoder or the archive partitions.
    """
    try:
        values = [max(-1.0, min(1.0, float(value))) for value in vector]
        if not values or len(values) > 512:
            return None
        raw = bytes(int(round(value * 127.0)) & 0xFF for value in values)
        return {
            "semantic_vector_b64": base64.b64encode(raw).decode("ascii"),
            "semantic_vector_model": _semantic_model_version(),
            "semantic_vector_dim": len(values),
            "semantic_vector_encoding": "int8-base64-v1",
        }
    except (TypeError, ValueError, OverflowError):
        return None


def _load_local_vectors(root: Path, keys: list[str]) -> dict[str, object]:
    if not keys:
        return {}
    database = Path(os.getenv(
        "ARQUIVO_NEWS_METADATA_DB",
        str(root / "archive_news_metadata.sqlite"),
    ))
    if not database.is_file():
        return {}
    vectors = {}
    try:
        with sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=5) as db:
            present = {row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'" )}
            if "article_embeddings" not in present:
                return {}
            for start in range(0, len(keys), 500):
                chunk = keys[start:start + 500]
                marks = ",".join("?" for _ in chunk)
                rows = db.execute(
                    f"SELECT semantic_key,vector FROM article_embeddings "
                    f"WHERE semantic_key IN ({marks})", chunk
                )
                for key, raw in rows:
                    vector = _vector(raw)
                    if vector is not None:
                        vectors[str(key)] = vector
    except (OSError, sqlite3.Error):
        return {}
    return vectors


def _load_remote_vectors(root: Path, candidates: list[dict], wanted: set[str]) -> dict[str, object]:
    """Read only the target day/year Parquet partitions from the public index."""
    if not wanted or os.getenv("ARQUIVO_SEMANTIC_REMOTE", "1").lower() in {"0", "false", "no"}:
        return {}
    try:
        import duckdb
        from huggingface_hub import hf_hub_download
    except (ImportError, ModuleNotFoundError):
        return {}
    repo = os.getenv("ARQUIVO_NEWS_HF_REPO", "MaNmAxImO/arquivo-pt-news-index")
    revision = os.getenv("ARQUIVO_NEWS_HF_REVISION", "main")
    cache_dir = os.getenv(
        "ARQUIVO_NEWS_HF_CACHE",
        str(Path.cwd() / ".cache" / "arquivo_news_index"),
    )
    partitions = sorted({
        (year, day) for item in candidates
        if (info := _partition_info(item)) is not None
        for year, day in [info]
    })
    local_paths = []
    for year, day in partitions:
        remote = f"articles/calendar_day={day}/year={year}.parquet"
        try:
            local_paths.append(str(hf_hub_download(
                repo_id=repo, filename=remote, repo_type="dataset",
                revision=revision, cache_dir=cache_dir,
                # The daily selector must not make a serial HTTP request for
                # every year. The archive index workflow publishes vectors;
                # optionally fetch missing partitions outside the daily path.
                local_files_only=os.getenv("ARQUIVO_SEMANTIC_FETCH_REMOTE", "0").lower() not in {"1", "true", "yes"},
                etag_timeout=3,
            )))
        except Exception:
            # Missing partitions are normal while progressive enrichment runs.
            continue
    if not local_paths:
        return {}
    quoted = ",".join("'" + path.replace("'", "''") + "'" for path in local_paths)
    vectors = {}
    try:
        with duckdb.connect(":memory:") as db:
            db.execute("SET memory_limit='128MB'")
            db.execute("SET threads=1")
            rows = db.execute(
                f"SELECT canonical_url,source_published_at,embedding "
                f"FROM read_parquet([{quoted}], hive_partitioning=false) "
                "WHERE embedding IS NOT NULL"
            )
            for canonical, published, raw in rows:
                key = _candidate_key({
                    "canonical_url": canonical,
                    "source_published_at": published,
                })
                if key not in wanted:
                    continue
                vector = _vector(raw)
                if vector is not None:
                    vectors[key] = vector
    except Exception:
        return {}
    return vectors


def _encode_missing(root: Path, candidates: list[dict], missing: list[str], query_text: str, *, headlines_only=False):
    """Encode only candidates with no persisted vector, in small CPU batches."""
    if not missing:
        return {}, None
    try:
        import numpy as np
        from archive_semantic_index import _encode, _open_encoder
    except (ImportError, ModuleNotFoundError):
        return {}, None
    try:
        tokenizer, session = _open_encoder(
            root, threads=max(1, min(2, int(os.getenv("ARQUIVO_SEMANTIC_THREADS", "1"))))
        )
        query = _encode(tokenizer, session, [f"query: {query_text[:4000]}"])[0]
        query = query.astype(np.float32) / 127.0
        query /= max(float(np.linalg.norm(query)), 1e-8)
    except Exception as exc:
        print(f"[Semântica] Modelo indisponível ({type(exc).__name__}); triage sem este sinal.")
        return {}, None

    missing_keys = set(missing)
    by_key = {key: item for key, item in zip(
        (_candidate_key(item) for item in candidates), candidates
    ) if key in missing_keys}
    vectors = {}
    batch_size = max(1, min(16, int(os.getenv("ARQUIVO_SEMANTIC_BATCH_SIZE", "8"))))
    for start in range(0, len(missing), batch_size):
        keys = missing[start:start + batch_size]
        items = [by_key[key] for key in keys if key in by_key]
        if not items:
            continue
        texts = []
        for item in items:
            title = str(item.get("title") or "").strip()
            context = str(
                item.get("global_context") or item.get("ai_summary") or
                item.get("summary") or item.get("snippet") or ""
            )
            texts.append(f"passage: {title}." if headlines_only else f"passage: {title}. {context[:2400]}".strip())
        try:
            encoded = _encode(tokenizer, session, texts)
        except Exception as exc:
            print(f"[Semântica] Falha ao codificar lote ({type(exc).__name__}); restantes sem sinal.")
            continue
        for key, raw in zip(keys, encoded):
            vector = raw.astype(np.float32) / 127.0
            vector /= max(float(np.linalg.norm(vector)), 1e-8)
            vectors[key] = vector
    return vectors, query


def annotate_candidates(candidates: Iterable[dict], profile: str, target_date: date, *,
                        compute_missing=None, headlines_only=False) -> list[dict]:
    """Attach ``_semantic_similarity`` to candidates without dropping any.

    The returned scalar is an ephemeral hint for this edition.  No vector or
    editorial score is written to the archive database or sent to the post
    generation stages.
    """
    items = [dict(item) for item in candidates]
    if not items or os.getenv("ARQUIVO_SEMANTIC_RERANK", "1").lower() in {"0", "false", "no"}:
        return items
    keyed = [(item, _candidate_key(item)) for item in items]
    keys = [key for _item, key in keyed if key]
    if not keys:
        return items
    root = Path(os.getenv("ARQUIVO_CDXJ_DIR", "arquivo_cdxj"))
    # Headline-only ranking must use the same representation for every title.
    # Persisted archive vectors can include the article's full context.
    vectors = {} if headlines_only else _load_local_vectors(root, keys)
    missing = {key for key in keys if key not in vectors}
    if not headlines_only:
        vectors.update(_load_remote_vectors(root, items, missing))
    missing = [key for key in keys if key not in vectors]
    query_text = f"{profile}\nEdição de referência: {target_date.isoformat()}"
    # Missing vectors do not make a story ineligible. Score all such stories
    # with the local editorial signals and let progressive enrichment fill the
    # index. On-demand encoding is an explicit option for an index run.
    if compute_missing is None:
        compute_missing = os.getenv("ARQUIVO_SEMANTIC_COMPUTE_MISSING", "0").lower() in {"1", "true", "yes"}
    computed, query = _encode_missing(root, items, missing if compute_missing else [], query_text,
                                      headlines_only=headlines_only)
    vectors.update(computed)
    if not vectors:
        return items
    if query is None:
        # If persisted vectors exist, still calculate the current query alone.
        try:
            from archive_semantic_index import _encode, _open_encoder

            tokenizer, session = _open_encoder(root, threads=1)
            import numpy as np
            query = _encode(tokenizer, session, [f"query: {query_text[:4000]}"])[0]
            query = query.astype(np.float32) / 127.0
            query /= max(float(np.linalg.norm(query)), 1e-8)
        except Exception:
            query = None
    for item, key in keyed:
        vector = vectors.get(key)
        if vector is None:
            continue
        try:
            handoff = encode_semantic_vector_handoff(vector)
            if handoff:
                # This compact metadata is copied only for candidates that
                # reach the review queue. It avoids keeping a model or SQLite
                # database available in the weekly preference workflow.
                item.update(handoff)
            if query is not None:
                item["_semantic_similarity"] = round(float(vector @ query), 4)
        except (TypeError, ValueError):
            continue
    return items

