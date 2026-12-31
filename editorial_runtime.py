"""Bounded editorial API requests and resumable, secret-free diagnostics."""
import json
import math
import os
import re
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from editorial_budget import (
    cloudflare_output_limit,
    gemma_budget_day,
    recorded_gemma_day,
    stage_limits,
)

CONFIG = json.loads(Path(__file__).with_name("editorial_models.json").read_text(encoding="utf-8"))
GEMMA_MODEL = "gemma-4-26b-a4b-it"
GEMMA_MODELS = {GEMMA_MODEL, "gemma-4-31b-it"}
GEMINI_FLASH_LITE_MODEL = "gemini-3.5-flash-lite"
# Production allow-list: the model catalog marks these standard endpoints as
# free-tier models. Per-project quotas remain account-specific and are bounded
# below by conservative application caps.
GEMINI_HELIUM_MODEL = "gemini-helium"
# Production may call only models documented as free at the standard API tier.
# Their exact per-project quotas still vary, so each model uses an application
# cap below and Google AI Studio remains authoritative for account limits.
GEMINI_PRODUCTION_FREE_MODELS = {
    GEMINI_FLASH_LITE_MODEL,
    GEMINI_HELIUM_MODEL,
    "gemini-4-hydrogen",
}


class ProviderFailure(RuntimeError):
    def __init__(self, kind, retry_at=0, status=None, scope="model"):
        super().__init__(kind)
        self.kind, self.retry_at, self.status = kind, retry_at, status
        self.scope = scope


def provider_failure_in_chain(error):
    """Keep the provider classification when a transport error is chained."""
    seen = set()
    while error is not None and id(error) not in seen:
        if isinstance(error, ProviderFailure):
            return error
        seen.add(id(error))
        error = error.__cause__
    return None


@dataclass(frozen=True)
class MeteredResponse:
    text: str
    neurons: float


def failure_kind(status, body=""):
    if status in (401, 403):
        return "credentials"
    if status in (404, 410):
        return "model_unavailable"
    if status == 408:
        return "temporary"
    if status == 429:
        return "daily_quota" if any(s in body.lower() for s in ("per day", "daily", "perday", "per_day", "requestsperday", "rpd")) else "rate_limit"
    if status >= 500:
        return "temporary"
    return "invalid_request"


def google_quota_scope(body):
    """Only share a cooldown when Google explicitly identifies a project quota."""
    try:
        details = json.loads(body).get("error", {}).get("details", [])
    except (ValueError, TypeError, AttributeError):
        return "model"
    if not isinstance(details, list):
        return "model"
    for detail in details:
        if not isinstance(detail, dict):
            continue
        violations = detail.get("violations")
        if not isinstance(violations, list):
            continue
        for violation in violations:
            if not isinstance(violation, dict):
                continue
            dimensions = violation.get("quotaDimensions") or {}
            identity = " ".join(str(violation.get(k, "")) for k in ("quotaId", "quotaMetric", "subject")).lower()
            if (isinstance(dimensions, dict) and any("model" in str(k).lower() for k in dimensions)
                    or "model" in identity):
                continue
            if "perproject" in identity.replace("_", "").replace(" ", ""):
                return "provider"
    return "model"


def cloudflare_failure_kind(status, body):
    """Distinguish the free allowance from temporary model capacity."""
    try:
        codes = {int(error.get("code", 0)) for error in json.loads(body).get("errors", [])}
    except (ValueError, TypeError, AttributeError):
        codes = set()
    if 3036 in codes:
        return "budget_exhausted"
    if 3040 in codes:
        return "rate_limit"
    if codes & {3042, 5028, 5035}:
        return "model_unavailable"
    kind = failure_kind(status, body)
    return "budget_exhausted" if kind == "daily_quota" else kind


def retry_seconds(response):
    """Read both HTTP and Google RPC retry delays without recording response bodies."""
    delays = []
    try:
        delays.append(float(response.headers.get("Retry-After", 0)))
    except (TypeError, ValueError):
        pass
    try:
        details = response.json().get("error", {}).get("details", [])
        for detail in details:
            value = str(detail.get("retryDelay", ""))
            if re.fullmatch(r"\d+(?:\.\d+)?s", value):
                delays.append(float(value[:-1]))
    except (ValueError, TypeError, AttributeError):
        pass
    return max(delays, default=0)


def run_seconds():
    try:
        return max(1, min(16800, int(os.getenv("EDITORIAL_RUN_SECONDS", "7200"))))
    except ValueError:
        return 7200


def cloudflare_reservation(model, prompt, stage=None, extra_input_tokens=0):
    """Conservative estimate in neurons, including the full output allowance."""
    input_rate, output_rate = CONFIG["cloudflare_neurons_per_token"][model]
    # UTF-8 bytes overestimate typical token counts. Include message overhead.
    return math.ceil((len(prompt.encode("utf-8")) + 256 + max(0, extra_input_tokens)) * input_rate
                     + cloudflare_output_limit(CONFIG, stage, prompt) * output_rate)


def cloudflare_enabled():
    # The flag confirms the account is on Workers Free. A token alone cannot
    # establish the plan, and a paid account can incur charges above allowance.
    return bool(os.getenv("CLOUDFLARE_FREE_ONLY") == "1"
                and os.getenv("CLOUDFLARE_ACCOUNT_ID")
                and os.getenv("CLOUDFLARE_API_TOKEN"))


def gemini_generation_config(model, max_tokens):
    config = {"responseMimeType": "application/json", "maxOutputTokens": max_tokens}
    if model == "gemini-4-hydrogen":
        config["thinkingConfig"] = {"thinkingLevel": "low"}
    elif model == GEMINI_HELIUM_MODEL:
        config["thinkingConfig"] = {"thinkingLevel": "low"}
    elif model in GEMMA_MODELS:
        config["thinkingConfig"] = {"thinkingLevel": "minimal"}
    return config


