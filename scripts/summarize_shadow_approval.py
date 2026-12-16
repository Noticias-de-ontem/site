"""Summarize shadow recommendations against explicitly confirmed human choices.

This command is read-only. It never approves, publishes, or changes any post.
"""

import argparse
import json
from datetime import date, timedelta
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from editorial_calendar import is_calendar_edition

FIRST_EDITION = date(2026, 10, 23)


def _story_key(option):
    url = str(option.get("article_url") or "").strip().rstrip("/").casefold()
    year = str(option.get("year") or "").strip()
    title = str(option.get("title") or "").strip().casefold()
    return ("url", url, year) if url else ("title", title, year)


def summarize(posts, as_of, window_days=30):
    start = as_of - timedelta(days=window_days - 1)
    eligible, concordant, critical = [], 0, 0
    for post in posts:
        if (not isinstance(post, dict) or post.get("lang", "pt") != "pt"
                or not is_calendar_edition(post)):
            continue
        try:
            post_date = date.fromisoformat(str(post.get("date", "")))
        except ValueError:
            continue
        recommendation = post.get("shadow_recommendation")
        if (post_date < start or post_date > as_of or post_date < FIRST_EDITION
                or not isinstance(recommendation, dict) or not recommendation.get("title")
                or recommendation.get("algorithm_version") != "independent-interest-v2"
                or recommendation.get("edition") != post_date.isoformat()
                or post.get("approval_source") == "automatic"
                or post.get("human_choice_confirmed") is not True
                or post.get("shadow_review_completed") is not True
                or str(post.get("status", "")).lower() not in {"approved", "published"}):
            continue
        options = post.get("options") or []
        try:
            selected = options[int(post.get("selected_option", 0) or 0)]
        except (IndexError, TypeError, ValueError):
            continue
        eligible.append(post)
        human_choice = _story_key(selected)
        ai_choice = _story_key(recommendation)
        if human_choice == ai_choice:
            concordant += 1
        if post.get("shadow_critical_error") is True:
            critical += 1

    total = len(eligible)
    agreement = concordant / total if total else None
    days_covered = len({str(post.get("date", "")) for post in eligible})
    return {
        "window_start": start.isoformat(),
        "window_end": as_of.isoformat(),
        "confirmed_comparisons": total,
        "days_covered": days_covered,
        "concordant": concordant,
        "concordance_rate": round(agreement, 4) if agreement is not None else None,
        "critical_errors": critical,
        "meets_experimental_threshold": bool(
            total and days_covered >= window_days and agreement >= 0.90 and critical == 0
        ),
        "note": "This report does not change approval settings.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--posts", default="pending_posts.json")
    parser.add_argument("--as-of", default=date.today().isoformat())
    parser.add_argument("--window-days", type=int, default=30)
    args = parser.parse_args()
    as_of = date.fromisoformat(args.as_of)
    if args.window_days < 1:
        parser.error("--window-days tem de ser pelo menos 1")
    posts = json.loads(Path(args.posts).read_text(encoding="utf-8"))
    from editorial_approval import approval_mode
    report = summarize(posts, as_of, args.window_days)
    report["approval_mode"] = approval_mode(posts, as_of)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
