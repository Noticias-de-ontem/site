"""Evaluate automatic approval using reviewed evidence and a reversible switch."""

import os
import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from scripts.summarize_shadow_approval import summarize
from editorial_calendar import is_calendar_edition
from editorial_copy_rules import (has_incomplete_copy, has_relative_time, has_truncated_headline, has_unfinished_sentence,
                                 reviewed_interest_tier, specific_headline)


PUBLICATION_REVALIDATION_VERSION = "publication-revalidation-v1"
APPROVAL_CERTIFICATE = Path(__file__).with_name("editorial_runs") / "approval_activation.json"
APPROVAL_ALGORITHM = "independent-interest-v2"
_DEFAULT_REVALIDATION_MAX_AGE_HOURS = 36


def _automatic_approval_authorized():
    """Require the explicit operator opt-in for every automatic mode.

    A certificate path, an old workflow flag, or ``EDITORIAL_APPROVAL_MODE``
    alone is not authorization.  Keeping this gate independent of the mode
    prevents ``partial`` and ``autonomous`` from silently bypassing the same
    explicit operator decision required by ``auto``.
    """
    explicit = os.getenv("EDITORIAL_AUTO_APPROVAL_AUTHORIZED", "").strip().lower()
    return explicit in {"1", "true", "yes", "on"}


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
    if not 10 <= len(title) <= _max_editorial_title_length() or "\ufffd" in title or has_truncated_headline(title):
        return False, "headline is incomplete"
    if not option.get("summary") or not option.get("caption"):
        return False, "copy is incomplete"
    if (not specific_headline(title) or has_incomplete_copy(title)
            or any(has_unfinished_sentence(option.get(key)) or has_relative_time(option.get(key))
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
            or not _automatic_approval_authorized()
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
        if not _automatic_approval_authorized():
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
    if mode in {"partial", "autonomous"} and not _automatic_approval_authorized():
        return "shadow"
    return mode if mode in {"manual", "shadow", "partial", "autonomous"} else "manual"


def eligible_option(option, edition, mode):
    """Require independent evidence and complete text for a decision.

    Interest is a ranking signal, not a validity gate: an independently
    verified lower-interest story can still be the best honest option for a
    slot.  Cover attribution belongs to the publication revalidation gate, not
    to this pre-publication text decision.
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
        and option.get("summary") and option.get("caption")
    )


def _article_identity(value):
    return str(value or "").strip().rstrip("/").casefold()


def _recommended_option(post, options, edition, mode):
    """Resolve the persisted comparative recommendation without guessing."""
    if post.get("archive_scan_pending") is True:
        return None, "archive_scan_incomplete"
    recommendation = post.get("shadow_recommendation")
    if not isinstance(recommendation, dict):
        return None, "shadow_recommendation_missing"
    # A persisted recommendation is only an automatic-approval input when it
    # explicitly declares the shadow comparison contract.  ``algorithm_version``
    # alone describes the independent-interest review and is not proof that the
    # current comparative selector made this choice.
    if recommendation.get("mode") != "shadow":
        return None, "shadow_recommendation_mode_mismatch"
    if recommendation.get("algorithm_version") != APPROVAL_ALGORITHM:
        return None, "shadow_recommendation_algorithm_mismatch"
    if recommendation.get("comparison_algorithm_version") not in {
            "comparative-selection-v3", "comparative-selection-v4"}:
        return None, "shadow_recommendation_comparison_algorithm_mismatch"
    if recommendation.get("edition") != edition.isoformat():
        return None, "shadow_recommendation_edition_mismatch"
    index = recommendation.get("selected_option")
    if type(index) is not int or not 0 <= index < len(options):
        return None, "shadow_recommendation_index_invalid"
    option = options[index]
    if not isinstance(option, dict):
        return None, "shadow_recommendation_option_invalid"
    try:
        from scripts.audit_editorial_day import shadow_recommendation_issue
        shared_issue = shadow_recommendation_issue(recommendation, options, edition)
    except (ImportError, AttributeError, TypeError, ValueError):
        # A missing validator is a safety failure, never a reason to trust a
        # persisted recommendation by falling back to local heuristics.
        return None, "shadow_recommendation_validator_unavailable"
    if shared_issue:
        if shared_issue == "invalid_comparative_evidence":
            if (recommendation.get("article_url") != option.get("article_url")
                    or not _article_identity(recommendation.get("article_url"))):
                return None, "shadow_recommendation_url_mismatch"
            if recommendation.get("title") != option.get("title"):
                return None, "shadow_recommendation_title_mismatch"
            return None, "shadow_recommendation_evidence_invalid"
        issue_map = {
            "outdated_comparative_recommendation": "shadow_recommendation_comparison_algorithm_mismatch",
            "invalid_comparative_option": "shadow_recommendation_index_invalid",
            "invalid_comparative_scope": "shadow_recommendation_scope_invalid",
            "missing_comparative_recommendation": "shadow_recommendation_missing",
        }
        return None, issue_map.get(shared_issue, "shadow_recommendation_invalid")
    if not eligible_option(option, edition, mode):
        return None, "shadow_recommendation_option_ineligible"
    return (index, option), ""


def _refresh_result(result, count):
    """Normalize a verifier response and retain whether every row was answered."""
    all_indices = set(range(count))

    def parse_indices(values):
        if not isinstance(values, (list, tuple, set)):
            return set(), False
        parsed = set()
        valid = True
        for index in values:
            if type(index) is not int or index not in all_indices:
                valid = False
                continue
            if index in parsed:
                valid = False
                continue
            parsed.add(index)
        return parsed, valid

    if isinstance(result, dict):
        raw_verified = result.get("verified_indices", result.get("verified", []))
        verified, verified_valid = parse_indices(raw_verified)
        if "rejected_indices" not in result:
            return verified, all_indices - verified, verified_valid
        rejected, rejected_valid = parse_indices(result.get("rejected_indices"))
        complete = (verified_valid and rejected_valid and not verified & rejected
                    and verified | rejected == all_indices)
        return verified, rejected, complete
    verified, verified_valid = parse_indices(result)
    return verified, all_indices - verified, verified_valid


def _request_recovery_for_recomparison(post, excluded_urls, edition, mode, recover):
    """Fetch reserve material for a later comparison, never approve it here."""
    if recover is None:
        return False
    try:
        recovered = recover(post, set(excluded_urls), edition) or []
    except Exception as exc:
        post["automatic_recovery_error"] = type(exc).__name__
        return False
    if not isinstance(recovered, (list, tuple)):
        return False
    pending = []
    seen = set(excluded_urls)
    for candidate in recovered:
        if not isinstance(candidate, dict):
            continue
        url = _article_identity(candidate.get("article_url"))
        if not url or url in seen or not eligible_option(candidate, edition, mode):
            continue
        seen.add(url)
        pending.append(candidate)
    if not pending:
        return False
    # Keep the displayed five-option review intact.  A later comparative run
    # must attach a fresh shadow_recommendation before any recovered story can
    # be approved.
    post["automatic_recovery_candidates"] = pending
    post["automatic_recovery_pending"] = True
    return True


def approval_plan(posts, edition, mode, refresh, recover=None, *, max_recovery_rounds=2):
    """Revalidate exactly the persisted comparative recommendation.

    A fresh verifier never silently replaces a rejected recommendation with a
    higher-scoring option.  Reserve recovery is recorded for a later
    recomparison, while the current run remains pending until a new
    ``shadow_recommendation`` is persisted.
    """
    if mode not in {"partial", "autonomous"} or not _automatic_approval_authorized():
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
    if any(post.get("archive_scan_pending") is True for post in rows):
        for post in rows:
            if post.get("status") == "pending":
                post["automatic_revalidation_error"] = "archive_scan_incomplete"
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
        recommendation, reason = _recommended_option(post, options, edition, mode)
        if reason:
            post["automatic_revalidation_error"] = reason
            continue
        index, option = recommendation
        option_url = _article_identity(option.get("article_url"))
        if option_url in {_article_identity(url) for url in used}:
            post["automatic_revalidation_error"] = "shadow_recommendation_conflicts_with_approved_story"
            continue
        try:
            result = refresh([option], edition)
            verified, rejected_indices, complete = _refresh_result(result, 1)
        except Exception as exc:
            # A rate limit, timeout, or malformed provider response is a
            # reason to retry later, never a reason to approve.
            post["automatic_revalidation_error"] = type(exc).__name__
            continue
        if not complete:
            post["automatic_revalidation_error"] = "incomplete_review"
            continue
        if 0 in verified:
            stamp = datetime.now(timezone.utc).isoformat()
            post.pop("automatic_revalidation_error", None)
            option["publication_revalidated_at"] = stamp
            option["publication_revalidation_version"] = PUBLICATION_REVALIDATION_VERSION
            post["publication_revalidated_at"] = stamp
            post["publication_revalidation_version"] = PUBLICATION_REVALIDATION_VERSION
            used.add(option.get("article_url"))
            choices.append((post, index))
            continue
        post["automatic_revalidation_error"] = "shadow_recommendation_rejected"
        rejected_urls = post.setdefault("automatic_rejected_urls", [])
        if option.get("article_url") and option.get("article_url") not in rejected_urls:
            rejected_urls.append(option["article_url"])
        _request_recovery_for_recomparison(
            post,
            set(used) | set(rejected_urls),
            edition,
            mode,
            recover,
        )
    return choices
