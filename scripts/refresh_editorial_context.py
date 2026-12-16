"""Refresh today's contextual suggestions without changing editorial choices."""

import argparse
import json
import os
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from editorial_calendar import is_calendar_edition
from editorial_copy_rules import needs_day_quality_refresh


def refresh(posts, day, generate, now):
    pending = [post for post in posts if post.get("lang", "pt") == "pt"
               and post.get("date") == str(day) and is_calendar_edition(post)
               and post.get("status", "pending") == "pending"]
    if not pending or any(post.get("review_action") for post in pending) or needs_day_quality_refresh(pending):
        return False
    options = [option for post in pending for option in post.get("options") or []]
    suggestions = generate(day, "pt", options)
    if len(suggestions) != 3 or len({str(s.get("title") or "").casefold().strip()
                                     for s in suggestions}) != 3:
        raise RuntimeError("A atualização não produziu três sugestões distintas.")
    for post in pending:
        post["external_suggestions"] = suggestions
        post["context_refreshed_at"] = now.isoformat()
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--posts", default="pending_posts.json")
    parser.add_argument("--date", type=date.fromisoformat)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    now = datetime.now(ZoneInfo("Europe/Lisbon"))
    day = args.date or now.date()
    path = Path(args.posts)
    posts = json.loads(path.read_text(encoding="utf-8"))
    os.environ["EDITORIAL_RUNTIME_ENABLED"] = "1"
    from editorial_runtime import get_runtime
    from pregenerator import generate_day_suggestions
    from generate_editorial_day import write_json

    runtime = get_runtime(day)
    try:
        changed = refresh(posts, day, generate_day_suggestions, now)
        if changed and args.apply:
            write_json(path, posts)
        print(f"Sugestões de {day}: {'atualizadas' if changed else 'sem rascunhos elegíveis'}.")
    finally:
        import editorial_cpu
        editorial_cpu.stop()
        runtime.save()


if __name__ == "__main__":
    main()
