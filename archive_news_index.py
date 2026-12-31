"""Local, reusable metadata cache for archived news pages.

This index stores source facts and descriptive signals only. Editorial rankings
remain specific to each target date and are never persisted here.
"""

import hashlib
import json
import os
import re
import sqlite3
import time
import unicodedata
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from archive_page import DATE_SOURCES, clean, iso_day


SCHEMA_VERSION = 7
INDEX_DATE_PROVENANCE = "archive_news_index_v7"


def verified_index_date(published_at, evidence, capture_at):
    """Validate the publication date and evidence carried by a verified index."""
    day = iso_day(published_at)
    try:
        capture_day = datetime.strptime(str(capture_at), "%Y%m%d%H%M%S").date().isoformat()
    except (TypeError, ValueError):
        return ""
    return day if day and evidence in DATE_SOURCES and day <= capture_day else ""


def retry_time(outcome):
    """Recheck missing snapshots after the HTTP cache expires, transient failures sooner."""
    if outcome == "no_article":
        return 0
    if outcome in {"http_404", "archive_http_404", "publisher_http_404"}:
        from http_cache import CACHE_EXPIRY_DAYS
        return int(time.time()) + 86400 * CACHE_EXPIRY_DAYS
    if outcome in {"http_403", "archive_http_403", "publisher_http_403", "publisher_blocked"}:
        return int(time.time()) + 86400
    return int(time.time()) + 3600

# No model decisions, feedback, generated copy or edition-specific flags.
_SOURCE_FIELDS = (
    "url", "source_url", "global_context", "archive_capture_at", "source_url_date",
    "source_profile", "domain", "source_platform", "source_access_method", "publication_evidence", "byline_evidence",
)


def canonical_article_url(url):
    parts = urlsplit(str(url or "").strip())
    if not parts.scheme or not parts.netloc:
        return str(url or "").strip().casefold()
    host = parts.netloc.casefold().removeprefix("www.")
    path = re.sub(r"/+", "/", parts.path).rstrip("/")
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if not k.lower().startswith("utm_") and k.lower() not in ("fbclid", "gclid", "msclkid")]
    return urlunsplit(("https", host, path, urlencode(query), ""))


def _fold(value):
    value = unicodedata.normalize("NFKD", str(value or ""))
    value = "".join(char for char in value if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", " ", value.casefold()).strip()


_INSTITUTION = re.compile(
    r"\b(?:Parlamento|Governo|Tribunal|Ministério|Comissão|União|Assembleia|Banco|"
    r"Associação|Conselho|Câmara|Universidade|Fundação|Federação|Instituto|Polícia|"
    r"Hospital|Secretaria|Administração|Direção|Procuradoria|República|Partido|Sindicato|"
    r"Universidades|Liga|Grupo|Clube|Conferência|Município|Organização|Agência)\b"
)
_NAME = re.compile(r"\b[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ'’-]+(?:\s+(?:(?:de|d[ao]s?|e)\s+)?[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ'’-]+){0,5}\b")
_NONPERSON = re.compile(r"\b(?:Estado|Nacional|Portugues[ae]|Europe[ui]a?|Presidente|Ministr[oa]|Primeiro|Segunda|Segundo|Norte|Sul|Centro|Mundial|Geral|Direito|Lusa|Lisboa|Porto|Portugal|Estados Unidos|Reino Unido|África|América|Justiça|Saúde|Educação|Finanças)\b")


def _entities(text):
    people, institutions = [], []
    for found in _NAME.finditer(text):
        value = re.sub(r"^(?:Para|Com|Segundo|Após|Sobre|Desde|Contra|Hoje|Ontem|Entre|Em|Por|De|Na|No) ", "", found.group())
        if value.endswith(("-", "’", "'")):
            continue
        if _INSTITUTION.search(value):
            institutions.append(value)
        elif (" " in value and not _NONPERSON.search(value)
              and not re.search(r"\b(?:Greve|Vacina|Operação|Libertação|Programa|Plano|São Paulo|Nova Iorque|Cimeira|Taça|Guerra|Dia|Semana|Festival)\b", value)):
            people.append(value)
    institutions.extend(re.findall(r"\b[A-Z]{2,9}\b", text))
    return list(dict.fromkeys(people))[:20], list(dict.fromkeys(institutions))[:25]


def _topic_candidates(text):
    words = re.findall(r"[A-Za-zÀ-ÿ]{4,}", str(text or "").casefold())
    stop = {
        "para", "pela", "pelo", "como", "mais", "menos", "sobre", "entre", "quando",
        "depois", "antes", "porque", "ainda", "tambem", "muito", "sua", "seu", "esta",
        "este", "isso", "essa", "esse", "foram", "seria", "tinha", "teria", "their",
        "there", "which", "from", "with", "that", "this", "have", "will", "would",
    }
    counts = {}
    for word in words:
        if word not in stop:
            counts[word] = counts.get(word, 0) + 1
    return [word for word, _count in sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))[:20]]


