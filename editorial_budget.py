"""Shared, conservative checks for the free editorial providers."""
import math


def minimum_cloudflare_reservation(config):
    output = min(config["max_output_tokens"], config["max_cloudflare_output_tokens"])
    rates = config["cloudflare_neurons_per_token"].values()
    return min((math.ceil(256 * input_rate + output * output_rate)
                for input_rate, output_rate in rates), default=0)
