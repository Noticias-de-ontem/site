"""Build a resumable global capture-state and digest index from local CDXJ files.

Every non-header capture remains represented by its original source file and byte
offset. CDXJ data itself is never modified. The first occurrence of a content
digest becomes its retrieval representative; later captures remain searchable as
duplicates in the capture table.
"""

import argparse
from contextlib import closing
from pathlib import Path
import re
import sqlite3

INDEX_NAME = "archive_capture_state.sqlite"
SCHEMA_VERSION = 1
URL_RE = re.compile(rb'"(?:url|originalURL|original|url_original)"\s*:\s*"([^"\\]+)"')
DIGEST_RE = re.compile(rb'"digest"\s*:\s*"([^"\\]*)"')
MIME_RE = re.compile(rb'"mime(?:-detected)?"\s*:\s*"([^"\\]*)"')
TIMESTAMP_RE = re.compile(rb"\b((?:19|20)\d{12})\b")
BATCH_SIZE = 20000
SQLITE_CACHE_KIB = 524288


def _decode(value):
    return value.decode("utf-8", "replace") if value else ""


def _parse(line):
    if not line.strip() or line.startswith(b"#"):
        return None
    payload = line
    prefix_url = b""
    timestamp = b""
    if not line.lstrip().startswith(b"{"):
        parts = line.split(None, 2)
        if len(parts) == 3:
            prefix_url, timestamp, payload = parts
    url_match = URL_RE.search(payload)
    url = url_match.group(1) if url_match else prefix_url
    if not TIMESTAMP_RE.fullmatch(timestamp):
        match = TIMESTAMP_RE.search(line)
        timestamp = match.group(1) if match else b""
    digest_match = DIGEST_RE.search(payload)
    digest = digest_match.group(1) if digest_match else b""
    if digest in (b"", b"-"):
        digest = b""
    mime_match = MIME_RE.search(payload)
    mime = mime_match.group(1) if mime_match else b""
    if not url:
        state = "invalid"
    elif not digest:
        state = "identified"
    else:
        state = "digest_pending"
    return _decode(url), _decode(timestamp), _decode(digest), _decode(mime), state


def _database(root):
    path = Path(root) / INDEX_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_dir = path.parent / ".archive_sqlite_temp"
    temp_dir.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=60)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")
    db.execute(f"PRAGMA cache_size=-{SQLITE_CACHE_KIB}")
    # Large one-time indexes must spill to the archive volume instead of
    # consuming RAM or filling the system drive's temporary directory.
    db.execute("PRAGMA temp_store=FILE")
    escaped_temp_dir = str(temp_dir).replace("'", "''")
    db.execute(f"PRAGMA temp_store_directory='{escaped_temp_dir}'")
    db.executescript("""
        CREATE TEMP TABLE IF NOT EXISTS batch_captures (
            source_file TEXT NOT NULL, byte_offset INTEGER NOT NULL,
            captured_at TEXT NOT NULL, url TEXT NOT NULL, digest TEXT NOT NULL,
            mime TEXT NOT NULL, base_state TEXT NOT NULL, line_size INTEGER NOT NULL,
            PRIMARY KEY(source_file,byte_offset)
        ) WITHOUT ROWID;
        CREATE TEMP TABLE IF NOT EXISTS batch_digests (
            digest TEXT PRIMARY KEY, source_file TEXT NOT NULL, byte_offset INTEGER NOT NULL,
            captured_at TEXT NOT NULL, url TEXT NOT NULL, mime TEXT NOT NULL
        ) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS source_files (
            path TEXT PRIMARY KEY, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL,
            next_offset INTEGER NOT NULL DEFAULT 0, records INTEGER NOT NULL DEFAULT 0,
            digests INTEGER NOT NULL DEFAULT 0, duplicates INTEGER NOT NULL DEFAULT 0,
            invalid INTEGER NOT NULL DEFAULT 0, complete INTEGER NOT NULL DEFAULT 0
        ) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS digest_representatives (
            digest TEXT PRIMARY KEY, source_file TEXT NOT NULL, byte_offset INTEGER NOT NULL,
            captured_at TEXT NOT NULL, url TEXT NOT NULL, mime TEXT NOT NULL
        ) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS captures (
            source_file TEXT NOT NULL, byte_offset INTEGER NOT NULL,
            captured_at TEXT NOT NULL, url TEXT NOT NULL, digest TEXT NOT NULL,
            mime TEXT NOT NULL, processing_state TEXT NOT NULL,
            PRIMARY KEY(source_file,byte_offset)
        ) WITHOUT ROWID;
        PRAGMA user_version=1;
    """)
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version != SCHEMA_VERSION:
        db.close()
        raise RuntimeError(f"Versão do índice de capturas incompatível: {version}")
    return path, db


