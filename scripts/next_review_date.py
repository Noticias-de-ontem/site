"""Print the next archive date to add to the editorial review queue."""

import json
import sys
from datetime import date, timedelta
from pathlib import Path

FIRST_EDITION = date(2026, 10, 23)
MAX_RETRY_ATTEMPTS = 3  # Threshold for a diagnostic warning; retries remain automatic.


def next_review_date(posts, today, retry_dates=None):
    eligible_retries = []
    if isinstance(retry_dates, dict):
        for raw_date, entry in retry_dates.items():
            if not isinstance(entry, dict):
                continue
            try:
                retry_date = date.fromisoformat(str(raw_date))
                attempts = int(entry.get("attempts", 0) or 0)
            except (TypeError, ValueError):
                continue
            if (retry_date >= FIRST_EDITION
                    and entry.get("status") in {"in_progress", "incomplete", "manual_attention"}):
                eligible_retries.append(retry_date)
    if eligible_retries:
        return min(eligible_retries)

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
    root = Path(__file__).resolve().parents[1]
    pending_path = root / "pending_posts.json"
    posts = json.loads(pending_path.read_text(encoding="utf-8"))
    state_path = root / "pregeneration_state.json"
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}
    pt_state = state.get("pt", {}) if isinstance(state, dict) else {}
    retries = pt_state.get("incomplete_review_dates", {}) if isinstance(pt_state, dict) else {}
    if isinstance(retries, dict):
        for raw_date, entry in sorted(retries.items()):
            exhausted = False
            if isinstance(entry, dict):
                try:
                    exhausted = int(entry.get("attempts", 0) or 0) >= MAX_RETRY_ATTEMPTS
                except (TypeError, ValueError):
                    exhausted = False
            if isinstance(entry, dict) and (
                    entry.get("status") == "manual_attention"
                    or (entry.get("status") == "in_progress" and exhausted)):
                reasons = entry.get("reasons") or []
                if not isinstance(reasons, list):
                    reasons = [str(reasons)]
                print(
                    f"[COMPLETUDE] {raw_date} continua incompleto após "
                    f"{entry.get('attempts', 0)} tentativas; continua na fila automática. "
                    f"Motivos registados: {', '.join(str(reason) for reason in reasons)}",
                    file=sys.stderr,
                )
    print(next_review_date(posts, date.today(), retries).isoformat())


if __name__ == "__main__":
    main()
