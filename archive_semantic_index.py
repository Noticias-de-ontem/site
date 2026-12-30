"""Incremental CPU embeddings and bounded Parquet export for verified articles.

This index describes article meaning only. It never stores an editorial score.
It operates on extracted, date-verified article records, not raw CDXJ captures.
"""

import argparse
from contextlib import closing
from datetime import datetime
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

import numpy as np

MODEL_ID = "intfloat/multilingual-e5-small"
MODEL_REVISION = "614241f622f53c4eeff9890bdc4f31cfecc418b3"
MODEL_FILE = "model_O4.onnx"
MODEL_VERSION = f"{MODEL_ID}@{MODEL_REVISION}:{MODEL_FILE}:mean-pool-l2-int8-v1:256"
MAX_TOKENS = 256
INDEX_DB = "archive_news_metadata.sqlite"
PARTITION_RE = re.compile(r"articles/calendar_day=(\d{2}-\d{2})/year=(\d{4})\.parquet$")
DATASET_DEFAULT = "MaNmAxImO/arquivo-pt-news-index"


def _model_dir(root):
    return Path(os.getenv("ARQUIVO_E5_DIR", Path(root) / "models" / "multilingual-e5-small"))


def download_model(root):
    from huggingface_hub import snapshot_download

    snapshot_download(
        repo_id=MODEL_ID,
        revision=MODEL_REVISION,
        local_dir=_model_dir(root),
        token=False,
        allow_patterns=["onnx/model_O4.onnx", "onnx/tokenizer.json"],
    )


def model_status(root):
    """Describe whether the pinned E5 model is fully present and usable."""
    directory = _model_dir(root) / "onnx"
    required = (directory / MODEL_FILE, directory / "tokenizer.json")
    files = {
        path.name: path.stat().st_size if path.is_file() else 0
        for path in required
    }
    missing = [name for name, size in files.items() if size <= 0]
    return {
        "ready": not missing,
        "model_version": MODEL_VERSION,
        "files": files,
        "missing": missing,
    }


def _open_encoder(root, threads=1):
    import onnxruntime as ort
    from tokenizers import Tokenizer

    directory = _model_dir(root)
    graph = directory / "onnx" / MODEL_FILE
    tokenizer_file = directory / "onnx" / "tokenizer.json"
    if not graph.is_file() or not tokenizer_file.is_file():
        raise FileNotFoundError("Descarrega primeiro o modelo E5 fixado com --download-model.")
    tokenizer = Tokenizer.from_file(str(tokenizer_file))
    tokenizer.enable_truncation(max_length=MAX_TOKENS)
    tokenizer.enable_padding()
    options = ort.SessionOptions()
    options.intra_op_num_threads = max(1, min(2, int(threads)))
    options.inter_op_num_threads = 1
    session = ort.InferenceSession(str(graph), sess_options=options, providers=["CPUExecutionProvider"])
    return tokenizer, session


def _input_text(payload):
    title = str(payload.get("title") or "").strip()
    context = str(payload.get("global_context") or payload.get("ai_summary") or payload.get("summary") or "")
    return f"passage: {title}. {context[:2400]}".strip()


