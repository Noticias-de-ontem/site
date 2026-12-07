"""Print the next archive date to add to the editorial review queue."""

import json
from datetime import date, timedelta
from pathlib import Path


def main():
    pending_path = Path(__file__).resolve().parents[1] / "pending_posts.json"
    posts = json.loads(pending_path.read_text(encoding="utf-8"))
    queued_dates = []
    for post in posts:
        if not isinstance(post, dict) or post.get("status") == "skip":
            continue
        if not post.get("options"):
            continue
        try:
            queued_dates.append(date.fromisoformat(post.get("date", "")))
        except ValueError:
            continue

    next_date = max(queued_dates) + timedelta(days=1) if queued_dates else date.today()
    print(next_date.isoformat())


if __name__ == "__main__":
    main()
