"""Dates of project editions, independent of the year in the archived story."""

import re
from datetime import date


FIRST_EDITION = date(2026, 10, 23)
EDITORIAL_PIPELINE_VERSION = "2026-12-18.1"


def edition_date(post):
    match = re.fullmatch(r"(?:pt|en)_(\d{4}-\d{2}-\d{2})_[12]", str(post.get("id", "")))
    day = match[1] if match else (post.get("published_at") or post.get("date") or "")[:10]
    return date.fromisoformat(day)


def is_calendar_edition(post):
    """Exclude publications moved to another calendar day from its edition."""
    try:
        return edition_date(post).isoformat() == post.get("date")
    except (TypeError, ValueError):
        return False


def editorial_queue(posts):
    """Keep decisions from real editions, including posts moved in the calendar."""
    for post in posts:
        try:
            edition = edition_date(post)
        except ValueError:
            continue
        if edition >= FIRST_EDITION:
            yield post

EDITORIAL_SELECTION_VERSION = "2026-12-21.1"