def _flush(db, relative, state):
    if not state:
        return
    with db:
        db.executemany("INSERT INTO batch_captures VALUES (?,?,?,?,?,?,?,?)", state)
        digest_rows = sorted(
            ((row[4], row[0], row[1], row[2], row[3], row[5])
             for row in state if row[4] and row[3]),
            key=lambda row: row[0],
        )
        db.executemany("INSERT OR IGNORE INTO batch_digests VALUES (?,?,?,?,?,?)", digest_rows)
        db.execute("""INSERT OR IGNORE INTO digest_representatives
            (digest,source_file,byte_offset,captured_at,url,mime)
            SELECT digest,source_file,byte_offset,captured_at,url,mime
            FROM batch_digests ORDER BY digest""")
        db.execute("""INSERT OR IGNORE INTO captures
            (source_file,byte_offset,captured_at,url,digest,mime,processing_state)
            SELECT c.source_file,c.byte_offset,c.captured_at,c.url,c.digest,c.mime,
              CASE WHEN c.url='' THEN 'invalid'
                   WHEN c.digest='' THEN 'identified'
                   WHEN r.source_file=c.source_file AND r.byte_offset=c.byte_offset THEN 'identified'
                   ELSE 'duplicate' END
            FROM batch_captures c LEFT JOIN digest_representatives r ON r.digest=c.digest""")
        records, digests, duplicates, invalid = db.execute("""SELECT count(*),sum(digest<>''),
            sum(processing_state='duplicate'),sum(processing_state='invalid')
            FROM captures WHERE source_file=? AND byte_offset BETWEEN ? AND ?""",
            (relative, state[0][1], state[-1][1])).fetchone()
        db.execute("""UPDATE source_files SET next_offset=?,records=records+?,digests=digests+?,
            duplicates=duplicates+?,invalid=invalid+? WHERE path=?""",
                   (state[-1][1] + state[-1][7], records, digests, duplicates, invalid, relative))
        db.execute("DELETE FROM batch_captures")
        db.execute("DELETE FROM batch_digests")


def _scan_file(db, root, path):
    stat = path.stat()
    relative = path.relative_to(root).as_posix()
    saved = db.execute("""SELECT size,mtime_ns,next_offset,complete FROM source_files WHERE path=?""",
                       (relative,)).fetchone()
    if saved and (saved[0], saved[1]) != (stat.st_size, stat.st_mtime_ns):
        if saved[3]:
            raise RuntimeError(f"CDXJ alterado desde o inventário: {relative}. Usa --rebuild para reconstruir.")
        raise RuntimeError(f"CDXJ alterado durante uma execução interrompida: {relative}. Usa --rebuild.")
    if saved and saved[3]:
        return 0
    start = saved[2] if saved else 0
    with db:
        db.execute("INSERT OR IGNORE INTO source_files(path,size,mtime_ns,next_offset) VALUES (?,?,?,?)",
                   (relative, stat.st_size, stat.st_mtime_ns, start))
    print(f"[Digest] {relative} a partir de {start} bytes.", flush=True)
    pending = []
    offset = 0
    with path.open("rb", buffering=1024 * 1024) as stream:
        if start:
            stream.seek(start)
            offset = start
        while line := stream.readline():
            row_offset = offset
            offset += len(line)
            parsed = _parse(line)
            if parsed is None:
                continue
            url, timestamp, digest, mime, state = parsed
            pending.append((relative, row_offset, timestamp, url, digest, mime, state, len(line)))
            if len(pending) >= BATCH_SIZE:
                _flush(db, relative, pending)
                pending.clear()
        if pending:
            _flush(db, relative, pending)
            pending.clear()
        if offset != stat.st_size:
            raise RuntimeError(f"Tamanho alterado durante a leitura: {relative}")
    after = path.stat()
    if (after.st_size, after.st_mtime_ns) != (stat.st_size, stat.st_mtime_ns):
        raise RuntimeError(f"CDXJ alterado durante a leitura: {relative}")
    with db:
        db.execute("UPDATE source_files SET next_offset=?,complete=1 WHERE path=?", (offset, relative))
    return 1


