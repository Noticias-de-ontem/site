"""Incremental discovery of articles captured outside their potential publication day.

An explicit date in the original URL is a retrieval hint only. The original
CDXJ files remain the catalogue for captures without hints. The additional
routes point back to the unmodified files and never establish publication.
"""
import argparse
import calendar
import gzip
import heapq
import json
import os
import re
import sqlite3
import struct
import zlib
from collections import defaultdict
from contextlib import closing
from datetime import date
from itertools import groupby
from pathlib import Path
from urllib.parse import urlsplit
from tempfile import NamedTemporaryFile

try:
    from orjson import loads
except ImportError:
    from json import loads

DATE_PATH = re.compile(r"/((?:19|20)\d{2})[-_/](\d{1,2})[-_/](\d{1,2})(?=[-_/.\s]|$)")
ROUTES = "archive_capture_routes.sqlite"


def date_hint(url):
    try:
        match = DATE_PATH.search(urlsplit(url).path)
        if match:
            return date(*map(int, match.groups())).isoformat()
    except (ValueError, TypeError):
        pass
    return ""


def scan(path):
    groups = defaultdict(bytearray)
    count = invalid = diverted = 0
    offset = 0
    with path.open("rb") as stream:
        for line in stream:
            start, offset = offset, offset + len(line)
            if not line.strip() or line.startswith(b"#"):
                continue
            count += 1
            try:
                payload = line if line.lstrip().startswith(b"{") else line.split(None, 2)[2]
                row = loads(payload)
                url = row.get("url") or row.get("originalURL") or row.get("original")
                if not isinstance(url, str) or not url:
                    raise ValueError("missing URL")
                # Most archival records do not contain a full date in the path.
                if "/20" not in url and "/19" not in url:
                    continue
                hint = date_hint(url)
                if hint and hint[5:] != path.stem:
                    groups[hint[5:]].extend(struct.pack("<Q", start))
                    diverted += 1
            except (ValueError, IndexError, AttributeError, TypeError):
                invalid += 1
    return count, invalid, diverted, groups


