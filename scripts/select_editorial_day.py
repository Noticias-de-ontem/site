"""Select one day and retry technical failures only after their cooldown."""
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))
from next_review_date import FIRST_EDITION, RESERVE_DAYS, next_review_date

from editorial_budget import minimum_cloudflare_reservation
from editorial_calendar import EDITORIAL_SELECTION_VERSION, is_calendar_edition
from editorial_copy_rules import needs_day_quality_refresh


def _env_truthy(name):
    return str(os.getenv(name, "")).strip().lower() in {"1", "true", "yes", "on"}


def generation_paused(now, pause_path=None):
    """Honor the automatic-generation pause without stopping publication.

    ``EDITORIAL_GENERATION_PAUSED`` (or its ``..._SUSPENDED`` alias) is the
    repository-variable switch used by both the GitHub schedule and the
    external dispatcher.  The old resume file
    remains supported for a time-bounded pause.  Only the isolated test
    workflow may explicitly bypass this check; publication has its separate
    ``EDITORIAL_PUBLICATION_SUSPENDED`` control and is never read here.
    """
    if _env_truthy("EDITORIAL_GENERATION_BYPASS_PAUSE") or _env_truthy(
            "EDITORIAL_ISOLATED_TEST_BYPASS_PAUSE"):
        return False
    if (_env_truthy("EDITORIAL_GENERATION_PAUSED")
            or _env_truthy("EDITORIAL_GENERATION_SUSPENDED")):
        return True
    path = pause_path or ROOT / "tools" / "editorial-test-scheduler" / "resume.json"
    if not path.exists():
        return False
    resume_at = datetime.fromisoformat(json.loads(path.read_text(encoding="utf-8"))["resume_at"].replace("Z", "+00:00"))
    if resume_at.tzinfo is None:
        raise ValueError("A retoma exige um fuso horário explícito.")
    return now < resume_at


def _interrupted_cooldown():
    """Return the minimum wait before retrying an abandoned run.

    A workflow can be cancelled after it writes ``in_progress`` and before its
    ``finally`` block records ``recovery_pending``.  Keeping a short cooldown
    avoids starting a second recovery while a cancelled runner is still being
    released, while allowing the next scheduled run to pick up legacy state.
    """
    try:
        minutes = int(os.getenv("EDITORIAL_INTERRUPTED_RETRY_COOLDOWN_MINUTES", "15"))
    except (TypeError, ValueError):
        minutes = 15
    return timedelta(minutes=max(1, min(120, minutes)))


