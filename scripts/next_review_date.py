"""Print the next archive date to add to the editorial review queue."""

import json
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from editorial_calendar import EDITORIAL_PIPELINE_VERSION, is_calendar_edition

FIRST_EDITION = date(2026, 10, 23)
MAX_RETRY_ATTEMPTS = 3  # Threshold for a diagnostic warning; retries remain automatic.
RETRY_COOLDOWN_HOURS = max(6, int(os.getenv("PREGENERATOR_RETRY_COOLDOWN_HOURS", "12")))
RESERVE_DAYS = max(1, int(os.getenv("EDITORIAL_RESERVE_DAYS", "14")))


def _retry_due(entry, now=None):
    if not isinstance(entry, dict) or not entry.get("updated_at"):
        return True
    try:
        last = datetime.fromisoformat(str(entry["updated_at"]).replace("Z", "+00:00"))
    except ValueError:
        return True
    now = now or datetime.now().astimezone()
    if last.tzinfo is None:
        last = last.astimezone()
    hours = max(RETRY_COOLDOWN_HOURS, 48) if entry.get("status") == "manual_attention" else RETRY_COOLDOWN_HOURS
    return now - last >= timedelta(hours=hours)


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
            if (max(FIRST_EDITION, today) <= retry_date < today + timedelta(days=RESERVE_DAYS)
                    and _retry_due(entry)
                    and entry.get("status") in {"in_progress", "incomplete", "manual_attention"}):
                eligible_retries.append(retry_date)
    if eligible_retries:
        return min(eligible_retries)

    by_date = {}
    for post in posts:
        if (not isinstance(post, dict) or post.get("lang", "pt") != "pt"
                or not is_calendar_edition(post)):
            continue
        try:
            post_date = date.fromisoformat(post.get("date", ""))
        except (ValueError, TypeError):
            continue
        by_date.setdefault(post_date, []).append(post)

    # Reparar primeiro dias futuros já iniciados que ficaram com um slot ou
    # opções em falta. Datas passadas não devem bloquear a fila editorial atual.
    missing_suggestions = None
    for post_date in sorted(d for d in by_date if today <= d < today + timedelta(days=RESERVE_DAYS)):
        day_posts = by_date[post_date]
        active = [post for post in day_posts if str(post.get("status", "pending")).lower() == "pending"]
        if not active:
            continue
        if any(post.get("editorial_pipeline_version") != EDITORIAL_PIPELINE_VERSION for post in active):
            return post_date
        present_slots = {int(post.get("slot", 0) or 0) for post in day_posts}
        incomplete = present_slots != {1, 2} or any(len(post.get("options") or []) < 5 for post in active)
        if incomplete and _retry_due((retry_dates or {}).get(post_date.isoformat())):
            return post_date
        if not missing_suggestions and any(len(post.get("external_suggestions") or []) < 3 for post in active):
            missing_suggestions = post_date
    if missing_suggestions:
        return missing_suggestions
    # Fill gaps even when an unrelated edition already exists farther ahead.
    for offset in range(RESERVE_DAYS):
        target = today + timedelta(days=offset)
        slots = {int(p.get("slot", 0) or 0) for p in by_date.get(target, [])}
        if slots != {1, 2}:
            return target
    return None


def next_incomplete_review_date(posts, retry_dates=None, today=None):
    """Return only a known incomplete day; never propose a fresh edition."""
    candidates = set()
    if isinstance(retry_dates, dict):
        for raw_date, entry in retry_dates.items():
            if not isinstance(entry, dict) or entry.get("status") not in {
                    "in_progress", "incomplete", "manual_attention"}:
                continue
            try:
                value = date.fromisoformat(str(raw_date))
            except ValueError:
                continue
            if value >= max(FIRST_EDITION, today or FIRST_EDITION) and _retry_due(entry):
                candidates.add(value)

    by_date = {}
    for post in posts:
        if (not isinstance(post, dict) or post.get("lang", "pt") != "pt"
                or not is_calendar_edition(post)):
            continue
        try:
            post_date = date.fromisoformat(str(post.get("date", "")))
        except ValueError:
            continue
        if post_date >= max(FIRST_EDITION, today or FIRST_EDITION):
            by_date.setdefault(post_date, []).append(post)
    for post_date, day_posts in by_date.items():
        active = [p for p in day_posts if str(p.get("status", "pending")).lower() == "pending"]
        if not active:
            continue
        if any(p.get("editorial_pipeline_version") != EDITORIAL_PIPELINE_VERSION for p in active):
            entry = (retry_dates or {}).get(post_date.isoformat())
            if _retry_due(entry):
                candidates.add(post_date)
            continue
        present_slots = {int(p.get("slot", 0) or 0) for p in day_posts}
        if (present_slots != {1, 2}
                or any(len(p.get("options") or []) < 5 for p in active)
                or any(len(p.get("external_suggestions") or []) < 3 for p in active)):
            entry = (retry_dates or {}).get(post_date.isoformat())
            if _retry_due(entry):
                candidates.add(post_date)
    return min(candidates) if candidates else None


def main():
    root = Path(__file__).resolve().parents[1]
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--incomplete-only", action="store_true",
                        help="Imprime apenas uma data incompleta; não cria uma data nova.")
    args = parser.parse_args()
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
    if args.incomplete_only:
        target = next_incomplete_review_date(posts, retries, datetime.now(ZoneInfo("Europe/Lisbon")).date())
        print(target.isoformat() if target else "")
    else:
        target = next_review_date(posts, datetime.now(ZoneInfo("Europe/Lisbon")).date(), retries)
        print(target.isoformat() if target else "")


if __name__ == "__main__":
    main()
