"""Summarize provider outcomes without exporting prompts, credentials or article data."""

import argparse
import json
from collections import Counter, defaultdict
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
    cpu_timeouts = Counter()
    cpu_circuits = Counter()
    for event in state.get("events", []):
        if not isinstance(event, dict):
            continue
        key = tuple(str(event.get(field) or "unknown") for field in ("stage", "model", "result", "http_status"))
        counts[key] += 1
        if str(event.get("model", "")).startswith("cpu:") and event.get("result") == "record_timeout":
            if event.get("reason") == "cpu_stage_circuit_open":
                cpu_circuits[str(event.get("stage") or "unknown")] += 1
            else:
                cpu_timeouts[str(event.get("stage") or "unknown")] += 1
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
    cache_counts = {}
    raw_cache = state.get("cache", {})
    if isinstance(raw_cache, dict):
        for stage, counts_for_stage in raw_cache.items():
            if not isinstance(counts_for_stage, dict):
                continue
            hits, misses = counts_for_stage.get("hits", 0), counts_for_stage.get("misses", 0)
            if (type(hits) is int and hits >= 0 and type(misses) is int and misses >= 0):
                cache_counts[str(stage)] = {"hits": hits, "misses": misses}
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
            "cache_counts": dict(sorted(cache_counts.items())),
            "cpu_timeout_count": sum(cpu_timeouts.values()),
            "cpu_timeout_stages": dict(sorted(cpu_timeouts.items())),
            "cpu_circuit_open_count": sum(cpu_circuits.values()),
            "cpu_circuit_open_stages": dict(sorted(cpu_circuits.items())),
            "routing_skips": skips, "outcomes": [
        dict(zip(("stage", "model", "result", "http_status"), key), count=count)
        for key, count in sorted(counts.items())
    ]}


def summarize_fragmentation(path, waits=(), *, event_start=0, routing_baseline=None,
                            request_baseline=0):
    """Flag repeated splitting, model rotation, or quota recovery pauses."""
    try:
        state = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        state = {}
    if not isinstance(state, dict):
        state = {}

    tagged_models = defaultdict(list)
    events = state.get("events", [])
    if isinstance(events, list) and isinstance(event_start, int) and not isinstance(event_start, bool):
        events = events[max(0, event_start):]
    for event in events if isinstance(events, list) else []:
        if not isinstance(event, dict) or not event.get("request_tag"):
            continue
        tagged_models[str(event["request_tag"])].append(str(event.get("model") or "unknown"))
    request_attempts = {tag: len(set(models)) for tag, models in tagged_models.items()}
    switched_requests = sum(1 for count in request_attempts.values() if count > 1)
    excessively_rotated_requests = sum(1 for count in request_attempts.values() if count > 2)
    tagged_count = len(request_attempts)
    # A fallback is useful when isolated, but repeatedly requiring a second
    # model across a stage is still rotation overhead. Keep the per-request
    # >2-provider check as an immediate hard failure, and measure repeated
    # two-provider fallbacks across the whole attempt separately.
    fallback_rate = switched_requests / tagged_count if tagged_count else 0.0
    model_switches = sum(sum(left != right for left, right in zip(models, models[1:]))
                         for models in tagged_models.values())

    split_events = 0
    durable_quota_blocks = 0
    skip_counts = state.get("routing_skips", {})
    routing_baseline = routing_baseline if isinstance(routing_baseline, dict) else {}
    quota_skip_reasons = {
        "daily_quota", "budget_exhausted", "daily_budget_exhausted",
        "rate_limit", "quota_pause_loop",
    }
    if isinstance(skip_counts, dict):
        for stage, models in skip_counts.items():
            if not isinstance(models, dict):
                continue
            baseline_models = routing_baseline.get(stage, {})
            for model, reasons in models.items():
                if isinstance(reasons, dict):
                    baseline_reasons = baseline_models.get(model, {}) if isinstance(baseline_models, dict) else {}
                    baseline_count = (int(baseline_reasons.get("split_required", 0) or 0)
                                      if isinstance(baseline_reasons, dict) else 0)
                    split_events += max(0, int(reasons.get("split_required", 0) or 0) - baseline_count)
                    for reason in quota_skip_reasons:
                        current_count = int(reasons.get(reason, 0) or 0)
                        baseline_count = (int(baseline_reasons.get(reason, 0) or 0)
                                          if isinstance(baseline_reasons, dict) else 0)
                        durable_quota_blocks += max(0, current_count - baseline_count)
    try:
        request_count = max(0, int(state.get("requests", 0) or 0))
        request_baseline = max(0, int(request_baseline or 0))
    except (TypeError, ValueError):
        request_count, request_baseline = 0, 0
    requests = max(1, request_count - request_baseline)
    split_rate = split_events / requests

    quota_waits = [wait for wait in waits if isinstance(wait, dict)
                   and str(wait.get("error") or "") in {
                       "daily_quota", "budget_exhausted", "rate_limit", "quota_pause_loop",
                   }]
    pause_seconds = sum(max(0, int(wait.get("seconds", 0) or 0)) for wait in quota_waits)
    reasons = []
    if split_events >= 10 and split_rate > 0.10:
        reasons.append("repeated_batch_splitting")
    if any(count > 2 for count in request_attempts.values()) or (tagged_count >= 10 and fallback_rate >= 0.20):
        reasons.append("excessive_model_rotation")
    # Routing skips are not pauses. Only measured waits count as quota pauses.
    quota_pause_count = len(quota_waits)
    if quota_pause_count >= 3 or pause_seconds >= 1800:
        reasons.append("repeated_quota_pauses")
    return {
        "status": "error" if reasons else "ok",
        "error": "limits_too_tight" if reasons else None,
        "reasons": reasons,
        "split_events": split_events,
        "split_rate": round(split_rate, 4),
        "model_switches": model_switches,
        "requests_with_fallback": switched_requests,
        "requests_with_excessive_rotation": excessively_rotated_requests,
        "fallback_rate": round(fallback_rate, 4),
        "max_models_per_request": max(request_attempts.values(), default=0),
        "quota_pauses": quota_pause_count,
        "durable_quota_blocks": durable_quota_blocks,
        "quota_pause_seconds": pause_seconds,
        "thresholds": {
            "split_events_minimum": 10,
            "split_rate_error_above": 0.10,
            "max_models_per_request": 2,
            "fallback_rate_error_at_or_above": 0.20,
            "fallback_rate_counts_requests_with_model_switch": True,
            "quota_pause_count_error_at_or_above": 3,
            "quota_pause_seconds_error_at_or_above": 1800,
        },
    }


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