def _aware_datetime(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def needs_approved_recommendation_refresh(edition, now=None):
    """Revisit approved recommendations at most once per cooldown window."""
    try:
        hours = max(1, min(168, int(os.getenv("EDITORIAL_APPROVED_RECOMMENDATION_REFRESH_HOURS", "24"))))
    except (TypeError, ValueError):
        hours = 24
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    cutoff = now.astimezone(timezone.utc) - timedelta(hours=hours)
    for post in edition:
        if (not isinstance(post, dict) or post.get("status", "pending") != "approved"
                or post.get("approval_source") != "human" or post.get("human_choice_confirmed") is not True
                or post.get("review_action")):
            continue
        if post.get("shadow_recommendation_pending") is True:
            return True
        latest = _aware_datetime(post.get("last_reconsidered_at"))
        if latest is None:
            for event in reversed(post.get("review_events") or []):
                if (isinstance(event, dict) and event.get("action") == "approved"
                        and event.get("actor") == "human"):
                    latest = _aware_datetime(event.get("occurred_at"))
                    break
        if latest is None or latest <= cutoff:
            return True
    return False


def _interrupted_due(day, state, now):
    """Calculate a stable retry time for a state left at ``in_progress``.

    New states have ``started_at``.  Older state files only have ``started_on``
    and use the start of that UTC day as a conservative fallback.  The result
    is deterministic across selector invocations, so a retry is not postponed
    forever merely because the selector itself does not write state files.
    """
    existing = _aware_datetime(state.get("retry_after"))
    if existing is not None:
        return existing
    started = _aware_datetime(state.get("started_at") or state.get("updated_at"))
    if started is None:
        try:
            started_day = date.fromisoformat(str(state.get("started_on") or day))
        except (TypeError, ValueError):
            return now + _interrupted_cooldown()
        started = datetime.combine(started_day, datetime.min.time(), tzinfo=timezone.utc)
    return started + _interrupted_cooldown()


def recover_interrupted_runs(states, now=None):
    """Make abandoned ``in_progress`` records visible to the retry selector.

    The mutation is intentionally in memory.  The generation workflow rewrites
    the selected state through its normal atomic save path, while callers that
    only inspect the queue do not unexpectedly commit files.  Existing retry
    states and completed states are left untouched.
    """
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(timezone.utc)
    recovered = []
    for day, state in states.items():
        if not isinstance(state, dict) or state.get("status") != "in_progress":
            continue
        state["status"] = "recovery_pending"
        state.setdefault("error", "interrupted")
        state["retry_after"] = _interrupted_due(day, state, now).isoformat()
        state.setdefault("interrupted_at", now.isoformat())
        recovered.append(day)
    return tuple(recovered)


def scheduled_start(today):
    """Prepare future editions; an explicit request can still target today."""
    return today + timedelta(days=1)


def select(posts, states, today, recovery=False, *, now=None):
    recover_interrupted_runs(states)
    end = today + timedelta(days=RESERVE_DAYS)
    current_time = now or datetime.now(timezone.utc)
    if current_time.tzinfo is None:
        current_time = current_time.replace(tzinfo=timezone.utc)
    current_time = current_time.astimezone(timezone.utc)
    if recovery:
        for day in sorted(states):
            if not today <= day < end:
                continue
            state = states[day]
            retryable_ready = (state.get("status") == "ready" and state.get("archive_retry") is True)
            if state.get("status") != "recovery_pending" and not retryable_ready:
                continue
            try:
                due = datetime.fromisoformat(state["retry_after"])
            except (KeyError, ValueError):
                continue
            if due <= current_time:
                return day
        return None
    # A verified-only review can be shown while unavailable Archive.pt
    # captures remain queued. Retry that edition once the persisted cooldown
    # has elapsed so new verified articles can replace its pending options.
    for day, state in sorted(states.items()):
        if (today <= day < end and state.get("status") == "ready"
                and state.get("archive_retry") is True):
            try:
                due = datetime.fromisoformat(str(state.get("retry_after") or ""))
            except ValueError:
                due = current_time
            if due.tzinfo is None:
                due = due.replace(tzinfo=timezone.utc)
            if due <= current_time:
                return day
    requested = sorted({date.fromisoformat(p["date"]) for p in posts
                        if p.get("lang", "pt") == "pt"
                        and is_calendar_edition(p)
                        and p.get("review_action") in {"regenerate", "refresh_image"}
                        and p.get("date", "") >= today.isoformat()
                        and p.get("date", "") < end.isoformat()
                        and states.get(date.fromisoformat(p["date"]), {}).get("status") != "attention_required"})
    if requested:
        return requested[0]
    # Refresh the next pending edition with the new selection process, preserving approvals.
    for post in sorted(posts, key=lambda p: p.get("date", "")):
        try:
            day = date.fromisoformat(post.get("date", ""))
        except (ValueError, TypeError):
            continue
        if (today <= day < end and post.get("lang", "pt") == "pt" and is_calendar_edition(post)
                and (post.get("status", "pending") == "pending"
                     or post.get("archive_scan_pending") is True)
                and (post.get("archive_scan_pending") is True
                     or post.get("editorial_selection_version") != EDITORIAL_SELECTION_VERSION)
                and states.get(day, {}).get("status") not in {"recovery_pending", "attention_required"}
                and not (states.get(day, {}).get("archive_retry") is True
                         and (_aware_datetime(states[day].get("retry_after")) or current_time) > current_time)):
            return day
    for day, state in sorted(states.items()):
        if today <= day < end and state.get("status") == "ready":
            edition = [post for post in posts if post.get("date") == str(day)
                       and post.get("lang", "pt") == "pt"]
            if (edition and (needs_day_quality_refresh(edition)
                             or needs_approved_recommendation_refresh(edition, current_time))):
                return day
    pending_days = {}
    for post in posts:
        if post.get("lang", "pt") == "pt" and is_calendar_edition(post):
            try:
                day = date.fromisoformat(post["date"])
            except (KeyError, ValueError):
                continue
            if today <= day < end and day not in states:
                pending_days.setdefault(day, []).append(post)
    for day, edition in sorted(pending_days.items()):
        if needs_day_quality_refresh(edition):
            return day
    candidates = list(posts)
    for day, state in states.items():
        if today <= day < end and state.get("status") in {"recovery_pending", "attention_required"}:
            # Prevent the normal scheduler from bypassing the retry policy.
            candidates = [p for p in candidates if p.get("date") != str(day) or p.get("lang") != "pt"]
            candidates.extend({"date": str(day), "lang": "pt", "slot": slot, "status": "skip"}
                              for slot in (1, 2))
        elif (today <= day < end and state.get("status") == "ready"
              and state.get("archive_retry") is True):
            try:
                due = datetime.fromisoformat(str(state.get("retry_after") or ""))
            except ValueError:
                due = current_time
            if due.tzinfo is None:
                due = due.replace(tzinfo=timezone.utc)
            if due > current_time:
                # Approved slots remain visible, but do not cause the normal
                # date selector to bypass the archive retry cooldown.
                candidates = [p for p in candidates if p.get("date") != str(day) or p.get("lang") != "pt"]
                candidates.extend({"date": str(day), "lang": "pt", "slot": slot, "status": "skip"}
                                  for slot in (1, 2))
    return next_review_date(candidates, today)


def select_scheduled(posts, states, today, recovery_only=False, *, recovery_today=None):
    # Finish an edition on its own date only if work began before that date.
    # Fresh editions still start tomorrow and past editions never enter the queue.
    recover_interrupted_runs(states)
    recovery_start = today
    if recovery_today is not None:
        state = states.get(recovery_today, {})
        try:
            started = date.fromisoformat(str(state.get("started_on") or state.get("started_at") or "")[:10])
        except (ValueError, TypeError):
            started = recovery_today
        # A legacy record without a start date cannot establish that work
        # began on this edition. Leave it outside same-day recovery.
        if started < recovery_today or (started == recovery_today and state.get("error") == "interrupted"
                                         and (state.get("started_on") or state.get("started_at"))):
            recovery_start = recovery_today
    recovery = select(posts, states, recovery_start, recovery=True)
    return recovery if recovery_only else recovery or select(posts, states, today)


def release_budget_retries(states, budget, now, cpu_available=False, cpu_limit=300):
    """Allow older retry records to resume when either free quota resets."""
    from editorial_budget import gemma_budget_day, recorded_gemma_day
    utc_day = now.astimezone(timezone.utc).date().isoformat()
    reset = (budget.get("budget_day") != utc_day
             or recorded_gemma_day(budget, now) != gemma_budget_day(now))
    cpu_capacity = cpu_available and (budget.get("budget_day") != utc_day
                                    or int(budget.get("cpu_requests", 0)) < cpu_limit)
    if reset or cpu_capacity:
        for state in states.values():
            if state.get("status") == "recovery_pending" and state.get("error") == "budget_exhausted":
                state["retry_after"] = now.isoformat()


def daily_budget_exhausted(budget, max_requests, now=None, *, cloudflare_limit=0, cloudflare_available=False,
                           hydrogen_limit=0, hydrogen_available=False, gemma_limit=0, gemma_available=False,
                           gemma_model_limit=0, production=False, cloudflare_min_reservation=1,
                           cpu_available=False, cpu_limit=300):
    now = now or datetime.now(timezone.utc)
    from editorial_budget import gemma_budget_day, recorded_gemma_day
    if budget.get("budget_day") != now.astimezone(timezone.utc).date().isoformat():
        return False
    hydrogen_requests = int(budget.get("gemini_hydrogen_requests", 0) or 0)
    gemma_current = recorded_gemma_day(budget, now) == gemma_budget_day(now)
    gemma_requests = int(budget.get("gemma_pacific_requests", budget.get("gemma_requests", 0)) or 0) if gemma_current else 0
    requests = (int(budget.get("requests", 0) or 0) - int(budget.get("cloudflare_requests", 0) or 0)
                - hydrogen_requests - int(budget.get("gemma_requests", 0) or 0)
                - int(budget.get("cpu_requests", 0) or 0))
    cloudflare_remaining = cloudflare_limit - int(budget.get("cloudflare_neurons_reserved", 0) or 0)
    model_counts = budget.get("gemma_model_requests", {}) if gemma_current else {}
    cpu_has_capacity = cpu_available and int(budget.get("cpu_requests", 0)) < cpu_limit
    gemma_has_capacity = (gemma_requests < gemma_limit and
                          (not gemma_model_limit or not model_counts
                           or any(int(count) < gemma_model_limit for count in model_counts.values())))
    if production:
        return (not cpu_has_capacity and not (gemma_available and gemma_has_capacity)
                and not (cloudflare_available and cloudflare_remaining >= cloudflare_min_reservation))
    return (requests >= max_requests and not (cloudflare_available and cloudflare_remaining >= cloudflare_min_reservation)
            and not (hydrogen_available and hydrogen_requests < hydrogen_limit)
            and not (gemma_available and gemma_has_capacity))


def select_context_day(posts, today):
    edition = [post for post in posts if post.get("lang", "pt") == "pt"
               and post.get("date") == str(today) and is_calendar_edition(post)]
    pending = [post for post in edition if post.get("status", "pending") == "pending"]
    if ({post.get("slot") for post in edition} == {1, 2} and pending
            and not any(post.get("review_action") for post in pending)
            and not needs_day_quality_refresh(pending)):
        return today
    return None


def main():
    from editorial_cpu import enabled as cpu_enabled
    today = max(FIRST_EDITION, datetime.now(ZoneInfo("Europe/Lisbon")).date())
    explicit = os.getenv("TARGET_INPUT", "").strip()
    recovery_only = os.getenv("RECOVERY_ONLY", "").strip().lower() == "true"
    # Recovery is still generation work: while the schedule is paused, neither
    # a new edition nor an incomplete future edition may be regenerated.
    if generation_paused(datetime.now(timezone.utc)):
        print()
        return
    if explicit:
        day = date.fromisoformat(explicit)
        if day < FIRST_EDITION:
            raise SystemExit("Data anterior ao lançamento.")
        print(day)
        return
    budget_path = ROOT / "editorial_runs" / "provider_budget.json"
    budget = {}
    models = {}
    try:
        budget = json.loads(budget_path.read_text(encoding="utf-8"))
        models = json.loads((ROOT / "editorial_models.json").read_text(encoding="utf-8"))
        if daily_budget_exhausted(budget, models["max_requests_per_day"],
                                  cloudflare_limit=models.get("max_cloudflare_neurons_per_day", 0),
                                  cloudflare_min_reservation=minimum_cloudflare_reservation(models),
                                  cloudflare_available=os.getenv("CLOUDFLARE_FREE_ONLY") == "1",
                                  hydrogen_limit=models.get("max_gemini_hydrogen_requests_per_day", 0),
                                  hydrogen_available=os.getenv("GEMINI_CONFIGURED", "").lower() == "true",
                                  gemma_limit=models.get("max_gemma_requests_per_day", 0),
                                  gemma_model_limit=models.get("max_gemma_model_requests_per_day", 0),
                                  gemma_available=os.getenv("GEMINI_CONFIGURED", "").lower() == "true",
                                  cpu_available=cpu_enabled(),
                                  cpu_limit=models.get("max_cpu_requests_per_day", 300),
                                  production=os.getenv("EDITORIAL_PRODUCTION") == "1"):
            print()
            return
    except (OSError, ValueError, TypeError, KeyError):
        pass
    posts = json.loads((ROOT / "pending_posts.json").read_text(encoding="utf-8"))
    first_target = scheduled_start(today)
    if os.getenv("CONTEXT_ONLY", "").lower() == "true":
        print(select_context_day(posts, first_target) or "")
        return
    states = {}
    for path in (ROOT / "editorial_runs").glob("*.json"):
        try:
            states[date.fromisoformat(path.stem)] = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue
    release_budget_retries(states, budget, datetime.now(timezone.utc), cpu_available=cpu_enabled(),
                           cpu_limit=models.get("max_cpu_requests_per_day", 300))
    recovery_only = os.getenv("RECOVERY_ONLY", "").lower() == "true"
    day = select_scheduled(posts, states, first_target, recovery_only, recovery_today=today)
    print(day or "")


if __name__ == "__main__":
    main()