def _fingerprint(payload):
    fields = {
        "title": payload.get("title", ""),
        "context": payload.get("global_context") or payload.get("ai_summary") or payload.get("summary", ""),
        "date": payload.get("source_published_at", ""),
        "evidence": payload.get("source_date_evidence") or payload.get("date_evidence", ""),
    }
    raw = json.dumps(fields, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _semantic_key(url, published):
    return hashlib.sha256(f"{url}\n{str(published)[:10]}".encode("utf-8")).hexdigest()


def _encode(tokenizer, session, texts):
    encoded = tokenizer.encode_batch(texts)
    arrays = {
        "input_ids": np.asarray([item.ids for item in encoded], dtype=np.int64),
        "attention_mask": np.asarray([item.attention_mask for item in encoded], dtype=np.int64),
    }
    if any(item.name == "token_type_ids" for item in session.get_inputs()):
        arrays["token_type_ids"] = np.asarray([item.type_ids for item in encoded], dtype=np.int64)
    inputs = {item.name: arrays[item.name] for item in session.get_inputs() if item.name in arrays}
    if len(inputs) != len(session.get_inputs()):
        raise RuntimeError("As entradas do modelo ONNX não correspondem ao tokenizer.")
    output = np.asarray(session.run(None, inputs)[0], dtype=np.float32)
    if output.ndim == 3:
        mask = arrays["attention_mask"].astype(np.float32)[..., None]
        vectors = (output * mask).sum(axis=1) / np.maximum(mask.sum(axis=1), 1.0)
    elif output.ndim == 2:
        vectors = output
    else:
        raise RuntimeError(f"Dimensão ONNX inesperada: {output.shape}")
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    vectors = vectors / np.maximum(norms, 1e-12)
    return np.rint(np.clip(vectors, -1.0, 1.0) * 127).astype(np.int8)


def _ensure_schema(root):
    database = Path(root) / INDEX_DB
    if not database.is_file():
        raise FileNotFoundError(f"Índice factual não encontrado: {database}")
    with closing(sqlite3.connect(database, timeout=30)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("""CREATE TABLE IF NOT EXISTS article_embeddings (
            semantic_key TEXT PRIMARY KEY,
            canonical_url TEXT NOT NULL,
            source_published_at TEXT NOT NULL,
            article_key TEXT NOT NULL,
            input_fingerprint TEXT NOT NULL,
            model_version TEXT NOT NULL,
            vector BLOB NOT NULL,
            updated_at TEXT NOT NULL
        )""")
        db.execute("CREATE INDEX IF NOT EXISTS semantic_date ON article_embeddings(source_published_at, model_version)")
        db.commit()
    return database


def embed_pending(root, *, max_articles=1000, batch_size=8, threads=1):
    from archive_news_index import SCHEMA_VERSION

    database = _ensure_schema(root)
    tokenizer, session = _open_encoder(root, threads)
    max_articles = max(1, int(max_articles))
    batch_size = max(1, min(32, int(batch_size)))
    db = sqlite3.connect(database, timeout=30)
    db.row_factory = sqlite3.Row
    # Prefer the richest recovered text when an article has several captures.
    cursor = db.execute("""SELECT a.key, a.canonical_url, a.archive_capture_at,
                                  a.source_published_at, a.payload
                           FROM articles a
                           WHERE a.extractor=? AND a.source_published_at<>''
                             AND a.date_evidence<>''
                           ORDER BY length(a.payload) DESC, a.source_published_at, a.canonical_url,
                                    a.archive_capture_at""", (SCHEMA_VERSION,))
    pending = []
    seen = set()
    saved = 0
    scanned = 0
    try:
        while saved < max_articles:
            rows = cursor.fetchmany(256)
            if not rows:
                break
            for row in rows:
                scanned += 1
                semantic_key = _semantic_key(row["canonical_url"], row["source_published_at"])
                if semantic_key in seen:
                    continue
                seen.add(semantic_key)
                payload = json.loads(row["payload"])
                fingerprint = _fingerprint(payload)
                current = db.execute("""SELECT input_fingerprint, model_version FROM article_embeddings
                                        WHERE semantic_key=?""", (semantic_key,)).fetchone()
                if current and current[0] == fingerprint and current[1] == MODEL_VERSION:
                    continue
                pending.append((row, payload, fingerprint, semantic_key))
                if len(pending) >= batch_size or saved + len(pending) >= max_articles:
                    saved += _save_batch(db, tokenizer, session, pending[:max_articles - saved])
                    pending.clear()
                    print(f"[E5] {saved}/{max_articles} vetores; {scanned} páginas verificadas.", flush=True)
                    if saved >= max_articles:
                        break
        if pending and saved < max_articles:
            saved += _save_batch(db, tokenizer, session, pending[:max_articles - saved])
    finally:
        cursor.close()
        db.close()
    print(f"[E5] {saved} vetores criados ou atualizados.", flush=True)
    return saved


def _save_batch(db, tokenizer, session, entries):
    vectors = _encode(tokenizer, session, [_input_text(payload) for _, payload, _, _ in entries])
    stamp = datetime.utcnow().replace(microsecond=0).isoformat() + "Z"
    values = [(semantic_key, row["canonical_url"], row["source_published_at"], row["key"],
               fingerprint, MODEL_VERSION, vector.tobytes(), stamp)
              for (row, _payload, fingerprint, semantic_key), vector in zip(entries, vectors)]
    with db:
        db.executemany("""INSERT INTO article_embeddings VALUES (?,?,?,?,?,?,?,?)
            ON CONFLICT(semantic_key) DO UPDATE SET
            canonical_url=excluded.canonical_url, source_published_at=excluded.source_published_at,
            article_key=excluded.article_key, input_fingerprint=excluded.input_fingerprint,
            model_version=excluded.model_version, vector=excluded.vector, updated_at=excluded.updated_at""", values)
    return len(values)


def search(root, text, *, limit=20, month_day=None, threads=1, chunk_size=1024):
    """Return semantically close verified articles using bounded-memory chunks."""
    from archive_news_index import SCHEMA_VERSION

    if month_day and not re.fullmatch(r"\d{2}-\d{2}", month_day):
        raise ValueError("month_day tem de usar MM-DD.")
    tokenizer, session = _open_encoder(root, threads)
    query = _encode(tokenizer, session, [f"query: {str(text)[:2400]}"])[0].astype(np.float32) / 127.0
    db = sqlite3.connect(Path(root) / INDEX_DB, timeout=30)
    db.row_factory = sqlite3.Row
    sql = """SELECT e.vector,a.payload FROM article_embeddings e
             JOIN articles a ON a.key=e.article_key
             WHERE e.model_version=? AND a.extractor=?"""
    args = [MODEL_VERSION, SCHEMA_VERSION]
    if month_day:
        sql += " AND substr(a.source_published_at,6,5)=?"
        args.append(month_day)
    cursor = db.execute(sql, args)
    best = []
    try:
        while rows := cursor.fetchmany(max(32, min(4096, int(chunk_size)))):
            matrix = np.frombuffer(b"".join(row["vector"] for row in rows), dtype=np.int8)
            matrix = matrix.reshape(len(rows), -1).astype(np.float32) / 127.0
            for row, score in zip(rows, matrix @ query):
                best.append((float(score), json.loads(row["payload"])))
            best.sort(key=lambda pair: pair[0], reverse=True)
            del best[max(1, int(limit)):]
    finally:
        cursor.close()
        db.close()
    return [{"similarity": score, "article": article} for score, article in best]


def search_lexical(root, text, *, limit=20, chunk_size=512):
    """Find verified articles without vectors using a bounded-memory lexical fallback.

    This is request-time retrieval only; the score is never written to the
    archive index and does not establish editorial relevance.
    """
    import unicodedata
    from archive_news_index import SCHEMA_VERSION

    def tokens(value):
        normalized = unicodedata.normalize("NFKD", str(value or "").casefold())
        normalized = "".join(char for char in normalized if not unicodedata.combining(char))
        return {word for word in re.findall(r"[a-z0-9]{3,}", normalized) if word not in {
            "para", "como", "mais", "pela", "pelo", "sobre", "entre", "apos", "contra",
            "durante", "antes", "depois", "onde", "quando", "este", "esta", "isso",
            "novo", "nova", "hoje", "ontem", "ainda", "the", "and", "with", "from",
            "this", "that", "for", "into", "after", "before", "over", "under",
        }}

    query = tokens(str(text)[:12000])
    if len(query) < 2:
        return []
    database = Path(root) / INDEX_DB
    if not database.is_file():
        return []
    best = []
    db = sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=10)
    try:
        cursor = db.execute("""SELECT payload FROM articles
            WHERE extractor=? AND source_published_at<>'' AND date_evidence<>''""",
            (SCHEMA_VERSION,))
        while rows := cursor.fetchmany(max(64, min(2048, int(chunk_size)))):
            for (raw,) in rows:
                try:
                    article = json.loads(raw)
                except (TypeError, ValueError):
                    continue
                title_tokens = tokens(article.get("title", ""))
                context_tokens = tokens(article.get("global_context") or article.get("summary", ""))
                title_hits = len(query & title_tokens)
                context_hits = len(query & context_tokens)
                weighted_hits = 2 * title_hits + context_hits
                if title_hits == 0 or weighted_hits < 3:
                    continue
                similarity = min(0.79, 0.79 * weighted_hits / max(6, 2 * len(query)))
                best.append((similarity, article))
            best.sort(key=lambda pair: pair[0], reverse=True)
            del best[max(1, int(limit)):]
        cursor.close()
    finally:
        db.close()
    return [{"similarity": score, "article": article, "retrieval_method": "lexical"}
            for score, article in best]


def search_context(root, queries, *, per_query=4, chunk_size=512):
    """Search individual current events in one bounded pass through verified articles."""
    import heapq
    import unicodedata
    from archive_news_index import SCHEMA_VERSION

    def tokens(text):
        value = unicodedata.normalize("NFKD", str(text or "").casefold())
        return {word for word in re.findall(r"[a-z0-9]{4,}", "".join(
            char for char in value if not unicodedata.combining(char)))
                if word not in {"para", "como", "mais", "pela", "pelo", "sobre", "entre", "apos",
                                "contra", "durante", "antes", "depois", "este", "esta", "hoje", "with", "from"}}

    queries = [str(q)[:2400] for q in queries[:24]]
    database = Path(root) / INDEX_DB
    if not queries or not database.is_file():
        return []
    query_tokens = [tokens(q) for q in queries]
    try:
        tokenizer, session = _open_encoder(root, threads=1)
        vectors = _encode(tokenizer, session, [f"query: {q}" for q in queries]).astype(np.float32) / 127.0
    except Exception:
        vectors = None
    limit = max(1, min(12, int(per_query)))
    lexical = [[] for _ in queries]
    semantic = [[] for _ in queries]

    def offer(heap, score, sequence, raw):
        entry = (float(score), sequence, raw)
        if len(heap) < limit:
            heapq.heappush(heap, entry)
        elif entry[:2] > heap[0][:2]:
            heapq.heapreplace(heap, entry)

    db = sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=30)
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='article_embeddings'").fetchone():
            vectors = None
        cursor = db.execute("""SELECT a.payload,e.vector FROM articles a
            LEFT JOIN article_embeddings e ON e.article_key=a.key AND e.model_version=?
            WHERE a.extractor=? AND a.source_published_at<>'' AND a.date_evidence<>''""",
            (MODEL_VERSION, SCHEMA_VERSION)) if vectors is not None else db.execute("""SELECT payload,NULL
            FROM articles WHERE extractor=? AND source_published_at<>'' AND date_evidence<>''""", (SCHEMA_VERSION,))
        sequence = 0
        while rows := cursor.fetchmany(max(32, min(2048, int(chunk_size)))):
            for raw, vector in rows:
                sequence += 1
                try:
                    article = json.loads(raw)
                    title = tokens(article.get("title"))
                    context = tokens(article.get("global_context") or article.get("summary"))
                except (ValueError, TypeError, AttributeError):
                    continue
                for i, query in enumerate(query_tokens):
                    hits = 2 * len(query & title) + len(query & context)
                    if title & query and hits >= 3:
                        offer(lexical[i], hits / max(6, 2 * len(query)), sequence, raw)
                if vectors is not None and vector:
                    value = np.frombuffer(vector, dtype=np.int8).astype(np.float32) / 127.0
                    if value.shape == vectors.shape[1:]:
                        for i, score in enumerate(vectors @ value):
                            offer(semantic[i], score, sequence, raw)
    finally:
        db.close()
    result = []
    # Interleave the queries so one widely reported event cannot fill the list.
    ranked = [sorted(heap, reverse=True) for pair in zip(semantic, lexical) for heap in pair]
    for position in range(limit):
        for heap in ranked:
            if position < len(heap):
                score, _, raw = heap[position]
                result.append({"similarity": score, "article": json.loads(raw)})
    return result


