"""Read-only quality summary for one Portuguese review date.

The audit deliberately stays deterministic.  It checks the evidence and the
artifacts that are present in the queue, while leaving semantic judgements to
the editorial pipeline.  Missing legacy metadata is reported as a warning so
that old publications do not become indistinguishable from a failed new
edition.
"""

import argparse
import json
import re
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

try:  # Running the file directly puts ``scripts`` on sys.path.
    from summarize_shadow_approval import summarize
except ModuleNotFoundError:  # Importing it as ``scripts.audit_editorial_day`` in tests.
    from scripts.summarize_shadow_approval import summarize

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from editorial_calendar import (
    EDITORIAL_PIPELINE_VERSION,
    EDITORIAL_SELECTION_VERSION,
    is_calendar_edition,
)
from editorial_copy_rules import (
    changes_future_to_completed,
    external_suggestion_key,
    has_editorial_metadata_artifact,
    has_relative_time,
    has_truncated_headline,
    has_unfinished_sentence,
    headline_exceeds_limit,
    headline_needs_concision,
    headline_summary_share_subject,
    reviewed_interest_tier,
    specific_headline,
)
from editorial_copy_rules import source_title_matches as _source_title_matches
from en_sync import is_valid_article_url

_TEXT_FIELDS = ("title", "summary", "caption", "overlay_description")
_EN_TEXT_FIELDS = ("title_en", "summary_en", "body_en", "caption_en")
_TEXT_ARTIFACT_RE = re.compile(
    r"(?:\ufffd|\.\.\.|…|Ã[\u0080-\u00ff]|Â[\u0080-\u00bf]|"
    r"â(?:€|€™|€œ|€\x9d)|ð[\u0080-\u00ff])"
)
_TRUNCATED_TITLE_RE = re.compile(r"(?:\.\.\.|…|\s(?:e|ou|de|do|da|dos|das|para|com|por)$)", re.IGNORECASE)
def _has_text_artifact(value):
    return bool(_TEXT_ARTIFACT_RE.search(str(value or "")))


def _is_local_reference(value):
    value = str(value or "").strip()
    return bool(value) and not re.match(r"^[a-z][a-z0-9+.-]*://", value, re.IGNORECASE)


def _path_exists(value, root):
    path = Path(str(value))
    if not path.is_absolute():
        path = root / path
    try:
        return path.is_file()
    except OSError:
        return False


def _valid_url_reference(value):
    """Accept a documented HTTP(S) page or feed reference for a suggestion."""
    try:
        parsed = urlparse(str(value or "").strip())
        return (parsed.scheme.lower() in {"http", "https"} and bool(parsed.hostname)
                and not parsed.username and not parsed.password)
    except ValueError:
        return False


