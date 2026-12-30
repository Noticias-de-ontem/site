"""Progressively replay digest representatives from the public capture index.

The capture index is deliberately kept separate from this queue.  Every CDXJ
capture remains in ``captures``; this command only records the outcome of
replaying one representative digest.  A run handles one or more digest
prefixes and a bounded number of due rows, then uploads the corresponding
``processing_state`` shard back to the same public dataset.
"""

from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
import re
import threading
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit


DATASET = "MaNmAxImO/arquivo-pt-capture-index"
STATE_COLUMNS = (
    "digest", "source_file", "byte_offset", "captured_at", "url", "mime",
    "state", "attempts", "retry_at", "article_key", "source_published_at",
    "title", "summary", "error", "updated_at",
)
STATE_TYPES = (
    ("digest", "VARCHAR"), ("source_file", "VARCHAR"), ("byte_offset", "BIGINT"),
    ("captured_at", "VARCHAR"), ("url", "VARCHAR"), ("mime", "VARCHAR"),
    ("state", "VARCHAR"), ("attempts", "INTEGER"), ("retry_at", "BIGINT"),
    ("article_key", "VARCHAR"), ("source_published_at", "VARCHAR"),
    ("title", "VARCHAR"), ("summary", "VARCHAR"), ("error", "VARCHAR"),
    ("updated_at", "VARCHAR"),
)
PREFIX_ALPHABET = "234567ABCDEFGHIJKLMNOPQRSTUVWXYZ"
PREFIX_RE = re.compile(rf"^[{PREFIX_ALPHABET}]{{2}}$")
PREFIX_CURSOR_PATH = "processing_state/prefix_cursor.json"
INITIAL_PREFIX = "22"
RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,100}$")
NON_NEWS_MIME_PREFIXES = ("image/", "audio/", "video/", "font/")
NON_NEWS_MIMES = {
    "application/javascript", "application/x-javascript", "application/wasm",
    "text/css", "text/javascript",
}
UNSUPPORTED_MIME_PREFIXES = (
    "application/pdf", "application/msword",
    "application/vnd.openxmlformats-officedocument/",
)
MAX_REPLAY_BYTES = max(
    64 * 1024,
    int(os.getenv("ARQUIVO_REPLAY_HTML_MAX_BYTES", str(2 * 1024 * 1024))),
)
UNSUPPORTED_RECHECK_SECONDS = 90 * 24 * 60 * 60
_REPLAY_THREADS = threading.local()


class _RateLimiter:
    """Keep replay request starts below the configured service-safe rate."""

    def __init__(self, requests_per_second):
        self.interval = 1.0 / max(0.1, min(4.0, float(requests_per_second)))
        self.lock = threading.Lock()
        self.next_start = 0.0

    def wait(self):
        with self.lock:
            now = time.monotonic()
            start = max(now, self.next_start)
            self.next_start = start + self.interval
        delay = start - now
        if delay > 0:
            time.sleep(delay)


def _session():
    session = getattr(_REPLAY_THREADS, "session", None)
    if session is None:
        import requests

        session = requests.Session()
        session.headers.update({
            "User-Agent": "NoticiasDeOntemArchiveIndexer/1.0 (+https://github.com/Noticias-de-ontem/site)",
        })
        _REPLAY_THREADS.session = session
    return session


def _read_replay_response(response, max_bytes=MAX_REPLAY_BYTES):
    body = bytearray()
    for chunk in response.iter_content(chunk_size=64 * 1024):
        if not chunk:
            continue
        remaining = max_bytes - len(body)
        body.extend(chunk[:remaining])
        if len(chunk) >= remaining or len(body) >= max_bytes:
            break
    return bytes(body)