def build(root):
    root = Path(root)
    files = sorted(root.glob("[0-9][0-9][0-9][0-9]/??-??.cdxj"))
    if not files:
        raise FileNotFoundError(f"Sem índices diários em {root}")
    with closing(sqlite3.connect(root / ROUTES, timeout=30)) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS files (
                path TEXT PRIMARY KEY, size INTEGER, mtime INTEGER,
                total INTEGER, invalid INTEGER, routed INTEGER
            );
            CREATE TABLE IF NOT EXISTS routes (
                path TEXT, day TEXT, offsets BLOB, PRIMARY KEY(path,day)
            ) WITHOUT ROWID;
            CREATE INDEX IF NOT EXISTS day_idx ON routes(day);
        """)
        db.execute("PRAGMA synchronous=NORMAL")
        for i, path in enumerate(files, 1):
            rel = path.relative_to(root).as_posix()
            stat = path.stat()
            stamp = (stat.st_size, stat.st_mtime_ns)
            if db.execute("SELECT size,mtime FROM files WHERE path=?", (rel,)).fetchone() == stamp:
                continue
            total, invalid, routed, groups = scan(path)
            after = path.stat()
            if stamp != (after.st_size, after.st_mtime_ns):
                raise RuntimeError(f"Ficheiro alterado durante a leitura: {rel}")
            with db:
                db.execute("DELETE FROM routes WHERE path=?", (rel,))
                db.executemany("INSERT INTO routes VALUES (?,?,?)", (
                    (rel, day, zlib.compress(data, 1)) for day, data in groups.items()
                ))
                db.execute("INSERT OR REPLACE INTO files VALUES (?,?,?,?,?,?)",
                           (rel, *stamp, total, invalid, routed))
            if i % 250 == 0:
                print(f"[CDXJ] {i}/{len(files)} · {rel}", flush=True)
        existing = {p.relative_to(root).as_posix() for p in files}
        with db:
            for (rel,) in db.execute("SELECT path FROM files").fetchall():
                if rel not in existing:
                    db.execute("DELETE FROM routes WHERE path=?", (rel,))
                    db.execute("DELETE FROM files WHERE path=?", (rel,))
        print("Ficheiros, registos, inválidos, pistas de outro dia:",
              db.execute("SELECT count(*),sum(total),sum(invalid),sum(routed) FROM files").fetchone())


def export_indexed(root):
    """Portable hints from all verified pages, including URLs with no date."""
    from archive_news_index import ArchiveNewsIndex
    root = Path(root)
    db = root / "archive_news_metadata.sqlite"
    if not db.is_file():
        raise FileNotFoundError(db)
    index = ArchiveNewsIndex(db)
    destination = root / "publication_routes" / "indexed.gz"
    destination.parent.mkdir(exist_ok=True)
    with NamedTemporaryFile(dir=destination.parent, delete=False) as handle:
        temp = Path(handle.name)
    try:
        count = 0
        with gzip.open(temp, "wt", encoding="utf-8") as stream:
            for month in range(1, 13):
                for day in range(1, calendar.monthrange(2000, month)[1] + 1):
                    for item in index.for_day(month, day):
                        pointer = dict(url=item["url"], timestamp=item["archive_capture_at"],
                                       route_day=f"{month:02d}-{day:02d}")
                        stream.write(json.dumps(pointer, ensure_ascii=False) + "\n")
                        count += 1
        os.replace(temp, destination)
    finally:
        temp.unlink(missing_ok=True)
    print(f"{destination}: {count} referências a páginas datadas.")
    return destination


def indexed_captures(root, month, day):
    path = Path(root) / "publication_routes" / "indexed.gz"
    if path.is_file():
        with gzip.open(path, "rb") as stream:
            for line in stream:
                row = loads(line)
                if row.get("route_day") == f"{month:02d}-{day:02d}":
                    yield row


def other_captures(root, month, day):
    root = Path(root)
    db_path = root / ROUTES
    wanted = f"{month:02d}-{day:02d}"
    if not db_path.is_file():
        # Runners with only one day's files use portable pointers. These
        # records still need the same HTML publication check as local CDXJ.
        portable = root / "publication_routes" / f"{wanted}.jsonl.gz"
        if portable.is_file():
            with gzip.open(portable, "rb") as stream:
                for line in stream:
                    row = loads(line)
                    if row.get("route_day") == wanted:
                        yield row
        return
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)) as db:
        rows = db.execute("""SELECT path,size,mtime,offsets FROM routes JOIN files USING(path)
                             WHERE day=? ORDER BY path""", (wanted,))
        for rel, size, mtime, offsets in rows:
            if not re.fullmatch(r"\d{4}/\d{2}-\d{2}\.cdxj", rel):
                continue
            path = root / rel
            if not path.is_file():
                continue
            stat = path.stat()
            if (size, mtime) != (stat.st_size, stat.st_mtime_ns):
                continue
            with path.open("rb") as stream:
                for (offset,) in struct.iter_unpack("<Q", zlib.decompress(offsets)):
                    stream.seek(offset)
                    line = stream.readline()
                    if line.lstrip().startswith(b"{"):
                        row = loads(line)
                    else:
                        _, stamp, data = line.split(None, 2)
                        row = loads(data)
                        row.setdefault("timestamp", stamp.decode("ascii"))
                    yield row


def export_day(root, month, day):
    """Pack replay pointers only. Reusable on a runner without the full archive."""
    from archive_news_index import ArchiveNewsIndex
    root = Path(root)
    if not (root / ROUTES).is_file():
        raise FileNotFoundError("Execute a leitura dos índices CDXJ antes de exportar.")
    wanted = date(2000, month, day).strftime("%m-%d")
    destination = root / "publication_routes" / f"{wanted}.jsonl.gz"
    destination.parent.mkdir(exist_ok=True)
    db = root / "archive_news_metadata.sqlite"
    known = ArchiveNewsIndex(db).for_day(month, day) if db.is_file() else ()
    seen = set()

    def pointers():
        for item in known:
            yield dict(url=item["url"], timestamp=item["archive_capture_at"])
        for item in other_captures(root, month, day):
            yield dict(url=item.get("url") or item.get("originalURL") or item.get("original"),
                       timestamp=item.get("timestamp") or item.get("tstamp"),
                       digest=item.get("digest") or "", mime=item.get("mime") or "",
                       status=item.get("status") or "")

    with NamedTemporaryFile(dir=destination.parent, delete=False) as tmp:
        temp = Path(tmp.name)
    try:
        with gzip.open(temp, "wt", encoding="utf-8", compresslevel=5) as stream:
            for record in pointers():
                pair = record["url"], record["timestamp"]
                if not all(pair) or pair in seen:
                    continue
                seen.add(pair)
                stream.write(json.dumps(dict(record, route_day=wanted), ensure_ascii=False) + "\n")
        os.replace(temp, destination)
    finally:
        temp.unlink(missing_ok=True)
    print(f"{destination}: {len(seen)} referências, sem textos nem classificações.")
    return destination


def export_all(root):
    """Export portable lookup pointers for every calendar day, including leap day."""
    root = Path(root)
    days = [(month, day) for month in range(1, 13)
            for day in range(1, calendar.monthrange(2000, month)[1] + 1)]
    route_dir = root / "publication_routes"
    route_dir.mkdir(exist_ok=True)
    destinations = {f"{month:02d}-{day:02d}": route_dir / f"{month:02d}-{day:02d}.jsonl.gz"
                    for month, day in days}
    pending = list(destinations)
    routes_db = root / ROUTES
    if not routes_db.is_file():
        return [export_day(root, month, day) for month, day in days]

    # Refresh all days in one pass through the route table and source
    # files. Running export_day 366 times reopens every CDXJ shard for each
    # calendar day, which turns a modest sidecar build into millions of opens.
    temporary, writers, counts, known_pairs = {}, {}, {}, {}
    for wanted in pending:
        with NamedTemporaryFile(dir=route_dir, delete=False) as tmp:
            temporary[wanted] = Path(tmp.name)
        writers[wanted] = gzip.open(temporary[wanted], "wt", encoding="utf-8", compresslevel=5)
        counts[wanted] = 0
        known_pairs[wanted] = set()

    success = False
    try:
        from archive_news_index import ArchiveNewsIndex

        article_db = root / "archive_news_metadata.sqlite"
        if article_db.is_file():
            index = ArchiveNewsIndex(article_db)
            for wanted in pending:
                month, day = map(int, wanted.split("-"))
                writer = writers[wanted]
                for item in index.for_day(month, day):
                    pair = item.get("url"), item.get("archive_capture_at")
                    if not all(pair) or pair in known_pairs[wanted]:
                        continue
                    known_pairs[wanted].add(pair)
                    writer.write(json.dumps(dict(url=pair[0], timestamp=pair[1], route_day=wanted),
                                             ensure_ascii=False) + "\n")
                    counts[wanted] += 1

        db_uri = routes_db.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(db_uri, uri=True, timeout=30)) as db:
            rows = db.execute("""SELECT path,size,mtime,day,offsets FROM routes JOIN files USING(path)
                                 ORDER BY path,day""")
            groups = groupby(rows, key=lambda row: row[0])
            total_files = 0
            for rel, file_rows in groups:
                route_groups = [(day, zlib.decompress(offsets), size, mtime)
                                for _, size, mtime, day, offsets in file_rows if day in writers]
                if not route_groups or not re.fullmatch(r"\d{4}/\d{2}-\d{2}\.cdxj", rel):
                    continue
                source = root / rel
                size, mtime = route_groups[0][2], route_groups[0][3]
                stat = source.stat()
                if (size, mtime) != (stat.st_size, stat.st_mtime_ns):
                    raise RuntimeError(f"Índice desatualizado antes da exportação: {rel}")

                streams = []
                for route_day, offsets, _, _ in route_groups:
                    def iter_offsets(blob=offsets, day=route_day):
                        for (offset,) in struct.iter_unpack("<Q", blob):
                            yield offset, day
                    streams.append(iter_offsets())

                seen_in_file = set()
                with source.open("rb") as stream:
                    for offset, route_day in heapq.merge(*streams):
                        stream.seek(offset)
                        line = stream.readline()
                        try:
                            if line.lstrip().startswith(b"{"):
                                record = loads(line)
                            else:
                                _, stamp, payload = line.split(None, 2)
                                record = loads(payload)
                                record.setdefault("timestamp", stamp.decode("ascii"))
                        except (ValueError, IndexError, AttributeError, TypeError):
                            continue
                        url = record.get("url") or record.get("originalURL") or record.get("original")
                        stamp = record.get("timestamp") or record.get("tstamp")
                        pair = (url, stamp)
                        unique_key = (route_day, url, stamp)
                        if not all(pair) or unique_key in seen_in_file or pair in known_pairs[route_day]:
                            continue
                        seen_in_file.add(unique_key)
                        pointer = dict(url=url, timestamp=stamp, route_day=route_day)
                        for key in ("digest", "mime", "status"):
                            if record.get(key):
                                pointer[key] = record[key]
                        writers[route_day].write(json.dumps(pointer, ensure_ascii=False) + "\n")
                        counts[route_day] += 1
                after = source.stat()
                if (size, mtime) != (after.st_size, after.st_mtime_ns):
                    raise RuntimeError(f"Ficheiro alterado durante a exportação: {rel}")
                total_files += 1
                if total_files % 500 == 0:
                    print(f"[Sidecars] {total_files} ficheiros CDXJ processados; "
                          f"{sum(counts.values())} referências exportadas.", flush=True)
        success = True
    finally:
        close_error = None
        for writer in writers.values():
            try:
                writer.close()
            except Exception as exc:
                close_error = close_error or exc
        if success and close_error is None:
            for wanted in pending:
                os.replace(temporary[wanted], destinations[wanted])
            print(f"[Rotas] {len(pending)} dias, {sum(counts.values())} referências.")
        else:
            for temp in temporary.values():
                temp.unlink(missing_ok=True)
            if close_error:
                raise close_error
    return [destinations[f"{month:02d}-{day:02d}"] for month, day in days]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--export-day", help="Exportar apenas os apontadores de MM-DD, sem analisar de novo os CDXJ.")
    parser.add_argument("--export-all", action="store_true", help="Exportar todos os apontadores MM-DD, incluindo 02-29.")
    parser.add_argument("--export-indexed", action="store_true", help="Exportar apontadores do índice de publicação.")
    args = parser.parse_args()
    if args.export_day:
        month, day = map(int, args.export_day.split("-"))
        export_day(args.root, month, day)
    elif args.export_indexed:
        export_indexed(args.root)
    elif args.export_all:
        export_all(args.root)
    else:
        build(args.root)