def build(root, *, max_files=None, rebuild=False):
    root = Path(root).resolve()
    if not root.is_dir():
        raise FileNotFoundError(root)
    database = root / INDEX_NAME
    if rebuild and database.exists():
        with closing(sqlite3.connect(database, timeout=60)) as old:
            old.execute("DROP TABLE IF EXISTS captures")
            old.execute("DROP TABLE IF EXISTS digest_representatives")
            old.execute("DROP TABLE IF EXISTS source_files")
            old.execute("PRAGMA user_version=0")
            old.commit()
    database_path, db = _database(root)
    all_files = sorted(path for path in root.rglob("*.cdxj") if path.is_file())
    if not all_files:
        db.close()
        raise FileNotFoundError(f"Sem ficheiros CDXJ em {root}")
    files = []
    for path in all_files:
        relative = path.relative_to(root).as_posix()
        saved = db.execute("SELECT size,mtime_ns,complete FROM source_files WHERE path=?", (relative,)).fetchone()
        current = path.stat()
        if saved and (saved[0], saved[1]) != (current.st_size, current.st_mtime_ns) and saved[2]:
            db.close()
            raise RuntimeError(f"CDXJ alterado desde o inventário: {relative}. Usa --rebuild para reconstruir.")
        if not saved or not saved[2]:
            files.append(path)
    if max_files:
        files = files[:max(1, int(max_files))]
    if not files:
        try:
            completed_count = db.execute(
                "SELECT count(*) FROM source_files WHERE complete=1"
            ).fetchone()[0]
            if completed_count == len(all_files):
                db.execute(
                    "CREATE INDEX IF NOT EXISTS capture_digest "
                    "ON captures(digest) WHERE digest<>''"
                )
        finally:
            db.execute("PRAGMA wal_checkpoint(PASSIVE)")
            db.close()
        print("[Digest] Todos os ficheiros CDXJ já têm estado global atualizado.", flush=True)
        return database_path
    completed = 0
    try:
        for number, path in enumerate(files, 1):
            completed += _scan_file(db, root, path)
            if number % 25 == 0:
                totals = db.execute("SELECT count(*),sum(records),sum(digests),sum(duplicates) FROM source_files WHERE complete=1").fetchone()
                print(f"[Digest] {number}/{len(files)} ficheiros nesta passagem; total acumulado={totals[1] or 0} capturas, "
                      f"{totals[2] or 0} com digest, {totals[3] or 0} repetidas.", flush=True)
        completed_count = db.execute("SELECT count(*) FROM source_files WHERE complete=1").fetchone()[0]
        if completed_count == len(all_files):
            db.execute("CREATE INDEX IF NOT EXISTS capture_digest ON captures(digest) WHERE digest<>''")
    finally:
        db.execute("PRAGMA wal_checkpoint(PASSIVE)")
        db.close()
    with closing(sqlite3.connect(database_path, timeout=60)) as result:
        summary = result.execute("""SELECT count(*),sum(records),sum(digests),sum(duplicates),sum(invalid)
            FROM source_files WHERE complete=1""").fetchone()
        unique = result.execute("SELECT count(*) FROM digest_representatives").fetchone()[0]
        captures = result.execute("SELECT processing_state,count(*) FROM captures GROUP BY processing_state").fetchall()
    print(f"[Digest] Concluídos nesta passagem: {completed}/{len(files)} ficheiros.", flush=True)
    print(f"[Digest] Estado: {summary[0]} ficheiros, {summary[1]} capturas, {unique} digests únicos.", flush=True)
    print(f"[Digest] Capturas por estado: {dict(captures)}", flush=True)
    return database_path


def representative(root, digest):
    database = Path(root) / INDEX_NAME
    with closing(sqlite3.connect(database)) as db:
        row = db.execute("""SELECT source_file,byte_offset,captured_at,url,mime
            FROM digest_representatives WHERE digest=?""", (digest,)).fetchone()
    if not row:
        return None
    return dict(zip(("source_file", "byte_offset", "captured_at", "url", "mime"), row))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(r"D:\arquivo_cdxj"))
    parser.add_argument("--max-files", type=int, help="Limitar ficheiros desta passagem. O checkpoint permite continuar.")
    parser.add_argument("--rebuild", action="store_true", help="Recriar apenas o índice derivado, preservando todos os CDXJ.")
    parser.add_argument("--lookup-digest", help="Consultar a captura representativa de um digest.")
    args = parser.parse_args()
    if args.lookup_digest:
        print(representative(args.root, args.lookup_digest))
    else:
        build(args.root, max_files=args.max_files, rebuild=args.rebuild)


if __name__ == "__main__":
    main()