def _suggestion_evidence_issue(suggestion, target):
    """Return a deterministic evidence failure for a new external suggestion.

    The producer has three explicit suggestion schemas.  This check stays
    structural and does not attempt to judge editorial interest.  Wikipedia
    anniversaries use the feed plus the page URL as their date evidence, while
    model-proposed anniversaries must carry the independently fetched excerpt.
    """
    if not isinstance(suggestion, dict):
        return "external_suggestion_not_an_object"
    suggestion_type = str(suggestion.get("suggestion_type") or "").strip().lower()
    if suggestion_type not in {"anniversary", "contextual", "archive"}:
        return "external_suggestion_unknown_type"
    if not str(suggestion.get("title") or "").strip():
        return "external_suggestion_missing_title"
    if not _valid_url_reference(suggestion.get("source_url")):
        return "external_suggestion_missing_valid_source_url"

    if suggestion_type == "anniversary":
        try:
            historical = date.fromisoformat(str(suggestion.get("historical_date") or ""))
            year = int(str(suggestion.get("year") or ""))
        except (TypeError, ValueError):
            return "anniversary_missing_historical_date"
        if (historical.year != year or historical.year >= target.year
                or (historical.month, historical.day) != (target.month, target.day)):
            return "anniversary_historical_date_mismatch"
        source_type = str(suggestion.get("source_type") or "").strip().lower()
        if source_type == "ai_verified_source":
            if not str(suggestion.get("date_evidence") or "").strip():
                return "anniversary_ai_missing_date_evidence"
        elif source_type == "wikipedia_onthisday":
            if not _valid_url_reference(suggestion.get("date_source_url")):
                return "anniversary_wikipedia_missing_date_source"
        else:
            return "anniversary_unknown_source_type"
        if (suggestion.get("source_verified") is not True
                or not str(suggestion.get("date_evidence") or "").strip()
                or not str(suggestion.get("source_excerpt") or "").strip()):
            return "anniversary_missing_verified_source_evidence"
        return None

    if suggestion_type == "archive":
        try:
            published = date.fromisoformat(str(suggestion.get("source_news_date") or "")[:10])
        except (TypeError, ValueError):
            return "archive_missing_source_news_date"
        if (published.year >= target.year
                or (published.month, published.day) != (target.month, target.day)):
            return "archive_source_news_date_mismatch"
        if not str(suggestion.get("source_date_evidence") or "").strip():
            return "archive_missing_source_date_evidence"
        if str(suggestion.get("source_type") or "").strip().lower() != "verified_archive":
            return "archive_unknown_source_type"
        return None

    context_evidence = suggestion.get("context_evidence")
    if not isinstance(context_evidence, dict):
        return "contextual_missing_context_evidence"
    required = ("event_anchor", "anchor_kind", "historical_quote", "current_quote")
    if any(not str(context_evidence.get(key) or "").strip() for key in required):
        return "contextual_incomplete_context_evidence"
    if context_evidence.get("anchor_kind") not in {"event", "measure", "process"}:
        return "contextual_invalid_anchor_kind"
    if not _valid_url_reference(suggestion.get("current_event_url")):
        return "contextual_missing_current_event_url"
    try:
        date.fromisoformat(str(suggestion.get("current_context_seen_date") or "")[:10])
    except (TypeError, ValueError):
        return "contextual_missing_current_context_date"
    return None


def _translation_pair(posts, post):
    if post.get("lang", "pt") != "pt":
        return None
    wanted = str(post.get("id") or "").replace("pt_", "en_", 1)
    return next((candidate for candidate in posts
                 if isinstance(candidate, dict) and candidate.get("id") == wanted), None)


def has_verified_target_date(option, target):
    """Return whether an option carries explicit, target-matching date proof.

    A boolean flag alone is not evidence: the source date must be parseable,
    earlier than the requested edition, and fall on the same calendar day.  If
    the option also records a year, that value must agree with the source date.
    Missing metadata is left missing; this helper never derives or fills it.
    """
    if not isinstance(option, dict) or not hasattr(target, "year"):
        return False
    if (option.get("source_news_date_verified") is not True
            or not str(option.get("source_date_evidence") or "").strip()):
        return False
    try:
        published = date.fromisoformat(str(option.get("source_news_date") or "")[:10])
    except (TypeError, ValueError):
        return False
    if (published.year >= target.year
            or (published.month, published.day) != (target.month, target.day)):
        return False
    recorded_year = str(option.get("year") or "").strip()
    return not recorded_year or recorded_year == str(published.year)