def describe_content(title, summary):
    text = _fold(title)
    if re.search(r"^(opiniao|opinion|coluna|editorial|cronica)\b", text):
        return "opinion"
    if re.search(r"\b(lista|veja|galeria|fotografias|photos|ranking)\b", text):
        return "list_or_gallery"
    if re.search(r"\b(entrevista|interview|conversa)\b", text):
        return "interview"
    if re.search(r"\b(publicidade|patrocinado|promocao|promo|ad)\b", text):
        return "promotion"
    if not summary or len(str(summary).split()) < 12:
        return "headline_only"
    return "news_story"


class ArchiveNewsIndex:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            previous_version = db.execute("PRAGMA user_version").fetchone()[0]
            if previous_version > SCHEMA_VERSION:
                raise RuntimeError("Versão mais recente do índice. Atualize o extrator antes de prosseguir.")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS articles (
                    key TEXT PRIMARY KEY, canonical_url TEXT NOT NULL, archive_capture_at TEXT NOT NULL,
                    source_published_at TEXT NOT NULL, date_evidence TEXT NOT NULL, duplicate_key TEXT NOT NULL,
                    payload TEXT NOT NULL, extractor INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS article_day ON articles(substr(source_published_at,6,5));
                CREATE INDEX IF NOT EXISTS article_duplicate ON articles(duplicate_key);
                CREATE INDEX IF NOT EXISTS article_url ON articles(canonical_url);
                CREATE TABLE IF NOT EXISTS imported_pages (
                    key TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, outcome TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS replay_attempts (
                    key TEXT PRIMARY KEY, outcome TEXT NOT NULL, retry_after INTEGER NOT NULL,
                    extractor INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS live_discovery_cursors (
                    cursor_key TEXT PRIMARY KEY, next_year TEXT NOT NULL, next_term TEXT NOT NULL,
                    updated_at INTEGER NOT NULL
                );
            """)
            if "extractor" not in {row[1] for row in db.execute("PRAGMA table_info(articles)")}:
                db.execute(f"ALTER TABLE articles ADD COLUMN extractor INTEGER NOT NULL DEFAULT {previous_version}")
            db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    @contextmanager
    def _connection(self):
        db = sqlite3.connect(str(self.path), timeout=30)
        db.row_factory = sqlite3.Row
        try:
            yield db
            db.commit()
        finally:
            db.close()

    @staticmethod
    def key_for(url, capture_at):
        canonical = canonical_article_url(url)
        return hashlib.sha256(f"{canonical}\n{str(capture_at or '')[:14]}".encode("utf-8")).hexdigest()

    @staticmethod
    def describe(item):
        url = item["url"]
        title = clean(item["title"])
        summary = clean(item.get("ai_summary") or item.get("summary"))
        if not title or not summary or "\ufffd" in title + summary:
            raise ValueError("Título ou resumo sem texto íntegro")
        stamp = str(item["archive_capture_at"])
        if not re.fullmatch(r"\d{14}", stamp):
            raise ValueError("Captura sem data válida")
        capture = datetime.strptime(stamp, "%Y%m%d%H%M%S").date().isoformat()
        evidence = item.get("source_date_evidence") or item.get("date_evidence") or ""
        published = clean(item.get("source_published_at"))
        day = iso_day(published)
        if published and (not day or day > capture or evidence not in DATE_SOURCES):
            raise ValueError("Data original sem evidência editorial")
        if published and not published.startswith(day):
            published = day
        people, institutions = _entities(f"{title}. {summary}")
        signature = _fold(title)
        source = {k: item[k] for k in _SOURCE_FIELDS if k in item}
        source["global_context"] = clean(item.get("global_context") or summary)
        status = "metadata_available" if published else (
            "conflict" if evidence.startswith("conflict:") else "date_not_found")
        return dict(source, title=title, ai_summary=summary, summary=summary,
                    year=(day or capture)[:4], archive_capture_at=stamp, archive_capture_date=capture,
                    source_date_status=status, published=False,
                    source_date_evidence=evidence, source_published_at=published,
                    canonical_url=canonical_article_url(url),
                    people_candidates=people, institution_candidates=institutions,
                    topic_terms=_topic_candidates(f"{title} {summary}"),
                    duplicate_key=hashlib.sha256(signature.encode()).hexdigest() if signature else "",
                    content_mode=describe_content(title, summary))

    def get(self, url, capture_at):
        return self.get_many([(url, capture_at)]).get(self.key_for(url, capture_at))

    def get_many(self, pairs):
        keys = list(dict.fromkeys(self.key_for(url, stamp) for url, stamp in pairs))
        results = {}
        with self._connection() as db:
            for start in range(0, len(keys), 500):
                batch = keys[start:start + 500]
                params = ",".join("?" for _ in batch)
                for key, raw in db.execute(f"SELECT key,payload FROM articles WHERE key IN ({params}) AND extractor=?",
                                           [*batch, SCHEMA_VERSION]):
                    results[key] = json.loads(raw)
        return results

    def for_day(self, month, day):
        with self._connection() as db:
            rows = db.execute("""SELECT payload FROM articles WHERE substr(source_published_at,6,5)=? AND extractor=?
                                 ORDER BY source_published_at, canonical_url, archive_capture_at""",
                              (f"{month:02d}-{day:02d}", SCHEMA_VERSION))
            for (raw,) in rows:
                yield json.loads(raw)

    def replay_state(self, keys, now=None):
        """Skip parsed snapshots. Temporary errors are deferred, never treated as articles."""
        now = int(time.time()) if now is None else now
        processed, deferred = set(), set()
        with self._connection() as db:
            for start in range(0, len(keys), 450):
                group = keys[start:start + 450]
                params = ",".join("?" for _ in group)
                processed.update(r[0] for r in db.execute(
                    f"SELECT key FROM articles WHERE key IN ({params}) AND extractor=?", [*group, SCHEMA_VERSION]))
                processed.update(r[0] for r in db.execute(
                    f"SELECT key FROM imported_pages WHERE key IN ({params})"
                    " AND outcome='no_article' AND fingerprint LIKE ?", [*group, f"{SCHEMA_VERSION}:%"]))
                for key, outcome, retry_after in db.execute(
                        f"SELECT key,outcome,retry_after FROM replay_attempts WHERE key IN ({params})"
                        " AND extractor=?", [*group, SCHEMA_VERSION]):
                    if outcome == "no_article":
                        processed.add(key)
                    elif retry_after > now:
                        deferred.add(key)
        return processed, deferred - processed

    def replay_due(self, keys, now=None):
        """Return retryable replay keys whose durable retry time has arrived.

        ``replay_state`` deliberately hides both terminal and future-deferred
        keys from the replay iterator.  A resumed cursor also needs to revisit
        a deferred key that occurs before the cursor once its retry time is
        due.  Keep that distinction in the index so a cursor cannot silently
        skip a temporary failure forever.
        """
        now = int(time.time()) if now is None else now
        keys = list(dict.fromkeys(keys))
        if not keys:
            return set()
        due = set()
        with self._connection() as db:
            for start in range(0, len(keys), 450):
                group = keys[start:start + 450]
                params = ",".join("?" for _ in group)
                due.update(r[0] for r in db.execute(
                    f"SELECT key FROM replay_attempts WHERE key IN ({params})"
                    " AND extractor=? AND outcome<>'no_article' AND retry_after<=?",
                    [*group, SCHEMA_VERSION, now],
                ))
        return due

    def get_replay_cursor(self, cursor_key):
        """Read the last durable replay candidate for one edition/configuration."""
        storage_key = f"replay:{cursor_key}"
        with self._connection() as db:
            row = db.execute(
                "SELECT next_term FROM live_discovery_cursors WHERE cursor_key=?",
                (storage_key,),
            ).fetchone()
        return str(row[0]) if row and row[0] else None

    def set_replay_cursor(self, cursor_key, candidate_key):
        """Atomically checkpoint the replay boundary in the existing cursor table."""
        storage_key = f"replay:{cursor_key}"
        with self._connection() as db:
            db.execute(
                """INSERT INTO live_discovery_cursors
                   (cursor_key, next_year, next_term, updated_at) VALUES (?, ?, ?, ?)
                   ON CONFLICT(cursor_key) DO UPDATE SET
                   next_year=excluded.next_year, next_term=excluded.next_term,
                   updated_at=excluded.updated_at""",
                (storage_key, "", str(candidate_key), int(time.time())),
            )

    def get_live_discovery_cursor(self, cursor_key):
        """Return the next live-search year/term pair for an edition, if any."""
        with self._connection() as db:
            row = db.execute(
                "SELECT next_year, next_term FROM live_discovery_cursors WHERE cursor_key=?",
                (str(cursor_key),),
            ).fetchone()
        return (row[0], row[1]) if row else None

    def set_live_discovery_cursor(self, cursor_key, next_year, next_term):
        """Persist a completed live-search checkpoint for a future run."""
        with self._connection() as db:
            db.execute(
                """INSERT INTO live_discovery_cursors
                   (cursor_key, next_year, next_term, updated_at) VALUES (?, ?, ?, ?)
                   ON CONFLICT(cursor_key) DO UPDATE SET
                   next_year=excluded.next_year, next_term=excluded.next_term,
                   updated_at=excluded.updated_at""",
                (str(cursor_key), str(next_year), str(next_term), int(time.time())),
            )

    def put_many(self, items, outcomes=(), *, revalidate=False, attempts=(), return_pages=False):
        records = []
        described = [self.describe(source) for source in items]
        if described:
            from archive_entities import VERSION, model_dir, enrich
            # Only reuse model outputs for identical inputs, never the older
            # publication date, summary, flags or other derived metadata.
            if revalidate:
                page_keys = [self.key_for(a["url"], a["archive_capture_at"]) for a in described]
                with self._connection() as db:
                    old = {}
                    for start in range(0, len(page_keys), 450):
                        batch = page_keys[start:start + 450]
                        params = ",".join("?" for _ in batch)
                        old.update(db.execute(f"SELECT key,payload FROM articles WHERE key IN ({params})", batch))
                for key, item in zip(page_keys, described):
                    if key not in old:
                        continue
                    prior = json.loads(old[key])
                    if (prior.get("entity_extractor") == VERSION and prior.get("title") == item["title"]
                            and prior.get("summary") == item["summary"]):
                        for field in ("people_candidates", "institution_candidates", "location_candidates", "entity_extractor"):
                            if field in prior:
                                item[field] = prior[field]
            directory = model_dir(self.path.parent)
            mode = os.getenv("ARQUIVO_NER_ENABLED", "auto").lower()
            if mode not in ("0", "false", "off") and (directory / "onnx/model_quantized.onnx").is_file():
                try:
                    enrich(described, directory)
                except (ImportError, OSError, ValueError, RuntimeError) as exc:
                    print(f"[Entidades] Modelo local indisponível ({type(exc).__name__}). A usar pistas textuais.")
        for item in described:
            records.append((self.key_for(item["url"], item["archive_capture_at"]), item["canonical_url"],
                            item["archive_capture_at"], item["source_published_at"], item["source_date_evidence"],
                            item["duplicate_key"], json.dumps(item, ensure_ascii=False, separators=(",", ":")), SCHEMA_VERSION))
        with self._connection() as db:
            if revalidate:
                # Remove superseded facts only within the transaction that
                # records the new extraction. Keep the prior page on I/O errors.
                db.executemany("DELETE FROM articles WHERE key=?", [
                    (key,) for key, _, status in outcomes
                    if status in ("date_not_found", "conflict", "no_article")
                ])
            db.executemany("""INSERT INTO articles VALUES (?,?,?,?,?,?,?,?)
                ON CONFLICT(key) DO UPDATE SET source_published_at=excluded.source_published_at,
                date_evidence=excluded.date_evidence, duplicate_key=excluded.duplicate_key, payload=excluded.payload,
                extractor=excluded.extractor
                WHERE articles.source_published_at='' OR excluded.source_published_at<>''
                   OR articles.extractor<>excluded.extractor
                   OR excluded.date_evidence LIKE 'conflict:%'""", records)
            db.executemany("INSERT OR REPLACE INTO imported_pages VALUES (?,?,?)", outcomes)
            db.executemany("DELETE FROM replay_attempts WHERE key=?", [(record[0],) for record in records])
            db.executemany("INSERT OR REPLACE INTO replay_attempts VALUES (?,?,?,?)",
                           [(key, outcome, retry, SCHEMA_VERSION) for key, outcome, retry in attempts])
        return described if return_pages else len(records)

    def put(self, item):
        self.put_many([item])
        return self.key_for(item["url"], item["archive_capture_at"])

    def duplicate_count(self, item):
        key = hashlib.sha256(_fold(item["title"]).encode()).hexdigest()
        with self._connection() as db:
            return db.execute("SELECT COUNT(*) FROM articles WHERE duplicate_key=? AND extractor=?",
                              (key, SCHEMA_VERSION)).fetchone()[0]