def _fetch_bulk_page(item, limiter):
    """Fetch one representative without retaining its full body in disk cache."""
    import requests
    from archive_news_index import ArchiveNewsIndex
    from archive_page import extract_article

    stamp = str(item.get("captured_at") or item.get("timestamp") or "")
    url = str(item.get("url") or "")
    if not re.fullmatch(r"\d{14}", stamp) or not url:
        return None, "invalid_capture_reference"
    base = "https://arquivo.pt/noFrame/replay/"
    session = _session()
    last_error = "no_article"
    # The raw replay avoids rewriting links/assets. Fall back to the normal
    # replay only when valid HTML did not yield an article from the raw body.
    for replay_url in (f"{base}{stamp}id_/{url}", f"{base}{stamp}/{url}"):
        limiter.wait()
        try:
            with session.get(replay_url, timeout=(6, 20), stream=True) as response:
                if response.status_code != 200:
                    last_error = f"http_{response.status_code}"
                    return None, last_error
                raw = _read_replay_response(response)
            page = extract_article(
                raw, url, stamp, item.get("domain", ""), max_bytes=MAX_REPLAY_BYTES,
            )
            if page:
                return ArchiveNewsIndex.describe(page), ""
            last_error = "no_article"
        except requests.RequestException as exc:
            last_error = type(exc).__name__
            # Defer transient network failures to the next backoff window.
            if replay_url.endswith(f"{stamp}id_/{url}"):
                return None, last_error
    return None, last_error


def _token():
    value = os.getenv("HF_TOKEN")
    if value:
        return value
    env_file = Path(".env")
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8-sig").splitlines():
            key, sep, item = line.partition("=")
            if sep and key.strip() == "HF_TOKEN":
                return item.strip().strip("\"'")
    return None


def _prefixes(value):
    values = [part.strip().upper() for part in str(value or "").split(",") if part.strip()]
    if not values:
        raise ValueError("Indica pelo menos um prefixo Base32 de dois caracteres (por exemplo, 22 ou 22,2A).")
    if any(not PREFIX_RE.fullmatch(part) for part in values):
        raise ValueError("Os prefixos têm de usar dois caracteres do alfabeto Base32 do índice.")
    return list(dict.fromkeys(values))


def _prefix_index(prefix):
    prefix = _prefixes(prefix)[0]
    base = len(PREFIX_ALPHABET)
    return PREFIX_ALPHABET.index(prefix[0]) * base + PREFIX_ALPHABET.index(prefix[1])


