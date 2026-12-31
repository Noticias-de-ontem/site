"""Shared, conservative checks for the free editorial providers."""
import json
import math
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo


def gemma_budget_day(now=None):
    now = now or datetime.now(timezone.utc)
    return now.astimezone(ZoneInfo("America/Los_Angeles")).date().isoformat()


def recorded_gemma_day(budget, now=None):
    day = budget.get("gemma_budget_day") or budget.get("budget_day")
    if ("gemma_budget_day" not in budget and day and not budget.get("gemma_requests", 0)
            and any(budget.get("gemma_model_requests", {}).values())):
        # Older budgets could carry model counts over UTC midnight while
        # resetting the aggregate. Attribute those counts to the prior day.
        try:
            return (date.fromisoformat(day) - timedelta(days=1)).isoformat()
        except ValueError:
            return None
    if "gemma_budget_day" not in budget and day and budget.get("gemma_requests", 0):
        now = now or datetime.now(timezone.utc)
        if day == now.astimezone(timezone.utc).date().isoformat():
            return gemma_budget_day(now)
    return day


CLOUDFLARE_OUTPUT_LIMITS = {
    "triage": (256, 112), "triage_priority": (128, 24), "analysis": (512, 850),
    "analysis_relevance": (256, 220),
    "audit": (384, 240), "audit_single": (384, 240),
    "audit_reconsider": (384, 240), "audit_reconsider_single": (384, 240),
    "proofread": (512, 650), "draft": (512, 650), "draft_repair": (512, 650),
}


def cloudflare_output_limit(config, stage, prompt):
    """Size decision responses by record count, keeping the full limit for other prompts."""
    maximum = min(config["max_output_tokens"], config["max_cloudflare_output_tokens"])
    if stage == "vision":
        return min(maximum, 1200)
    if stage == "shadow_comparison":
        # Two short recommendations are returned for ten source options.
        # A full generic generation allowance makes this reserved final call
        # look unaffordable after the archive stages have used their budget.
        return min(maximum, 768)
    if stage not in CLOUDFLARE_OUTPUT_LIMITS:
        return maximum
    try:
        rows = json.loads(prompt.rsplit("\n", 1)[-1])
    except (ValueError, TypeError):
        return maximum
    if not isinstance(rows, list) or not rows:
        return maximum
    base, per_item = CLOUDFLARE_OUTPUT_LIMITS[stage]
    return min(maximum, base + per_item * len(rows))


def minimum_cloudflare_reservation(config):
    maximum = min(config["max_output_tokens"], config["max_cloudflare_output_tokens"])
    output = min(maximum, min(base + per_item for base, per_item in CLOUDFLARE_OUTPUT_LIMITS.values()))
    rates = config["cloudflare_neurons_per_token"].values()
    return min((math.ceil(256 * input_rate + output * output_rate)
                for input_rate, output_rate in rates), default=0)


FINISH_STAGES = {
    "global_selection", "global_coverage", "suggestions", "draft", "draft_article",
    "proofread", "translation", "suggestions_context",
}


def stage_limits(config, stage, production, *, isolated=False):
    """Reserve capacity for final selection and copy work across all earlier stages."""
    # The isolated 500-source workflow shares the daily free-provider budget
    # with other work. Keep enough capacity for its final cross-slot
    # comparison, without changing production routing or other isolated stages.
    finish_stage = stage in FINISH_STAGES or (isolated and stage == "shadow_comparison")
    early = production and not finish_stage
    return {
        "cloudflare": max(0, config["max_cloudflare_neurons_per_day"]
                          - (config.get("finish_reserve_cloudflare_neurons", 0) if early else 0)),
        "gemma": max(0, config["max_gemma_requests_per_day"]
                     - (config.get("finish_reserve_gemma_requests", 0) if early else 0)),
        "gemma_model": max(0, config["max_gemma_model_requests_per_day"]
                           - (config.get("finish_reserve_gemma_per_model", 0) if early else 0)),
    }
