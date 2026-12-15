"""Read-only quality summary for one Portuguese review date."""

import argparse
import json
from collections import defaultdict
from datetime import date
from pathlib import Path

from summarize_shadow_approval import summarize

EDITORIAL_PIPELINE_VERSION = "2026-12-15.1"


def audit_day(posts, target):
    entries = [post for post in posts if isinstance(post, dict)
               and post.get("lang", "pt") == "pt" and post.get("date") == target.isoformat()]
    by_slot = defaultdict(list)
    issues = []
    unique_stories = set()
    verified_dates = 0
    images_present = 0
    for post in entries:
        slot = int(post.get("slot", 0) or 0)
        by_slot[slot].append(post)
        if (str(post.get("status", "pending")).lower() == "pending"
                and post.get("editorial_pipeline_version") != EDITORIAL_PIPELINE_VERSION):
            issues.append(f"slot_{slot}_uses_an_outdated_editorial_pipeline")
        options = post.get("options") or []
        if len(options) != 5:
            issues.append(f"slot_{slot}_has_{len(options)}_options")
        for option in options:
            if not isinstance(option, dict):
                issues.append(f"slot_{slot}_contains_non_object_option")
                continue
            title = str(option.get("title") or "").strip()
            if not title:
                issues.append(f"slot_{slot}_has_empty_title")
            url = str(option.get("article_url") or "").strip().rstrip("/").casefold()
            year = str(option.get("year") or "").strip()
            story_key = ("url", url, year) if url else ("title", title.casefold(), year)
            unique_stories.add(story_key)
            source_day = str(option.get("source_news_date") or "")[:10]
            try:
                published = date.fromisoformat(source_day)
                valid_day = (published.year < target.year and published.year == int(year)
                             and (published.month, published.day) == (target.month, target.day))
            except (TypeError, ValueError):
                valid_day = False
            if (valid_day and option.get("source_news_date_verified") is True
                    and bool(option.get("source_date_evidence"))):
                verified_dates += 1
            else:
                issues.append(f"slot_{slot}_option_missing_verified_target_date")
            if option.get("image_url") or option.get("local_image_path") or option.get("local_background_path"):
                images_present += 1
            else:
                issues.append(f"slot_{slot}_option_missing_image_reference")
    if sorted(by_slot) != [1, 2] or any(len(by_slot[slot]) != 1 for slot in by_slot):
        issues.append("day_does_not_have_exactly_one_entry_per_slot")
    if len(unique_stories) != 10:
        issues.append(f"only_{len(unique_stories)}_distinct_stories_for_10_options")
    if len(entries) != 2:
        issues.append(f"day_has_{len(entries)}_entries_instead_of_2")
    for post in entries:
        count = len(post.get("external_suggestions") or [])
        if count != 3:
            issues.append(f"slot_{post.get('slot')}_has_{count}_external_suggestions")

    return {
        "target_date": target.isoformat(),
        "entries": len(entries),
        "slots": {str(slot): {"entries": len(rows),
                              "options": len((rows[0].get("options") or [])) if rows else 0,
                              "external_suggestions": len((rows[0].get("external_suggestions") or [])) if rows else 0}
                  for slot, rows in sorted(by_slot.items())},
        "distinct_stories_across_slots": len(unique_stories),
        "options_with_verified_target_date": verified_dates,
        "options_with_image_reference": images_present,
        "complete": not issues,
        "issues": sorted(set(issues)),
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
    report = {
        "days": [audit_day(posts, target) for target in args.date],
        "shadow_approval_window": summarize(posts, max(args.date), 30),
        "automatic_approval_enabled": False,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.strict and any(not day["complete"] for day in report["days"]):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
