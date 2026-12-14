"""Progressively replay digest representatives from the public capture index.

The capture index is deliberately kept separate from this queue.  Every CDXJ
capture remains in ``captures``; this command only records the outcome of
replaying one representative digest.  A run handles one or more digest
prefixes and a bounded number of due rows, then uploads the corresponding
``processing_state`` shard back to the same public dataset.
"""

from __future__ import annotations

import argparse
import os
import re
import tempfile
import time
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
PREFIX_RE = re.compile(r"^[0-9a-f]{2}$")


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
    values = [part.strip().lower() for part in str(value or "").split(",") if part.strip()]
    if not values:
        raise ValueError("Indica pelo menos um prefixo hexadecimal (por exemplo, 00 ou 00,01).")
    if any(not PREFIX_RE.fullmatch(part) for part in values):
        raise ValueError("Os prefixos têm de ter exatamente dois caracteres hexadecimais.")
    return list(dict.fromkeys(values))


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
            return (), None
        raise
    reps = tuple(sorted(
        item for item in files
        if item.startswith(f"digest_representatives/prefix={prefix}/")
        and item.endswith(".parquet")
    ))
    state = next((item for item in files if item == f"processing_state/prefix={prefix}.parquet"), None)
    return reps, state


def _download(api, dataset, filename, directory):
    from huggingface_hub import hf_hub_download

    return Path(hf_hub_download(
        repo_id=dataset, repo_type="dataset", filename=filename,
        token=api.token, local_dir=str(directory),
    ))


def _now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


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


def _existing_state(con, state_path):
    if not state_path:
        return None
    # The state is queried in DuckDB rather than loaded into Python, so a
    # prefix may grow without making the runner's memory grow with it.
    return _quote(state_path)


def _select_due(con, rep_paths, state_path, limit, now):
    reps = ", ".join(_quote(path) for path in rep_paths)
    source = f"read_parquet([{reps}])"
    state_join = ""
    where = ""
    if state_path:
        state_join = f"LEFT JOIN read_parquet({_quote(state_path)}) AS s ON s.digest=r.digest"
        where = f"WHERE s.digest IS NULL OR (s.state NOT IN ('validated','retrieved','conflict','no_article','non_news') AND s.retry_at <= {int(now)})"
    else:
        where = "WHERE TRUE"
    return con.execute(f"""
        SELECT r.digest, r.source_file, r.byte_offset, r.captured_at, r.url, r.mime
        FROM {source} AS r
        {state_join}
        {where}
        ORDER BY r.digest
        LIMIT {int(limit)}
    """).fetchall()


def _merge_state(con, state_path, output_path, updates):
    schema = ", ".join(f"{name} {kind}" for name, kind in STATE_TYPES)
    marks = ",".join("?" for _ in STATE_COLUMNS)
    con.execute(f"CREATE OR REPLACE TEMP TABLE updates ({schema})")
    for start in range(0, len(updates), 500):
        con.executemany(
            f"INSERT INTO updates VALUES ({marks})",
            updates[start:start + 500],
        )
    if state_path:
        old = f"SELECT {', '.join(STATE_COLUMNS)} FROM read_parquet({_quote(state_path)})"
    else:
        old = "SELECT " + ", ".join(
            f"CAST(NULL AS {kind}) AS {name}" for name, kind in STATE_TYPES
        ) + " WHERE FALSE"
    output_parent = Path(output_path).parent
    output_parent.mkdir(parents=True, exist_ok=True)
    con.execute(f"""
        COPY (
            SELECT {', '.join(STATE_COLUMNS)} FROM (
                SELECT {', '.join(STATE_COLUMNS)},
                       row_number() OVER (PARTITION BY digest ORDER BY updated_at DESC) AS rn
                FROM ({old} UNION ALL SELECT {', '.join(STATE_COLUMNS)} FROM updates)
            ) WHERE rn=1
        ) TO {_quote(output_path)} (FORMAT PARQUET, COMPRESSION ZSTD)
    """)