def _partition_path(day, year):
    return f"articles/calendar_day={day}/year={year}.parquet"


def _partition_rows(root, day, year):
    from archive_news_index import SCHEMA_VERSION

    _ensure_schema(root)
    db = sqlite3.connect(Path(root) / INDEX_DB, timeout=30)
    db.row_factory = sqlite3.Row
    cursor = db.execute("""SELECT a.key,a.canonical_url,a.archive_capture_at,a.source_published_at,
                                 a.date_evidence,a.duplicate_key,a.payload,
                                 e.model_version,e.input_fingerprint,e.vector,e.updated_at
                          FROM articles a LEFT JOIN article_embeddings e ON a.key=e.article_key
                          WHERE a.extractor=? AND a.source_published_at<>'' AND a.date_evidence<>''
                            AND substr(a.source_published_at,6,5)=? AND substr(a.source_published_at,1,4)=?
                          ORDER BY a.source_published_at,a.canonical_url""",
                        (SCHEMA_VERSION, day, str(year)))
    try:
        while rows := cursor.fetchmany(128):
            for row in rows:
                payload = json.loads(row["payload"])
                yield (
                    row["key"], row["canonical_url"], payload.get("url", ""), payload.get("source_url", ""),
                    row["archive_capture_at"], row["source_published_at"], row["date_evidence"],
                    payload.get("title", ""), payload.get("ai_summary") or payload.get("summary") or "",
                    payload.get("global_context", ""), payload.get("source_profile", ""),
                    payload.get("content_mode", ""), row["duplicate_key"],
                    json.dumps(payload.get("topic_terms", []), ensure_ascii=False),
                    json.dumps(payload.get("people_candidates", []), ensure_ascii=False),
                    json.dumps(payload.get("institution_candidates", []), ensure_ascii=False),
                    row["model_version"], row["input_fingerprint"], row["vector"], row["updated_at"],
                )
    finally:
        cursor.close()
        db.close()


