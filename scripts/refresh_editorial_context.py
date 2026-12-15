"""Refresh current-event suggestions for today's pending Portuguese editions."""

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--posts", default="pending_posts.json")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    from pregenerator import generate_archive_contextual_suggestions, generate_external_day_suggestions

    today = datetime.now(ZoneInfo("Europe/Lisbon")).date()
    path = Path(args.posts)
    posts = json.loads(path.read_text(encoding="utf-8"))
    pending = [p for p in posts if isinstance(p, dict) and p.get("lang", "pt") == "pt"
               and p.get("date") == today.isoformat() and p.get("status") == "pending"
               and not p.get("review_action")]
    if not pending:
        print("No pending editions for today.")
        return
    contextual = generate_archive_contextual_suggestions(today, "pt")
    anniversaries = [s for p in pending for s in p.get("external_suggestions") or []
                     if s.get("suggestion_type") == "anniversary"]
    if len({s.get("title") for s in anniversaries}) < 3 - len(contextual):
        anniversaries += generate_external_day_suggestions(today, "pt", [])
    ordered = contextual[:2] + anniversaries + contextual[2:]
    suggestions, seen = [], set()
    for item in ordered:
        key = str(item.get("title") or "").casefold().strip()
        if key and key not in seen:
            seen.add(key)
            suggestions.append(item)
        if len(suggestions) == 3:
            break
    if args.apply:
        for post in pending:
            post["external_suggestions"] = suggestions
            post["context_refreshed_at"] = datetime.now(ZoneInfo("Europe/Lisbon")).isoformat()
        path.write_text(json.dumps(posts, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Refreshed {len(suggestions)} suggestions for {today}.")


if __name__ == "__main__":
    main()
