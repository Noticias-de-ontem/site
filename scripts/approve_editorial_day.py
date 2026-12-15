"""Review today's pending editions for optional automatic approval."""

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from editorial_approval import approval_mode, approval_plan


def refresh(options, edition):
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
                        "previous_review": option["independent_editorial_review"], "current_context": context})
    prompt = f"""Independently recheck each article for publication on {edition.isoformat()}.
Use only its evidence. Verify the proposed headline and summary against the source, including
actor, status, scope and numbers. Reject expired decisions, unsupported claims, opinion, routine
events and weak interest for Portugal. International events need exceptional relevance. A past
event needs documented lasting significance. Current context is a set of possible links, not proof
of relevance. Use it only when the connection is supported and distinguish observation dates from
publication dates. Return idx, edition (copy {edition.isoformat()}),
verified (boolean), and reason. If evidence is insufficient return verified=false."""
    def valid(row):
        return (row.get("edition") == edition.isoformat() and type(row.get("verified")) is bool
                and isinstance(row.get("reason"), str) and bool(row["reason"].strip()))
    rows = decisions(nvidia_pool, "automatic_refresh", edition, "pt", prompt, records, valid, 4,
                     independent=True, allow_unresolved=True)
    return [row["idx"] for row in rows if row["verified"]]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--posts", default="pending_posts.json")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    path = Path(args.posts)
    posts = json.loads(path.read_text(encoding="utf-8"))
    today = datetime.now(ZoneInfo("Europe/Lisbon")).date()
    mode = approval_mode()
    choices = approval_plan(posts, today, mode, refresh)
    if args.apply:
        for post, index in choices:
            post.update(selected_option=index, status="approved", approval_source="automatic",
                        human_choice_confirmed=False, shadow_review_completed=False,
                        automatic_approved_at=datetime.now(ZoneInfo("Europe/Lisbon")).isoformat())
        if choices:
            path.write_text(json.dumps(posts, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Mode {mode}; {'approved' if args.apply else 'proposed'} slots: {len(choices)}")


if __name__ == "__main__":
    main()
