"""Summarize provider outcomes without exporting prompts, credentials or article data."""

import argparse
import json
from collections import Counter
from pathlib import Path


def summarize_cache(root, day):
    """Count saved decisions by stage and model without exposing source text."""
    base = Path(root) / str(day)
    counts = Counter()
    for path in base.glob("*/*/*.json"):
        if len(path.stem) != 64 or any(char not in "0123456789abcdef" for char in path.stem):
            continue
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            counts[(path.parent.parent.name, "unreadable")] += 1
            continue
        model = row.get("_model", "unspecified") if isinstance(row, dict) else "invalid"
        counts[(path.parent.parent.name, str(model))] += 1
    return [{"stage": stage, "model": model, "count": count}
            for (stage, model), count in sorted(counts.items())]


def summarize(path, budget_path=None):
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
    budget = {}
    if budget_path is not None:
        try:
            raw = json.loads(budget_path.read_text(encoding="utf-8"))
            for key in ("budget_day", "gemma_budget_day", "requests", "cpu_requests", "cloudflare_requests",
                        "cloudflare_neurons_reserved", "gemma_pacific_requests"):
                if isinstance(raw.get(key), (int, float, str)):
                    budget[key] = raw[key]
        except (OSError, ValueError, AttributeError):
            pass
    return {"available": True, "requests": state.get("requests", 0), "shared_budget": budget,
            "routing_skips": skips, "outcomes": [
        dict(zip(("stage", "model", "result", "http_status"), key), count=count)
        for key, count in sorted(counts.items())
    ]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("--budget", type=Path)
    parser.add_argument("--cache-root", type=Path)
    parser.add_argument("--date")
    args = parser.parse_args()
    result = summarize(args.runtime, args.budget)
    if args.cache_root and args.date:
        result["saved_decisions"] = summarize_cache(args.cache_root, args.date)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
