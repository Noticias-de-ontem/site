"""Classify every CDXJ position offline. Retrieval hints are not publication evidence."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from functools import lru_cache
import json
from pathlib import Path
import re
import sqlite3
import struct
import zlib

from archive_routes import loads
from build_arquivo_cdxj_index import NEWS_DOMAINS, NEWS_DOMAIN_HOST_ALIASES


INVENTORY = "archive_inventory.sqlite"
VERSION = 1
GROUPS = ("article_path", "other_path", "repeat_url", "other_host", "invalid")
_HOST = re.compile(r"^https?://([^/?#]+)", re.I)
_DATE = re.compile(r"/(?:19|20)\d\d[-_/]\d\d?[-_/]\d\d?(?:[-_/.]|$)")
_ARTICLE = re.compile(r"/(?:noticias?|artigo|article|story|shownews)[/.?_-]|(?:[\w%]+[-_]){4}", re.I)
_DOMAINS = frozenset(NEWS_DOMAINS)
_ALIASES = {alias: domain for domain, aliases in NEWS_DOMAIN_HOST_ALIASES.items() for alias in aliases}


@lru_cache(maxsize=16384)
def source_host(authority):
    if "@" in authority:
        return ""
    host = authority.split(":", 1)[0].lower().rstrip(".")
    if host in _ALIASES:
        return _ALIASES[host]
    while "." in host:
        if host in _DOMAINS:
            return host
        host = host.partition(".")[2]
    return ""


def inspect_file(path):
    """Partition positions, including repeated URLs and malformed input, without removing any."""
    stat = path.stat()
    groups = {name: bytearray() for name in GROUPS}
    counts = Counter(records=0)
    seen_urls, seen_digests = set(), set()
    offset = 0
    with path.open("rb", buffering=1024 * 1024) as source:
        for line in source:
            pos, offset = offset, offset + len(line)
            if not line.strip() or line.startswith(b"#"):
                continue
            counts["records"] += 1
            try:
                row = loads(line if line.lstrip().startswith(b"{") else line.split(None, 2)[2])
                url = row.get("url") or row.get("originalURL") or row.get("original") or row.get("url_original")
                match = _HOST.match(url)
                if not match:
                    raise ValueError("Missing HTTP address")
                domain = source_host(match[1])
                if row.get("title"):
                    counts["title"] += 1
                if row.get("source_published_at") or row.get("datePublished") or row.get("published_at"):
                    counts["publication_field"] += 1
                digest = row.get("digest")
                if digest and digest != "-":
                    counts["digest"] += 1
                    if digest in seen_digests:
                        counts["repeat_digest_in_file"] += 1
                    seen_digests.add(digest)
                if domain and row.get("domain") and row["domain"] != domain:
                    counts["different_publisher"] += 1
                if not domain:
                    group = "other_host"
                elif url in seen_urls:
                    group = "repeat_url"
                else:
                    seen_urls.add(url)
                    route = url[match.end():].partition("?")[0].partition("#")[0]
                    group = "article_path" if _DATE.search(route) or _ARTICLE.search(route) else "other_path"
            except (TypeError, ValueError, IndexError, AttributeError):
                group = "invalid"
            groups[group].extend(struct.pack("<Q", pos))
    after = path.stat()
    if offset != stat.st_size or after.st_mtime_ns != stat.st_mtime_ns or after.st_size != stat.st_size:
        raise RuntimeError(f"CDXJ alterado durante a leitura: {path}")
    for name in GROUPS:
        counts[name] = len(groups[name]) // 8
    return stat.st_size, stat.st_mtime_ns, counts, zlib.compress(b"".join(groups.values()), 1)


def positions(blob, counts, size):
    data = zlib.decompress(blob)
    if len(data) != 8 * counts["records"] or sum(counts[g] for g in GROUPS) != counts["records"]:
        raise ValueError("Inventário incompleto")
    offsets = [pos for (pos,) in struct.iter_unpack("<Q", data)]
    if len(set(offsets)) != len(offsets) or any(pos >= size for pos in offsets):
        raise ValueError("Posições repetidas ou inválidas")
    return offsets


def catalogue(root):
    """Return file signatures and counts without loading all the offset lists."""
    path = Path(root) / INVENTORY
    if not path.is_file():
        return {}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)) as db:
        return {key: (size, mtime, {"records": 0, **json.loads(raw)}) for key, size, mtime, raw in db.execute(
            "SELECT path,size,mtime,counts FROM inventory WHERE version=?", (VERSION,))}


def file_positions(root, key, info):
    size, mtime, counts = info
    with closing(sqlite3.connect((Path(root) / INVENTORY).resolve().as_uri() + "?mode=ro",
                                 uri=True, timeout=30)) as db:
        row = db.execute("SELECT offsets FROM inventory WHERE path=? AND size=? AND mtime=? AND version=?",
                         (key, size, mtime, VERSION)).fetchone()
    if not row:
        raise RuntimeError(f"Inventário alterado durante a leitura: {key}")
    return positions(row[0], counts, size)


def inventory(root, workers=3):
    root = Path(root)
    files = sorted(root.glob("[0-9][0-9][0-9][0-9]/??-??.cdxj"))
    if not files:
        raise FileNotFoundError(root)
    with closing(sqlite3.connect(root / INVENTORY, timeout=30)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")
        db.execute("""CREATE TABLE IF NOT EXISTS inventory (
            path TEXT PRIMARY KEY, size INTEGER, mtime INTEGER, version INTEGER, counts TEXT, offsets BLOB)""")
        saved = {k: (s, m) for k, s, m in db.execute("SELECT path,size,mtime FROM inventory WHERE version=?", (VERSION,))}
        pending = []
        present = set()
        for path in files:
            key = path.relative_to(root).as_posix()
            present.add(key)
            stat = path.stat()
            if saved.get(key) != (stat.st_size, stat.st_mtime_ns):
                pending.append(path)
        print(f"[Inventário] {len(files)} ficheiros, {len(pending)} por analisar.", flush=True)
        total = 0
        if pending:
            with ProcessPoolExecutor(max_workers=workers) as pool:
                for start in range(0, len(pending), 48):
                    batch = pending[start:start + 48]
                    results = list(pool.map(inspect_file, batch))
                    with db:
                        for path, (size, mtime, counts, blob) in zip(batch, results):
                            positions(blob, counts, size)
                            db.execute("INSERT OR REPLACE INTO inventory VALUES(?,?,?,?,?,?)",
                                       (path.relative_to(root).as_posix(), size, mtime, VERSION, json.dumps(counts), blob))
                            total += counts["records"]
                    if start % 480 == 0:
                        print(f"[Inventário] {start + len(batch)}/{len(pending)} ficheiros, {total} capturas.", flush=True)
        with db:
            stale = [row for row in db.execute("SELECT path FROM inventory") if row[0] not in present]
            db.executemany("DELETE FROM inventory WHERE path=?", stale)
        summary = Counter()
        for (raw,) in db.execute("SELECT counts FROM inventory WHERE version=?", (VERSION,)):
            summary.update(json.loads(raw))
        return dict(summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--workers", type=int, default=3, choices=range(1, 9))
    args = parser.parse_args()
    print(json.dumps(inventory(args.root, args.workers), indent=2))
