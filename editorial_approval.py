"""Evaluate automatic approval using reviewed evidence and a reversible switch."""

import os
import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from scripts.summarize_shadow_approval import summarize
from editorial_calendar import is_calendar_edition
from editorial_copy_rules import (has_incomplete_copy, has_relative_time,
                                 reviewed_interest_tier, specific_headline)


PUBLICATION_REVALIDATION_VERSION = "publication-revalidation-v1"
APPROVAL_CERTIFICATE = Path(__file__).with_name("editorial_runs") / "approval_activation.json"
APPROVAL_ALGORITHM = "independent-interest-v2"
_DEFAULT_REVALIDATION_MAX_AGE_HOURS = 36


def _automatic_approval_authorized(certificate_path=None):
    """Require an explicit operator opt-in before using the auto mode.

    ``EDITORIAL_APPROVAL_MODE=auto`` is kept as a workflow-compatible default,
    but it is shadow-only in normal runs.  A deliberate
    ``EDITORIAL_AUTO_APPROVAL_AUTHORIZED=1`` opt-in enables the recorded
    certificate; a caller-supplied certificate path is also treated as an
    explicit test/operator boundary and keeps existing dry-run tooling
    deterministic.
    """
    explicit = os.getenv("EDITORIAL_AUTO_APPROVAL_AUTHORIZED", "").strip().lower()
    return explicit in {"1", "true", "yes", "on"} or certificate_path is not None


def _revalidation_max_age():
    try:
        value = int(os.getenv("EDITORIAL_REVALIDATION_MAX_AGE_HOURS", str(_DEFAULT_REVALIDATION_MAX_AGE_HOURS)))
    except (TypeError, ValueError):
        value = _DEFAULT_REVALIDATION_MAX_AGE_HOURS
    return max(1, min(value, 24 * 14))


def _max_editorial_title_length():
    """Use the selection pipeline's visual/editorial ceiling when available."""
    try:
        from pregenerator import MAX_EDITORIAL_TITLE_LENGTH
        return int(MAX_EDITORIAL_TITLE_LENGTH)
    except (ImportError, AttributeError, TypeError, ValueError):
        # Older queues predate the shared constant and retain the former gate.
        return 70


