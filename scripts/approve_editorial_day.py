"""Review today's pending editions for optional automatic approval."""

import argparse
import copy
import json
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from editorial_approval import approval_mode, approval_plan, certify_automatic_approval
from editorial_calendar import is_calendar_edition


def refresh(options, edition, *, detailed=False):
    # Import the provider only when automatic approval is enabled and eligible.
    from pregenerator import get_current_portugal_news_context, nvidia_pool, _story_tokens
    from editorial_steps import decisions

    current = get_current_portugal_news_context()
    records = []
    for option in options:
        words = _story_tokens(option["title"])
        related = sorted(current, key=lambda a: len(words & _story_tokens(a["title"])), reverse=True)
        context = [a for a in related[:8] if len(words & _story_tokens(a["title"])) >= 2]
        records.append({"headline": option["source_headline"], "excerpt": option["editorial_source_excerpt"],
                        "proposed_title": option["title"], "summary": option["summary"],
                        "previous_review": option["independent_editorial_review"], "current_context": context,
                        "_analysis_model": option["independent_editorial_review"].get("model")
                        or option.get("editorial_analysis_model", "")})
    prompt = f"""Independently recheck each historical article for the edition on day {edition.day} of month {edition.month}.
Use only its evidence. Verify the proposed headline and summary against the source, including
actor, status, scope and numbers. Reject claims that falsely present expired decisions as active,
unsupported claims, opinion, routine
events and weak interest for Portugal. International events need exceptional relevance. A past
event can merit attention through documented historical importance, collective impact at the time
or lasting consequences. Publication dates have already been checked and precede the edition.
Current context is a set of possible links, not proof
of relevance. Use it only when the connection is supported and distinguish observation dates from
publication dates. Return idx, verified (boolean), and reason. If evidence is insufficient return verified=false."""
    def valid(row):
        row.setdefault("edition", edition.isoformat())
        return (row.get("edition") == edition.isoformat() and type(row.get("verified")) is bool
                and isinstance(row.get("reason"), str) and bool(row["reason"].strip()))
    # Reuse an independent check within the hour, then obtain fresh evidence.
    window = datetime.now(ZoneInfo("UTC")).strftime("%Y%m%d%H")
    rows = decisions(nvidia_pool, "automatic_audit_" + window, edition, "pt", prompt, records, valid, 4,
                     independent=True, allow_unresolved=True)
    verified = [row["idx"] for row in rows if row["verified"]]
    if detailed:
        return {"verified_indices": verified, "rejected_indices": [row["idx"] for row in rows if not row["verified"]]}
    return verified


def build_reserve_recovery(posts):
    """Build a bounded callback that retrieves candidates beyond five options.

    The callback keeps a per-edition reserve in memory for the current workflow
    run. It uses the same progressive archive selector as daily generation and
    prepares only text for the candidate requested by the approval planner.
    A later recovery round therefore continues through the remaining ranked
    sources without creating covers before a recommendation is approved.
    """
    cache = {}

    def recover(post, excluded_urls, edition):
        key = (post.get("lang", "pt"), edition.isoformat())
        state = cache.get(key)
        if state is None:
            from pregenerator import (
                PREGENERATOR_SOURCE_MODE,
                _edition_batches,
                build_selected_history,
                prepare_options_for_review,
                rank_all_stories_for_day,
            )

            waves = _edition_batches(edition, "pt", PREGENERATOR_SOURCE_MODE)
            first_wave = next(waves, [])
            if not first_wave:
                cache[key] = {"candidates": [], "matching_news": []}
                return []
            existing = [
                option
                for entry in posts
                if entry.get("lang", "pt") == "pt" and entry.get("date") == edition.isoformat()
                and is_calendar_edition(entry)
                for option in entry.get("options") or []
            ]
            ranked = rank_all_stories_for_day(
                first_wave,
                "pt",
                selected_history=build_selected_history(posts, lang="pt"),
                current_date=edition,
                discovery_batches=waves,
                existing_options=existing,
            )
            cache[key] = {
                "candidates": list(ranked or []),
                "matching_news": first_wave,
                "prepare": prepare_options_for_review,
            }
            state = cache[key]

        candidates = state["candidates"]
        while candidates:
            candidate = candidates.pop(0)
            article_url = candidate.get("article_url")
            if not article_url or article_url in excluded_urls:
                continue
            prepared = state["prepare"](
                [candidate],
                "pt",
                edition.isoformat(),
                matching_news=state["matching_news"],
                selected_option_index=0,
                render_images=False,
            )
            if prepared:
                return prepared
        return []

    return recover


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--posts", default="pending_posts.json")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--date", type=date.fromisoformat, help="Data da edição a rever")
    args = parser.parse_args()
    path = Path(args.posts)
    posts = json.loads(path.read_text(encoding="utf-8"))
    original = copy.deepcopy(posts) if args.apply else None
    today = datetime.now(ZoneInfo("Europe/Lisbon")).date()
    edition = args.date or today
    if edition < today:
        parser.error("A aprovação automática não revê edições passadas.")
    if args.apply:
        certify_automatic_approval(posts, today)
    mode = approval_mode(posts, today)
    choices = approval_plan(posts, edition, mode, lambda options, day: refresh(options, day, detailed=True),
                            recover=build_reserve_recovery(posts))
    if args.apply:
        for post, index in choices:
            post.update(selected_option=index, status="approved", approval_source="automatic",
                        human_choice_confirmed=False, shadow_review_completed=False,
                        automatic_approved_at=datetime.now(ZoneInfo("Europe/Lisbon")).isoformat())
        if posts != original:
            temporary = path.with_suffix(path.suffix + ".tmp")
            temporary.write_text(json.dumps(posts, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            temporary.replace(path)
    print(f"Mode {mode}; {'approved' if args.apply else 'proposed'} slots: {len(choices)}")


if __name__ == "__main__":
    main()