def shadow_recommendation_issue(recommendation, options, target, *, slot=None):
    """Return a deterministic issue for a persisted shadow recommendation.

    ``comparison_slots`` and ``compared_options`` were added after the first
    comparative-selection rollout.  They are validated when present, while
    older records remain readable as long as their original identity/evidence
    fields still match the selected option.
    """
    if not isinstance(recommendation, dict) or not isinstance(options, list):
        return "missing_comparative_recommendation"
    if (recommendation.get("edition") != target.isoformat()
            or recommendation.get("comparison_algorithm_version") not in {
                "comparative-selection-v3", "comparative-selection-v4", "comparative-selection-v5"}):
        return "outdated_comparative_recommendation"
    index = recommendation.get("selected_option")
    if type(index) is not int or not 0 <= index < len(options) or not isinstance(options[index], dict):
        return "invalid_comparative_option"
    option = options[index]
    if (not is_valid_article_url(option.get("article_url"))
            or recommendation.get("article_url") != option.get("article_url")
            or recommendation.get("title") != option.get("title")
            or not str(recommendation.get("reason") or "").strip()
            or not str(recommendation.get("factual_justification") or "").strip()):
        return "invalid_comparative_evidence"

    compared = recommendation.get("compared_options")
    compared_slots = None
    if compared is not None:
        if not isinstance(compared, list) or not compared:
            return "invalid_comparative_scope"
        compared_indices = {}
        for item in compared:
            if (not isinstance(item, dict) or type(item.get("slot")) is not int
                    or type(item.get("selected_option")) is not int
                    or item["slot"] not in (1, 2) or not 0 <= item["selected_option"] < 5):
                return "invalid_comparative_scope"
            indices = compared_indices.setdefault(item["slot"], set())
            if item["selected_option"] in indices:
                return "invalid_comparative_scope"
            indices.add(item["selected_option"])
        if any(indices != set(range(len(indices))) for indices in compared_indices.values()):
            return "invalid_comparative_scope"
        if slot is not None and (slot not in compared_indices
                                 or compared_indices[slot] != set(range(len(options)))):
            return "invalid_comparative_scope"
        compared_slots = list(compared_indices)

    declared_slots = recommendation.get("comparison_slots")
    if declared_slots is not None:
        if (not isinstance(declared_slots, list)
                or any(type(slot) is not int for slot in declared_slots)
                or not declared_slots
                or len(set(declared_slots)) != len(declared_slots)):
            return "invalid_comparative_scope"
        declared_slots = sorted(declared_slots)
        if compared_slots is not None and sorted(set(compared_slots)) != declared_slots:
            return "invalid_comparative_scope"

    declared_scope = str(recommendation.get("comparison_scope") or "").strip()
    if declared_scope and not declared_slots:
        return "invalid_comparative_scope"
    if declared_scope and declared_slots:
        expected_scope = "single_slot" if len(declared_slots) == 1 else "two_slots" if declared_slots == [1, 2] else "multi_slot"
        if declared_scope != expected_scope:
            return "invalid_comparative_scope"
    return None


def _comparison_issue(post, target):
    """Check that a current edition has a usable comparative recommendation."""
    return shadow_recommendation_issue(
        post.get("shadow_recommendation"), post.get("options"), target, slot=post.get("slot"),
    )


