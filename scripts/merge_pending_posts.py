#!/usr/bin/env python3
"""Three-way merge generated review changes into a newer editorial queue."""

from __future__ import annotations

import argparse
import json
from copy import deepcopy
from pathlib import Path
from typing import Any

MISSING = object()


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


def _equal(left: Any, right: Any) -> bool:
    if left is MISSING or right is MISSING:
        return left is right
    return left == right


def _copy(value: Any) -> Any:
    return MISSING if value is MISSING else deepcopy(value)


def _identity(value: Any) -> str:
    if isinstance(value, dict):
        for field in ("id", "article_url", "source_url", "date_source_url", "url"):
            if value.get(field):
                return f"{field}:{value[field]}"
    return "json:" + json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _indexed(values: list[Any]) -> dict[str, Any] | None:
    result = {_identity(value): value for value in values}
    return result if len(result) == len(values) else None


def _merge(base: Any, current: Any, generated: Any) -> Any:
    """Apply non-conflicting generated edits while preferring newer remote edits."""
    # A decision and its option list form one record. Never attach a newly
    # generated list to an approval made against the previous list.
    if (isinstance(current, dict) and isinstance(generated, dict)
            and current.get("id") and current.get("status") in {"approved", "published", "skip"}
            and current.get("status") != (base.get("status") if isinstance(base, dict) else None)):
        return deepcopy(current)
    if _equal(generated, base):
        return _copy(current)
    if _equal(current, base):
        return _copy(generated)
    if _equal(current, generated):
        return _copy(current)
    if base is not MISSING and current is MISSING:
        return MISSING
    if base is not MISSING and generated is MISSING:
        return deepcopy(current)

    if all(value is MISSING or isinstance(value, dict) for value in (base, current, generated)):
        base_map = {} if base is MISSING else base
        current_map = {} if current is MISSING else current
        generated_map = {} if generated is MISSING else generated
        merged = {}
        for key in base_map.keys() | current_map.keys() | generated_map.keys():
            value = _merge(
                base_map.get(key, MISSING),
                current_map.get(key, MISSING),
                generated_map.get(key, MISSING),
            )
            if value is not MISSING:
                merged[key] = value
        return merged

    if all(value is MISSING or isinstance(value, list) for value in (base, current, generated)):
        base_list = [] if base is MISSING else base
        current_list = [] if current is MISSING else current
        generated_list = [] if generated is MISSING else generated
        base_map = _indexed(base_list)
        current_map = _indexed(current_list)
        generated_map = _indexed(generated_list)
        if base_map is not None and current_map is not None and generated_map is not None:
            base_order = [_identity(item) for item in base_list]
            current_order = [_identity(item) for item in current_list]
            generated_order = [_identity(item) for item in generated_list]
            preferred_order = generated_order if current_order == base_order else current_order
            identities = list(dict.fromkeys(
                preferred_order + current_order + generated_order + base_order
            ))
            merged = []
            for identity in identities:
                value = _merge(
                    base_map.get(identity, MISSING),
                    current_map.get(identity, MISSING),
                    generated_map.get(identity, MISSING),
                )
                if value is not MISSING:
                    merged.append(value)
            return merged

    # Conflicting scalar edits and unidentifiable collections keep the remote
    # value, preserving the latest approval/editorial decision.
    return _copy(current)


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
    base_by_id = {post["id"]: post for post in base}
    generated_by_id = {post["id"]: post for post in generated}
    current_ids = {post["id"] for post in current}
    merged = []
    for post in current:
        post_id = post["id"]
        if post_id in base_by_id and post_id in generated_by_id:
            merged.append(_merge(base_by_id[post_id], post, generated_by_id[post_id]))
        else:
            merged.append(post)
    merged.extend(
        post for post in generated
        if post["id"] not in base_by_id and post["id"] not in current_ids
    )
    args.output.write_text(
        json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
