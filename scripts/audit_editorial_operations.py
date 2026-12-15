"""Audit the editorial queue, publication records and deployed site."""

import argparse
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from audit_editorial_day import audit_day
from publication_ledger import BRANCH, PublicationLedger


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--posts", default="pending_posts.json")
    parser.add_argument("--check-site", action="store_true")
    parser.add_argument("--check-ledger", action="store_true")
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args()
    today = datetime.now(ZoneInfo("Europe/Lisbon")).date()
    posts = json.loads(Path(args.posts).read_text(encoding="utf-8"))
    issues, days = [], []
    for offset in range(3):
        target = today + timedelta(days=offset)
        result = audit_day(posts, target)
        days.append(result)
        if not result["complete"]:
            issues.append(f"incomplete_edition:{target}")
    state_path = Path(args.posts).with_name("pregeneration_state.json")
    if state_path.is_file():
        state = json.loads(state_path.read_text(encoding="utf-8"))
        retries = (state.get("pt") or {}).get("incomplete_review_dates") or {}
        for day, entry in retries.items():
            if isinstance(entry, dict) and entry.get("status") == "manual_attention" and day >= str(today):
                issues.append(f"review_repeatedly_incomplete:{day}")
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
            live = {p.get("id") for p in response.json().get("all", []) if isinstance(p, dict)}
            for post in recent:
                if post.get("id") not in live:
                    issues.append(f"not_on_deployed_site:{post.get('id')}")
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
    print(json.dumps({"date": str(today), "days": days, "issues": sorted(set(issues))}, ensure_ascii=False, indent=2))
    if args.strict and issues:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