def audit_day(posts, target, *, project_root=None, allow_missing_external_suggestions=False):
    """Audit the two slots for ``target`` without mutating the queue.

    ``issues`` are deterministic failures that make an edition unsafe to
    publish. ``warnings`` identify evidence that the queue cannot prove, most
    commonly metadata absent from a legacy publication.  Only issues affect
    ``complete`` and ``--strict``.
    """
    entries = [post for post in posts if isinstance(post, dict)
               and post.get("lang", "pt") == "pt" and post.get("date") == target.isoformat()
               and is_calendar_edition(post)]
    by_slot = defaultdict(list)
    issues = []
    warnings = []
    metadata_artifacts = []
    unique_stories = set()
    verified_dates = 0
    images_present = 0
    images_with_provenance = 0
    images_waiting_for_approval = 0
    source_matches = 0
    source_checks = 0
    clean_text_options = 0
    interest_tiers = []
    translation_pairs_checked = 0
    translation_pairs_matching = 0
    root = Path(project_root or Path.cwd())
    for post in entries:
        try:
            slot = int(post.get("slot", 0) or 0)
        except (TypeError, ValueError):
            slot = 0
            issues.append("invalid_slot_number")
        by_slot[slot].append(post)
        post_status = str(post.get("status", "pending")).strip().lower()
        legacy_terminal = (post_status in {"approved", "published"}
                           and post.get("editorial_pipeline_version") != EDITORIAL_PIPELINE_VERSION)
        if (str(post.get("status", "pending")).lower() == "pending"
                and post.get("editorial_pipeline_version") != EDITORIAL_PIPELINE_VERSION):
            issues.append(f"slot_{slot}_uses_an_outdated_editorial_pipeline")
        if (str(post.get("status", "pending")).lower() == "pending"
                and post.get("editorial_selection_version") == EDITORIAL_SELECTION_VERSION):
            comparison_issue = _comparison_issue(post, target)
            if comparison_issue:
                issues.append(f"slot_{slot}_{comparison_issue}")
        options = post.get("options") or []
        if len(options) != 5:
            marker = f"slot_{slot}_has_{len(options)}_options"
            (warnings if legacy_terminal else issues).append(marker)
        try:
            selected_index = int(post.get("selected_option", 0) or 0)
        except (TypeError, ValueError):
            selected_index = -1
        for option_index, option in enumerate(options):
            if not isinstance(option, dict):
                issues.append(f"slot_{slot}_contains_non_object_option")
                continue
            title = str(option.get("title") or "").strip()
            if not title:
                issues.append(f"slot_{slot}_has_empty_title")
            else:
                if _TRUNCATED_TITLE_RE.search(title) or has_truncated_headline(title):
                    marker = f"slot_{slot}_has_truncated_title"
                    (warnings if legacy_terminal else issues).append(marker)
                if headline_exceeds_limit(title):
                    marker = f"slot_{slot}_has_title_over_70_characters"
                    (warnings if legacy_terminal else issues).append(marker)
                elif headline_needs_concision(title):
                    warnings.append(f"slot_{slot}_has_title_over_60_characters")
                if str(post.get("status", "pending")).lower() == "pending":
                    if not specific_headline(title):
                        issues.append(f"slot_{slot}_option_has_nonspecific_headline")
                    if (not headline_summary_share_subject(title, option.get("summary"))
                            and option.get("headline_fact_alignment_verified") is not True):
                        issues.append(f"slot_{slot}_option_has_unverified_headline_focus")
                    tier = reviewed_interest_tier(option)
                    interest_tiers.append(tier)
                    if tier is None:
                        issues.append(f"slot_{slot}_option_has_unverified_interest_tier")
                generated_text = [option.get(field) for field in _TEXT_FIELDS]
                generated_text.extend(option.get(field) for field in _EN_TEXT_FIELDS
                                      if option.get(field))
                relevance = option.get("relevance") if isinstance(option.get("relevance"), dict) else {}
                review = option.get("independent_editorial_review") if isinstance(
                    option.get("independent_editorial_review"), dict) else {}
                artifact_fields = [name for name, value in (("relevance.justification", relevance.get("justification")),
                                                           ("independent_editorial_review.reason", review.get("reason")))
                                   if has_editorial_metadata_artifact(value)]
                if artifact_fields:
                    marker = f"slot_{slot}_has_editorial_metadata_artifact"
                    (warnings if legacy_terminal else issues).append(marker)
                    metadata_artifacts.append({"slot": slot, "option": option_index, "fields": artifact_fields})
                if changes_future_to_completed(option.get("source_headline"), option.get("source_news_date"),
                                               *(option.get(key) for key in ("title", "summary", "caption", "overlay_description"))):
                    issues.append(f"slot_{slot}_changes_scheduled_action_to_completed")
                if any(_has_text_artifact(value) for value in generated_text):
                    marker = f"slot_{slot}_has_text_encoding_or_truncation_artifact"
                    (warnings if legacy_terminal else issues).append(marker)
                elif str(post.get("status", "pending")).lower() == "pending" and any(
                        has_unfinished_sentence(option.get(field))
                        for field in ("summary", "caption", "overlay_description")
                        if field != "overlay_description" or option.get(field) != title):
                    issues.append(f"slot_{slot}_has_incomplete_copy")
                elif str(post.get("status", "pending")).lower() == "pending" and any(
                        has_relative_time(option.get(field)) for field in _TEXT_FIELDS):
                    issues.append(f"slot_{slot}_has_relative_time_reference")
                else:
                    clean_text_options += 1

            source_match = _source_title_matches(option)
            if source_match is False:
                marker = f"slot_{slot}_option_source_title_mismatch"
                (warnings if legacy_terminal else issues).append(marker)
            elif source_match is True:
                source_matches += 1
                source_checks += 1
            elif option.get("source_headline"):
                warnings.append(f"slot_{slot}_option_source_title_not_checkable")

            url = str(option.get("article_url") or "").strip().rstrip("/").casefold()
            if not is_valid_article_url(option.get("article_url")):
                if str(post.get("status", "pending")).lower() == "pending":
                    issues.append(f"slot_{slot}_option_missing_valid_source_url")
                else:
                    warnings.append(f"slot_{slot}_legacy_source_url_missing")
            year = str(option.get("year") or "").strip()
            story_key = ("url", url, year) if url else ("title", title.casefold(), year)
            unique_stories.add(story_key)
            valid_day = has_verified_target_date(option, target)
            if valid_day:
                verified_dates += 1
            else:
                marker = f"slot_{slot}_option_missing_verified_target_date"
                # New pending editions must prove every candidate date.  A
                # published/approved legacy row may predate these fields; keep
                # it visible as an explicit warning instead of invalidating a
                # previously published edition or inventing a date.
                if post_status == "pending":
                    issues.append(marker)
                else:
                    warnings.append(marker)
            image_reference = bool(
                option.get("image_url") or option.get("local_image_path") or option.get("local_background_path")
            )
            # Review entries are intentionally text-only.  Once a human has
            # approved a slot, only its selected option must have a prepared
            # cover before publication; alternatives remain text candidates.
            image_required = post_status in {
                "approved", "published", "in_progress", "incomplete", "manual_attention"
            } and option_index == selected_index
            if image_reference:
                images_present += 1
            elif image_required:
                issues.append(f"slot_{slot}_option_missing_image_reference")
            elif post_status == "pending":
                images_waiting_for_approval += 1

            local_image = option.get("local_image_path")
            local_background = option.get("local_background_path")
            if local_image and not _path_exists(local_image, root):
                marker = f"slot_{slot}_option_local_image_missing"
                (warnings if legacy_terminal else issues).append(marker)
            if local_background and not _path_exists(local_background, root):
                marker = f"slot_{slot}_option_local_background_missing"
                (warnings if legacy_terminal else issues).append(marker)
            if image_reference:
                if option.get("background_source_url"):
                    images_with_provenance += 1
                else:
                    # A published legacy image may predate provenance fields.
                    # It remains visible in the report without failing a new
                    # edition unless it is still pending in the current queue.
                    if (image_required and post_status != "published") or post_status in {
                            "pending", "in_progress", "incomplete", "manual_attention"}:
                        marker = f"slot_{slot}_option_missing_image_provenance"
                        (warnings if legacy_terminal else issues).append(marker)
                    else:
                        warnings.append(f"slot_{slot}_published_image_provenance_unknown")

        pair = _translation_pair(posts, post)
        if pair is not None and str(post.get("status", "pending")).lower() in {
                "approved", "published", "in_progress", "incomplete", "manual_attention"}:
            translation_pairs_checked += 1
            try:
                pt_index = int(post.get("selected_option", 0) or 0)
                en_index = int(pair.get("selected_option", 0) or 0)
                pt_option = (post.get("options") or [])[pt_index]
                en_option = (pair.get("options") or [])[en_index]
            except (TypeError, ValueError, IndexError):
                issues.append(f"slot_{slot}_translation_selected_option_missing")
            else:
                same_source = (
                    str(pt_option.get("article_url") or "").rstrip("/").casefold()
                    == str(en_option.get("article_url") or "").rstrip("/").casefold()
                    and str(pt_option.get("year") or "") == str(en_option.get("year") or "")
                )
                if same_source:
                    translation_pairs_matching += 1
                else:
                    issues.append(f"slot_{slot}_translation_source_mismatch")
                if not str(en_option.get("title") or "").strip():
                    issues.append(f"slot_{slot}_translation_missing_title")
    if sorted(by_slot) != [1, 2] or any(len(by_slot[slot]) != 1 for slot in by_slot):
        issues.append("day_does_not_have_exactly_one_entry_per_slot")
    if len(unique_stories) != 10:
        marker = f"only_{len(unique_stories)}_distinct_stories_for_10_options"
        legacy_terminal_day = bool(entries) and all(
            str(post.get("status", "pending")).strip().lower() in {"approved", "published"}
            and post.get("editorial_pipeline_version") != EDITORIAL_PIPELINE_VERSION
            for post in entries
        )
        (warnings if legacy_terminal_day else issues).append(marker)
    if len(entries) != 2:
        issues.append(f"day_has_{len(entries)}_entries_instead_of_2")
    if len(interest_tiers) == 10 and (interest_tiers.count("high") < 8
                                      or interest_tiers.count("lower_relevance") > 2):
        # A lower-interest but fully evidenced story is still an honest
        # candidate when it is the best valid option for the slot.  Keep the
        # distribution visible without turning it into a fabricated-filler
        # failure; selection/fact gates remain critical above.
        warnings.append("day_has_insufficient_high_interest_options")
    for post in entries:
        suggestions = post.get("external_suggestions") or []
        suggestion_keys = {external_suggestion_key(item) for item in suggestions} - {""}
        count = len(suggestions)
        if count != 3:
            marker = f"slot_{post.get('slot')}_has_{count}_external_suggestions"
            post_status = str(post.get("status", "pending")).strip().lower()
            legacy_terminal = (post_status in {"approved", "published"}
                               and post.get("editorial_pipeline_version") != EDITORIAL_PIPELINE_VERSION)
            isolated_empty_reserve = count == 0 and allow_missing_external_suggestions
            (warnings if legacy_terminal or isolated_empty_reserve else issues).append(marker)
        elif len(suggestion_keys) != 3:
            marker = f"slot_{post.get('slot')}_has_duplicate_external_suggestions"
            post_status = str(post.get("status", "pending")).strip().lower()
            legacy_terminal = (post_status in {"approved", "published"}
                               and post.get("editorial_pipeline_version") != EDITORIAL_PIPELINE_VERSION)
            (warnings if legacy_terminal else issues).append(marker)
        post_status = str(post.get("status", "pending")).strip().lower()
        current_pipeline = post.get("editorial_pipeline_version") == EDITORIAL_PIPELINE_VERSION
        enforce_suggestion_evidence = current_pipeline and post_status in {
            "pending", "approved", "in_progress", "incomplete", "manual_attention"
        }
        for suggestion in suggestions:
            evidence_issue = _suggestion_evidence_issue(suggestion, target)
            if evidence_issue:
                marker = f"slot_{post.get('slot')}_{evidence_issue}"
                if enforce_suggestion_evidence:
                    issues.append(marker)
                else:
                    warnings.append(marker)
    return {
        "target_date": target.isoformat(),
        "entries": len(entries),
        "slots": {str(slot): {"entries": len(rows),
                              "options": len(rows[0].get("options") or []) if rows else 0,
                              "external_suggestions": len(rows[0].get("external_suggestions") or []) if rows else 0}
                  for slot, rows in sorted(by_slot.items())},
        "distinct_stories_across_slots": len(unique_stories),
        "options_with_verified_target_date": verified_dates,
        "options_with_image_reference": images_present,
        "options_with_image_provenance": images_with_provenance,
        "options_waiting_for_approval_image": images_waiting_for_approval,
        "options_with_source_title_match": source_matches,
        "options_with_clean_text": clean_text_options,
        "translation_pairs_checked": translation_pairs_checked,
        "translation_pairs_matching": translation_pairs_matching,
        "complete": not issues,
        "issues": sorted(set(issues)),
        "warnings": sorted(set(warnings)),
        "metadata_artifacts": metadata_artifacts,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", action="append", required=True, type=date.fromisoformat)
    parser.add_argument("--posts", default="pending_posts.json")
    parser.add_argument("--strict", action="store_true",
                        help="Return a failing exit code when any date is incomplete.")
    args = parser.parse_args()
    posts = json.loads(Path(args.posts).read_text(encoding="utf-8"))
    if not isinstance(posts, list):
        raise SystemExit("pending_posts.json must contain a list")
    project_root = Path(args.posts).resolve().parent
    from editorial_approval import approval_mode
    report = {
        "days": [audit_day(posts, target, project_root=project_root) for target in args.date],
        "shadow_approval_window": summarize(posts, max(args.date), 30),
        "automatic_approval_enabled": approval_mode(posts, max(args.date)) in {"partial", "autonomous"},
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.strict and any(not day["complete"] for day in report["days"]):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
