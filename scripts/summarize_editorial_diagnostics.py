"""Summarize provider outcomes without exporting prompts, credentials or article data."""

import argparse
import json
from collections import Counter
from pathlib import Path


def summarize(path):
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"available": False, "outcomes": []}
    if not isinstance(state, dict):
        return {"available": False, "outcomes": []}
    counts = Counter()
    for event in state.get("events", []):
        if not isinstance(event, dict):
            continue
        key = tuple(str(event.get(field) or "unknown") for field in ("stage", "model", "result", "http_status"))
        counts[key] += 1
    skips = []
    for stage, models in (state.get("routing_skips") or {}).items():
        if not isinstance(models, dict):
            continue
        for model, reasons in models.items():
            if not isinstance(reasons, dict):
                continue
            for reason, count in reasons.items():
                if type(count) is int:
                    skips.append({"stage": stage, "model": model, "reason": reason, "count": count})
    return {"available": True, "requests": state.get("requests", 0), "routing_skips": skips, "outcomes": [
        dict(zip(("stage", "model", "result", "http_status"), key), count=count)
        for key, count in sorted(counts.items())
    ]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runtime", type=Path)
    args = parser.parse_args()
    print(json.dumps(summarize(args.runtime), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
