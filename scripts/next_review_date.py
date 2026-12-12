"""Print the next archive date to add to the editorial review queue."""

import json
from datetime import date, timedelta
from pathlib import Path


def next_review_date(posts, today):
    by_date = {}
    for post in posts:
        if not isinstance(post, dict) or post.get("lang", "pt") != "pt":
            continue
        try:
            post_date = date.fromisoformat(post.get("date", ""))
        except (ValueError, TypeError):
            continue
        by_date.setdefault(post_date, []).append(post)

    # Reparar primeiro dias futuros já iniciados que ficaram com um slot ou
    # opções em falta. Datas passadas não devem bloquear a fila editorial atual.
    missing_suggestions = None
    for post_date in sorted(d for d in by_date if d >= today):
        day_posts = by_date[post_date]
        active = [post for post in day_posts if str(post.get("status", "pending")).lower() == "pending"]
        if not active:
            continue
        present_slots = {int(post.get("slot", 0) or 0) for post in day_posts}
        if present_slots != {1, 2} or any(len(post.get("options") or []) < 5 for post in active):
            return post_date
        if not missing_suggestions and any(len(post.get("external_suggestions") or []) < 3 for post in active):
            missing_suggestions = post_date
    if missing_suggestions:
        return missing_suggestions
    return max(max(by_date) + timedelta(days=1), today) if by_date else today


def main():
    pending_path = Path(__file__).resolve().parents[1] / "pending_posts.json"
    posts = json.loads(pending_path.read_text(encoding="utf-8"))
    print(next_review_date(posts, date.today()).isoformat())


if __name__ == "__main__":
    main()
