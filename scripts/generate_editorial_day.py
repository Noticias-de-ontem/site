"""Generate one edition, committing the queue only after a complete audit."""
import argparse
import json
import os
import signal
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

RETRY_EXIT_CODE = 75
RECOVERABLE_ERRORS = {"temporary", "rate_limit", "daily_quota", "budget_exhausted", "invalid_json",
                      "model_unavailable", "record_timeout", "record_invalid", "deadline",
                      "insufficient_verified_candidates", "archive_scan_incomplete"}


class Deadline(BaseException):
    pass


def stop_at_deadline(*_):
    raise Deadline()


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def approval_improvement_alerts(posts, previous_state):
    """Return once-per-recommendation alerts for approved slots."""
    from audit_editorial_day import shadow_recommendation_issue

    prior = previous_state.get("approval_improvement_fingerprints")
    prior = prior if isinstance(prior, dict) else {}
    fingerprints = dict(prior)
    alerts = []
    for post in posts:
        if (not isinstance(post, dict) or post.get("lang", "pt") != "pt"
                or post.get("status") != "approved"):
            continue
        recommendation = post.get("shadow_recommendation")
        options = post.get("options") if isinstance(post.get("options"), list) else []
        try:
            selected_index = int(post.get("selected_option", 0) or 0)
        except (TypeError, ValueError):
            continue
        if not (0 <= selected_index < len(options)) or not isinstance(recommendation, dict):
            continue
        if shadow_recommendation_issue(recommendation, options, date.fromisoformat(post["date"]),
                                       slot=post.get("slot")):
            continue
        approved = options[selected_index]
        if not isinstance(approved, dict):
            continue
        recommended_url = str(recommendation.get("article_url") or "").strip()
        approved_url = str(approved.get("article_url") or "").strip()
        if not recommended_url or not approved_url or recommended_url == approved_url:
            continue
        try:
            approved_at = datetime.fromisoformat(
                str(post.get("approved_at") or post.get("published_at") or "").replace("Z", "+00:00")
            )
            recommendation_at = datetime.fromisoformat(
                str(recommendation.get("created_at") or "").replace("Z", "+00:00")
            )
            if (approved_at.tzinfo is None or recommendation_at.tzinfo is None
                    or recommendation_at <= approved_at):
                continue
        except ValueError:
            continue
        slot_key = f"{post.get('date')}:{post.get('slot')}"
        fingerprint = recommended_url + "\n" + str(recommendation.get("title") or "")
        if prior.get(slot_key) != fingerprint:
            alerts.append({"slot": post.get("slot"), "approved_title": approved.get("title", ""),
                           "approved_source": approved_url,
                           "recommendation": {"title": recommendation.get("title", ""),
                                              "article_url": recommended_url},
                           "reason": str(recommendation.get("reason") or "").strip()})
        fingerprints[slot_key] = fingerprint
    return alerts, fingerprints


def can_reuse_discovery(previous, day):
    """Reuse a completed snapshot when retrying a provider or shadow comparison."""
    # A completed edition may still reuse its archive discovery when an
    # isolated run refreshes the same date. The snapshot itself is checked
    # for completion and current archive identity by the caller.
    if (previous.get("status") == "ready" and previous.get("date") == str(day)
            and not previous.get("archive_retry")):
        return True
    if (previous.get("date") == str(day) and not previous.get("archive_retry")
            and previous.get("error") == "quality_audit_failed"
            and previous.get("stage") == "shadow_comparison"
            and previous.get("status") in {"recovery_pending", "attention_required"}):
        # The discovery loader still checks the snapshot identity and completion.
        # A failed comparison does not invalidate the underlying source search.
        return True
    return (previous.get("status") == "recovery_pending"
            and previous.get("date") == str(day)
            and previous.get("error") in RECOVERABLE_ERRORS - {
                "insufficient_verified_candidates", "archive_scan_incomplete",
            }
            and not previous.get("archive_retry"))


def invalidate_pending(targets):
    """Regenerate pending slots while preserving approved and published posts."""
    for post in targets:
        if post.get("status", "pending") == "pending":
            post.pop("editorial_pipeline_version", None)