def export_partition(root, output, day, year):
    import duckdb

    if not re.fullmatch(r"\d{2}-\d{2}", day) or not re.fullmatch(r"\d{4}", str(year)):
        raise ValueError("A partição exige MM-DD e AAAA.")
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    temp = output.with_name(output.stem + ".tmp.parquet")
    temp.unlink(missing_ok=True)
    db = duckdb.connect(":memory:")
    db.execute("SET memory_limit='128MB'")
    db.execute("""CREATE TABLE articles (
        article_key VARCHAR, canonical_url VARCHAR, url VARCHAR, source_url VARCHAR,
        archive_capture_at VARCHAR, source_published_at VARCHAR, date_evidence VARCHAR,
        title VARCHAR, summary VARCHAR, global_context VARCHAR, source_profile VARCHAR,
        content_mode VARCHAR, duplicate_key VARCHAR, topic_terms VARCHAR,
        people_candidates VARCHAR, institution_candidates VARCHAR, model_version VARCHAR,
        input_fingerprint VARCHAR, embedding BLOB, embedding_updated_at VARCHAR)""")
    inserted = 0
    try:
        rows_iter = _partition_rows(root, day, year)
        while rows := list(_take(rows_iter, 128)):
            db.executemany("INSERT INTO articles VALUES (" + ",".join("?" for _ in range(20)) + ")", rows)
            inserted += len(rows)
        if not inserted:
            return None
        db.execute("COPY articles TO ? (FORMAT PARQUET, COMPRESSION ZSTD)", [str(temp)])
        temp.replace(output)
        return output
    finally:
        db.close()
        temp.unlink(missing_ok=True)


