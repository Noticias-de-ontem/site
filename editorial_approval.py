"""Evaluate automatic approval using reviewed evidence and a reversible switch."""

import os
import hashlib
import json
from datetime import date

from scripts.summarize_shadow_approval import summarize


def translation_fingerprint(portuguese, english):
    fields = ("title", "summary", "body", "caption")
    copy = [{field: option.get(field, "") for field in fields} for option in (portuguese, english)]
    return hashlib.sha256(json.dumps(copy, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def approval_mode():
    if os.getenv("EDITORIAL_PUBLICATION_SUSPENDED", "false").lower() in {"1", "true", "yes"}:
        return "manual"
    mode = os.getenv("EDITORIAL_APPROVAL_MODE", "shadow").lower()
    return mode if mode in {"manual", "shadow", "partial", "autonomous"} else "manual"


def eligible_option(option, edition, mode):
    """Require independent evidence, complete copy and an attributed image."""
    review = option.get("independent_editorial_review") or {}
    try:
        published = date.fromisoformat(str(option.get("source_news_date", ""))[:10])
        score = int(review.get("interest", 0))
    except (ValueError, TypeError):
        return False
    title = str(option.get("title") or "").strip()
    minimum = (92 if mode == "partial" else 86) + (4 if option.get("audience_scope") == "international" else 0)
    return bool(
        published.year < edition.year and (published.month, published.day) == (edition.month, edition.day)
        and option.get("source_news_date_verified") is True and option.get("source_date_evidence")
        and option.get("article_url") and option.get("editorial_source_excerpt") and option.get("source_headline")
        and review.get("edition") == edition.isoformat() and review.get("source_match") is True
        and review.get("current_relevance") is True and minimum <= score <= 100
        and option.get("audience_scope") in {"portugal", "international"}
        and 10 <= len(title) <= 70 and "\ufffd" not in title and not title.endswith(("…", "..."))
        and option.get("summary") and option.get("caption") and option.get("image_url")
        and option.get("background_source_url")
    )


def approval_plan(posts, edition, mode, refresh):
    """Return choices only after the observed threshold and fresh independent review.

    refresh receives candidate options and returns the indices it verified. An
    unavailable reviewer leaves the edition pending.
    """
    if mode not in {"partial", "autonomous"}:
        return []
    metrics = summarize(posts, edition)
    if not metrics["meets_experimental_threshold"]:
        return []
    rows = [p for p in posts if isinstance(p, dict) and p.get("lang", "pt") == "pt"
            and p.get("date") == edition.isoformat() and p.get("status") in {"pending", "approved", "published"}]
    if {p.get("slot") for p in rows} != {1, 2} or len(rows) != 2:
        return []
    choices, used = [], set()
    for post in rows:
        if post.get("status") in {"approved", "published"}:
            try:
                index = int(post.get("selected_option", 0))
                used.add(post["options"][index].get("article_url"))
            except (KeyError, IndexError, TypeError, ValueError):
                return []
    for post in sorted(rows, key=lambda p: p["slot"]):
        if post.get("status") != "pending" or post.get("review_action"):
            continue
        options = post.get("options") or []
        rejected = set(post.get("automatic_rejected_urls") or [])
        candidates = [(i, o) for i, o in enumerate(options)
                      if isinstance(o, dict) and o.get("article_url") not in rejected
                      and eligible_option(o, edition, mode)]
        candidates.sort(key=lambda pair: pair[1]["independent_editorial_review"]["interest"], reverse=True)
        candidates = [(i, o) for i, o in candidates if o.get("article_url") not in used]
        if not candidates:
            continue
        verified = set(refresh([o for _, o in candidates], edition))
        choice = next(((i, o) for j, (i, o) in enumerate(candidates) if j in verified), None)
        if choice:
            i, option = choice
            used.add(option["article_url"])
            choices.append((post, i))
    return choices
