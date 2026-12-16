"""Shared, conservative checks for the free editorial providers."""
import math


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
