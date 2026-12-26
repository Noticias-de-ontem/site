"""Small, durable ledger for successfully published editorial posts.

The working queue is disposable, so published rows are copied to a versioned
JSON ledger. Source evidence stays separate from generated display fields:
legacy rows may have a display title, summary and URL while their source
headline/date stay empty. Writes are atomic and ledger conflicts are merged as
an append-only union.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Iterable, Mapping
from datetime import date, datetime
from pathlib import Path
from typing import Any


SCHEMA_VERSION = 1
LEDGER_PROVENANCE = "durable_ledger"
QUEUE_PROVENANCE = "pending_posts"
DEFAULT_LEDGER_FILENAME = "published_history.json"
DEFAULT_QUEUE_FILENAME = "pending_posts.json"


def _path(value: str | os.PathLike[str] | None, default: str) -> Path:
    if value is not None:
        return Path(value)
    if default == DEFAULT_LEDGER_FILENAME:
        configured = os.environ.get("PUBLISHED_HISTORY_PATH", "").strip()
        if configured:
            return Path(configured)
    return Path(default)


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def normalize_locale(value: Any) -> str:
    return _text(value).replace("_", "-").casefold()


def _locale(record: Mapping[str, Any]) -> str:
    return normalize_locale(record.get("locale") or record.get("lang"))


def _post_id(record: Mapping[str, Any]) -> str:
    for field in ("post_id", "id", "stable_post_id"):
        value = _text(record.get(field))
        if value:
            return value
    return ""


def _edition_date(record: Mapping[str, Any]) -> str:
    """Use the project ID's edition date before mutable calendar placement."""

    post_id = _post_id(record)
    if post_id:
        try:
            from editorial_calendar import edition_date
            candidate = dict(record)
            candidate["id"] = post_id
            return edition_date(candidate).isoformat()
        except (ImportError, TypeError, ValueError):
            pass
    value = record.get("edition_date") or record.get("edition") or record.get("date")
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return _text(value)[:10]


def _slot(record: Mapping[str, Any]) -> int | str:
    value = record.get("slot")
    try:
        return int(value) if value not in (None, "") and not isinstance(value, bool) else ""
    except (TypeError, ValueError):
        return _text(value)