def process_prefix(api, dataset, prefix, *, max_items, pause, output_dir, now, news_db=None):
    import duckdb

    reps, remote_state = _remote_files(api, dataset, prefix)
    if not reps:
        print(f"[Enriquecimento] Prefixo {prefix}: nenhuma partição encontrada; a adiar.", flush=True)
        return 0
    with tempfile.TemporaryDirectory(prefix=f"archive-enrich-{prefix}-") as temp:
        temp_dir = Path(temp)
        rep_paths = [_download(api, dataset, name, temp_dir) for name in reps]
        state_path = _download(api, dataset, remote_state, temp_dir) if remote_state else None
        con = duckdb.connect(":memory:")
        con.execute("SET memory_limit='128MB'")
        con.execute("SET threads=1")
        rows = _select_due(con, rep_paths, state_path, max_items, now)
        if not rows:
            print(f"[Enriquecimento] Prefixo {prefix}: nenhum digest pendente neste momento.", flush=True)
            con.close()
            return 0
        try:
            from publisher import fetch_archive_page
        except Exception as exc:
            con.close()
            raise RuntimeError(f"Não foi possível carregar o recuperador Arquivo.pt: {exc}") from exc
        from archive_news_index import ArchiveNewsIndex

        news_index = ArchiveNewsIndex(news_db) if news_db else None
        updates = []
        for number, (digest, source_file, byte_offset, captured_at, url, mime) in enumerate(rows, 1):
            if number > 1 and pause:
                time.sleep(pause)
            item = {"digest": digest, "source_file": source_file, "byte_offset": byte_offset,
                    "captured_at": captured_at, "timestamp": captured_at, "url": url, "mime": mime,
                    "domain": urlsplit(url).hostname or ""}
            previous_attempts = 0
            if state_path:
                previous_attempts = int(con.execute(
                    f"SELECT coalesce(attempts,0) FROM read_parquet({_quote(state_path)}) WHERE digest=? LIMIT 1",
                    [digest]).fetchone()[0] or 0)
            attempts = previous_attempts + 1
            try:
                page, status = fetch_archive_page(item)
            except Exception as exc:
                page, status = None, type(exc).__name__
            if page:
                article_key = ""
                if news_index:
                    try:
                        article_key = news_index.key_for(page["url"], page["archive_capture_at"])
                        news_index.put_many([page])
                    except Exception as exc:
                        # The replay result is still useful even if optional
                        # local fact persistence is unavailable.
                        print(f"[Enriquecimento] Digest {digest[:12]}: falha a guardar factos ({type(exc).__name__}).", flush=True)
                article_key = str(article_key or "")
                page_state = {
                    "metadata_available": "validated",
                    "conflict": "conflict",
                }.get(str(page.get("source_date_status") or ""), "retrieved")
                updates.append(_state_row(
                    item, page_state, attempts, 0, article_key=article_key,
                    source_published_at=page.get("source_published_at", ""),
                    title=page.get("title", ""), summary=page.get("summary", ""),
                ))
            else:
                retry_at = _retry_after(status, attempts)
                terminal = "no_article" if status == "no_article" else "unavailable"
                updates.append(_state_row(item, terminal, attempts, retry_at, error=status))
            if number % 25 == 0:
                print(f"[Enriquecimento] Prefixo {prefix}: {number}/{len(rows)}", flush=True)
        out_path = temp_dir / "state.parquet"
        _merge_state(con, state_path, out_path, updates)
        con.close()
        target = Path(output_dir) / f"prefix={prefix}.parquet"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(out_path.read_bytes())
        print(f"[Enriquecimento] Prefixo {prefix}: {len(updates)} resultados preparados.", flush=True)
        return target


def _upload_state_files(api, dataset, prefixes, output_dir):
    uploaded = 0
    for prefix in prefixes:
        target = Path(output_dir) / f"prefix={prefix}.parquet"
        if not target.is_file():
            print(f"[Enriquecimento] Estado local ausente para {prefix}; nada a publicar.", flush=True)
            continue
        api.upload_file(
            path_or_fileobj=str(target), path_in_repo=f"processing_state/prefix={prefix}.parquet",
            repo_id=dataset, repo_type="dataset", commit_message=f"Update replay state for digest prefix {prefix}",
        )
        uploaded += 1
    print(f"[Enriquecimento] {uploaded} shards de estado publicados.", flush=True)
    return uploaded


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", default=os.getenv("HF_DATASET", DATASET))
    parser.add_argument("--prefixes", default=os.getenv("HF_PREFIXES", "00"))
    parser.add_argument("--max-items", type=int, default=int(os.getenv("HF_MAX_ITEMS", "5000")))
    parser.add_argument("--pause", type=float, default=float(os.getenv("HF_REPLAY_PAUSE", "1.0")))
    parser.add_argument("--output-dir", type=Path, default=Path("progressive_state"))
    parser.add_argument("--news-db", type=Path, help="Opcional: índice factual local do runner.")
    parser.add_argument("--skip-state-upload", action="store_true",
                        help="Guardar shards localmente para publicar depois dos factos e embeddings.")
    parser.add_argument("--upload-state", action="store_true",
                        help="Publicar os shards já existentes em --output-dir e terminar.")
    args = parser.parse_args(argv)
    if args.max_items < 1 or args.pause < 0:
        parser.error("--max-items tem de ser positivo e --pause não pode ser negativo.")
    prefixes = _prefixes(args.prefixes)
    try:
        from huggingface_hub import HfApi
        api = HfApi(token=_token())
    except Exception as exc:
        name = type(exc).__name__
        if "NotFound" in name or "Repository" in name or "HTTP" in name:
            print(f"[Enriquecimento] Dataset indisponível ({name}); a adiar sem falhar o workflow.", flush=True)
            return 0
        raise
    if args.upload_state:
        _upload_state_files(api, args.dataset, prefixes, args.output_dir)
        return 0
    total = 0
    now = int(time.time())
    for prefix in prefixes:
        target = process_prefix(
            api, args.dataset, prefix, max_items=args.max_items, pause=args.pause,
            output_dir=args.output_dir, now=now, news_db=args.news_db,
        )
        if target:
            total += 1
    if not args.skip_state_upload:
        _upload_state_files(api, args.dataset, prefixes, args.output_dir)
    print(f"[Enriquecimento] Total de shards gerados: {total}; restantes permanecem na fila.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