def _take(iterator, count):
    for _ in range(count):
        try:
            yield next(iterator)
        except StopIteration:
            return


def export_day(root, output_dir, day):
    if not re.fullmatch(r"\d{2}-\d{2}", day):
        raise ValueError("O dia tem de usar MM-DD.")
    _ensure_schema(root)
    database = Path(root) / INDEX_DB
    with closing(sqlite3.connect(database)) as db:
        years = [row[0] for row in db.execute("""SELECT DISTINCT substr(source_published_at,1,4)
            FROM articles WHERE source_published_at<>'' AND date_evidence<>''
              AND substr(source_published_at,6,5)=? ORDER BY 1""", (day,))]
    exported = []
    for year in years:
        path = Path(output_dir) / f"articles/calendar_day={day}/year={year}.parquet"
        result = export_partition(root, path, day, year)
        if result:
            exported.append(result)
    return exported


def _read_dataset_token(token=None):
    if token:
        return token
    token = os.getenv("HF_TOKEN")
    if token:
        return token
    env_file = Path(".env")
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8-sig").splitlines():
            name, sep, value = line.partition("=")
            if sep and name.strip() == "HF_TOKEN":
                return value.strip().strip("\"'")
    raise RuntimeError("Define HF_TOKEN no ambiente, no .env local ou nos secrets do GitHub.")