def _prefix_at(index):
    base = len(PREFIX_ALPHABET)
    count = base * base
    index = int(index) % count
    return PREFIX_ALPHABET[index // base] + PREFIX_ALPHABET[index % base]


def _load_prefix_cursor(api, dataset):
    from huggingface_hub import hf_hub_download

    try:
        path = hf_hub_download(
            repo_id=dataset,
            filename=PREFIX_CURSOR_PATH,
            repo_type="dataset",
            token=api.token,
            force_download=True,
        )
    except Exception as exc:
        if type(exc).__name__ in ("EntryNotFoundError", "RemoteEntryNotFoundError"):
            return {"next_prefix": INITIAL_PREFIX, "retry_prefixes": {},
                    "last_prefix": INITIAL_PREFIX}
        raise
    try:
        with open(path, "r", encoding="utf-8") as handle:
            cursor = json.load(handle)
    except (OSError, ValueError, TypeError) as exc:
        raise ValueError(f"O cursor de prefixos não é JSON válido: {exc}") from exc
    if not isinstance(cursor, dict):
        raise ValueError("O cursor de prefixos tem de ser um objeto JSON.")
    next_prefix = _prefixes(cursor.get("next_prefix", INITIAL_PREFIX))[0]
    retry_prefixes = cursor.get("retry_prefixes", {})
    if not isinstance(retry_prefixes, dict):
        raise ValueError("O cursor de prefixos tem retry_prefixes inválido.")
    normalized_retries = {}
    for prefix, status in retry_prefixes.items():
        normalized = _prefixes(prefix)[0]
        if not isinstance(status, dict):
            raise ValueError(f"O estado de repetição do prefixo {normalized} é inválido.")
        normalized_retries[normalized] = {
            "more_due": bool(status.get("more_due", False)),
            "retry_at": max(0, int(status.get("retry_at", 0) or 0)),
        }
    last_prefix = _prefixes(cursor.get("last_prefix", next_prefix))[0]
    return {"next_prefix": next_prefix, "retry_prefixes": normalized_retries,
            "last_prefix": last_prefix}


def _select_next_prefix(api, dataset, now=None):
    cursor = _load_prefix_cursor(api, dataset)
    now = int(time.time()) if now is None else int(now)
    due = [
        (prefix, status)
        for prefix, status in cursor["retry_prefixes"].items()
        if status["more_due"] or status["retry_at"] <= now
    ]
    if due:
        # Rotate among equally urgent prefixes. Without this, a single prefix
        # with more than one batch due could monopolize every scheduled run.
        last_index = _prefix_index(cursor["last_prefix"])
        prefix_count = len(PREFIX_ALPHABET) ** 2
        due.sort(key=lambda item: (
            not item[1]["more_due"],
            0 if item[1]["more_due"] else item[1]["retry_at"],
            (_prefix_index(item[0]) - last_index - 1) % prefix_count,
        ))
        return due[0][0]
    return cursor["next_prefix"]


def _write_prefix_summary(output_dir, prefix, run_id, *, more_due, retry_at,
                          advance_cursor=True, reason=""):
    directory = Path(output_dir) / f"prefix={prefix}"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"cursor-summary-{run_id}.json"
    path.write_text(json.dumps({
        "prefix": prefix,
        "more_due": bool(more_due),
        "retry_at": max(0, int(retry_at or 0)),
        "advance_cursor": bool(advance_cursor),
        "run_id": run_id,
    }, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    if reason:
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["reason"] = str(reason)
        path.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    return path


def _advance_prefix_cursor(api, dataset, prefix, output_dir, run_id, now=None):
    prefix = _prefixes(prefix)[0]
    now = int(time.time()) if now is None else int(now)
    summary_path = Path(output_dir) / f"prefix={prefix}" / f"cursor-summary-{run_id}.json"
    if not summary_path.is_file():
        raise FileNotFoundError(f"Resumo de progresso ausente para o prefixo {prefix}.")
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    if summary.get("prefix") != prefix or str(summary.get("run_id")) != str(run_id):
        raise ValueError("O resumo de progresso não corresponde à execução atual.")
    if summary.get("advance_cursor", True) is not True:
        print(f"[Enriquecimento] Cursor não avançado para {prefix}: "
              f"{summary.get('reason') or 'o dataset remoto não estava disponível'}.", flush=True)
        return False

    cursor = _load_prefix_cursor(api, dataset)
    if cursor["next_prefix"] == prefix:
        cursor["next_prefix"] = _prefix_at(_prefix_index(prefix) + 1)
    elif cursor.get("last_prefix") == prefix:
        # A retry of the same workflow (or a duplicate dispatcher delivery)
        # must be idempotent.  Rewriting an old cursor here could otherwise
        # move ``next_prefix`` backwards and make a later prefix disappear.
        print(f"[Enriquecimento] Cursor já avançou o prefixo {prefix}; nada a fazer.", flush=True)
        return False
    elif prefix not in cursor["retry_prefixes"]:
        raise ValueError(
            f"O cursor aponta para {cursor['next_prefix']}, não para o prefixo processado {prefix}."
        )

    retry_at = max(0, int(summary.get("retry_at", 0) or 0))
    if summary.get("more_due") or retry_at > now:
        cursor["retry_prefixes"][prefix] = {
            "more_due": bool(summary.get("more_due")),
            "retry_at": retry_at,
        }
    else:
        cursor["retry_prefixes"].pop(prefix, None)

    payload = {
        "version": 1,
        "next_prefix": cursor["next_prefix"],
        "retry_prefixes": cursor["retry_prefixes"],
        "last_prefix": prefix,
        "last_run_id": str(run_id),
        "updated_at": _now_iso(),
    }
    api.upload_file(
        path_or_fileobj=io.BytesIO((json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")),
        path_in_repo=PREFIX_CURSOR_PATH,
        repo_id=dataset,
        repo_type="dataset",
        commit_message=f"Advance progressive archive prefix cursor after {prefix}",
    )
    print(f"[Enriquecimento] Cursor: próximo={cursor['next_prefix']}; prefixo={prefix}; "
          f"mais_vencidos={bool(summary.get('more_due'))}; retry_at={retry_at}.", flush=True)
    return True


def _quote(path):
    return "'" + str(path).replace("'", "''") + "'"


def _remote_files(api, dataset, prefix):
    try:
        files = api.list_repo_files(dataset, repo_type="dataset")
    except Exception as exc:
        # A first run is allowed before the capture dataset exists.  The
        # workflow should finish cleanly and retry at its next schedule.
        name = type(exc).__name__
        if "NotFound" in name or "Repository" in name or "HTTP" in name:
            print(f"[Enriquecimento] Dataset {dataset} ainda não está disponível ({name}); a adiar.", flush=True)
            return None, None
        raise
    reps = tuple(sorted(
        item for item in files
        if item.startswith(f"digest_representatives/prefix={prefix}/")
        and item.endswith(".parquet")
    ))
    # New runs append immutable parts. Keep recognizing the original single
    # shard so a dataset created by an older revision remains resumable.
    state_paths = sorted(
        item for item in files
        if item.startswith(f"processing_state/prefix={prefix}/part=")
        and item.endswith(".parquet")
    )
    legacy = f"processing_state/prefix={prefix}.parquet"
    if legacy in files:
        state_paths.insert(0, legacy)
    return reps, tuple(state_paths)


def _download(api, dataset, filename, directory):
    from huggingface_hub import hf_hub_download

    return Path(hf_hub_download(
        repo_id=dataset, repo_type="dataset", filename=filename,
        token=api.token, local_dir=str(directory),
    ))


def _now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _resolve_run_id(output_dir, supplied, *, upload_state):
    value = str(supplied or os.getenv("HF_RUN_ID") or os.getenv("GITHUB_RUN_ID") or "").strip()
    marker = Path(output_dir) / ".run-id"
    if not value and upload_state and marker.is_file():
        value = marker.read_text(encoding="utf-8").strip()
    if not value:
        value = "manual-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:12]
        Path(output_dir).mkdir(parents=True, exist_ok=True)
        marker.write_text(value + "\n", encoding="utf-8")
    if not RUN_ID_RE.fullmatch(value):
        raise ValueError("O run-id só pode conter letras, números, '.', '_' e '-'.")
    return value


def _retry_after(status, attempts):
    status = str(status or "")
    if status == "no_article":
        return 0
    # Back off transient failures while keeping a bounded retry delay.  The
    # remaining rows stay eligible in later workflow runs.
    delay = min(7 * 86400, 3600 * (2 ** min(max(attempts - 1, 0), 6)))
    if status.startswith("http_404"):
        delay = 30 * 86400
    return int(time.time()) + delay


def _state_row(row, state, attempts, retry_at, *, article_key="", source_published_at="",
               title="", summary="", error=""):
    return (
        str(row.get("digest") or ""), str(row.get("source_file") or ""), int(row.get("byte_offset") or 0),
        str(row.get("captured_at") or ""), str(row.get("url") or ""), str(row.get("mime") or ""),
        state, int(attempts), int(retry_at), article_key, source_published_at, title, summary,
        error[:1000], _now_iso(),
    )


def _prepare_latest_state(con, state_paths):
    """Create a bounded DuckDB view with the newest row for each digest."""
    con.execute("DROP VIEW IF EXISTS latest_state")
    if not state_paths:
        return False
    paths = ", ".join(_quote(path) for path in state_paths)
    columns = ", ".join(STATE_COLUMNS)
    con.execute(f"""
        CREATE TEMP VIEW latest_state AS
        SELECT {columns} FROM (
            SELECT {columns}, row_number() OVER (
                PARTITION BY digest ORDER BY updated_at DESC
            ) AS state_rank
            FROM read_parquet([{paths}])
        ) WHERE state_rank=1
    """)
    return True


def _select_due(con, rep_paths, state_paths, limit, now):
    reps = ", ".join(_quote(path) for path in rep_paths)
    # Append-only capture checkpoints can contain the same digest in several
    # immutable shards. Replay each digest once before applying the run limit.
    source = (f"(SELECT * FROM read_parquet([{reps}]) "
              "QUALIFY row_number() OVER (PARTITION BY digest "
              "ORDER BY captured_at, source_file, byte_offset) = 1)")
    has_state = _prepare_latest_state(con, state_paths)
    state_join = "LEFT JOIN latest_state AS s ON s.digest=r.digest" if has_state else ""
    where = (
        f"WHERE s.digest IS NULL OR (s.state NOT IN ('validated','retrieved','conflict','no_article','non_news') AND s.retry_at <= {int(now)})"
        if has_state else "WHERE TRUE"
    )
    previous_attempts = "coalesce(s.attempts,0)" if has_state else "0"
    rows = con.execute(f"""
        SELECT r.digest, r.source_file, r.byte_offset, r.captured_at, r.url, r.mime,
               {previous_attempts} AS previous_attempts
        FROM {source} AS r
        {state_join}
        {where}
        ORDER BY r.digest
        LIMIT {int(limit) + 1}
    """).fetchall()
    more_due = len(rows) > int(limit)
    return rows[:int(limit)], more_due, has_state


def _minimum_retry_at(con, updates, has_state, now):
    con.execute("CREATE OR REPLACE TEMP TABLE changed_states (digest VARCHAR, state VARCHAR, retry_at BIGINT)")
    if updates:
        con.executemany(
            "INSERT INTO changed_states VALUES (?, ?, ?)",
            [(str(row[0]), str(row[6]), int(row[8])) for row in updates],
        )
    if has_state:
        query = """
            SELECT min(retry_at) FROM (
                SELECT s.state, s.retry_at
                FROM latest_state AS s
                LEFT JOIN changed_states AS c ON c.digest=s.digest
                WHERE c.digest IS NULL
                UNION ALL
                SELECT state, retry_at FROM changed_states
            )
            WHERE state IN ('unavailable','unsupported') AND retry_at > ?
        """
    else:
        query = """
            SELECT min(retry_at) FROM changed_states
            WHERE state IN ('unavailable','unsupported') AND retry_at > ?
        """
    value = con.execute(query, [int(now)]).fetchone()[0]
    return max(0, int(value or 0))


def _write_state_part(con, output_path, updates):
    """Write only this run's outcomes; prior parts remain immutable."""
    schema = ", ".join(f"{name} {kind}" for name, kind in STATE_TYPES)
    marks = ",".join("?" for _ in STATE_COLUMNS)
    con.execute(f"CREATE OR REPLACE TEMP TABLE updates ({schema})")
    for start in range(0, len(updates), 500):
        con.executemany(
            f"INSERT INTO updates VALUES ({marks})",
            updates[start:start + 500],
        )
    output_parent = Path(output_path).parent
    output_parent.mkdir(parents=True, exist_ok=True)
    con.execute(f"""
        COPY (SELECT {', '.join(STATE_COLUMNS)} FROM updates)
        TO {_quote(output_path)} (FORMAT PARQUET, COMPRESSION ZSTD)
    """)


def _persist_state_checkpoint(con, updates, target, output_dir, prefix, run_id, *,
                             more_due, retry_at, complete=False, reason=""):
    """Atomically persist this run's latest state and its cursor guard.

    The runner can be interrupted between replay windows.  Keep the latest
    completed windows in a run-specific shard so a later workflow can upload
    and resume them.  The summary deliberately disables cursor advancement for
    partial checkpoints; only the final successful call may opt in.
    """
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    try:
        _write_state_part(con, temporary, updates)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    _write_prefix_summary(
        output_dir, prefix, run_id,
        more_due=more_due, retry_at=retry_at,
        advance_cursor=bool(complete),
        reason=reason if not complete else "",
    )
    return target


def process_prefix(api, dataset, prefix, *, max_items, pause, output_dir, now,
                   run_id, news_db=None, workers=1, requests_per_second=1.0):
    import duckdb

    reps, state_paths = _remote_files(api, dataset, prefix)
    if reps is None:
        # A transient HF outage must never consume a prefix.  The workflow may
        # still upload the diagnostic summary, but the persistent cursor stays
        # exactly where it was for the next scheduled run.
        _write_prefix_summary(
            output_dir, prefix, run_id, more_due=False, retry_at=0,
            advance_cursor=False, reason="dataset_unavailable",
        )
        return 0
    if not reps:
        print(f"[Enriquecimento] Prefixo {prefix}: nenhuma partição encontrada; a adiar.", flush=True)
        _write_prefix_summary(
            output_dir, prefix, run_id, more_due=False, retry_at=0,
            advance_cursor=False, reason="no_representatives",
        )
        return 0
    with tempfile.TemporaryDirectory(prefix=f"archive-enrich-{prefix}-") as temp:
        temp_dir = Path(temp)
        rep_paths = [_download(api, dataset, name, temp_dir) for name in reps]
        local_state_paths = tuple(_download(api, dataset, path, temp_dir) for path in state_paths)
        con = duckdb.connect(":memory:")
        con.execute("SET memory_limit='128MB'")
        con.execute("SET threads=1")
        rows, more_due, has_state = _select_due(con, rep_paths, local_state_paths, max_items, now)
        if not rows:
            print(f"[Enriquecimento] Prefixo {prefix}: nenhum digest pendente neste momento.", flush=True)
            retry_at = _minimum_retry_at(con, [], has_state, now)
            con.close()
            _write_prefix_summary(output_dir, prefix, run_id, more_due=False, retry_at=retry_at)
            return 0
        from archive_news_index import ArchiveNewsIndex

        news_index = ArchiveNewsIndex(news_db) if news_db else None
        workers = max(1, min(16, int(workers)))
        if workers == 1 and pause > 0:
            requests_per_second = min(float(requests_per_second), 1.0 / float(pause))
        limiter = _RateLimiter(requests_per_second)
        updates = []
        window_size = workers * 2
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for start in range(0, len(rows), window_size):
                window = rows[start:start + window_size]
                prepared = []
                fetch_jobs = []
                for (digest, source_file, byte_offset, captured_at, url, mime,
                     previous_attempts) in window:
                    item = {"digest": digest, "source_file": source_file,
                            "byte_offset": byte_offset, "captured_at": captured_at,
                            "timestamp": captured_at, "url": url, "mime": mime,
                            "domain": urlsplit(url).hostname or ""}
                    attempts = int(previous_attempts or 0) + 1
                    base_mime = str(mime or "").split(";", 1)[0].strip().lower()
                    if (base_mime.startswith(NON_NEWS_MIME_PREFIXES)
                            or base_mime in NON_NEWS_MIMES):
                        prepared.append((item, attempts, None, "non_news"))
                    elif base_mime.startswith(UNSUPPORTED_MIME_PREFIXES):
                        prepared.append((item, attempts, None, "unsupported"))
                    else:
                        future = pool.submit(_fetch_bulk_page, item, limiter)
                        fetch_jobs.append((item, attempts, future))

                for item, attempts, future in fetch_jobs:
                    try:
                        page, status = future.result()
                    except Exception as exc:
                        page, status = None, type(exc).__name__
                    prepared.append((item, attempts, page, status))

                pages = [page for _item, _attempts, page, status in prepared
                         if page and status != "non_news"]
                persist_error = ""
                if pages:
                    if news_index:
                        try:
                            news_index.put_many(pages)
                        except Exception as exc:
                            persist_error = type(exc).__name__
                            print(f"[Enriquecimento] Prefixo {prefix}: falha a guardar {len(pages)} factos ({persist_error}).", flush=True)
                    else:
                        persist_error = "fact_store_missing"

                for item, attempts, page, status in prepared:
                    if status == "non_news":
                        updates.append(_state_row(item, "non_news", attempts - 1, 0,
                                                  error="unsupported_media_type"))
                    elif status == "unsupported":
                        updates.append(_state_row(item, "unsupported", attempts - 1,
                                                  int(time.time()) + UNSUPPORTED_RECHECK_SECONDS,
                                                  error="requires_document_parser"))
                    elif page and not persist_error:
                        article_key = news_index.key_for(page["url"], page["archive_capture_at"])
                        page_state = {
                            "metadata_available": "validated",
                            "conflict": "conflict",
                        }.get(str(page.get("source_date_status") or ""), "retrieved")
                        updates.append(_state_row(
                            item, page_state, attempts, 0, article_key=article_key,
                            source_published_at=page.get("source_published_at", ""),
                            title=page.get("title", ""), summary=page.get("summary", ""),
                        ))
                    elif page:
                        updates.append(_state_row(
                            item, "unavailable", attempts,
                            _retry_after(persist_error, attempts), error=persist_error,
                        ))
                    else:
                        retry_at = _retry_after(status, attempts)
                        terminal = "no_article" if status == "no_article" else "unavailable"
                        updates.append(_state_row(item, terminal, attempts, retry_at, error=status))
                processed = min(start + len(window), len(rows))
                checkpoint_retry_at = _minimum_retry_at(con, updates, has_state, now)
                checkpoint_target = Path(output_dir) / f"prefix={prefix}" / f"part={run_id}.parquet"
                _persist_state_checkpoint(
                    con, updates, checkpoint_target, output_dir, prefix, run_id,
                    more_due=bool(more_due or processed < len(rows)),
                    retry_at=checkpoint_retry_at,
                    complete=False, reason="partial_checkpoint",
                )
                print(f"[Enriquecimento] Prefixo {prefix}: {processed}/{len(rows)}", flush=True)
        state_counts = Counter(row[6] for row in updates)
        print(f"[Enriquecimento] Prefixo {prefix}: resultado por estado {dict(state_counts)}.", flush=True)
        retry_at = _minimum_retry_at(con, updates, has_state, now)
        target = Path(output_dir) / f"prefix={prefix}" / f"part={run_id}.parquet"
        _persist_state_checkpoint(
            con, updates, target, output_dir, prefix, run_id,
            more_due=more_due, retry_at=retry_at, complete=True,
        )
        con.close()
        print(f"[Enriquecimento] Prefixo {prefix}: {len(updates)} resultados preparados.", flush=True)
        return target


def _upload_state_files(api, dataset, prefixes, output_dir, run_id, advance_cursor_from=""):
    uploaded = 0
    for prefix in prefixes:
        target = Path(output_dir) / f"prefix={prefix}" / f"part={run_id}.parquet"
        if not target.is_file():
            print(f"[Enriquecimento] Estado local ausente para {prefix}; nada a publicar.", flush=True)
            continue
        api.upload_file(
            path_or_fileobj=str(target),
            path_in_repo=f"processing_state/prefix={prefix}/part={run_id}.parquet",
            repo_id=dataset, repo_type="dataset", commit_message=f"Update replay state for digest prefix {prefix}",
        )
        uploaded += 1
    print(f"[Enriquecimento] {uploaded} shards de estado publicados.", flush=True)
    if advance_cursor_from:
        if advance_cursor_from not in prefixes:
            raise ValueError("O prefixo do cursor não faz parte dos prefixos processados.")
        _advance_prefix_cursor(api, dataset, advance_cursor_from, output_dir, run_id)
    return uploaded


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", default=os.getenv("HF_DATASET", DATASET))
    parser.add_argument("--prefixes", default=os.getenv("HF_PREFIXES", "22"))
    parser.add_argument("--max-items", type=int, default=int(os.getenv("HF_MAX_ITEMS", "10000")))
    parser.add_argument("--pause", type=float, default=float(os.getenv("HF_REPLAY_PAUSE", "1.0")))
    parser.add_argument("--workers", type=int, default=int(os.getenv("HF_REPLAY_WORKERS", "1")),
                        help="Máximo de pedidos Arquivo.pt em simultâneo (1–16).")
    parser.add_argument("--requests-per-second", type=float,
                        default=float(os.getenv("HF_REPLAY_REQUESTS_PER_SECOND", "4.0")),
                        help="Limite global de início de pedidos por segundo (máximo 4).")
    parser.add_argument("--output-dir", type=Path, default=Path("progressive_state"))
    parser.add_argument("--run-id", default="", help="Identificador estável da execução e do shard publicado.")
    parser.add_argument("--select-next-prefix", action="store_true",
                        help="Imprimir o próximo prefixo automático indicado pelo cursor persistente.")
    parser.add_argument("--advance-cursor-from", default="",
                        help="Avançar o cursor após publicar o estado deste prefixo automático.")
    parser.add_argument("--news-db", type=Path, help="Opcional: índice factual local do runner.")
    parser.add_argument("--skip-state-upload", action="store_true",
                        help="Guardar shards localmente para publicar depois dos factos e embeddings.")
    parser.add_argument("--upload-state", action="store_true",
                        help="Publicar os shards já existentes em --output-dir e terminar.")
    parser.add_argument("--advance-cursor-only", action="store_true",
                        help="Avançar o cursor a partir do resumo final sem reenviar o shard.")
    args = parser.parse_args(argv)
    if (args.max_items < 1 or args.pause < 0 or args.workers < 1
            or args.workers > 16 or args.requests_per_second <= 0
            or args.requests_per_second > 4):
        parser.error("--max-items tem de ser positivo, --pause não negativo, --workers entre 1 e 16 e --requests-per-second maior que 0 e até 4.")
    try:
        from huggingface_hub import HfApi
        api = HfApi(token=_token())
    except Exception as exc:
        name = type(exc).__name__
        if "NotFound" in name or "Repository" in name or "HTTP" in name:
            print(f"[Enriquecimento] Dataset indisponível ({name}); a adiar sem falhar o workflow.", flush=True)
            return 0
        raise
    if args.select_next_prefix:
        try:
            print(_select_next_prefix(api, args.dataset), flush=True)
        except Exception as exc:
            parser.error(f"Não foi possível ler o cursor progressivo ({type(exc).__name__}: {exc}).")
        return 0
    try:
        run_id = _resolve_run_id(
            args.output_dir, args.run_id,
            upload_state=args.upload_state or args.advance_cursor_only,
        )
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    prefixes = _prefixes(args.prefixes)
    if args.advance_cursor_only:
        if not args.advance_cursor_from:
            parser.error("--advance-cursor-only exige --advance-cursor-from.")
        _advance_prefix_cursor(api, args.dataset, args.advance_cursor_from,
                               args.output_dir, run_id)
        return 0
    if args.upload_state:
        _upload_state_files(api, args.dataset, prefixes, args.output_dir, run_id,
                            advance_cursor_from=args.advance_cursor_from)
        return 0
    total = 0
    now = int(time.time())
    for prefix in prefixes:
        target = process_prefix(
            api, args.dataset, prefix, max_items=args.max_items, pause=args.pause,
            output_dir=args.output_dir, now=now, run_id=run_id, news_db=args.news_db,
            workers=args.workers, requests_per_second=args.requests_per_second,
        )
        if target:
            total += 1
    if not args.skip_state_upload:
        _upload_state_files(api, args.dataset, prefixes, args.output_dir, run_id,
                            advance_cursor_from=args.advance_cursor_from)
    print(f"[Enriquecimento] Total de shards gerados: {total}; restantes permanecem na fila.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