def _parse_revalidation_time(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _option_revalidation_time(option, checked_at=None):
    """Return the most recent independent check recorded for an option."""
    review = option.get("independent_editorial_review") or {}
    values = [
        checked_at,
        option.get("publication_revalidated_at"),
        option.get("current_relevance_checked_at"),
        option.get("context_refreshed_at"),
        review.get("checked_at"),
        review.get("reviewed_at"),
    ]
    parsed = [_parse_revalidation_time(value) for value in values]
    parsed = [value for value in parsed if value is not None]
    return max(parsed) if parsed else None


def publication_revalidation_status(option, edition, *, now=None, checked_at=None,
                                    require_fresh=False):
    """Validate the immutable facts required immediately before publication.

    This check intentionally does not infer a story's relevance from its title.
    A fresh independent reviewer must set ``current_relevance`` and, when
    ``require_fresh`` is true, record a timestamp no older than the configured
    reserve window. The function returns ``(ok, reason)`` so callers can keep a
    durable reason for a deferred publication.
    """
    if not isinstance(option, dict):
        return False, "option is not an object"
    try:
        published = date.fromisoformat(str(option.get("source_news_date", ""))[:10])
    except ValueError:
        return False, "source date is invalid"
    if published.year >= edition.year or (published.month, published.day) != (edition.month, edition.day):
        return False, "source date does not match the target edition"
    from en_sync import is_valid_article_url
    if (option.get("source_news_date_verified") is not True
            or not option.get("source_date_evidence")
            or not is_valid_article_url(option.get("article_url"))
            or not option.get("source_headline")
            or not option.get("editorial_source_excerpt")):
        return False, "source evidence is incomplete"

    review = option.get("independent_editorial_review") or {}
    if (review.get("edition") != edition.isoformat()
            or review.get("source_match") is not True
            or review.get("current_relevance") is not True):
        return False, "independent relevance review is missing or negative"
    title = str(option.get("title") or "").strip()
    if not 10 <= len(title) <= _max_editorial_title_length() or "\ufffd" in title or title.endswith(("…", "...")):
        return False, "headline is incomplete"
    if not option.get("summary") or not option.get("caption"):
        return False, "copy is incomplete"
    if (not specific_headline(title) or has_incomplete_copy(title)
            or any(has_incomplete_copy(option.get(key)) or has_relative_time(option.get(key))
                   for key in ("summary", "caption"))
            or has_relative_time(title)):
        return False, "copy is incomplete or lacks a historical context"
    if not option.get("image_url") or not option.get("background_source_url"):
        return False, "image attribution is incomplete"

    if require_fresh:
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        checked = _option_revalidation_time(option, checked_at=checked_at)
        if checked is None:
            return False, "publication revalidation timestamp is missing"
        if current.astimezone(timezone.utc) - checked > timedelta(hours=_revalidation_max_age()):
            return False, "publication revalidation has expired"
    return True, "ok"


def revalidate_option_for_publication(option, edition, verifier=None, *, now=None):
    """Run local checks and an optional independent verifier.

    ``verifier`` receives ``(option, edition)`` and may return a boolean or a
    mapping with a boolean ``verified`` field. Provider errors are propagated so
    callers can defer publication instead of silently approving stale material.
    """
    ok, reason = publication_revalidation_status(option, edition)
    if not ok:
        return False, reason
    if verifier is not None:
        result = verifier(option, edition)
        if isinstance(result, dict):
            verified = result.get("verified") is True
            reason = str(result.get("reason") or reason)
        else:
            verified = result is True
        if not verified:
            return False, reason or "independent verifier rejected the option"
        stamp = now or datetime.now(timezone.utc)
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        option["publication_revalidated_at"] = stamp.astimezone(timezone.utc).isoformat()
        option["publication_revalidation_version"] = PUBLICATION_REVALIDATION_VERSION
        option["publication_revalidation_reason"] = reason
    return True, reason


def translation_fingerprint(portuguese, english):
    fields = ("title", "summary", "body", "caption")
    copy = [{field: option.get(field, "") for field in fields} for option in (portuguese, english)]
    return hashlib.sha256(json.dumps(copy, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _approval_day():
    return datetime.now(ZoneInfo("Europe/Lisbon")).date()


def _critical_since(posts, first, last):
    return any(isinstance(post, dict) and post.get("shadow_critical_error") is True
               and first <= str(post.get("date", ""))[:10] <= last
               for post in posts)


def automatic_approval_certified(posts, as_of, certificate_path=None):
    """Require a recorded successful trial and stop on a subsequent critical error."""
    path = Path(certificate_path) if certificate_path is not None else APPROVAL_CERTIFICATE
    try:
        certificate = json.loads(path.read_text(encoding="utf-8"))
        start = date.fromisoformat(certificate["window_start"])
        end = date.fromisoformat(certificate["window_end"])
        valid = (certificate["algorithm_version"] == APPROVAL_ALGORITHM
                 and (end - start).days >= 29 and end <= as_of
                 and certificate["days_covered"] >= 30
                 and certificate["concordance_rate"] >= 0.90
                 and certificate["critical_errors"] == 0)
    except (OSError, ValueError, TypeError, KeyError):
        return False
    return bool(valid and not _critical_since(posts, start.isoformat(), as_of.isoformat()))


def certify_automatic_approval(posts, as_of, certificate_path=None):
    """Record the completed human trial once. A critical error requires review."""
    if (os.getenv("EDITORIAL_APPROVAL_MODE", "auto").strip().lower() != "auto"
            or not _automatic_approval_authorized(certificate_path)
            or os.getenv("EDITORIAL_PUBLICATION_SUSPENDED", "false").lower() in {"1", "true", "yes"}):
        return False
    path = Path(certificate_path) if certificate_path is not None else APPROVAL_CERTIFICATE
    if path.exists():
        return False
    metrics = summarize(posts, as_of)
    if (not metrics["meets_experimental_threshold"]
            or _critical_since(posts, metrics["window_start"], as_of.isoformat())):
        return False
    certificate = {key: metrics[key] for key in ("window_start", "window_end", "days_covered",
                                                    "confirmed_comparisons", "concordance_rate", "critical_errors")}
    certificate["algorithm_version"] = APPROVAL_ALGORITHM
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(certificate, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return True


def approval_mode(posts=None, as_of=None, certificate_path=None):
    if os.getenv("EDITORIAL_PUBLICATION_SUSPENDED", "false").lower() in {"1", "true", "yes"}:
        return "manual"
    mode = os.getenv("EDITORIAL_APPROVAL_MODE", "auto").strip().lower()
    if mode == "auto":
        if not _automatic_approval_authorized(certificate_path):
            return "shadow"
        path = Path(certificate_path) if certificate_path is not None else APPROVAL_CERTIFICATE
        if not path.exists():
            return "shadow"
        if posts is None:
            try:
                posts = json.loads(Path(__file__).with_name("pending_posts.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return "shadow"
        return "autonomous" if automatic_approval_certified(posts, as_of or _approval_day(), path) else "shadow"
    return mode if mode in {"manual", "shadow", "partial", "autonomous"} else "manual"


def eligible_option(option, edition, mode):
    """Require independent evidence, complete copy and an attributed image.

    Interest is a ranking signal, not a validity gate: an independently
    verified lower-interest story can still be the best honest option for a
    slot.  Automatic approval remains separately gated by ``approval_mode``.
    """
    from en_sync import is_valid_article_url

    if reviewed_interest_tier(option) is None:
        return False
    review = option.get("independent_editorial_review") or {}
    try:
        published = date.fromisoformat(str(option.get("source_news_date", ""))[:10])
        score = int(review.get("interest", 0))
    except (ValueError, TypeError):
        return False
    title = str(option.get("title") or "").strip()
    return bool(
        not option.get("editorial_source_fallback")
        and published.year < edition.year and (published.month, published.day) == (edition.month, edition.day)
        and option.get("source_news_date_verified") is True and option.get("source_date_evidence")
        and is_valid_article_url(option.get("article_url")) and option.get("editorial_source_excerpt") and option.get("source_headline")
        and review.get("edition") == edition.isoformat() and review.get("source_match") is True
        and review.get("current_relevance") is True and 0 <= score <= 100
        and option.get("audience_scope") in {"portugal", "international"}
        and 10 <= len(title) <= _max_editorial_title_length() and "\ufffd" not in title and not title.endswith(("…", "..."))
        and option.get("summary") and option.get("caption") and option.get("image_url")
        and option.get("background_source_url")
    )


def approval_plan(posts, edition, mode, refresh, recover=None, *, max_recovery_rounds=2):
    """Return choices only after the observed threshold and fresh independent review.

    refresh receives candidate options and returns the indices it verified. An
    unavailable reviewer leaves the edition pending. ``recover`` is an optional
    bounded callback with signature ``(post, excluded_urls, edition)``. It may
    append new, verified reserve candidates when all five displayed options are
    rejected. A provider exception never triggers automatic approval.
    """
    if mode not in {"partial", "autonomous"}:
        return []
    metrics = summarize(posts, edition)
    if not metrics["meets_experimental_threshold"] and not (
            mode == "autonomous" and automatic_approval_certified(posts, edition)):
        return []
    rows = [p for p in posts if isinstance(p, dict) and p.get("lang", "pt") == "pt"
            and p.get("date") == edition.isoformat() and is_calendar_edition(p)
            and p.get("status") in {"pending", "approved", "published"}]
    if {p.get("slot") for p in rows} != {1, 2} or len(rows) != 2:
        return []
    choices, used = [], set()
    for post in rows:
        if post.get("status") in {"approved", "published"}:
            try:
                index = int(post.get("selected_option", 0))
                used.add(post["options"][index].get("article_url"))
            except (KeyError, IndexError, TypeError, ValueError):
                return []
    for post in sorted(rows, key=lambda p: p["slot"]):
        if post.get("status") != "pending" or post.get("review_action"):
            continue
        options = post.get("options") or []
        rejected = set(post.get("automatic_rejected_urls") or [])
        candidates = [(i, o) for i, o in enumerate(options)
                      if isinstance(o, dict) and o.get("article_url") not in rejected
                      and eligible_option(o, edition, mode)]
        candidates.sort(key=lambda pair: pair[1]["independent_editorial_review"]["interest"], reverse=True)
        candidates = [(i, o) for i, o in candidates if o.get("article_url") not in used]
        recovery_round = 0
        while recovery_round <= max(0, int(max_recovery_rounds)):
            if not candidates:
                verified = set()
                rejected_indices = set()
            else:
                try:
                    result = refresh([o for _, o in candidates], edition)
                    if isinstance(result, dict):
                        rejected_indices = {index for index in result.get("rejected_indices", [])
                                            if type(index) is int and 0 <= index < len(candidates)}
                        result = result.get("verified_indices", result.get("verified", []))
                    else:
                        rejected_indices = None
                    verified = {
                        index for index in result or []
                        if type(index) is int and 0 <= index < len(candidates)
                    }
                    if rejected_indices is None:
                        rejected_indices = set(range(len(candidates))) - verified
                except Exception as exc:
                    # A rate limit, timeout, or malformed provider response is
                    # a reason to retry later, never a reason to approve.
                    post["automatic_revalidation_error"] = type(exc).__name__
                    break
            choice = next(((i, o) for j, (i, o) in enumerate(candidates) if j in verified), None)
            if choice:
                i, option = choice
                stamp = datetime.now(timezone.utc).isoformat()
                post.pop("automatic_revalidation_error", None)
                option["publication_revalidated_at"] = stamp
                option["publication_revalidation_version"] = PUBLICATION_REVALIDATION_VERSION
                post["publication_revalidated_at"] = stamp
                post["publication_revalidation_version"] = PUBLICATION_REVALIDATION_VERSION
                used.add(option["article_url"])
                choices.append((post, i))
                break

            if candidates and len(verified | rejected_indices) < len(candidates):
                # Missing model rows remain eligible for a later review.
                post["automatic_revalidation_error"] = "incomplete_review"
                break
            if candidates:
                rejected_urls = post.setdefault("automatic_rejected_urls", [])
                for _index, rejected in candidates:
                    url = rejected.get("article_url")
                    if url and url not in rejected_urls:
                        rejected_urls.append(url)
            if recover is None or recovery_round >= max(0, int(max_recovery_rounds)):
                break
            try:
                recovered = recover(post, set(used) | set(post.get("automatic_rejected_urls") or []), edition) or []
            except Exception as exc:
                post["automatic_recovery_error"] = type(exc).__name__
                break
            if not isinstance(recovered, (list, tuple)):
                break
            existing_urls = {o.get("article_url") for o in options if isinstance(o, dict)}
            added = []
            for candidate in recovered:
                if (isinstance(candidate, dict) and candidate.get("article_url")
                        and candidate["article_url"] not in existing_urls):
                    options.append(candidate)
                    existing_urls.add(candidate["article_url"])
                    added.append(candidate)
            if not added:
                break
            recovery_round += 1
            candidates = [(i, o) for i, o in enumerate(options)
                          if isinstance(o, dict) and o.get("article_url") not in post.get("automatic_rejected_urls", [])
                          and o.get("article_url") not in used and eligible_option(o, edition, mode)]
            candidates.sort(key=lambda pair: pair[1]["independent_editorial_review"]["interest"], reverse=True)
    return choices