def gemini_daily_reset_seconds(now):
    """Google API daily quotas reset at midnight Pacific time."""
    local = datetime.fromtimestamp(now, ZoneInfo("America/Los_Angeles"))
    reset = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(1, reset.timestamp() - now)


class EditorialRuntime:
    def __init__(self, day, root=Path("temp_pregen/editorial_runtime"), clock=time.time):
        self.path = Path(root).resolve() / (str(day) + ".json")
        self.shared_path = Path(os.getenv("EDITORIAL_SHARED_BUDGET_PATH",
                                         str(Path(root) / "_providers.json"))).resolve()
        self.clock = clock
        try:
            self.state = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.state = {"requests": 0, "providers": {}, "stages": {}, "events": []}
        if not isinstance(self.state, dict):
            self.state = {}
        for key, default in (("requests", 0), ("providers", {}), ("stages", {}), ("events", [])):
            self.state.setdefault(key, default)
        utc_day = datetime.now(timezone.utc).date().isoformat()
        if self.state.get("budget_day") != utc_day:
            self.state.update(budget_day=utc_day, requests=0, cpu_requests=0, stages={}, events=[], routing_skips={})
        try:
            self.shared = json.loads(self.shared_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.shared = {}
        if not isinstance(self.shared, dict):
            self.shared = {}
        # Google daily quotas reset at Pacific midnight, independently of
        # Cloudflare's UTC reset. Preserve that counter across UTC midnight.
        prior_gemma_day = recorded_gemma_day(self.shared)
        prior_counts = self.shared.get("gemma_model_requests", {})
        prior_gemma_requests = self.shared.get("gemma_pacific_requests", max(
            int(self.shared.get("gemma_requests", 0)), sum(int(v) for v in prior_counts.values())))
        prior_flash_lite_requests = int(self.shared.get("gemini_flash_lite_requests", 0) or 0)
        prior_helium_requests = int(self.shared.get("gemini_helium_requests", 0) or 0)
        recovered_gemma = recovered_flash_lite = recovered_helium = False
        flash_lite_seen = False
        if self.shared.get("budget_day") != utc_day:
            # Recover earlier editions when upgrading from per-edition state
            # or when the shared budget is first created.
            requests, providers = 0, dict(self.shared.get("providers", {}))
            cloudflare_seen = hydrogen_seen = helium_seen = gemma_seen = False
            for path in self.path.parent.glob("????-??-??.json"):
                try:
                    prior = json.loads(path.read_text(encoding="utf-8"))
                    if prior.get("budget_day") != utc_day:
                        continue
                    requests += int(prior.get("requests", 0))
                    cloudflare_seen |= any(str(event.get("model", "")).startswith("cloudflare:")
                                           for event in prior.get("events", []))
                    hydrogen_seen |= any(event.get("model") == "gemini:gemini-4-hydrogen"
                                         for event in prior.get("events", []))
                    helium_seen |= any(event.get("model") == "gemini:" + GEMINI_HELIUM_MODEL
                                       for event in prior.get("events", []))
                    gemma_seen |= any(event.get("model") in {"gemini:" + m for m in GEMMA_MODELS}
                                      for event in prior.get("events", []))
                    flash_lite_seen |= any(event.get("model") == "gemini:" + GEMINI_FLASH_LITE_MODEL
                                           for event in prior.get("events", []))
                    for key, value in prior.get("providers", {}).items():
                        saved = providers.setdefault(key, {})
                        saved["next_at"] = max(saved.get("next_at", 0), value.get("next_at", 0))
                        if value.get("retry_at", 0) > saved.get("retry_at", 0):
                            saved.update(retry_at=value["retry_at"], last_kind=value.get("last_kind", "rate_limit"))
                except (OSError, ValueError, TypeError, AttributeError):
                    continue
            self.shared.update(budget_day=utc_day, requests=requests, providers=providers,
                               cpu_requests=0,
                               cloudflare_requests=0,
                               gemini_hydrogen_requests=(CONFIG["max_gemini_hydrogen_requests_per_day"]
                                                         if hydrogen_seen else 0),
                               gemini_helium_requests=(CONFIG["max_gemini_helium_requests_per_day"]
                                                       if helium_seen else 0),
                               gemini_flash_lite_requests=(CONFIG["max_gemini_flash_lite_requests_per_day"]
                                                           if flash_lite_seen else 0),
                               gemma_requests=(CONFIG["max_gemma_requests_per_day"] if gemma_seen else 0),
                               cloudflare_neurons_reserved=(CONFIG["max_cloudflare_neurons_per_day"]
                                                           if cloudflare_seen else 0))
            self.shared.pop("provider_requests", None)
            recovered_gemma = gemma_seen
            recovered_flash_lite = flash_lite_seen
            recovered_helium = helium_seen
        pacific_day = gemma_budget_day()
        if prior_gemma_day == pacific_day:
            self.shared["gemma_pacific_requests"] = prior_gemma_requests
            self.shared["gemini_flash_lite_requests"] = prior_flash_lite_requests
            self.shared["gemini_helium_requests"] = prior_helium_requests
        elif recovered_gemma or recovered_flash_lite or recovered_helium:
            self.shared["gemma_pacific_requests"] = self.shared["gemma_requests"]
            self.shared["gemini_flash_lite_requests"] = (
                CONFIG["max_gemini_flash_lite_requests_per_day"] if recovered_flash_lite else 0)
            self.shared["gemini_helium_requests"] = (
                CONFIG["max_gemini_helium_requests_per_day"] if recovered_helium else 0)
        else:
            self.shared["gemma_pacific_requests"] = 0
            self.shared["gemini_flash_lite_requests"] = 0
            self.shared["gemini_helium_requests"] = 0
            self.shared["gemma_model_requests"] = {model: 0 for model in GEMMA_MODELS}
        self.shared["gemma_budget_day"] = pacific_day
        self.shared.setdefault("requests", 0)
        self.shared.setdefault("cloudflare_requests", 0)
        self.shared.setdefault("cpu_requests", 0)
        self.shared.setdefault("gemini_hydrogen_requests", 0)
        self.shared.setdefault("gemini_helium_requests", 0)
        self.shared.setdefault("gemini_flash_lite_requests", 0)
        self.shared.setdefault("gemma_requests", 0)
        if "gemma_model_requests" not in self.shared:
            recorded = Counter(str(event.get("model", "")).split(":", 1)[-1]
                               for event in self.state.get("events", [])
                               if str(event.get("model", "")) in {"gemini:" + m for m in GEMMA_MODELS})
            unknown = max(0, self.shared["gemma_pacific_requests"] - sum(recorded.values()))
            self.shared["gemma_model_requests"] = {model: recorded[model] + unknown for model in GEMMA_MODELS}
        self.shared.setdefault("cloudflare_neurons_reserved", 0)
        if "provider_requests" not in self.shared:
            # Older budgets contain only a total. Use recorded events and charge
            # unknown requests to each legacy provider until the next UTC day.
            counts = Counter()
            for event in self.state.get("events", []):
                entry = str(event.get("model", ""))
                provider = entry.split(":", 1)[0]
                if provider in {"gemini", "nvidia"} and entry not in (
                        {"gemini:gemini-4-hydrogen", "gemini:" + GEMINI_HELIUM_MODEL}
                        | {"gemini:" + m for m in GEMMA_MODELS}):
                    counts[provider] += 1
            legacy = (self.shared["requests"] - self.shared["cloudflare_requests"]
                      - self.shared["gemini_hydrogen_requests"] - self.shared["gemma_requests"]
                      - self.shared.get("cpu_requests", 0))
            unknown = max(0, legacy - sum(counts.values()))
            self.shared["provider_requests"] = {p: counts[p] + unknown for p in ("gemini", "nvidia")}
        providers = self.shared.setdefault("providers", {})
        for key, value in self.state["providers"].items():
            providers.setdefault(key, value)
        # Older runs treated Cloudflare's daily limit as a rolling 24-hour
        # cooldown. It resets at UTC midnight instead.
        for key, entry in providers.items():
            if key.startswith("cloudflare:") and entry.get("last_kind") == "daily_quota":
                failed_at = datetime.fromtimestamp(max(0, entry.get("retry_at", 0) - 86400), timezone.utc)
                reset = (failed_at + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
                entry.update(last_kind="budget_exhausted", retry_at=reset)
        self.state["providers"] = providers
        self.started = time.monotonic()
        self.deadline = time.monotonic() + run_seconds()
        # These counters intentionally live only for this process. A scheduled
        # recovery starts a fresh runtime and may continue unresolved records,
        # while the shared daily counter below still enforces the hard quota.
        self.run_cpu_requests = 0
        self.run_cpu_bulk_requests = 0
        self.run_cpu_stage_requests = Counter()
        self.cpu_stage_circuit = set()
        # A long triage pass may try several providers for every batch. Keep
        # the console readable by announcing each failure class once per
        # stage; detailed counts and model names remain in provider diagnostics.
        self._logged_triage_fallbacks = set()

    def save(self):
        self.state["elapsed_seconds"] = round(time.monotonic() - self.started, 2)
        for path, value in ((self.shared_path, self.shared), (self.path, self.state)):
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_suffix(".tmp")
            temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
            temp.replace(path)

    def cache_counts(self, stage, hits, misses):
        counts = self.state.setdefault("cache", {}).setdefault(stage, {"hits": 0, "misses": 0})
        counts["hits"] += hits
        counts["misses"] += misses
        self.save()

    def reject_cpu_decision(self, stage):
        """Back off when valid JSON fails the editorial row validator."""
        events = self.state["events"]
        if not events or events[-1].get("stage") != stage or not events[-1].get("model", "").startswith("cpu:"):
            return
        event = events[-1]
        event["result"] = "invalid_decision"
        state = self.state["providers"].setdefault(event["model"], {})
        state.update(retry_at=self.clock() + 180, last_kind="invalid_json")
        self.save()

    @staticmethod
    def _cpu_run_limit(key, fallback):
        try:
            return max(0, int(CONFIG.get(key, fallback)))
        except (TypeError, ValueError):
            return fallback

    def _cpu_run_limit_failure(self, stage, entry, request_tag=None):
        """Stop bulk CPU work without turning an unresolved row into a result."""
        if stage in self.cpu_stage_circuit:
            event = {"stage": stage, "model": entry, "result": "record_timeout",
                     "reason": "cpu_stage_circuit_open"}
            if request_tag:
                event["request_tag"] = request_tag
            self.state["events"].append(event)
            self.save()
            return ProviderFailure("record_timeout")
        limit = self._cpu_run_limit("max_cpu_requests_per_run", 40)
        bulk_limit = self._cpu_run_limit("max_cpu_bulk_requests_per_run", 24)
        stage_key = f"max_cpu_{stage}_requests_per_run"
        stage_limit = self._cpu_run_limit(stage_key, bulk_limit)
        if self.run_cpu_requests >= limit:
            reason = "total"
        elif stage in {"triage", "triage_priority", "analysis", "analysis_relevance"} and self.run_cpu_bulk_requests >= bulk_limit:
            reason = "bulk"
        elif stage in {"triage", "triage_priority", "analysis", "analysis_relevance"} and self.run_cpu_stage_requests[stage] >= stage_limit:
            reason = stage
        else:
            return None
        event = {"stage": stage, "model": entry, "result": "budget_exhausted",
                 "reason": "cpu_run_limit_" + reason}
        if request_tag:
            event["request_tag"] = request_tag
        self.state["events"].append(event)
        self.save()
        return ProviderFailure("budget_exhausted")

    def request(self, stage, prompt, pool, transport=None, *, avoid_providers=(), avoid_models=(), retry_transient=True,
                only_provider=None, exclude_providers=(), extra_input_tokens=0, max_attempts=None,
                request_tag=None, response_validator=None):
        # The caller supplies only a compact stage/batch label. Sanitize it
        # before it reaches logs or the diagnostic state so source text can
        # never be echoed as an identifier.
        request_tag = re.sub(r"[^A-Za-z0-9_.-]", "_", str(request_tag or ""))[:80] or None
        role = ("vision" if stage == "vision" else "suggestions" if "suggestions" in stage or stage.startswith("anniversary_") else "audit" if "audit" in stage or stage == "shadow_comparison" else "proofread" if "proofread" in stage
                else "draft" if "draft" in stage else "translation" if "translat" in stage
                else "triage" if stage in {"triage", "triage_priority"} else "analysis")
        limits = stage_limits(
            CONFIG, stage, os.getenv("EDITORIAL_PRODUCTION") == "1",
            isolated=os.getenv("EDITORIAL_ISOLATED_ROUTING") == "1",
        )
        # Isolated editorial experiments must leave a durable pending record
        # quickly when a provider is unhealthy. Production keeps the normal
        # retry and rotation policy unless this explicit opt-in is present.
        isolated_routing = os.getenv("EDITORIAL_ISOLATED_ROUTING") == "1"
        try:
            isolated_provider_cooldown = max(
                60.0, float(os.getenv("EDITORIAL_ISOLATED_PROVIDER_COOLDOWN_SECONDS", "900"))
            )
        except (TypeError, ValueError):
            isolated_provider_cooldown = 900.0
        self.state["current_stage"] = role
        preferred = os.getenv("EDITORIAL_AI_PROVIDER", "").lower()
        def wait_for(entry):
            provider = entry.split(":", 1)[0]
            model_state = self.state["providers"].get(entry, {})
            provider_state = self.state["providers"].get("provider:" + provider, {})
            return max(0, model_state.get("next_at", 0) - self.clock(),
                       provider_state.get("next_at", 0) - self.clock())

        routing_skips_dirty = False

        def skipped(entry, reason):
            nonlocal routing_skips_dirty
            # Routing decisions are distinct from HTTP requests and never consume
            # provider allowance. Keep them out of the request event stream.
            # Isolated runs can encounter the same exhausted route for every
            # record in a batch; aggregate those counters until the next real
            # request (or the final failure) instead of writing on every skip.
            counts = self.state.setdefault("routing_skips", {}).setdefault(stage, {}).setdefault(entry, {})
            counts[reason] = counts.get(reason, 0) + 1
            if isolated_routing:
                routing_skips_dirty = True
            else:
                self.save()

        def flush_routing_skips():
            nonlocal routing_skips_dirty
            if routing_skips_dirty:
                routing_skips_dirty = False
                self.save()

        # Use another available provider during long cooldowns. Independent
        # reviews still prefer a provider different from the analysis provider.
        entries = list(CONFIG["models"][role])
        if only_provider:
            entries = [entry for entry in entries if entry.split(":", 1)[0] == only_provider]
        from editorial_cpu import MODEL as CPU_MODEL
        from editorial_cpu import enabled as cpu_enabled
        # Use the free runner when remote providers cannot supply suggestions.
        # The small local model has repeatedly timed out on global editorial
        # comparisons. Keep it available for explicit CPU diagnostics, but do
        # not let it silently replace the provider-backed final ranking.
        if (cpu_enabled() and only_provider in (None, "cpu")
                and (stage != "global_selection" or only_provider == "cpu")):
            entries.append("cpu:" + CPU_MODEL)
        if role == "proofread":
            # A second provider can complete copy checks when Gemini is busy.
            # Reuse the configured audit model without invalidating cached
            # editorial judgements when only provider fallback changes.
            entries = [entry for entry in CONFIG["models"]["audit"]
                       if entry.startswith("nvidia:")] + entries
        models = sorted(dict.fromkeys(entries), key=lambda entry: (
            entry.startswith("cpu:"),
            entry.split(":", 1)[0] in avoid_providers,
            entry in avoid_models,
            wait_for(entry) > 15,
            wait_for(entry) if wait_for(entry) > 15 else 0,
            bool(preferred) and entry.split(":", 1)[0] != preferred))
        if isolated_routing:
            # Keep each isolated request to one remote route and the local CPU
            # fallback. Cycling through every configured model after a 429 or
            # 503 creates long, noisy runs without improving the cached result.
            remote_models = [entry for entry in models if not entry.startswith("cpu:")]
            if stage == "shadow_comparison" and cloudflare_enabled():
                # The final comparison has an explicit Cloudflare finish
                # reserve. Prefer that bounded free route over a primary model
                # that may have consumed its daily quota earlier in the run.
                remote_models.sort(key=lambda entry: not entry.startswith("cloudflare:"))
            cpu_fallback = (next((entry for entry in models if entry.startswith("cpu:")), None)
                            if cpu_enabled() else None)
            primary_provider = remote_models[0].split(":", 1)[0] if remote_models else None
            remote_fallback = next((
                entry for entry in remote_models[1:]
                if entry.split(":", 1)[0] != primary_provider
            ), None)
            fallback = cpu_fallback or remote_fallback
            models = [entry for entry in (remote_models[0] if remote_models else None, fallback)
                      if entry is not None]
        last = ProviderFailure("no_available_provider")
        # A depleted fallback must not hide a different model's temporary
        # outage. Preserve the most useful recovery reason across providers.
        priority = {"no_available_provider": 0, "budget_exhausted": 1, "model_unavailable": 2,
                    "daily_quota": 3, "credentials": 4, "invalid_request": 4,
                    "temporary": 5, "rate_limit": 5, "invalid_json": 5, "record_timeout": 6, "record_invalid": 6}
        max_wait = 150 if cpu_enabled() and stage in {"anniversary_audit", "anniversary_reconsider"} else 60
        attempts = (1 if isolated_routing else
                    CONFIG["attempts"] if max_attempts is None else
                    max(1, min(CONFIG["attempts"], int(max_attempts))))
        for attempt in range(attempts):
            retry_times = []
            failures = []
            for entry in models:
                provider, model = entry.split(":", 1)
                if provider in exclude_providers:
                    continue
                if provider == "cloudflare" and not cloudflare_enabled():
                    skipped(entry, "disabled")
                    continue
                if provider == "gemini" and not os.getenv("GEMINI_API_KEY"):
                    skipped(entry, "disabled")
                    continue
                if provider == "nvidia" and not getattr(pool, "api_keys", []):
                    continue
                if provider == "nvidia" and os.getenv("EDITORIAL_PRODUCTION") == "1":
                    # The developer endpoint is licensed for testing and development.
                    continue
                if provider == "cpu" and not cpu_enabled():
                    continue
                if (provider == "gemini" and model.startswith("gemini-")
                        and model not in GEMINI_PRODUCTION_FREE_MODELS
                        and os.getenv("EDITORIAL_PRODUCTION") == "1"):
                    # Do not risk billing when the key's project tier is unknown.
                    continue
                state = self.state["providers"].setdefault(entry, {})
                provider_state = self.state["providers"].setdefault("provider:" + provider, {})
                if time.monotonic() >= self.deadline:
                    self.save()
                    raise ProviderFailure("budget_exhausted")
                reservation = 0
                if provider == "cpu":
                    from editorial_cpu import (
                        FINISH_RESERVE_SECONDS,
                        max_items,
                        prompt_item_count,
                        seconds_remaining,
                    )
                    if stage not in {"suggestions", "draft_article"} and prompt_item_count(prompt) > max_items(stage):
                        # This is a routing decision, not an inference failure:
                        # the caller will split the unresolved records and
                        # retry them without charging a CPU request slot.
                        skipped(entry, "split_required")
                        self.save()
                        raise ProviderFailure("split_required")
                    if stage == "historical_dedup" and prompt_item_count(prompt) > 1:
                        from editorial_cpu import compact_historical_prompt
                        compact, _ = compact_historical_prompt(prompt)
                        if len(compact.encode("utf-8")) > 32000:
                            skipped(entry, "split_required")
                            self.save()
                            raise ProviderFailure("split_required")
                    limited = self._cpu_run_limit_failure(stage, entry, request_tag)
                    if limited is not None:
                        skipped(entry, limited.kind)
                        failures.append(limited)
                        continue
                    cpu_seconds = seconds_remaining()
                    if (cpu_seconds == 0 or (role in {"triage", "analysis"}
                                            and stage not in {"global_selection", "global_coverage"} and cpu_seconds is not None
                                            and cpu_seconds <= FINISH_RESERVE_SECONDS)):
                        skipped(entry, "cpu_time_exhausted" if cpu_seconds == 0 else "finish_reserve")
                        failures.append(ProviderFailure("budget_exhausted"))
                        continue
                    if self.shared.get("cpu_requests", 0) >= CONFIG["max_cpu_requests_per_day"]:
                        skipped(entry, "daily_budget_exhausted")
                        failures.append(ProviderFailure("budget_exhausted"))
                        continue
                elif provider == "cloudflare":
                    try:
                        reservation = cloudflare_reservation(model, prompt, stage, extra_input_tokens)
                    except KeyError:
                        continue
                    if self.shared["cloudflare_neurons_reserved"] + reservation > limits["cloudflare"]:
                        skipped(entry, "budget_exhausted")
                        failures.append(ProviderFailure("budget_exhausted"))
                        continue
                elif provider == "gemini" and model == "gemini-4-hydrogen":
                    if self.shared["gemini_hydrogen_requests"] >= CONFIG["max_gemini_hydrogen_requests_per_day"]:
                        skipped(entry, "daily_budget_exhausted")
                        failures.append(ProviderFailure("budget_exhausted"))
                        continue
                elif provider == "gemini" and model == GEMINI_HELIUM_MODEL:
                    if self.shared["gemini_helium_requests"] >= CONFIG["max_gemini_helium_requests_per_day"]:
                        skipped(entry, "budget_exhausted")
                        failures.append(ProviderFailure("budget_exhausted"))
                        continue
                elif provider == "gemini" and model in GEMMA_MODELS:
                    if (self.shared["gemma_pacific_requests"] >= limits["gemma"]
                            or self.shared["gemma_model_requests"].get(model, 0)
                            >= limits["gemma_model"]):
                        skipped(entry, "budget_exhausted")
                        failures.append(ProviderFailure("budget_exhausted"))
                        continue
                elif provider == "gemini" and model == GEMINI_FLASH_LITE_MODEL:
                    flash_lite_limit = CONFIG["max_gemini_flash_lite_requests_per_day"]
                    finish_reserve = CONFIG["finish_reserve_gemini_flash_lite_requests"]
                    bulk_limit = max(0, flash_lite_limit - finish_reserve)
                    from editorial_budget import FINISH_STAGES
                    is_isolated_shadow_finish = (
                        isolated_routing and stage == "shadow_comparison"
                    )
                    is_bulk_stage = stage not in FINISH_STAGES and not is_isolated_shadow_finish
                    if (self.shared["gemini_flash_lite_requests"] >= flash_lite_limit
                            or (is_bulk_stage and self.shared["gemini_flash_lite_requests"] >= bulk_limit)
                            or self.shared["provider_requests"].get(provider, 0)
                            >= CONFIG["provider_daily_request_limits"].get(provider, 0)):
                        skipped(entry, "budget_exhausted")
                        failures.append(ProviderFailure("budget_exhausted"))
                        continue
                elif (self.shared["requests"] - self.shared["cloudflare_requests"]
                      - self.shared["gemini_hydrogen_requests"] - self.shared["gemma_requests"]
                      - self.shared.get("cpu_requests", 0)
                      >= CONFIG["max_requests_per_day"]) or (self.shared["provider_requests"].get(provider, 0)
                      >= CONFIG["provider_daily_request_limits"].get(provider, 0)):
                    skipped(entry, "daily_budget_exhausted")
                    failures.append(ProviderFailure("budget_exhausted"))
                    continue
                if state.get("retry_at", 0) > self.clock():
                    last = ProviderFailure(state.get("last_kind", "rate_limit"),
                                           state["retry_at"] - self.clock())
                    failures.append(last)
                    if last.kind in {"temporary", "rate_limit", "invalid_json"} and last.retry_at <= max_wait:
                        retry_times.append(state["retry_at"])
                    continue
                if provider_state.get("retry_at", 0) > self.clock():
                    remaining = provider_state["retry_at"] - self.clock()
                    last = ProviderFailure(provider_state.get("last_kind", "temporary"), remaining,
                                           provider_state.get("status"))
                    failures.append(last)
                    if last.kind in {"temporary", "rate_limit"} and remaining <= max_wait:
                        retry_times.append(provider_state["retry_at"])
                    continue
                wait = max(0, state.get("next_at", 0) - self.clock(),
                           provider_state.get("next_at", 0) - self.clock())
                if wait > 0:
                    if time.monotonic() + wait >= self.deadline:
                        raise ProviderFailure("budget_exhausted")
                    time.sleep(wait)
                self.state["requests"] += 1
                self.shared["requests"] += 1
                if provider == "cpu":
                    self.state["cpu_requests"] = self.state.get("cpu_requests", 0) + 1
                    self.shared["cpu_requests"] = self.shared.get("cpu_requests", 0) + 1
                    self.run_cpu_requests += 1
                    if stage in {"triage", "triage_priority", "analysis", "analysis_relevance"}:
                        self.run_cpu_bulk_requests += 1
                        self.run_cpu_stage_requests[stage] += 1
                elif provider == "cloudflare":
                    self.shared["cloudflare_requests"] += 1
                    # Reserve before sending, including failed or interrupted calls.
                    self.shared["cloudflare_neurons_reserved"] += reservation
                elif provider == "gemini" and model == "gemini-4-hydrogen":
                    self.shared["gemini_hydrogen_requests"] += 1
                elif provider == "gemini" and model == GEMINI_HELIUM_MODEL:
                    self.shared["gemini_helium_requests"] += 1
                elif provider == "gemini" and model in GEMMA_MODELS:
                    self.shared["gemma_requests"] += 1
                    self.shared["gemma_pacific_requests"] += 1
                    counts = self.shared["gemma_model_requests"]
                    counts[model] = counts.get(model, 0) + 1
                elif provider == "gemini" and model == GEMINI_FLASH_LITE_MODEL:
                    self.shared["gemini_flash_lite_requests"] += 1
                    counts = self.shared["provider_requests"]
                    counts[provider] = counts.get(provider, 0) + 1
                else:
                    counts = self.shared["provider_requests"]
                    counts[provider] = counts.get(provider, 0) + 1
                self.state["current_stage"] = stage
                self.state["stages"][stage] = self.state["stages"].get(stage, 0) + 1
                state["next_at"] = self.clock() + CONFIG.get(provider + "_cooldown", 0 if provider == "cpu" else 12)
                # Pace each model separately. A short shared spacing also
                # protects the project endpoint when rotating models.
                shared_spacing = CONFIG.get(provider + "_shared_cooldown", 1)
                provider_state["next_at"] = self.clock() + (0 if provider == "cpu" else shared_spacing)
                self.save()
                try:
                    result = (transport(provider, model, prompt, pool) if transport else
                              self._send(provider, model, prompt, pool, stage=stage,
                                        request_tag=request_tag))
                    if provider == "cloudflare" and isinstance(result, MeteredResponse):
                        # The provider reports the actual neuron charge. Keep a
                        # margin and retain the full reservation on failed calls.
                        charged = math.ceil(result.neurons * 1.1 + 1)
                        self.shared["cloudflare_neurons_reserved"] += charged - reservation
                        result = result.text
                        self.save()
                    try:
                        parsed_result = json.loads(result)
                    except (ValueError, TypeError):
                        from nvidia_client import _repair_model_json
                        result = _repair_model_json(re.sub(r"<think>.*?</think>", "", result or "", flags=re.DOTALL))
                        parsed_result = json.loads(result)
                    if response_validator is not None:
                        try:
                            valid_response = bool(response_validator(parsed_result))
                        except (ValueError, KeyError, TypeError, AttributeError):
                            valid_response = False
                        if not valid_response:
                            raise ProviderFailure("invalid_json")
                    event = {"stage": stage, "model": entry, "result": "ok"}
                    if request_tag:
                        event["request_tag"] = request_tag
                    self.state["events"].append(event)
                    state.pop("failure_streak", None)
                    state.pop("retry_at", None)
                    state.pop("last_kind", None)
                    if provider != "cpu":
                        provider_state.pop("failure_streak", None)
                        provider_state.pop("retry_at", None)
                        provider_state.pop("last_kind", None)
                        provider_state.pop("status", None)
                    self.save()
                    return result
                except ProviderFailure as exc:
                    last = exc
                    if (provider == "cpu" and exc.kind == "record_timeout"
                            and (stage == "global_selection" or (isolated_routing and stage in {
                                "analysis", "analysis_relevance", "audit", "audit_single",
                                "audit_reconsider", "audit_reconsider_single", "historical_dedup",
                                "audit_metadata_repair", "anniversary_audit", "anniversary_reconsider",
                                "suggestions_context"}))):
                        self.cpu_stage_circuit.add(stage)
                        if stage == "global_selection":
                            print("[Seleção] CPU excedeu o tempo neste passo; os próximos lotes usarão "
                                  "pontuações editoriais verificadas.", flush=True)
                        else:
                            print(f"[Editorial] CPU excedeu o tempo em {stage}; os registos pendentes "
                                  "ficam para a retoma em cache.", flush=True)
                except (requests.RequestException, TimeoutError):
                    last = ProviderFailure("temporary")
                except (ValueError, KeyError, TypeError):
                    last = ProviderFailure("invalid_json")
                if stage in {"triage", "triage_priority"}:
                    message = ("Resposta incompleta; a recuperar apenas os títulos pendentes."
                               if last.kind == "invalid_json" else
                               "Um modelo ficou indisponível; a tentar a alternativa seguinte.")
                    log_key = (stage, message)
                    if log_key not in self._logged_triage_fallbacks:
                        self._logged_triage_fallbacks.add(log_key)
                        print(f"[Escolha] {message}", flush=True)
                delay = {"daily_quota": 86400, "credentials": 86400, "model_unavailable": 3600, "record_timeout": 0,
                         "record_invalid": 0,
                         "budget_exhausted": 86400, "rate_limit": 60, "temporary": 30, "invalid_json": 60}.get(last.kind, 3600)
                if last.kind == "daily_quota" and provider == "gemini":
                    delay = gemini_daily_reset_seconds(self.clock())
                if last.kind == "budget_exhausted" and provider == "cloudflare":
                    utc = datetime.fromtimestamp(self.clock(), timezone.utc)
                    delay = ((utc + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0) - utc).total_seconds()
                    # A provider 429 blocks Cloudflare for the reset window,
                    # but must not overwrite our local usage counter. Earlier
                    # calls already reserve their estimated usage; replacing
                    # it with the daily maximum would destroy the finish-stage
                    # reserve for global selection.
                if last.kind in {"temporary", "rate_limit"}:
                    state["failure_streak"] = state.get("failure_streak", 0) + 1
                    if state["failure_streak"] >= 3:
                        delay = max(delay, 120)
                if provider != "cpu" and last.scope == "provider" and last.kind in {
                        "rate_limit", "daily_quota", "budget_exhausted", "temporary"}:
                    provider_state.update(retry_at=self.clock() + max(delay, last.retry_at),
                                          last_kind=last.kind, status=last.status)
                elif provider != "cpu" and last.kind == "temporary" and last.status == 503:
                    provider_streak = provider_state.get("failure_streak", 0) + 1
                    provider_state["failure_streak"] = provider_streak
                    if isolated_routing or provider_streak >= 3:
                        # Repeated gateway outages should not rotate through
                        # every model and consume the run before recovery.
                        circuit_delay = (isolated_provider_cooldown if isolated_routing else
                                         min(1800, 120 * (2 ** (provider_streak - 3))))
                        delay = max(delay, circuit_delay)
                        provider_state.update(retry_at=self.clock() + max(delay, last.retry_at),
                                             last_kind=last.kind, status=last.status)
                elif provider != "cpu":
                    provider_state.pop("failure_streak", None)
                    provider_state.pop("retry_at", None)
                    provider_state.pop("last_kind", None)
                    provider_state.pop("status", None)
                last.retry_at = max(delay, last.retry_at)
                state["retry_at"] = self.clock() + max(delay, last.retry_at)
                state["last_kind"] = last.kind
                event = {"stage": stage, "model": entry, "result": last.kind}
                if request_tag:
                    event["request_tag"] = request_tag
                failures.append(last)
                if last.status is not None:
                    event["http_status"] = last.status
                self.state["events"].append(event)
                if last.kind in {"temporary", "rate_limit", "invalid_json"}:
                    retry_times.append(state["retry_at"])
                self.save()
            last = max(failures, key=lambda failure: (priority.get(failure.kind, 0), -failure.retry_at),
                       default=ProviderFailure("no_available_provider"))
            short_rate_limit = last.kind == "rate_limit" and last.retry_at <= 60
            if (last.kind in {"record_timeout", "record_invalid"} or (not retry_transient and not short_rate_limit)
                    or attempt + 1 >= attempts or not retry_times):
                break
            wait = max(0, min(retry_times) - self.clock())
            # Brief transient failures can recover during this run. Longer
            # limits are left for the next scheduled recovery.
            if wait > max_wait or time.monotonic() + wait >= self.deadline:
                break
            time.sleep(wait)
        # A request that found only exhausted/disabled routes may not have
        # reached the normal request-level save. Keep its aggregated routing
        # diagnostics before returning the durable failure to the orchestrator.
        flush_routing_skips()
        raise last

    @staticmethod
    def _send(provider, model, prompt, pool, *, stage=None, image_data=None, request_tag=None):
        if provider == "cpu":
            from editorial_cpu import CPUInvalidResponse, CPUUnavailable, ask
            try:
                return ask(prompt, stage=stage, request_tag=request_tag)
            except CPUInvalidResponse as exc:
                kind = ("record_invalid" if stage in {"analysis", "analysis_relevance", "historical_dedup", "shadow_comparison", "audit", "audit_single", "audit_reconsider", "audit_metadata_repair",
                                                     "audit_reconsider_single", "anniversary_audit",
                                                     "anniversary_reconsider", "suggestions_context"} else "invalid_json")
                raise ProviderFailure(kind) from exc
            except CPUUnavailable as exc:
                if str(exc) == "timeout":
                    raise ProviderFailure("record_timeout") from exc
                raise ProviderFailure("model_unavailable", 300) from exc
        timeout = CONFIG["timeout_seconds"]
        messages = [{"role": "user", "content": prompt}]
        if provider == "nvidia":
            # Use the selected model explicitly, avoiding an untracked model rotation.
            key = pool.api_keys[pool.current_index % len(pool.api_keys)]
            url = "https://integrate.api.nvidia.com/v1/chat/completions"
            headers = {"Authorization": "Bearer " + key}
            payload = {
                "model": model,
                "messages": [{"role": "system", "content": "Return only valid JSON, with no markdown or extended reasoning."},
                             *messages],
                "temperature": 0.2, "max_tokens": CONFIG["max_output_tokens"],
                "response_format": {"type": "json_object"},
            }
            if model.startswith("nvidia/"):
                payload["chat_template_kwargs"] = {"enable_thinking": False}
            elif model.startswith("openai/"):
                payload["reasoning_effort"] = "low"
        elif provider == "gemini":
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            headers = {"x-goog-api-key": os.environ["GEMINI_API_KEY"]}
            if model in ({"gemini-4-hydrogen"} | GEMMA_MODELS):
                timeout = max(timeout, 120)
            payload = {"contents": [{"parts": [{"text": prompt}]}],
                       "generationConfig": gemini_generation_config(model, CONFIG["max_output_tokens"])}
        else:
            url = f"https://api.cloudflare.com/client/v4/accounts/{os.environ['CLOUDFLARE_ACCOUNT_ID']}/ai/run/{model}"
            headers = {"Authorization": "Bearer " + os.environ["CLOUDFLARE_API_TOKEN"]}
            payload = {"messages": messages, "max_tokens": cloudflare_output_limit(CONFIG, stage, prompt)}
            if image_data:
                payload["messages"] = [{"role": "user", "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + image_data}},
                ]}]
            if model in {"@cf/openai/gpt-oss-20b", "@cf/openai/gpt-oss-120b"}:
                payload["reasoning_effort"] = "low"
                payload["response_format"] = {"type": "json_object"}
            elif model == "@cf/google/gemma-4-26b-a4b-it":
                # Reasoning can consume the entire output allowance in small batches.
                payload["chat_template_kwargs"] = {"enable_thinking": False}
                payload["response_format"] = {"type": "json_object"}
        if os.getenv("EDITORIAL_ISOLATED_ROUTING") == "1" and provider != "cpu":
            # Isolated cache experiments must not spend up to two minutes on
            # each unhealthy remote model before moving to the already-ready
            # CPU fallback. Production keeps the provider timeout unchanged.
            try:
                isolated_timeout = max(5, min(120, int(
                    os.getenv("EDITORIAL_ISOLATED_REMOTE_TIMEOUT_SECONDS", "20"))))
            except (TypeError, ValueError):
                isolated_timeout = 20
            timeout = min(timeout, isolated_timeout)
        response = requests.post(url, headers=headers, json=payload, timeout=timeout)
        if not response.ok:
            kind = (cloudflare_failure_kind(response.status_code, response.text) if provider == "cloudflare"
                    else failure_kind(response.status_code, response.text))
            scope = ("provider" if provider == "cloudflare" and kind == "budget_exhausted"
                     else google_quota_scope(response.text) if provider == "gemini" and response.status_code == 429
                     else "model")
            raise ProviderFailure(kind, retry_seconds(response), response.status_code, scope)
        data = response.json()
        if provider == "gemini":
            return "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"] if not p.get("thought"))
        if provider == "cloudflare":
            if data.get("success") is False:
                kind = cloudflare_failure_kind(response.status_code, json.dumps(data))
                raise ProviderFailure(kind, scope="provider" if kind == "budget_exhausted" else "model")
            result = data["result"]
            value = result.get("response") if "response" in result else result["choices"][0]["message"]["content"]
            value = json.dumps(value) if isinstance(value, dict) else value
            neurons = (result.get("usage") or {}).get("neurons")
            if isinstance(neurons, (int, float)) and math.isfinite(neurons) and neurons > 0:
                return MeteredResponse(value, neurons)
            return value
        return data["choices"][0]["message"]["content"]


_runtime = None


def active_runtime():
    """Return the active edition runtime so nested calls share its budget."""
    return _runtime


def get_runtime(day):
    global _runtime
    expected = Path("temp_pregen/editorial_runtime").resolve() / (str(day) + ".json")
    if _runtime is None or _runtime.path != expected:
        _runtime = EditorialRuntime(day)
    return _runtime
