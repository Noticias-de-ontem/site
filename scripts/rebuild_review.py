#!/usr/bin/env python3
"""Rebuild the Portuguese review page from the merged queue without generation."""

import json
import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pregenerator import generate_review_html  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--focus-month", default="", help="Mês editorial YYYY-MM ou uma data YYYY-MM-DD")
    args = parser.parse_args()
    posts = json.loads((ROOT / "pending_posts.json").read_text(encoding="utf-8"))
    if not isinstance(posts, list):
        raise ValueError("pending_posts.json is not a JSON list")
    generate_review_html(posts, focus_month=args.focus_month[:7], lang_filter="pt")


if __name__ == "__main__":
    main()