def _ensure_public_dataset(api, dataset):
    created = api.create_repo(repo_id=dataset, repo_type="dataset", private=False, exist_ok=True)
    files = {item.rfilename for item in api.list_repo_tree(dataset, repo_type="dataset", recursive=True)
             if hasattr(item, "rfilename")}
    if "README.md" not in files:
        card = Path(__file__).parent / "docs" / "HF_ARCHIVE_NEWS_INDEX_CARD.md"
        if card.is_file():
            from huggingface_hub import CommitOperationAdd
            api.create_commit(
                repo_id=dataset, repo_type="dataset",
                operations=[CommitOperationAdd(path_in_repo="README.md", path_or_fileobj=str(card))],
                commit_message="Add dataset card and field documentation",
            )
    return files


def upload_partitions(root, *, dataset=DATASET_DEFAULT, token=None, only_day=None, since=None):
    """Publish verified fact partitions, merging by capture key before upload."""
    import duckdb
    from huggingface_hub import CommitOperationAdd, HfApi, hf_hub_download

    if only_day and not re.fullmatch(r"\d{2}-\d{2}", only_day):
        raise ValueError("only_day tem de usar MM-DD.")
    _ensure_schema(root)
    token = _read_dataset_token(token)
    api = HfApi(token=token)
    existing = _ensure_public_dataset(api, dataset)
    database = Path(root) / INDEX_DB
    conditions = ["source_published_at<>''", "date_evidence<>''"]
    params = []
    if only_day:
        conditions.append("substr(source_published_at,6,5)=?")
        params.append(only_day)
    if since:
        conditions.append("source_published_at<>''")
    with closing(sqlite3.connect(database, timeout=30)) as source:
        if since:
            pairs = source.execute("""SELECT DISTINCT substr(a.source_published_at,6,5),
                    substr(a.source_published_at,1,4)
                FROM article_embeddings e JOIN articles a ON a.key=e.article_key
                WHERE e.model_version=? AND e.updated_at>=? AND a.source_published_at<>''
                  AND a.date_evidence<>'' ORDER BY 1,2""", (MODEL_VERSION, since)).fetchall()
        else:
            pairs = source.execute("SELECT DISTINCT substr(source_published_at,6,5),"
                                   "substr(source_published_at,1,4) FROM articles WHERE " +
                                   " AND ".join(conditions) + " ORDER BY 1,2", params).fetchall()
    additions = []
    with tempfile.TemporaryDirectory(prefix="archive-news-index-") as temp_name:
        temp_root = Path(temp_name)
        for position, (day, year) in enumerate(pairs, 1):
            relative = _partition_path(day, year)
            local = export_partition(root, temp_root / relative, day, year)
            if not local:
                continue
            if relative in existing:
                remote = Path(hf_hub_download(dataset, relative, repo_type="dataset", token=token))
                merge = duckdb.connect(":memory:")
                merged_path = local.with_name(local.stem + ".merged.parquet")
                try:
                    merge.execute("SET memory_limit='128MB'")
                    merge.execute("""CREATE TABLE combined AS
                        SELECT * EXCLUDE (_priority) FROM (
                          SELECT *,0 AS _priority FROM read_parquet(?, hive_partitioning=false)
                          UNION ALL BY NAME
                          SELECT *,1 AS _priority FROM read_parquet(?, hive_partitioning=false)
                        ) QUALIFY row_number() OVER
                          (PARTITION BY article_key ORDER BY _priority DESC)=1""", [str(remote), str(local)])
                    merge.execute("COPY combined TO ? (FORMAT PARQUET, COMPRESSION ZSTD)", [str(merged_path)])
                finally:
                    merge.close()
                merged_path.replace(local)
            additions.append(CommitOperationAdd(path_in_repo=relative, path_or_fileobj=str(local)))
            if position % 100 == 0:
                print(f"[Hugging Face] Preparadas {position}/{len(pairs)} partições.", flush=True)
        for start in range(0, len(additions), 50):
            api.create_commit(
                repo_id=dataset, repo_type="dataset", operations=additions[start:start + 50],
                commit_message=f"Sync verified Arquivo.pt facts ({only_day or 'incremental'})",
            )
            print(f"[Hugging Face] Commit {min(start + 50, len(additions))}/{len(additions)} partições.", flush=True)
    print(f"[Hugging Face] {len(additions)} partições atualizadas em {dataset}.", flush=True)
    return len(additions)