def retry_after(state, runtime, now):
    from editorial_budget import minimum_cloudflare_reservation, stage_limits
    from editorial_runtime import CONFIG, GEMMA_MODELS, cloudflare_enabled, gemini_daily_reset_seconds
    from editorial_cpu import enabled as cpu_enabled
    # A transient failure of the hosted fallback can recover before either
    # remote provider's daily quota resets.
    if (state.get("error") in {"temporary", "rate_limit", "invalid_json", "record_timeout", "record_invalid"} and cpu_enabled()
            and runtime.shared.get("cpu_requests", 0) < CONFIG["max_cpu_requests_per_day"]):
        delay = max(300, min(3600, float(state.get("retry_seconds", 0) or 0)))
        return now + timedelta(seconds=delay)
    model_counts = runtime.shared.get("gemma_model_requests", {})
    models_exhausted = bool(model_counts) and all(
        int(count) >= CONFIG["max_gemma_model_requests_per_day"] for count in model_counts.values())
    if os.getenv("EDITORIAL_PRODUCTION") == "1":
        stage = getattr(runtime, "state", {}).get("current_stage", "")
        limits = stage_limits(CONFIG, stage, True)
        gemma_available = bool(os.getenv("GEMINI_API_KEY"))
        gemma_exhausted = (runtime.shared.get("gemma_pacific_requests", runtime.shared.get("gemma_requests", 0)) >= limits["gemma"]
                           or all(int(model_counts.get(model, 0)) >= limits["gemma_model"]
                                  for model in GEMMA_MODELS))
        cf_available = cloudflare_enabled()
        cf_exhausted = (limits["cloudflare"] - runtime.shared.get("cloudflare_neurons_reserved", 0)
                        < minimum_cloudflare_reservation(CONFIG))
        if state.get("error") == "budget_exhausted" and gemma_available and gemma_exhausted:
            google_reset = now + timedelta(seconds=gemini_daily_reset_seconds(now.timestamp()) + 300)
            if not cf_available:
                return google_reset
            cloudflare_reset = (now + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)
            return min(google_reset, cloudflare_reset)
        if ((gemma_available or cf_available) and (not gemma_available or gemma_exhausted)
                and (not cf_available or cf_exhausted)):
            if not cf_available:
                return now + timedelta(seconds=gemini_daily_reset_seconds(now.timestamp()) + 300)
            return (now + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)
    legacy_requests = (runtime.shared.get("requests", 0) - runtime.shared.get("cloudflare_requests", 0)
                       - runtime.shared.get("gemini_hydrogen_requests", 0) - runtime.shared.get("gemma_requests", 0)
                       - runtime.shared.get("cpu_requests", 0))
    if (state.get("error") == "budget_exhausted" and (
            (os.getenv("EDITORIAL_PRODUCTION") != "1" and legacy_requests >= CONFIG["max_requests_per_day"])
            or runtime.shared.get("gemma_requests", 0) >= CONFIG["max_gemma_requests_per_day"] or models_exhausted)):
        return (now + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)
    if state.get("error") == "daily_quota":
        # Google resets at Pacific midnight. Respect a provider-supplied delay
        # and allow a small margin before scheduling another attempt.
        delay = float(state.get("retry_seconds", 0) or 0) or gemini_daily_reset_seconds(now.timestamp())
        return now + timedelta(seconds=max(300, min(26 * 3600, delay + 300)))
    provider_delay = float(state.get("retry_seconds", 0) or 0)
    minimum = 300 if state.get("error") in {
        "rate_limit", "temporary", "invalid_json", "record_timeout", "record_invalid",
        "archive_scan_incomplete",
    } else 3600
    delay = max(minimum, min(26 * 3600, provider_delay))
    return now + timedelta(seconds=delay)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", required=True, type=date.fromisoformat)
    parser.add_argument("--regenerate-pending", action="store_true")
    args = parser.parse_args()
    day = args.date
    from pregenerator import (FIRST_EDITION, generate_pending_posts_for_interval,
                              regenerate_marked_posts, refresh_marked_post_images)
    from editorial_runtime import get_runtime, ProviderFailure, provider_failure_in_chain, run_seconds
    from editorial_copy_rules import needs_day_quality_refresh
    from editorial_calendar import is_calendar_edition, EDITORIAL_SELECTION_VERSION
    from select_editorial_day import needs_approved_recommendation_refresh
    from audit_editorial_day import audit_day
    if day < FIRST_EDITION:
        parser.error("Data anterior ao lançamento.")
    os.environ["EDITORIAL_RUNTIME_ENABLED"] = "1"
    # The workflow has already restored the verified index from Hugging Face.
    os.environ["PREGENERATOR_SKIP_HF_SYNC"] = "1"
    runtime = get_runtime(day)
    queue = ROOT / "pending_posts.json"
    state_path = ROOT / "editorial_runs" / (day.isoformat() + ".json")
    original = json.loads(queue.read_text(encoding="utf-8"))
    previous = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    approved_refresh_due = needs_approved_recommendation_refresh(
        [p for p in original if p.get("date") == str(day) and p.get("lang") == "pt" and is_calendar_edition(p)]
    )
    if approved_refresh_due:
        print(f"{day}: a próxima pesquisa poderá atualizar a recomendação; a escolha humana fica preservada.",
              flush=True)
    if (previous.get("status") == "ready" and previous.get("archive_retry") is True
            and not args.regenerate_pending):
        try:
            retry_time = datetime.fromisoformat(str(previous.get("retry_after") or ""))
            if retry_time.tzinfo is None:
                retry_time = retry_time.replace(tzinfo=timezone.utc)
            retry_time = retry_time.astimezone(timezone.utc)
        except ValueError:
            retry_time = datetime.now(timezone.utc)
        if retry_time > datetime.now(timezone.utc):
            print(f"{day}: nova pesquisa do arquivo adiada até {retry_time.isoformat()}.", flush=True)
            return 0
    os.environ["EDITORIAL_REUSE_DISCOVERY"] = "1" if can_reuse_discovery(previous, day) else "0"
    regenerate_pending = args.regenerate_pending or previous.get("regenerate_pending") is True
    os.environ["PREGENERATOR_REFRESH_APPROVED_RECOMMENDATIONS"] = "1" if approved_refresh_due else "0"
    if previous:
        requested = any(p.get("date") == str(day) and p.get("lang", "pt") == "pt" and is_calendar_edition(p)
                        and p.get("review_action") for p in original)
        outdated_selection = any(p.get("date") == str(day) and p.get("lang", "pt") == "pt"
                                 and (p.get("status", "pending") == "pending"
                                      or p.get("archive_scan_pending") is True
                                      or (approved_refresh_due and p.get("status") == "approved"))
                                 and (p.get("archive_scan_pending") is True
                                      or (approved_refresh_due and p.get("status") == "approved")
                                      or p.get("editorial_selection_version") != EDITORIAL_SELECTION_VERSION)
                                 for p in original)
        if (previous.get("status") == "ready" and previous.get("archive_retry") is not True
                and not regenerate_pending and not requested and not outdated_selection):
            report = audit_day(original, day, project_root=ROOT)
            if report["complete"]:
                # Older ready states may lack the audit expected by the attempt runner.
                if previous.get("audit") != report:
                    previous["audit"] = report
                    write_json(state_path, previous)
                print(f"{day}: edição já verificada.")
                return 0
    started_at = datetime.now(timezone.utc).replace(microsecond=0)
    state = {"date": str(day), "version": 1, "status": "in_progress", "stage": "discovery",
             "started_on": previous.get("started_on") or started_at.astimezone(
                 ZoneInfo("Europe/Lisbon")).date().isoformat(),
             "started_at": previous.get("started_at") or started_at.isoformat(),
             "attempt_started_at": started_at.isoformat()}
    if regenerate_pending:
        state["regenerate_pending"] = True
        # The request time stays stable across waves and scheduled recoveries.
        prior_request = (previous.get("regeneration_requested_at") or previous.get("started_at")
                         if previous.get("regenerate_pending") is True else None)
        state["regeneration_requested_at"] = prior_request or started_at.isoformat()
    write_json(state_path, state)
    stop_signals = [signal.SIGINT, signal.SIGTERM]
    if hasattr(signal, "SIGALRM"):
        stop_signals.append(signal.SIGALRM)
    prior_signal_handlers = {}
    for stop_signal in stop_signals:
        try:
            prior_signal_handlers[stop_signal] = signal.signal(stop_signal, stop_at_deadline)
        except (OSError, RuntimeError, ValueError):
            # Signal handlers can only be installed from the main thread; a
            # caller that embeds this generator still gets normal exceptions.
            continue
    if hasattr(signal, "SIGALRM"):
        signal.alarm(run_seconds())
    try:
        for attempt in range(1, 4):
            # Keep historical metrics, but classify only failures from this wave.
            runtime.state.pop("deferred_provider_failure", None)
            runtime.state.pop("current_stage", None)
            event_start = len(runtime.state.get("events", []))
            posts = json.loads(json.dumps(original))
            state["attempt"] = attempt
            try:
                targets = [p for p in posts if p.get("date") == str(day) and p.get("lang", "pt") == "pt"
                           and is_calendar_edition(p)]
                if any(p.get("review_action") == "refresh_image" for p in targets):
                    refresh_marked_post_images(targets)
                if any(p.get("review_action") == "regenerate" for p in targets):
                    regenerate_marked_posts(posts, target_date=day)
                if any(p.get("review_action") for p in targets):
                    state["status"] = "attention_required"
                    state["error"] = "requested_refresh_incomplete"
                    break
                # The generator may refresh an approved recommendation without
                # changing the editor's approved option or approval state.
                outdated_selection = any((p.get("status", "pending") == "pending"
                                          or p.get("archive_scan_pending") is True
                                          or (approved_refresh_due and p.get("status") == "approved"))
                                         and (p.get("archive_scan_pending") is True
                                              or (approved_refresh_due and p.get("status") == "approved")
                                              or p.get("editorial_selection_version") != EDITORIAL_SELECTION_VERSION)
                                         for p in targets)
                refreshing = (regenerate_pending or outdated_selection or approved_refresh_due
                              or needs_day_quality_refresh(targets))
                if refreshing:
                    invalidate_pending(targets)
                generated = generate_pending_posts_for_interval(posts, "pt", day, day, source_mode="arquivo-first")
                # A failed refresh deliberately leaves the previous queue intact.
                # Auditing its two stale slots would turn a temporary shortage
                # or a provider failure into a hard failure of the new edition.
                retained_old_queue = (refreshing and isinstance(generated, tuple) and not generated[0]
                                      and any(p.get("status", "pending") == "pending" for p in targets))
                archive_pending_for_audit = any(
                    p.get("date") == str(day) and p.get("lang", "pt") == "pt"
                    and is_calendar_edition(p) and p.get("archive_scan_pending") is True
                    for p in posts
                )
                isolated_suggestion_bypass = False
                if (archive_pending_for_audit
                        and os.getenv("EDITORIAL_ISOLATED_TEST_BYPASS_PAUSE") == "1"):
                    metrics_path = ROOT / "temp_pregen" / "editorial_batches" / str(day) / "selection_metrics.json"
                    try:
                        metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        metrics = {}
                    isolated_suggestion_bypass = (
                        isinstance(metrics, dict) and metrics.get("complete") is True
                        and metrics.get("archive_scan_limit") == 500
                        and type(metrics.get("verified_sources")) is int
                        and metrics["verified_sources"] >= 500
                        and type(metrics.get("externally_triaged")) is int
                        and metrics["externally_triaged"] >= 500
                    )
                report = audit_day(
                    posts, day, project_root=ROOT,
                    allow_missing_external_suggestions=isolated_suggestion_bypass,
                )
                state["audit"] = report
                if retained_old_queue:
                    report["complete"] = False
                    report["retained_previous_queue"] = True
                if not report["complete"]:
                    print(f"[Auditoria] Problemas da edição: {report.get('issues', [])}", flush=True)
                    if os.getenv("EDITORIAL_ISOLATED_TEST_BYPASS_PAUSE") == "1":
                        # Keep failed test drafts available for diagnosis without
                        # changing the real queue or treating them as approved.
                        write_json(ROOT / "editorial_runs" / f"{day}-isolated-draft.json", posts)
                    events = runtime.state.get("events", [])[event_start:]
                    last_result = events[-1].get("result", "") if events else ""
                    deferred = runtime.state.get("deferred_provider_failure", {})
                    # Discovery has already exhausted its available sources
                    # or time budget. Preserve progress for the next run.
                    state["status"] = "recovery_pending"
                    quality_failed = not retained_old_queue and report.get("entries") == 2 and bool(report.get("issues"))
                    state["error"] = ("quality_audit_failed" if quality_failed else
                                      deferred.get("kind") or (last_result if last_result and last_result != "ok"
                                                               else "insufficient_verified_candidates"))
                    if not quality_failed and deferred.get("retry_seconds"):
                        state["retry_seconds"] = deferred["retry_seconds"]
                    break
                write_json(queue, posts)
                state["status"] = "ready"
                state.pop("error", None)
                state.pop("regenerate_pending", None)
                state["stage"] = "ready"
                alerts, fingerprints = approval_improvement_alerts(posts, previous)
                state["approval_improvement_alerts"] = alerts
                state["approval_improvement_fingerprints"] = fingerprints
                archive_pending = any(
                    p.get("date") == str(day) and p.get("lang", "pt") == "pt"
                    and is_calendar_edition(p) and p.get("archive_scan_pending") is True
                    for p in posts
                )
                state["archive_scan_complete"] = not archive_pending
                isolated_triage_accepted = False
                if archive_pending and os.getenv("EDITORIAL_ISOLATED_TEST_BYPASS_PAUSE") == "1":
                    metrics_path = ROOT / "temp_pregen" / "editorial_batches" / str(day) / "selection_metrics.json"
                    try:
                        metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        metrics = {}
                    isolated_triage_accepted = (
                        isinstance(metrics, dict) and metrics.get("complete") is True
                        and metrics.get("archive_scan_limit") == 500
                        and type(metrics.get("verified_sources")) is int
                        and metrics["verified_sources"] >= 500
                        and type(metrics.get("externally_triaged")) is int
                        and metrics["externally_triaged"] >= 500
                    )
                if archive_pending and not isolated_triage_accepted:
                    state["status"] = "recovery_pending"
                    state["stage"] = "discovery"
                    state["error"] = "archive_scan_incomplete"
                    state["archive_retry"] = True
                    state["retry_after"] = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat()
                    print("[Arquivo.pt] Revisão parcial disponível; a edição permanece pendente até concluir as capturas.",
                          flush=True)
                elif isolated_triage_accepted:
                    state["isolated_triage_accepted"] = True
                    state.pop("archive_retry", None)
                    state.pop("retry_after", None)
                    print("[Arquivo.pt] Edição isolada aceite após 500 fontes verificadas e triadas; "
                          "a pesquisa de melhoria fica pendente.", flush=True)
                else:
                    state.pop("archive_retry", None)
                    state.pop("retry_after", None)
                break
            except RuntimeError as exc:
                cause = provider_failure_in_chain(exc)
                kind = cause.kind if isinstance(cause, ProviderFailure) else "technical_error"
                state["error"] = kind
                if isinstance(cause, ProviderFailure) and cause.retry_at:
                    state["retry_seconds"] = cause.retry_at
                if isinstance(cause, ProviderFailure) or attempt == 3:
                    # The provider gateway has already tried its alternatives.
                    # Repeating the entire edition would rescan the archive
                    # while the same provider cooldowns remain in force.
                    state["status"] = ("attention_required" if kind in {
                        "credentials", "invalid_request", "no_available_provider"} else "recovery_pending")
                    break
                time.sleep(30 * attempt)
    except Deadline:
        state["status"] = "recovery_pending"
        state["error"] = "deadline"
    except Exception as exc:
        state["status"] = "recovery_pending"
        state["error"] = type(exc).__name__
        raise
    finally:
        if hasattr(signal, "SIGALRM"):
            signal.alarm(0)
        if state["status"] == "recovery_pending":
            state["retry_after"] = retry_after(state, runtime, datetime.now(timezone.utc)).isoformat()
        finished_at = datetime.now(timezone.utc)
        state["finished_at"] = finished_at.isoformat()
        state["elapsed_seconds"] = max(
            0, int((finished_at - started_at).total_seconds())
        )
        state["requests"] = runtime.state["requests"]
        state["cpu_requests"] = runtime.state.get("cpu_requests", 0)
        if state["status"] != "ready":
            state["stage"] = runtime.state.get("current_stage", state["stage"])
        runtime.save()
        write_json(state_path, state)
        print(json.dumps({k: v for k, v in state.items() if k != "audit"}, ensure_ascii=False))
        for stop_signal, previous_handler in prior_signal_handlers.items():
            if stop_signal == getattr(signal, "SIGALRM", None):
                continue
            try:
                signal.signal(stop_signal, previous_handler)
            except (OSError, RuntimeError, ValueError):
                pass
    if state["status"] == "ready":
        return 0
    if state["status"] == "recovery_pending" and state.get("error") in RECOVERABLE_ERRORS:
        return RETRY_EXIT_CODE
    return 1


if __name__ == "__main__":
    sys.exit(main())