def stable_post_identity(record: Mapping[str, Any]) -> str:
    """Return locale-qualified post identity, with a deterministic fallback."""

    supplied = _text(record.get("identity"))
    if supplied:
        return supplied
    locale = _locale(record) or "und"
    post_id = _post_id(record)
    if post_id:
        return f"{locale}:{post_id}"
    edition = _edition_date(record)
    slot = _slot(record)
    if not edition and slot == "":
        return ""
    material = json.dumps(
        {"locale": locale, "edition_date": edition, "slot": slot},
        sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    return "synthetic:" + hashlib.sha256(material).hexdigest()


def _first(record: Mapping[str, Any], fields: tuple[str, ...]) -> str:
    for field in fields:
        value = _text(record.get(field))
        if value:
            return value
    return ""


def _source_headline(record: Mapping[str, Any]) -> str:
    # title/headline are intentionally excluded: they are commonly generated
    # display text in pending_posts.json, not original source evidence.
    return _first(record, ("source_headline", "_source_headline", "source_title", "original_headline"))


def _source_url(record: Mapping[str, Any]) -> str:
    return _first(record, ("source_url", "article_url", "canonical_url", "original_url", "url"))


def _source_date(record: Mapping[str, Any]) -> str:
    # Queue/edition date and option year are not source-date evidence.
    return _first(record, ("source_news_date", "source_published_at", "source_date", "original_date"))[:10]


def _platforms(record: Mapping[str, Any]) -> dict[str, dict[str, str]]:
    result: dict[str, dict[str, str]] = {}
    nested = record.get("platforms")
    if isinstance(nested, Mapping):
        for name, details in nested.items():
            name = _text(name).casefold()
            if not name:
                continue
            values = ({str(k): _text(v) for k, v in details.items() if _text(v)}
                      if isinstance(details, Mapping) else {"id": _text(details)} if _text(details) else {})
            if values:
                result[name] = values
    for platform in ("instagram", "facebook", "buffer"):
        values = {key: _text(record.get(platform + suffix)) for suffix, key in (("_id", "id"), ("_url", "url"))
                  if _text(record.get(platform + suffix))}
        if values:
            result.setdefault(platform, {}).update(values)
    return result


def normalize_record(record: Mapping[str, Any], *, provenance: str = LEDGER_PROVENANCE) -> dict[str, Any]:
    """Normalize one record without inventing source fields."""

    if not isinstance(record, Mapping):
        raise TypeError("published history records must be objects")
    row = dict(record)
    post_id = _post_id(record)
    edition = _edition_date(record)
    source_date = _source_date(record)
    locale = _locale(record)
    if locale:
        row.update(locale=locale, lang=locale)
    else:
        row.setdefault("locale", "")
    if post_id:
        row.update(post_id=post_id, id=post_id)
    if edition:
        row.update(edition_date=edition, date=edition)
    calendar_date = _text(record.get("calendar_date"))[:10]
    if calendar_date:
        row["calendar_date"] = calendar_date
    slot = _slot(record)
    if slot != "":
        row["slot"] = slot
    prior_sources = record.get("provenance_sources", [])
    sources = set(prior_sources) if isinstance(prior_sources, (list, tuple, set)) else set()
    sources.update(value for value in (_text(record.get("provenance")), _text(record.get("record_source")), provenance) if value)
    row.update(
        display_title=_first(record, ("display_title", "title", "display_headline")),
        summary=_first(record, ("summary", "display_summary", "source_summary")),
        source_headline=_source_headline(record),
        source_url=_source_url(record),
        source_news_date=source_date,
        source_date=source_date,
        article_url=_source_url(record),
        identity=stable_post_identity(row),
        provenance=provenance,
        record_source=provenance,
        provenance_sources=sorted(_text(value) for value in sources if _text(value)),
        status="published",
        published=True,
    )
    if not row["identity"]:
        raise ValueError("published history record has no stable post identity")
    platforms = _platforms(record)
    if platforms:
        row["platforms"] = platforms
    else:
        row.pop("platforms", None)
    return row


def _merge_platforms(left: Any, right: Any) -> dict[str, dict[str, str]]:
    result: dict[str, dict[str, str]] = {}
    for value in (left, right):
        if not isinstance(value, Mapping):
            continue
        for platform, details in value.items():
            name = _text(platform).casefold()
            if not name:
                continue
            target = result.setdefault(name, {})
            if isinstance(details, Mapping):
                for key, item in details.items():
                    item = _text(item)
                    if item and not target.get(str(key)):
                        target[str(key)] = item
    return result


def merge_records(left: Mapping[str, Any], right: Mapping[str, Any]) -> dict[str, Any]:
    first = normalize_record(left, provenance=_text(left.get("provenance")) or LEDGER_PROVENANCE)
    second = normalize_record(right, provenance=_text(right.get("provenance")) or LEDGER_PROVENANCE)
    if first["identity"] != second["identity"]:
        raise ValueError("cannot merge records with different identities")
    result = dict(first)
    ignored = {"identity", "provenance", "record_source", "provenance_sources", "platforms"}
    for key, value in second.items():
        if key not in ignored and result.get(key) in (None, "", [], {}):
            result[key] = value
    platforms = _merge_platforms(first.get("platforms"), second.get("platforms"))
    if platforms:
        result["platforms"] = platforms
    sources = set(first.get("provenance_sources", [])) | set(second.get("provenance_sources", []))
    result["provenance_sources"] = sorted(sources)
    result["provenance"] = LEDGER_PROVENANCE if LEDGER_PROVENANCE in sources else first["provenance"]
    result["record_source"] = result["provenance"]
    return result


def deduplicate_records(
    records: Iterable[Mapping[str, Any]], *, provenance: str = LEDGER_PROVENANCE,
    force_provenance: bool = False,
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    positions: dict[str, int] = {}
    for raw in records:
        source = provenance if force_provenance else (_text(raw.get("provenance")) or provenance)
        row = normalize_record(raw, provenance=source)
        identity = row["identity"]
        if identity in positions:
            index = positions[identity]
            result[index] = merge_records(result[index], row)
        else:
            positions[identity] = len(result)
            result.append(row)
    return result


def _load_document(path: str | os.PathLike[str] | None, default: str) -> dict[str, Any]:
    target = _path(path, default)
    if not target.exists():
        return {"schema_version": SCHEMA_VERSION, "records": []}
    try:
        value = json.loads(target.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{target} is not valid JSON") from exc
    if not isinstance(value, Mapping) or not isinstance(value.get("records", []), list):
        raise ValueError(f"{target} must contain a records list")
    records = value["records"]
    if any(not isinstance(item, Mapping) for item in records):
        raise ValueError(f"{target} records must be objects")
    return {"schema_version": value.get("schema_version", SCHEMA_VERSION), "records": list(records)}


def _atomic_write(path: Path, document: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(document, ensure_ascii=False, indent=2) + "\n"
    temporary = ""
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False,
        ) as handle:
            temporary = handle.name
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass


def read_ledger(path: str | os.PathLike[str] | None = None) -> list[dict[str, Any]]:
    document = _load_document(path, DEFAULT_LEDGER_FILENAME)
    return deduplicate_records(
        [dict(row, provenance=LEDGER_PROVENANCE) for row in document["records"]],
        force_provenance=True,
    )


def write_ledger(records: Iterable[Mapping[str, Any]], path: str | os.PathLike[str] | None = None) -> list[dict[str, Any]]:
    rows = deduplicate_records(records, force_provenance=True)
    _atomic_write(_path(path, DEFAULT_LEDGER_FILENAME), {"schema_version": SCHEMA_VERSION, "records": rows})
    return rows


def append_published_record(record: Mapping[str, Any], path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    row = normalize_record(record, provenance=LEDGER_PROVENANCE)
    rows = write_ledger([*read_ledger(path), row], path)
    return next(item for item in rows if item["identity"] == row["identity"])


def _selected_option(post: Mapping[str, Any]) -> Mapping[str, Any]:
    options = post.get("options")
    try:
        index = int(post.get("selected_option", 0))
    except (TypeError, ValueError):
        return {}
    if isinstance(options, list) and 0 <= index < len(options) and isinstance(options[index], Mapping):
        return options[index]
    return {}


def record_from_pending_post(post: Mapping[str, Any], *, provenance: str = QUEUE_PROVENANCE) -> dict[str, Any] | None:
    if not isinstance(post, Mapping):
        return None
    if post.get("published") is not True and _text(post.get("status")).casefold() != "published":
        return None
    option = _selected_option(post)
    source = dict(post)
    source.update(option)
    record = {
        "post_id": _post_id(post), "locale": _locale(post),
        "edition_date": _edition_date(post), "calendar_date": _text(post.get("date"))[:10],
        "slot": _slot(post), "display_title": _first(option, ("title",)) or _first(post, ("title",)),
        "summary": _first(option, ("summary",)) or _first(post, ("summary",)),
        "source_headline": _source_headline(source), "source_url": _source_url(source),
        "source_news_date": _source_date(source), "published_at": _first(post, ("published_at",)),
        "status": "published", "published": True, "provenance": provenance,
    }
    for field in ("instagram_id", "instagram_url", "facebook_id", "facebook_url", "buffer_id", "buffer_url"):
        if _text(post.get(field)):
            record[field] = post[field]
    return normalize_record(record, provenance=provenance)


def read_published_history(
    ledger_path: str | os.PathLike[str] | None = None,
    queue_path: str | os.PathLike[str] | None = None,
) -> list[dict[str, Any]]:
    queue_target = _path(queue_path, DEFAULT_QUEUE_FILENAME)
    queue_rows: list[dict[str, Any]] = []
    if queue_target.exists():
        value = json.loads(queue_target.read_text(encoding="utf-8"))
        if not isinstance(value, list):
            raise ValueError(f"{queue_target} must contain a list of posts")
        queue_rows = [row for post in value if (row := record_from_pending_post(post)) is not None]
    return deduplicate_records([*read_ledger(ledger_path), *queue_rows])


def load_published_history(
    pending_posts: Iterable[Mapping[str, Any]] | None, lang: str = "",
    path: str | os.PathLike[str] | None = None,
) -> list[dict[str, Any]]:
    rows = [record_from_pending_post(post) for post in (pending_posts or [])]
    rows = [row for row in rows if row is not None]
    rows = deduplicate_records([*read_ledger(path), *rows])
    wanted = normalize_locale(lang)
    # Legacy ledger rows may predate locale tracking.  Their story can still
    # repeat a published item in either language, so keep unknown-locale rows
    # available to the semantic comparison instead of silently omitting them.
    return [row for row in rows if not wanted or not row["locale"] or row["locale"] == wanted]


def make_publication_record(
    post: Mapping[str, Any] | None, option: Mapping[str, Any] | None = None, *,
    locale: str = "", edition_date: Any = "", slot: Any = "", platform: str = "",
    result: Mapping[str, Any] | Any = None, published_at: Any = "",
) -> dict[str, Any]:
    post = post if isinstance(post, Mapping) else {}
    option = option if isinstance(option, Mapping) else {}
    source = dict(post)
    source.update(option)
    record = {
        "post_id": _post_id(post) or _post_id(source),
        "locale": normalize_locale(locale) or _locale(post) or _locale(option),
        "edition_date": _text(edition_date)[:10] or _edition_date(post),
        "calendar_date": _text(post.get("date"))[:10], "slot": slot or _slot(post),
        "display_title": _first(option, ("title",)) or _first(post, ("title",)),
        "summary": _first(option, ("summary",)) or _first(post, ("summary",)),
        "source_headline": _source_headline(source), "source_url": _source_url(source),
        "source_news_date": _source_date(source), "published_at": _text(published_at) or _first(post, ("published_at",)),
        "status": "published", "published": True, "provenance": LEDGER_PROVENANCE,
    }
    name = _text(platform).casefold()
    if name:
        details: dict[str, str] = {}
        if isinstance(result, Mapping):
            identifier = _text(result.get("id") or result.get("post_id"))
            permalink = _text(result.get("permalink") or result.get("url"))
            if identifier:
                details["id"] = identifier
            if permalink:
                details["url"] = permalink
        elif _text(result):
            details["id"] = _text(result)
        if details:
            record["platforms"] = {name: details}
    return normalize_record(record, provenance=LEDGER_PROVENANCE)


def persist_published_queue(
    queue_path: str | os.PathLike[str] | None = None,
    ledger_path: str | os.PathLike[str] | None = None,
) -> list[dict[str, Any]]:
    queue_target = _path(queue_path, DEFAULT_QUEUE_FILENAME)
    if not queue_target.exists():
        return read_ledger(ledger_path)
    value = json.loads(queue_target.read_text(encoding="utf-8"))
    if not isinstance(value, list):
        raise ValueError(f"{queue_target} must contain a list of posts")
    incoming = [row for post in value if (row := record_from_pending_post(post)) is not None]
    return write_ledger([*read_ledger(ledger_path), *incoming], ledger_path)


def merge_ledger_documents(*documents: Mapping[str, Any]) -> dict[str, Any]:
    rows: list[Mapping[str, Any]] = []
    for document in documents:
        if isinstance(document, Mapping) and isinstance(document.get("records", []), list):
            rows.extend(item for item in document["records"] if isinstance(item, Mapping))
    return {"schema_version": SCHEMA_VERSION, "records": deduplicate_records(rows, force_provenance=True)}


def merge_ledger_files(base_path: str | os.PathLike[str], current_path: str | os.PathLike[str],
                       generated_path: str | os.PathLike[str], output_path: str | os.PathLike[str]) -> list[dict[str, Any]]:
    documents = [_load_document(path, DEFAULT_LEDGER_FILENAME) for path in (base_path, current_path, generated_path)]
    merged = merge_ledger_documents(*documents)
    _atomic_write(Path(output_path), merged)
    return merged["records"]


__all__ = [
    "SCHEMA_VERSION", "LEDGER_PROVENANCE", "QUEUE_PROVENANCE", "DEFAULT_LEDGER_FILENAME",
    "normalize_locale", "stable_post_identity", "normalize_record", "read_ledger", "write_ledger",
    "append_published_record", "record_from_pending_post", "read_published_history",
    "load_published_history", "make_publication_record", "persist_published_queue",
    "merge_records", "deduplicate_records", "merge_ledger_documents", "merge_ledger_files",
]
