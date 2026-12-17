"""Shared, conservative checks for the free editorial providers."""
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


def minimum_cloudflare_reservation(config):
    output = min(config["max_output_tokens"], config["max_cloudflare_output_tokens"])
    rates = config["cloudflare_neurons_per_token"].values()
    return min((math.ceil(256 * input_rate + output * output_rate)
                for input_rate, output_rate in rates), default=0)


def stage_limits(config, stage, production):
    """Keep capacity for audit, copy and contextual suggestions."""
    early = production and stage in {"triage", "analysis"}
    return {
        "cloudflare": max(0, config["max_cloudflare_neurons_per_day"]
                          - (config.get("finish_reserve_cloudflare_neurons", 0) if early else 0)),
        "gemma": max(0, config["max_gemma_requests_per_day"]
                     - (config.get("finish_reserve_gemma_requests", 0) if early else 0)),
        "gemma_model": max(0, config["max_gemma_model_requests_per_day"]
                           - (config.get("finish_reserve_gemma_per_model", 0) if early else 0)),
    }
