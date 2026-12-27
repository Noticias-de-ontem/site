"""Build a bounded editorial shortlist from date-verified archive records.

The archive reader is responsible for proving the original publication date
before calling :func:`rank_verified_candidates`.  This module only coordinates
editorial scoring.  It sends every supplied record to ``evaluate_batch`` in
bounded lots, keeps a small top set from each lot, and then ranks those lot
winners together.  Records left outside that operational shortlist remain in
the returned reserve and may be evaluated by a later wave.

The evaluator must return dictionaries carrying the source identity and an
integer ``_triage_score`` from 1 to 5 plus a non-empty ``_triage_reason``.
Rows that do not meet that contract are unresolved.  They are returned in the
reserve as their original records, without an invented score or reason.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any
from urllib.parse import urlsplit, urlunsplit


_EVALUATION_FIELDS = {
    "_triage_score", "_triage_reason", "_editorial_priority_score", "_model", "idx", "score",
    "priority_score", "reason",
}
_IDENTITY_FIELDS = (
    "source_id", "article_id", "canonical_url", "article_url", "source_url",
    "url", "digest", "record_id", "key", "id",
)


def _normalise_url(value: Any) -> str:
    """Return a stable URL key without changing the source record."""

    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return raw.casefold().rstrip("/")
    if not parsed.scheme or not parsed.netloc:
        return raw.casefold().rstrip("/")
    return urlunsplit((parsed.scheme.casefold(), parsed.netloc.casefold(),
                       parsed.path.rstrip("/"), parsed.query, ""))


def _explicit_identity(record: Mapping[str, Any]) -> str:
    for field in _IDENTITY_FIELDS:
        value = record.get(field)
        if value in (None, ""):
            continue
        if "url" in field:
            value = _normalise_url(value)
        else:
            value = str(value).strip().casefold()
        published = str(record.get("source_published_at") or record.get("year") or "")[:10]
        return f"{field}:{value}|{published}"
    return ""


def _identity(record: Mapping[str, Any]) -> str:
    explicit = _explicit_identity(record)
    if explicit:
        return explicit
    title = str(record.get("title") or record.get("headline") or "").strip().casefold()
    year = str(record.get("year") or record.get("source_published_at") or "").strip()[:4]
    domain = str(record.get("source_profile") or record.get("domain") or "").strip().casefold()
    if title or year or domain:
        return f"text:{title}|{year}|{domain}"
    stable = {
        str(key): value for key, value in record.items()
        if str(key) not in _EVALUATION_FIELDS
    }
    payload = json.dumps(stable, ensure_ascii=False, sort_keys=True, default=str)
    return "hash:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _rows(value: Any) -> list[Mapping[str, Any]]:
    if isinstance(value, Mapping):
        value = value.get("items", ())
    if isinstance(value, (str, bytes, bytearray)):
        return []
    try:
        return [row for row in value if isinstance(row, Mapping)]
    except TypeError:
        return []


def _valid_score(row: Mapping[str, Any]) -> bool:
    score = row.get("_triage_score")
    reason = row.get("_triage_reason")
    return (type(score) is int and 1 <= score <= 5
            and isinstance(reason, str) and bool(reason.strip()))


def _same_source(row: Mapping[str, Any], original: Mapping[str, Any]) -> bool:
    row_identity = _explicit_identity(row)
    if not row_identity:
        return True
    return row_identity == _identity(original)


def _merge_evaluation(row: Mapping[str, Any], original: Mapping[str, Any], index: int) -> dict[str, Any] | None:
    if not _same_source(row, original):
        return None
    merged = dict(original)
    merged.update(dict(row))
    merged.setdefault("idx", index)
    return merged


def _bucket(record: Mapping[str, Any]) -> tuple[str, str, str]:
    source = str(record.get("source_profile") or record.get("source_platform")
                 or record.get("domain") or "").casefold()
    category = str(record.get("category") or record.get("content_mode") or "").casefold()
    year = str(record.get("year") or record.get("source_published_at") or "")[:4]
    try:
        decade = str(int(year) // 10 * 10)
    except ValueError:
        decade = ""
    return source, category, decade


def _sort_key(record: Mapping[str, Any], position: int) -> tuple[int, str, int]:
    return (-int(record.get("_triage_score", 0)), _identity(record), position)


def _local_editorial_score(record: Mapping[str, Any]) -> float:
    """Return a local editorial score when one is present on a record.

    Local ranking is an input-side hint and has appeared under a few names as
    the triage pipeline evolved.  Missing or malformed hints deliberately
    compare as zero; they must never make an otherwise valid triage decision
    invalid or receive a fabricated triage score.
    """

    values = (
        record.get("local_editorial_score"),
        record.get("_local_editorial_score"),
        record.get("local_score"),
        record.get("editorial_local_score"),
    )
    rank = record.get("_local_editorial_rank")
    if isinstance(rank, Mapping):
        values += (rank.get("score"),)
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if math.isfinite(float(value)):
            return float(value)
    return 0.0


def _global_sort_key(record: Mapping[str, Any], position: int) -> tuple[float, int, float, str, int]:
    """Order all externally scored sources by priority, then supporting hints."""

    priority = record.get("_editorial_priority_score")
    if type(priority) is not int or not 0 <= priority <= 100:
        # Older evaluators may only return the coarse score. Preserve their
        # former ordering until all new triage decisions include priority.
        priority = float(record.get("_triage_score", 0)) * 20
    return (-float(priority), -int(record.get("_triage_score", 0)),
            -_local_editorial_score(record), _identity(record), position)


def _pick_batch(scored: Sequence[tuple[int, Mapping[str, Any]]], per_batch: int) -> list[tuple[int, Mapping[str, Any]]]:
    """Keep the best rows plus one lower-ranked bucket when available."""

    ordered = sorted(scored, key=lambda pair: _sort_key(pair[1], pair[0]))
    target = min(per_batch, len(ordered))
    if target <= 1:
        return ordered[:target]
    selected = ordered[:target - 1]
    selected_ids = {_identity(row) for _, row in selected}
    buckets = {_bucket(row) for _, row in selected}
    exploration = next(
        (pair for pair in ordered[target - 1:]
         if _identity(pair[1]) not in selected_ids and _bucket(pair[1]) not in buckets),
        None,
    )
    selected.append(exploration or ordered[target - 1])
    return selected


def _unique_originals(candidates: Sequence[Mapping[str, Any]]) -> list[tuple[str, Mapping[str, Any]]]:
    seen: set[str] = set()
    result: list[tuple[str, Mapping[str, Any]]] = []
    for candidate in candidates:
        key = _identity(candidate)
        if key in seen:
            continue
        seen.add(key)
        result.append((key, candidate))
    return result


def rank_verified_candidates(
    candidates: Iterable[Mapping[str, Any]],
    evaluate_batch: Callable[[list[Mapping[str, Any]]], Any],
    *,
    batch_size: int = 24,
    per_batch: int = 6,
    limit: int = 100,
    propagate_errors: bool = False,
    global_order: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return ``(shortlist, reserve)`` for already date-verified records.

    Every input record is passed to the evaluator exactly once, in input-order
    chunks of ``batch_size``.  Only valid scored rows can enter the shortlist.
    Up to ``per_batch`` rows are retained from each lot, with the final place
    reserved for a different source/category/decade bucket when possible.
    Lot winners are then globally sorted by score and stable source identity,
    and at most ``limit`` are returned in the shortlist.  Set
    ``global_order=True`` to let every valid evaluated row compete globally;
    in that mode triage score is primary, ``local_editorial_score`` (or the
    equivalent local-rank hint on the record) is the tie-breaker, and stable
    source identity is the final ordering key.  All other unique records,
    including rows from failed or incomplete evaluator calls, remain in the
    reserve in their original order.  A reserve record is never given a
    fabricated score or editorial reason.
    """

    if not isinstance(batch_size, int) or isinstance(batch_size, bool) or batch_size < 1:
        raise ValueError("batch_size must be a positive integer")
    if not isinstance(per_batch, int) or isinstance(per_batch, bool) or per_batch < 1:
        raise ValueError("per_batch must be a positive integer")
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 0:
        raise ValueError("limit must be a non-negative integer")
    if not isinstance(global_order, bool):
        raise ValueError("global_order must be a boolean")

    original_rows = [dict(row) for row in candidates if isinstance(row, Mapping)]
    unique_inputs = _unique_originals(original_rows)
    evaluated_best: dict[str, tuple[int, dict[str, Any]]] = {}
    winner_keys: set[str] = set()

    for start in range(0, len(original_rows), batch_size):
        batch = original_rows[start:start + batch_size]
        try:
            responses = _rows(evaluate_batch(batch))
        except Exception:
            if propagate_errors:
                raise
            responses = []
        batch_scored: dict[str, tuple[int, dict[str, Any]]] = {}
        for response in responses:
            idx = response.get("idx")
            original = None
            original_index = None
            if type(idx) is int and 0 <= idx < len(batch):
                original = batch[idx]
                original_index = start + idx
            else:
                response_key = _explicit_identity(response) or _identity(response)
                for candidate_index, candidate in enumerate(batch):
                    if _identity(candidate) == response_key:
                        original, original_index = candidate, start + candidate_index
                        break
            if original is None or original_index is None:
                continue
            merged = _merge_evaluation(response, original, original_index)
            if merged is None or not _valid_score(merged):
                continue
            key = _identity(original)
            previous = batch_scored.get(key)
            sort_key = _global_sort_key if global_order else _sort_key
            if previous is None or sort_key(merged, original_index) < sort_key(previous[1], previous[0]):
                batch_scored[key] = (original_index, merged)
        winners = _pick_batch(list(batch_scored.values()), per_batch) if not global_order else []
        if not global_order:
            winner_keys.update(_identity(row) for _, row in winners)
        for position, row in batch_scored.values():
            key = _identity(row)
            previous = evaluated_best.get(key)
            if previous is None or sort_key(row, position) < sort_key(previous[1], previous[0]):
                evaluated_best[key] = (position, row)

    if global_order:
        ranked = sorted(evaluated_best.values(),
                        key=lambda pair: _global_sort_key(pair[1], pair[0]))
    else:
        ranked = sorted((evaluated_best[key] for key in winner_keys),
                        key=lambda pair: _sort_key(pair[1], pair[0]))
    shortlist = [dict(row) for _, row in ranked[:limit]]
    selected_keys = {_identity(row) for row in shortlist}
    reserve: list[dict[str, Any]] = []
    for key, original in unique_inputs:
        if key in selected_keys:
            continue
        candidate = evaluated_best.get(key, (0, original))[1]
        reserve.append(dict(candidate if key in evaluated_best else original))
    return shortlist, reserve


__all__ = ["rank_verified_candidates"]
