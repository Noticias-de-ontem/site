"""Merge editorial runtime state when two workflow commits overlap."""

import argparse
import json
import sys
from datetime import datetime
from copy import deepcopy
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _merge_utc_budget(base, current, generated):
    """Keep both runs' usage and the longest provider cooldowns."""
    day = max(current.get("budget_day", ""), generated.get("budget_day", ""))
    if not day:
        return deepcopy(current or generated)
    current_day = current.get("budget_day") == day
    generated_day = generated.get("budget_day") == day
    if not generated_day:
        return deepcopy(current)
    if not current_day:
        return deepcopy(generated)
    baseline = int(base.get("requests", 0)) if base.get("budget_day") == day else 0
    result = deepcopy(current)
    result["requests"] = int(current.get("requests", 0)) + max(0, int(generated.get("requests", 0)) - baseline)
    for field in ("cloudflare_requests", "cloudflare_neurons_reserved", "gemini_hydrogen_requests", "gemini_flash_lite_requests", "gemma_requests", "cpu_requests"):
        prior = int(base.get(field, 0)) if base.get("budget_day") == day else 0
        result[field] = int(current.get(field, 0)) + max(0, int(generated.get(field, 0)) - prior)
    base_counts = base.get("provider_requests", {}) if base.get("budget_day") == day else {}
    merged_counts = result.setdefault("provider_requests", {})
    for provider, count in generated.get("provider_requests", {}).items():
        merged_counts[provider] = int(merged_counts.get(provider, 0)) + max(0, int(count) - int(base_counts.get(provider, 0)))
    base_gemma = base.get("gemma_model_requests", {}) if base.get("budget_day") == day else {}
    gemma_counts = result.setdefault("gemma_model_requests", {})
    for model, count in generated.get("gemma_model_requests", {}).items():
        gemma_counts[model] = int(gemma_counts.get(model, 0)) + max(0, int(count) - int(base_gemma.get(model, 0)))
    providers = result.setdefault("providers", {})
    for key, entry in generated.get("providers", {}).items():
        saved = providers.setdefault(key, {})
        for field in ("next_at", "retry_at"):
            if entry.get(field, 0) > saved.get(field, 0):
                saved[field] = entry[field]
                if field == "retry_at" and "last_kind" in entry:
                    saved["last_kind"] = entry["last_kind"]
    return result


def merge_budget(base, current, generated):
    result = _merge_utc_budget(base, current, generated)
    if not any("gemma_budget_day" in value for value in (base, current, generated)):
        return result
    from editorial_budget import recorded_gemma_day
    day = max(filter(None, (recorded_gemma_day(current), recorded_gemma_day(generated))), default=None)
    if day is None:
        return result
    def counts(value):
        return value.get("gemma_model_requests", {}) if recorded_gemma_day(value) == day else {}
    def total(value):
        if recorded_gemma_day(value) != day:
            return 0
        return int(value.get("gemma_pacific_requests", value.get("gemma_requests", 0)))
    base_counts, current_counts, generated_counts = map(counts, (base, current, generated))
    result["gemma_budget_day"] = day
    result["gemma_pacific_requests"] = total(current) + max(0, total(generated) - total(base))
    result["gemma_model_requests"] = {
        model: int(current_counts.get(model, 0)) + max(0, int(generated_counts.get(model, 0))
                                                       - int(base_counts.get(model, 0)))
        for model in current_counts.keys() | generated_counts.keys()
    }
    return result


def _state_timestamp(value):
    """Read an aware timestamp without treating missing dates as newer."""
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return stamp if stamp.tzinfo is not None else None
    except (TypeError, ValueError):
        return None


def merge_state(base, current, generated):
    """Protect ready editions while retaining a later explicit regeneration."""
    if generated == base:
        return deepcopy(current)
    if current.get("status") == "ready" and generated.get("status") != "ready":
        requested = _state_timestamp(generated.get("regeneration_requested_at"))
        ready_started = _state_timestamp(current.get("started_at"))
        newer_request = (generated.get("regenerate_pending") is True
                         and requested is not None
                         and (ready_started is None or requested > ready_started))
        if not newer_request:
            return deepcopy(current)
    return deepcopy(generated or current)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind", choices=("budget", "state"), required=True)
    for name in ("base", "current", "generated", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    values = [json.loads(path.read_text(encoding="utf-8")) for path in (args.base, args.current, args.generated)]
    merged = (merge_budget if args.kind == "budget" else merge_state)(*values)
    args.output.write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
