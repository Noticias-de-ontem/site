#!/usr/bin/env python3
"""Merge publisher state written by overlapping publication workflows."""

from __future__ import annotations

import argparse
import json
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def _latest_timestamp(current: Any, generated: Any) -> Any:
    current_time = _timestamp(current)
    generated_time = _timestamp(generated)
    if current_time is None:
        return deepcopy(generated if generated_time is not None else current)
    if generated_time is None:
        return deepcopy(current)
    return deepcopy(generated if generated_time > current_time else current)


def _merge_value(base: Any, current: Any, generated: Any, path: tuple[str, ...] = ()) -> Any:
    """Three-way merge JSON, retaining independent additions and remote edits."""
    key = path[-1] if path else ""
    if key == "date":
        return deepcopy(max(str(current or ""), str(generated or "")))
    if key in {"updated_at", "last_post_time", "published_at"}:
        return _latest_timestamp(current, generated)
    if isinstance(current, bool) and isinstance(generated, bool):
        return current or generated
    if key == "post_ids" and isinstance(current, list) and isinstance(generated, list):
        return list(dict.fromkeys([*current, *generated]))

    if generated == base:
        return deepcopy(current)
    if current == base:
        return deepcopy(generated)
    if current == generated:
        return deepcopy(current)

    if all(isinstance(value, dict) for value in (base, current, generated)):
        merged: dict[str, Any] = {}
        for child in sorted(base.keys() | current.keys() | generated.keys()):
            if child not in current and child not in generated:
                continue
            child_base = base.get(child)
            child_current = current.get(child)
            child_generated = generated.get(child)
            if child not in current:
                if child not in base or child_generated != child_base:
                    merged[child] = deepcopy(child_generated)
                continue
            if child not in generated:
                if child not in base or child_current != child_base:
                    merged[child] = deepcopy(child_current)
                continue
            merged[child] = _merge_value(
                child_base, child_current, child_generated, path + (str(child),)
            )
        return merged

    if all(isinstance(value, list) for value in (base, current, generated)):
        # Lists of publication IDs are append-only and must retain additions
        # from both runs. Other ordered lists keep the latest remote version.
        return deepcopy(current)

    # On a conflicting scalar, preserve the current branch's value. This is
    # the latest committed state and avoids replacing a concurrent approval.
    return deepcopy(current)


def merge_publish_state(base: dict, current: dict, generated: dict) -> dict:
    merged = _merge_value(base, current, generated)
    if not isinstance(merged, dict):
        return deepcopy(current)
    for language in current.keys() | generated.keys():
        current_state = current.get(language)
        generated_state = generated.get(language)
        if not isinstance(current_state, dict) or not isinstance(generated_state, dict):
            continue
        current_date = str(current_state.get("date") or "")
        generated_date = str(generated_state.get("date") or "")
        if current_date != generated_date:
            merged[language] = deepcopy(
                generated_state if generated_date > current_date else current_state
            )
    return merged


def merge_carousel_state(base: dict, current: dict, generated: dict) -> dict:
    """Merge carousel transitions by ID, letting the later transition win."""
    del base  # Active/retired transitions are append-only for each post ID.
    merged: dict[str, Any] = {"active": {}, "retired": {}}
    ids = set()
    for source in (current, generated):
        for status in ("active", "retired"):
            ids.update((source.get(status) or {}).keys())
    for post_id in ids:
        candidates: list[tuple[datetime | None, str, Any]] = []
        for source in (current, generated):
            for status in ("active", "retired"):
                value = (source.get(status) or {}).get(post_id)
                if value is not None:
                    candidates.append((_timestamp(value), status, value))
        if not candidates:
            continue
        candidates.sort(key=lambda item: (
            item[0].astimezone(timezone.utc).isoformat() if item[0] is not None else "",
            item[1] == "retired",
        ))
        _, status, value = candidates[-1]
        merged[status][post_id] = value
    merged["updated_at"] = _latest_timestamp(current.get("updated_at"), generated.get("updated_at"))
    for source in (current, generated):
        for key, value in source.items():
            if key not in {"active", "retired", "updated_at"} and key not in merged:
                merged[key] = deepcopy(value)
    return merged


def merge_social_metrics(base: dict, current: dict, generated: dict) -> dict:
    merged = _merge_value(base, current, generated)
    current_networks = current.get("networks") or {}
    generated_networks = generated.get("networks") or {}
    networks = merged.setdefault("networks", {})
    for network in current_networks.keys() | generated_networks.keys():
        left = current_networks.get(network)
        right = generated_networks.get(network)
        if not isinstance(left, dict) or not isinstance(right, dict):
            continue
        left_time = _timestamp(left.get("updated_at"))
        right_time = _timestamp(right.get("updated_at"))
        networks[network] = deepcopy(right if right_time is not None and
                                      (left_time is None or right_time > left_time) else left)
    publications = merged.setdefault("publications", {})
    post_ids = publications.get("post_ids")
    if isinstance(post_ids, list):
        publications["post_ids"] = list(dict.fromkeys(post_ids))
        publications["count"] = len(publications["post_ids"])
    return merged


def merge_json_map(base: dict, current: dict, generated: dict) -> dict:
    """Merge keyed caches while retaining additions from both workflows."""
    merged = _merge_value(base, current, generated)
    return merged if isinstance(merged, dict) else deepcopy(current)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind", choices=("publish", "carousel", "social", "json-map"), required=True)
    for name in ("base", "current", "generated", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    values = [json.loads(path.read_text(encoding="utf-8-sig")) for path in
              (args.base, args.current, args.generated)]
    merger = {
        "publish": merge_publish_state,
        "carousel": merge_carousel_state,
        "social": merge_social_metrics,
        "json-map": merge_json_map,
    }[args.kind]
    merged = merger(*values)
    args.output.write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
