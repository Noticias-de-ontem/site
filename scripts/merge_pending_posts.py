#!/usr/bin/env python3
"""Merge only newly generated review posts into a newer editorial queue."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def load_posts(path: Path) -> list[dict[str, Any]]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, list) or any(not isinstance(post, dict) for post in value):
        raise ValueError(f"{path} is not a JSON list of post objects")
    ids = [post.get("id") for post in value]
    if any(not isinstance(post_id, str) or not post_id for post_id in ids):
        raise ValueError(f"{path} contains a post without a string id")
    if len(set(ids)) != len(ids):
        raise ValueError(f"{path} contains duplicate post ids")
    return value


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, required=True, help="Queue before generation")
    parser.add_argument("--current", type=Path, required=True, help="Latest remote queue")
    parser.add_argument("--generated", type=Path, required=True, help="Queue from this run")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    base = load_posts(args.base)
    current = load_posts(args.current)
    generated = load_posts(args.generated)
    base_ids = {post["id"] for post in base}
    current_ids = {post["id"] for post in current}

    # Keep every change from the remote queue. Add only posts created by this
    # generation commit; this also avoids restoring posts removed remotely.
    current.extend(
        post
        for post in generated
        if post["id"] not in base_ids and post["id"] not in current_ids
    )
    args.output.write_text(
        json.dumps(current, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