def restore_dataset(root, *, dataset=DATASET_DEFAULT, token=None, calendar_day=None):
    """Restore factual rows and any stored vectors from the public Parquet shards."""
    import duckdb
    from huggingface_hub import HfApi, snapshot_download
    from archive_news_index import (ArchiveNewsIndex, INDEX_DATE_PROVENANCE, SCHEMA_VERSION,
                                    verified_index_date)

    if calendar_day is not None:
        if not re.fullmatch(r"\d{2}-\d{2}", calendar_day):
            raise ValueError("O dia do calendário deve usar MM-DD.")
        datetime.strptime("2000-" + calendar_day, "%Y-%m-%d")
    pattern = f"articles/calendar_day={calendar_day}/year=*.parquet" if calendar_day else "articles/calendar_day=*/year=*.parquet"
    token = _read_dataset_token(token)
    api = HfApi(token=token)
    # ``dataset_info`` is already dataset-specific and recent huggingface_hub
    # releases reject the generic ``repo_type`` keyword here.
    info = api.dataset_info(repo_id=dataset)
    revision = getattr(info, "sha", None)
    if not revision:
        raise RuntimeError(f"Não foi possível fixar a revisão do dataset {dataset}.")
    expected_files = sorted(
        name for name in api.list_repo_files(repo_id=dataset, repo_type="dataset", revision=revision)
        if fnmatch.fnmatchcase(name, pattern)
    )
    if not expected_files:
        raise FileNotFoundError(f"O dataset {dataset} não lista shards para {calendar_day or 'o arquivo completo'}.")
    snapshot = Path(snapshot_download(
        repo_id=dataset, repo_type="dataset", token=token,
        revision=revision, allow_patterns=[pattern], max_workers=8,
    ))
    files = sorted(snapshot.glob(pattern))
    restored_names = {path.relative_to(snapshot).as_posix() for path in files}
    missing_files = [name for name in expected_files if name not in restored_names]
    if missing_files:
        preview = ", ".join(missing_files[:5])
        suffix = f" e mais {len(missing_files) - 5}" if len(missing_files) > 5 else ""
        raise FileNotFoundError(
            f"Restauro incompleto do dataset {dataset}: faltam {len(missing_files)} shards "
            f"da revisão {revision} ({preview}{suffix})."
        )
    root = Path(root)
    database = root / INDEX_DB
    ArchiveNewsIndex(database)
    _ensure_schema(root)
    restored = 0
    with closing(sqlite3.connect(database, timeout=30)) as target:
        target.execute("PRAGMA journal_mode=WAL")
        for local in files:
            reader = duckdb.connect(":memory:")
            try:
                cursor = reader.execute("SELECT * FROM read_parquet(?, hive_partitioning=false)", [str(local)])
                names = [col[0] for col in cursor.description]
                while values := cursor.fetchmany(128):
                    article_rows, embedding_rows = [], []
                    for row_values in values:
                        item = dict(zip(names, row_values))
                        published = verified_index_date(item.get("source_published_at"), item.get("date_evidence"),
                                                        item.get("archive_capture_at"))
                        if not published:
                            continue
                        decode = lambda value: json.loads(value) if value else []
                        payload = {
                            "url": item.get("url") or item["canonical_url"],
                            "source_url": item.get("source_url") or "",
                            "global_context": item.get("global_context") or item.get("summary") or "",
                            "archive_capture_at": item["archive_capture_at"],
                            "source_profile": item.get("source_profile") or "",
                            "title": item.get("title") or "",
                            "ai_summary": item.get("summary") or "",
                            "summary": item.get("summary") or "",
                            "year": str(item["source_published_at"])[:4],
                            "archive_capture_date": str(item["archive_capture_at"])[:8],
                            "source_date_status": "metadata_available",
                            "source_date_verified": True,
                            "source_date_verification": INDEX_DATE_PROVENANCE,
                            "published": False,
                            "source_date_evidence": item["date_evidence"],
                            "source_published_at": published,
                            "canonical_url": item["canonical_url"],
                            "people_candidates": decode(item.get("people_candidates")),
                            "institution_candidates": decode(item.get("institution_candidates")),
                            "topic_terms": decode(item.get("topic_terms")),
                            "duplicate_key": item.get("duplicate_key") or "",
                            "content_mode": item.get("content_mode") or "news_story",
                        }
                        article_rows.append((item["article_key"], item["canonical_url"],
                                             item["archive_capture_at"], item["source_published_at"],
                                             item["date_evidence"], item.get("duplicate_key") or "",
                                             json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                                             SCHEMA_VERSION))
                        vector = item.get("embedding")
                        if vector and item.get("model_version"):
                            embedding_rows.append((_semantic_key(item["canonical_url"], item["source_published_at"]),
                                item["canonical_url"], item["source_published_at"], item["article_key"],
                                item.get("input_fingerprint") or "", item["model_version"], bytes(vector),
                                item.get("embedding_updated_at") or ""))
                    with target:
                        target.executemany("""INSERT INTO articles VALUES (?,?,?,?,?,?,?,?)
                            ON CONFLICT(key) DO UPDATE SET canonical_url=excluded.canonical_url,
                            archive_capture_at=excluded.archive_capture_at,
                            source_published_at=excluded.source_published_at,date_evidence=excluded.date_evidence,
                            duplicate_key=excluded.duplicate_key,payload=excluded.payload,extractor=excluded.extractor""",
                            article_rows)
                        target.executemany("""INSERT INTO article_embeddings VALUES (?,?,?,?,?,?,?,?)
                            ON CONFLICT(semantic_key) DO UPDATE SET article_key=excluded.article_key,
                            input_fingerprint=excluded.input_fingerprint,model_version=excluded.model_version,
                            vector=excluded.vector,updated_at=excluded.updated_at""", embedding_rows)
                    restored += len(article_rows)
            finally:
                reader.close()
    print(f"[Hugging Face] Restauradas {restored} capturas verificadas de {len(files)} partições.", flush=True)
    return restored


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(r"D:\arquivo_cdxj"))
    parser.add_argument("--max-articles", type=int, default=1000,
                        help="Máximo de vetores novos por execução; repetível e retomável.")
    parser.add_argument("--batch-size", type=int, default=8)
    parser.add_argument("--threads", type=int, default=1)
    parser.add_argument("--download-model", action="store_true")
    parser.add_argument("--check-model", action="store_true",
                        help="Validar os ficheiros E5 fixados sem iniciar a análise.")
    parser.add_argument("--export-day", help="Exportar embeddings e factos para MM-DD.")
    parser.add_argument("--export-dir", type=Path, default=Path("archive_news_export"))
    parser.add_argument("--query", help="Consultar o índice semântico local.")
    parser.add_argument("--query-day", help="Restringir a consulta a notícias publicadas em MM-DD.")
    parser.add_argument("--top-k", type=int, default=20)
    parser.add_argument("--restore-dataset", action="store_true", help="Restaurar artigos e embeddings do dataset HF.")
    parser.add_argument("--restore-day", help="Restringir a restauração às partições de publicação MM-DD.")
    parser.add_argument("--upload", action="store_true", help="Criar/atualizar o dataset HF público.")
    parser.add_argument("--upload-since", help="Enviar apenas partições com vetores atualizados desde este ISO UTC.")
    parser.add_argument("--dataset", default=DATASET_DEFAULT)
    parser.add_argument("--skip-embeddings", action="store_true")
    args = parser.parse_args()
    if args.check_model:
        status = model_status(args.root)
        print(json.dumps(status, ensure_ascii=False))
        if not status["ready"]:
            print("[E5] Modelo incompleto; o ranking semântico não está disponível.", flush=True)
            return 1
        print("[E5] Modelo fixado disponível.", flush=True)
        return 0
    if args.restore_dataset:
        restore_dataset(args.root, dataset=args.dataset, calendar_day=args.restore_day)
    if args.download_model:
        download_model(args.root)
    if not args.skip_embeddings:
        embed_pending(args.root, max_articles=args.max_articles,
                      batch_size=args.batch_size, threads=args.threads)
    if args.export_day and not args.upload:
        for path in export_day(args.root, args.export_dir, args.export_day):
            print(path)
    if args.upload:
        upload_partitions(args.root, dataset=args.dataset, only_day=args.export_day,
                          since=args.upload_since)
    if args.query:
        results = search(args.root, args.query, limit=args.top_k,
                         month_day=args.query_day, threads=args.threads)
        print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    raise SystemExit(main())
