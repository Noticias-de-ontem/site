"""Audit the editorial queue, publication records and deployed site."""

import argparse
import json
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    from audit_editorial_day import audit_day
except ModuleNotFoundError:
    from scripts.audit_editorial_day import audit_day
from editorial_calendar import EDITORIAL_PIPELINE_VERSION, is_calendar_edition
from publication_ledger import BRANCH, PublicationLedger
from scripts.select_editorial_day import generation_paused


def _paused_legacy_queue(posts, target):
    """Identify a complete pair of unapproved legacy drafts awaiting regeneration."""
    entries = [post for post in posts if isinstance(post, dict)
               and post.get("lang", "pt") == "pt" and post.get("date") == target.isoformat()
               and is_calendar_edition(post)]
    return (len(entries) == 2 and {post.get("slot") for post in entries} == {1, 2}
            and all(post.get("status") == "pending"
                    and post.get("editorial_pipeline_version") != EDITORIAL_PIPELINE_VERSION
                    for post in entries))


def _deployed_publication_issue(post, live_by_id):
    """The site combines an English post with its Portuguese card."""
    post_id = str(post.get("id") or "")
    if post_id.startswith("en_"):
        card = live_by_id.get("pt_" + post_id[3:])
        if not card:
            return f"not_on_deployed_site:{post_id}"
        if not all(card.get(field) for field in ("title_en", "body_en", "url_path_en")):
            return f"missing_deployed_english:{post_id}"
    elif post_id not in live_by_id:
        return f"not_on_deployed_site:{post_id}"
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--posts", default="pending_posts.json")
    parser.add_argument("--check-site", action="store_true")
    parser.add_argument("--check-ledger", action="store_true")
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--respect-generation-pause", action="store_true")
    args = parser.parse_args()
    today = datetime.now(ZoneInfo("Europe/Lisbon")).date()
    posts = json.loads(Path(args.posts).read_text(encoding="utf-8"))
    issues, days, deferred = [], [], []
    paused = args.respect_generation_pause and generation_paused(datetime.now(ZoneInfo("UTC")))
    for offset in range(3):
        target = today + timedelta(days=offset)
        result = audit_day(posts, target)
        days.append(result)
        if not result["complete"]:
            issue = f"incomplete_edition:{target}"
            if paused and _paused_legacy_queue(posts, target):
                deferred.append(issue)
            else:
                issues.append(issue)
    state_path = Path(args.posts).with_name("pregeneration_state.json")
    if state_path.is_file():
        state = json.loads(state_path.read_text(encoding="utf-8"))
        retries = (state.get("pt") or {}).get("incomplete_review_dates") or {}
        for day, entry in retries.items():
            if isinstance(entry, dict) and entry.get("status") == "manual_attention" and day >= str(today):
                issue = f"review_repeatedly_incomplete:{day}"
                try:
                    legacy_paused = paused and _paused_legacy_queue(posts, date.fromisoformat(day))
                except ValueError:
                    legacy_paused = False
                (deferred if legacy_paused else issues).append(issue)
    recent = [p for p in posts if isinstance(p, dict) and p.get("status") == "published"
              and str(today - timedelta(days=2)) <= str(p.get("date", "")) <= str(today)]
    for post in recent:
        if not post.get("editorial_pipeline_version"):
            continue
        if post.get("approval_source") == "automatic" and not post.get("translation_review_fingerprint"):
            issues.append(f"missing_translation_review:{post.get('id')}")
        try:
            option = post["options"][int(post.get("selected_option", 0))]
        except (KeyError, IndexError, TypeError, ValueError):
            issues.append(f"missing_selected_option:{post.get('id')}")
            continue
        for network in option.get("networks") or []:
            if network in {"instagram", "facebook"} and not post.get(f"{network}_id"):
                issues.append(f"missing_provider_id:{post.get('id')}:{network}")
    if args.check_site:
        try:
            response = requests.get("https://www.noticiasdeontem.pt/data/news.json", timeout=30)
            response.raise_for_status()
            live = {p.get("id"): p for p in response.json().get("all", []) if isinstance(p, dict)}
            for post in recent:
                issue = _deployed_publication_issue(post, live)
                if issue:
                    issues.append(issue)
        except (requests.RequestException, ValueError, AttributeError):
            issues.append("site_unavailable")
    if args.check_ledger:
        try:
            ledger = PublicationLedger()
            for offset in range(3):
                day = today - timedelta(days=offset)
                response = ledger.session.get(f"{ledger.base}/contents/publications/{day}",
                                              params={"ref": BRANCH}, timeout=30)
                if response.status_code == 404:
                    continue
                response.raise_for_status()
                for entry in response.json():
                    record, _ = ledger.read(entry["path"])
                    if record and record.get("status") != "confirmed":
                        issues.append(f"unreconciled_publication:{record.get('key')}")
        except (requests.RequestException, RuntimeError, ValueError, KeyError):
            issues.append("ledger_unavailable")
    print(json.dumps({"date": str(today), "days": days, "issues": sorted(set(issues)),
                      "deferred_issues": sorted(set(deferred))}, ensure_ascii=False, indent=2))
    if args.strict and issues:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
