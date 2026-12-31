"""Run one bounded, resumable editorial generation attempt.

``generate_editorial_day.py`` deliberately stops after one generation wave so
that a provider outage cannot turn a workflow job into an unbounded retry
loop.  This entry point is the workflow-facing companion: it starts that
generator in fresh processes, allowing the existing runtime and archive
caches to survive between waves, and stops as soon as the edition is ready or
the reason for suspension is no longer transient.

The module keeps the orchestration policy separate from process management.
``run_attempt`` accepts injectable clock, sleep, fingerprint, and wave-runner
functions, which makes the retry decisions testable without an API call.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from functools import partial
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional
try:
    from .summarize_editorial_diagnostics import summarize_fragmentation
except ImportError:
    from summarize_editorial_diagnostics import summarize_fragmentation


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
RETRY_EXIT_CODE = 75

# Keep this in sync with the generator's public recoverable result set.  The
# generator remains the authority for deciding whether a provider failure is
# recoverable; this list only tells the wrapper whether another wave is safe.
RECOVERABLE_ERRORS = {
    "temporary",
    "record_timeout",
    "record_invalid",
    "rate_limit",
    "daily_quota",
    "budget_exhausted",
    "invalid_json",
    "model_unavailable",
    "deadline",
    "insufficient_verified_candidates",
    # Discovery can end with retryable Arquivo.pt captures still pending.
    # The generator persists this as recovery_pending; the wave orchestrator
    # must preserve that state instead of converting it to attention_required.
    "archive_scan_incomplete",
}

# Fields which describe the attempt itself rather than durable editorial work.
# In particular, retry timestamps and runtime counters must not make an
# unchanged candidate search look like progress.
_VOLATILE_FIELDS = {
    "attempt",
    "attempted_at",
    "captured_at",
    "created_at",
    "current_stage",
    "elapsed_seconds",
    "last_checked_at",
    "last_image_refresh_at",
    "last_regenerated_at",
    "multi_wave",
    "next_at",
    "retry_after",
    "retry_at",
    "started_at",
    "started_on",
    "stage",
    "updated_at",
    "error",
    "requests",
    "cpu_requests",
    "started",
}
_VOLATILE_FILENAMES = {
    "selection_metrics.json",
    "provider_budget.json",
    "_providers.json",
}


@dataclass(frozen=True)
class WaveResult:
    """The small part of a child process result needed by the policy."""

    returncode: int
    timed_out: bool = False
    terminated: bool = False
    output: str = ""


def _env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        value = default
    return max(minimum, min(maximum, value))


def attempt_seconds() -> int:
    """Overall wall-clock budget for one workflow invocation."""

    # 18,000 seconds leaves roughly 30 minutes in the 330-minute workflow
    # timeout for the caller's save/audit steps.
    return _env_int("EDITORIAL_ATTEMPT_SECONDS", 18_000, 1, 86_400)


def max_waves() -> int:
    return _env_int("EDITORIAL_ATTEMPT_MAX_WAVES", 12, 1, 100)


def max_wait_seconds() -> int:
    """Maximum provider cooldown the wrapper may wait in-process."""

    return _env_int("EDITORIAL_ATTEMPT_MAX_WAIT_SECONDS", 300, 0, 3_600)


def _generator_seconds() -> int:
    # editorial_runtime.run_seconds() clamps this to 16,800.  Mirror the
    # useful bound here without importing the runtime in test-only callers.
    return _env_int("EDITORIAL_RUN_SECONDS", 7_200, 1, 16_800)


def _state_path(root: Path, day: date) -> Path:
    return root / "editorial_runs" / f"{day.isoformat()}.json"


def _discovery_path(root: Path, day: date) -> Path:
    """Return the durable per-edition discovery directory."""

    directory = Path(root) / "temp_pregen" / "editorial_discovery" / day.isoformat()
    directory.mkdir(parents=True, exist_ok=True)
    try:
        for path in directory.iterdir():
            if path.is_file() and path.name.endswith((".tmp", ".part")):
                path.unlink(missing_ok=True)
    except OSError:
        pass
    return directory


def _load_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return default


def _write_json(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def _aware(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _iso_after(seconds: float, now: Callable[[], datetime]) -> str:
    return (now() + timedelta(seconds=max(1, int(seconds)))).isoformat()


def _stable(value: Any, *, drop_fields: Iterable[str] = _VOLATILE_FIELDS) -> Any:
    """Return JSON-like data with volatile bookkeeping removed."""

    fields = set(drop_fields)
    if isinstance(value, dict):
        return {
            str(key): _stable(item, drop_fields=fields)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
            if str(key) not in fields
        }
    if isinstance(value, list):
        return [_stable(item, drop_fields=fields) for item in value]
    if isinstance(value, tuple):
        return [_stable(item, drop_fields=fields) for item in value]
    return value


def _queue_progress(root: Path, day: date) -> Any:
    queue = _load_json(root / "pending_posts.json", [])
    if not isinstance(queue, list):
        return []
    wanted = day.isoformat()
    # The queue is the authoritative durable result.  Keep only the target
    # Portuguese calendar edition so unrelated scheduled dates cannot reset
    # the wave decision.
    selected = [
        item for item in queue
        if isinstance(item, dict)
        and item.get("date") == wanted
        and item.get("lang", "pt") == "pt"
    ]
    return _stable(selected)


def _runtime_progress(root: Path, day: date) -> Any:
    runtime = _load_json(root / "temp_pregen" / "editorial_runtime" / f"{day.isoformat()}.json", {})
    if not isinstance(runtime, dict):
        return {}
    # Runtime request events and counters are intentionally excluded: a retry
    # can append an event without validating a new candidate.  Newer runtime
    # versions may expose durable per-record cache sections; include those if
    # present without coupling this wrapper to a particular schema.
    durable_keys = (
        "decision_cache",
        "record_results",
        "resolved_records",
        "replay_progress",
        "verified_candidates",
    )
    return _stable({key: runtime[key] for key in durable_keys if key in runtime})


def _sqlite_paths(root: Path) -> list[Path]:
    paths: list[Path] = []

    def add(raw: Any) -> None:
        if not raw:
            return
        path = Path(str(raw))
        if not path.is_absolute():
            path = root / path
        path = path.resolve()
        if path not in paths and path.is_file() and path.suffix.lower() in {".sqlite", ".db"}:
            paths.append(path)

    add(os.environ.get("ARQUIVO_NEWS_METADATA_DB"))
    cdxj = os.environ.get("ARQUIVO_CDXJ_DIR")
    if cdxj:
        add(Path(cdxj) / "archive_news_metadata.sqlite")
    add(root / "arquivo_cdxj" / "archive_news_metadata.sqlite")
    add(root / "archive_news_metadata.sqlite")
    return paths


def _sqlite_progress(path: Path, day: date) -> Any:
    """Summarize durable archive rows while ignoring retry timestamps.

    ``replay_attempts.retry_after`` is deliberately omitted because touching a
    temporary failure should not count as a new candidate.  Counts, payload
    sizes, and a deterministic digest of row identities detect new verified
    records and changed extracted facts without hashing SQLite's volatile WAL
    bytes.
    """

    tables = {
        # Only rows for this calendar day can affect this edition.  The other
        # tables are shared replay/discovery checkpoints and are summarized
        # without retaining their payloads.
        "articles": "key,source_published_at,date_evidence,duplicate_key,payload",
        "imported_pages": "key,fingerprint,outcome",
        "replay_attempts": "key,outcome,extractor",
        "live_discovery_cursors": "cursor_key,next_year,next_term",
        "live_discovery_candidates": "cursor_key,candidate_key",
    }
    result: dict[str, Any] = {"path": str(path), "tables": {}}
    try:
        connection = sqlite3.connect(str(path), timeout=2)
    except (OSError, sqlite3.Error):
        return result
    try:
        for table, columns in tables.items():
            try:
                if table == "articles":
                    query = (f"SELECT {columns} FROM {table} "
                             "WHERE substr(source_published_at,6,5)=? OR source_published_at='' "
                             "ORDER BY 1")
                    cursor = connection.execute(query, (day.strftime("%m-%d"),))
                else:
                    cursor = connection.execute(f"SELECT {columns} FROM {table} ORDER BY 1,2")
            except sqlite3.Error:
                continue
            digest = hashlib.sha256()
            count = 0
            for row in cursor:
                # Exclude retry_after by selecting only stable columns above.
                encoded = json.dumps(row, ensure_ascii=False, separators=(",", ":"), default=str)
                digest.update(encoded.encode("utf-8"))
                digest.update(b"\n")
                count += 1
            result["tables"][table] = {"count": count, "digest": digest.hexdigest()}
    finally:
        connection.close()
    return result


def _stable_cache_files(root: Path, day: date) -> Any:
    cache_root = root / "temp_pregen"
    if not cache_root.is_dir():
        return []
    result = []
    try:
        files = sorted(cache_root.rglob("*.json"))
    except OSError:
        return []
    day_key = day.isoformat()
    for path in files:
        if path.name in _VOLATILE_FILENAMES or path.name in {"unresolved.json"} or path.name.endswith(".tmp"):
            continue
        if "editorial_runtime" in path.parts or "selection_metrics" in path.name:
            continue
        # Candidate and suggestion caches are date-keyed.  Shared discovery
        # checkpoints live in SQLite and are handled separately.
        if day_key not in str(path):
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeError):
            continue
        result.append({
            "path": str(path.relative_to(root)).replace(os.sep, "/"),
            "value": _stable(payload),
        })
    return result


def progress_fingerprint(root: Path = ROOT, day: Optional[date] = None) -> str:
    """Hash durable candidate/replay progress, excluding volatile bookkeeping."""

    if day is None:
        raise ValueError("progress_fingerprint requires a target date")
    state = _load_json(_state_path(root, day), {})
    audit = state.get("audit") if isinstance(state, dict) else None
    audit_progress = None
    if isinstance(audit, dict):
        # Audit counts are a compact representation of validated work; issues
        # and warnings are not progress and can change as diagnostics evolve.
        candidate_counts = {
            key: audit.get(key)
            for key in (
                "entries",
                "slots",
                "distinct_stories_across_slots",
                "options_with_verified_target_date",
                "options_with_source_title_match",
                "options_with_clean_text",
                "complete",
            )
            if key in audit
        }
        if (bool(audit.get("complete"))
                or any(isinstance(audit.get(key), (int, float)) and audit.get(key) > 0
                       for key in ("entries", "distinct_stories_across_slots",
                                   "options_with_verified_target_date"))):
            audit_progress = candidate_counts
    payload = {
        "queue": _queue_progress(root, day),
        "audit": audit_progress,
        "runtime": _runtime_progress(root, day),
        "archive": [_sqlite_progress(path, day) for path in _sqlite_paths(root)],
        "caches": _stable_cache_files(root, day),
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _runtime_json(root: Path, day: date) -> dict[str, Any]:
    value = _load_json(root / "temp_pregen" / "editorial_runtime" / f"{day.isoformat()}.json", {})
    return value if isinstance(value, dict) else {}


def _shared_budget_json(root: Path) -> dict[str, Any]:
    raw = os.environ.get("EDITORIAL_SHARED_BUDGET_PATH")
    path = Path(raw) if raw else root / "temp_pregen" / "editorial_runtime" / "_providers.json"
    if not path.is_absolute():
        path = root / path
    value = _load_json(path, {})
    return value if isinstance(value, dict) else {}


def _decision_cache_fingerprint(root: Path, day: date) -> str:
    """Track validated editorial decisions, excluding replay and retry churn."""
    base = root / "temp_pregen" / "editorial_batches" / day.isoformat()
    digest = hashlib.sha256()
    for path in sorted(base.glob("*/*/*.json")):
        # Decision files use the SHA-256 of their source evidence as the name.
        if len(path.stem) != 64 or any(c not in "0123456789abcdef" for c in path.stem):
            continue
        try:
            content = path.read_bytes()
        except OSError:
            continue
        digest.update(path.relative_to(base).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(content)
        digest.update(b"\n")
    return digest.hexdigest()


def _runtime_event_count(root: Path, day: date) -> int:
    events = _runtime_json(root, day).get("events", [])
    return len(events) if isinstance(events, list) else 0


def _cpu_wave_limited(
    root: Path,
    day: date,
    state: Mapping[str, Any],
    *,
    since: Optional[int] = None,
) -> bool:
    if state.get("error") not in RECOVERABLE_ERRORS:
        return False
    runtime = _runtime_json(root, day)
    events = runtime.get("events", [])
    if not isinstance(events, list):
        return False
    if since is None:
        marker = (state.get("multi_wave") or {}).get("cpu_event_count")
        try:
            since = int(marker) if marker is not None else max(0, len(events) - 1)
        except (TypeError, ValueError):
            since = max(0, len(events) - 1)
    events = events[max(0, since):]
    return any(
        isinstance(event, dict)
        and event.get("result") == "budget_exhausted"
        and str(event.get("reason", "")).startswith("cpu_run_limit_")
        for event in reversed(events)
    )


def _cpu_daily_headroom(root: Path) -> bool:
    budget = _shared_budget_json(root)
    try:
        from editorial_runtime import CONFIG

        limit = int(CONFIG.get("max_cpu_requests_per_day", 300))
    except (ImportError, TypeError, ValueError):
        limit = 300
    try:
        return int(budget.get("cpu_requests", 0) or 0) < limit
    except (TypeError, ValueError):
        return True


def _cpu_fallback_enabled() -> bool:
    from editorial_cpu import enabled
    return enabled()


def _has_provider_quota_block(root: Path, day: date, now: Callable[[], datetime]) -> bool:
    """Detect a durable daily-quota block even when the child labels it temporary."""

    runtime = _runtime_json(root, day)
    providers = runtime.get("providers", {})
    if not isinstance(providers, dict):
        return False
    current = now().timestamp()
    for entry in providers.values():
        if not isinstance(entry, dict):
            continue
        kind = str(entry.get("last_kind") or "")
        try:
            retry_at = float(entry.get("retry_at", 0) or 0)
        except (TypeError, ValueError):
            retry_at = 0
        if kind in {"daily_quota", "budget_exhausted"} and retry_at > current:
            return True
    return False


def _remote_stage_unavailable(root: Path, day: date, stage: str, now: Callable[[], datetime]) -> bool:
    """Return true only when every configured remote route for a stage is blocked.

    A temporary failure on one provider should still wait for that provider if
    another remote model can run. When every remote route is either over its
    daily budget or in a durable provider/model cooldown, the hosted CPU model
    can continue the same cached edition without waiting for a remote reset.
    """

    try:
        from editorial_runtime import CONFIG
        models = CONFIG.get("models", {}).get(stage, ())
    except (ImportError, AttributeError, TypeError):
        return False
    remote_models = [str(entry) for entry in models if ":" in str(entry)
                     and str(entry).partition(":")[0] != "cpu"]
    if not remote_models:
        return False

    runtime = _runtime_json(root, day)
    providers = runtime.get("providers", {})
    routing_skips = runtime.get("routing_skips", {})
    if not isinstance(providers, dict) or not isinstance(routing_skips, dict):
        return False
    stage_skips = routing_skips.get(stage, {})
    if not isinstance(stage_skips, dict):
        stage_skips = {}
    current = now().timestamp()
    durable_blocks = {"daily_quota", "budget_exhausted", "temporary", "rate_limit", "model_unavailable"}
    exhausted_reasons = {"budget_exhausted", "daily_budget_exhausted", "disabled", "finish_reserve"}

    def blocked(entry: str) -> bool:
        provider = entry.partition(":")[0]
        for key in (entry, "provider:" + provider):
            state = providers.get(key, {})
            if not isinstance(state, dict):
                continue
            kind = str(state.get("last_kind") or "")
            try:
                retry_at = float(state.get("retry_at", 0) or 0)
            except (TypeError, ValueError):
                retry_at = 0
            if kind in durable_blocks and retry_at > current:
                return True
        reasons = stage_skips.get(entry, {})
        return (isinstance(reasons, dict)
                and any(reason in exhausted_reasons and int(count or 0) > 0
                        for reason, count in reasons.items()))

    return all(blocked(entry) for entry in remote_models)



def _archive_retry_at(root: Path, now: Callable[[], datetime]) -> Optional[datetime]:
    """Find a pending transient archive replay before declaring no progress."""
    transient = (
        "http_404", "http_408", "http_429", "http_500", "http_502", "http_503", "http_504",
        "ConnectionError", "ConnectTimeout", "ReadTimeout", "Timeout", "SSLError",
        "ProxyError", "ChunkedEncodingError", "publisher_unavailable", "publisher_unverified",
        "publisher_too_large", "publisher_blocked",
    )
    earliest = None
    timestamp = now().timestamp()
    for path in _sqlite_paths(root):
        try:
            with sqlite3.connect(str(path), timeout=2) as db:
                placeholders = ",".join("?" for _ in transient)
                row = db.execute(
                    f"SELECT MIN(retry_after) FROM replay_attempts "
                    f"WHERE retry_after > ? AND outcome IN ({placeholders})",
                    (timestamp, *transient),
                ).fetchone()
            if row and row[0] is not None:
                earliest = min(earliest, row[0]) if earliest is not None else row[0]
        except sqlite3.Error:
            continue
    return datetime.fromtimestamp(earliest, timezone.utc) if earliest is not None else None


def _default_retry_after(error: str, now: Callable[[], datetime]) -> str:
    if error in {"daily_quota", "budget_exhausted", "model_unavailable"}:
        # The child normally supplies the provider-specific reset.  This is a
        # defensive fallback for an interrupted child with no state at all.
        return _iso_after(3600, now)
    return _iso_after(300, now)


def _state_ready(state: Mapping[str, Any]) -> bool:
    audit = state.get("audit")
    isolated_triage_accepted = (
        state.get("isolated_triage_accepted") is True
        and os.getenv("EDITORIAL_ISOLATED_TEST_BYPASS_PAUSE") == "1"
    )
    return (state.get("status") == "ready" and isinstance(audit, dict)
            and audit.get("complete") is True
            and (state.get("archive_scan_complete") is not False or isolated_triage_accepted)
            and state.get("archive_retry") is not True)


def _state_error(
    state: Mapping[str, Any], *, root: Optional[Path] = None, day: Optional[date] = None,
) -> str:
    error = str(state.get("error") or "insufficient_verified_candidates")
    # Older runs could persist a provider quota failure in runtime diagnostics
    # while the edition state kept the generic technical_error label. Recover
    # that durable classification so CPU fallback can resume from cached work
    # without waiting for remote provider quotas to reset.
    if error == "technical_error" and root is not None and day is not None:
        deferred = _runtime_json(Path(root), day).get("deferred_provider_failure")
        if isinstance(deferred, dict) and deferred.get("kind") == "budget_exhausted":
            return "budget_exhausted"
    return error


def _write_recovery(
    state: Mapping[str, Any],
    path: Path,
    *,
    error: str,
    retry_after: str,
    wave: int,
    fingerprint: str,
    reason: str = "",
    decision_fingerprint: Optional[str] = None,
    cpu_no_progress_waves: Optional[int] = None,
) -> dict[str, Any]:
    updated = dict(state)
    updated["status"] = "recovery_pending"
    updated["error"] = error
    updated["retry_after"] = retry_after
    metadata = dict(updated.get("multi_wave") or {})
    metadata.update({
        "wave": wave,
        "progress_fingerprint": fingerprint,
        "last_error": error,
    })
    if decision_fingerprint is not None:
        metadata["decision_cache_fingerprint"] = decision_fingerprint
    if cpu_no_progress_waves is not None:
        metadata["cpu_no_progress_waves"] = max(0, int(cpu_no_progress_waves))
    if reason:
        metadata["stop_reason"] = reason
        updated["reason"] = reason
    updated["multi_wave"] = metadata
    _write_json(path, updated)
    return updated


def _write_attention(
    state: Mapping[str, Any],
    path: Path,
    *,
    error: str,
    wave: int,
    fingerprint: str,
    reason: str,
) -> dict[str, Any]:
    updated = dict(state)
    updated["status"] = "attention_required"
    updated["error"] = error
    updated.pop("retry_after", None)
    updated["reason"] = reason
    metadata = dict(updated.get("multi_wave") or {})
    metadata.update({
        "wave": wave,
        "progress_fingerprint": fingerprint,
        "last_error": error,
        "stop_reason": reason,
    })
    updated["multi_wave"] = metadata
    _write_json(path, updated)
    return updated


def _terminate_process(process: Any) -> None:
    """Stop a timed-out child without leaving it orphaned."""

    try:
        process.terminate()
    except (OSError, ProcessLookupError, AttributeError):
        return
    try:
        process.wait(timeout=5)
        return
    except (subprocess.TimeoutExpired, OSError, ProcessLookupError, AttributeError):
        pass
    try:
        process.kill()
    except (OSError, ProcessLookupError, AttributeError):
        return
    try:
        process.wait(timeout=5)
    except (subprocess.TimeoutExpired, OSError, ProcessLookupError, AttributeError):
        pass


def invoke_generator(
    day: date,
    *,
    regenerate_pending: bool = False,
    timeout_seconds: Optional[float] = None,
    root: Path = ROOT,
    popen_factory: Callable[..., Any] = subprocess.Popen,
    discovery_dir: Optional[str] = None,
) -> WaveResult:
    """Invoke the existing one-wave generator in a clean child process."""

    command = [
        sys.executable,
        "-u",
        str(root / "scripts" / "generate_editorial_day.py"),
        "--date",
        day.isoformat(),
    ]
    if regenerate_pending:
        command.append("--regenerate-pending")
    kwargs = {}
    if discovery_dir:
        kwargs["env"] = dict(os.environ, EDITORIAL_DISCOVERY_DIR=discovery_dir)
    process = popen_factory(command, cwd=str(root), **kwargs)
    try:
        output = process.communicate(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        _terminate_process(process)
        return WaveResult(RETRY_EXIT_CODE, timed_out=True, terminated=True)
    returncode = getattr(process, "returncode", 0)
    if returncode is None:
        returncode = 0
    if isinstance(output, tuple):
        text_output = "".join(str(item or "") for item in output)
    else:
        text_output = str(output or "")
    return WaveResult(int(returncode), output=text_output)


def _normalise_result(value: Any) -> WaveResult:
    if isinstance(value, WaveResult):
        return value
    if isinstance(value, int):
        return WaveResult(value)
    if isinstance(value, Mapping):
        return WaveResult(
            int(value.get("returncode", value.get("code", RETRY_EXIT_CODE))),
            bool(value.get("timed_out", False)),
            bool(value.get("terminated", False)),
            str(value.get("output", "")),
        )
    return WaveResult(int(getattr(value, "returncode", RETRY_EXIT_CODE)))


def _short_cooldown(
    state: Mapping[str, Any],
    *,
    now: Callable[[], datetime],
    sleep: Callable[[float], None],
    max_wait: int,
    remaining: float,
) -> bool:
    retry_at = _aware(state.get("retry_after"))
    if retry_at is None:
        return False
    delay = max(0.0, (retry_at - now()).total_seconds())
    if delay <= 0:
        return True
    if delay > max_wait or delay >= max(0.0, remaining):
        return False
    if delay:
        sleep(delay)
    return True


def _can_bypass_recorded_retry(
    state: Mapping[str, Any],
    before: str,
    current: str,
    *,
    root: Path,
    day: date,
    now: Optional[Callable[[], datetime]] = None,
) -> bool:
    error = _state_error(state, root=root, day=day)
    metadata = state.get("multi_wave") if isinstance(state, Mapping) else {}
    metadata = metadata if isinstance(metadata, Mapping) else {}
    recorded_decisions = str(metadata.get("decision_cache_fingerprint") or "")
    current_decisions = _decision_cache_fingerprint(root, day)
    decisions_changed = bool(recorded_decisions) and current_decisions != recorded_decisions
    if error == "insufficient_verified_candidates":
        # Archive replay rows and retry timestamps are useful progress, but do
        # not justify bypassing a scheduled wait. Only a new validated
        # editorial decision can restart a source-shortage recovery.
        return decisions_changed
    # A previous run may have recorded the old daily CPU guard before its
    # limit changed. The hosted CPU fallback can resume when it has headroom.
    deferred = _runtime_json(root, day).get("deferred_provider_failure") or {}
    stage = str(deferred.get("stage") or state.get("stage") or "") if isinstance(deferred, dict) else ""
    current_time = (now or (lambda: datetime.now(timezone.utc)))()
    cpu_can_resume = (
        error == "budget_exhausted"
        or (error in {"temporary", "rate_limit", "model_unavailable"}
            and _remote_stage_unavailable(root, day, stage, lambda: current_time))
    )
    if cpu_can_resume and _cpu_fallback_enabled() and _cpu_daily_headroom(root):
        try:
            no_progress_waves = int(metadata.get("cpu_no_progress_waves", 0) or 0)
        except (TypeError, ValueError):
            no_progress_waves = 0
        # New state records the decision fingerprint and stops after two
        # CPU waves that only touched archive/provider bookkeeping. Legacy
        # state has no marker and receives one compatibility retry.
        if recorded_decisions and not decisions_changed and no_progress_waves >= 2:
            return False
        return True
    # A CPU run limit is per-process, not a daily quota.  Starting a fresh
    # wave is safe as long as the shared CPU allowance still has headroom.
    if _cpu_wave_limited(root, day, state) and _cpu_daily_headroom(root):
        try:
            no_progress_waves = int(metadata.get("cpu_no_progress_waves", 0) or 0)
        except (TypeError, ValueError):
            no_progress_waves = 0
        if recorded_decisions and not decisions_changed and no_progress_waves >= 2:
            return False
        return True
    return False


def run_attempt(
    day: date | str,
    *,
    regenerate_pending: bool = False,
    root: Path = ROOT,
    wave_runner: Optional[Callable[..., Any]] = None,
    fingerprint_fn: Callable[[Path, date], str] = progress_fingerprint,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    overall_seconds: Optional[int] = None,
    wave_limit: Optional[int] = None,
    cooldown_limit: Optional[int] = None,
) -> int:
    """Run waves until ready, suspended, or hard failure.

    ``wave_runner`` receives ``day``, ``regenerate_pending``,
    ``timeout_seconds``, and ``root`` as keyword arguments.  It may return an
    integer or a :class:`WaveResult`; this is the seam used by unit tests and
    by callers embedding the policy.
    """

    if isinstance(day, str):
        day = date.fromisoformat(day)
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    state_path = _state_path(root, day)
    state = _load_json(state_path, {})
    if not isinstance(state, dict):
        state = {}
    if state.get("status") == "attention_required" and not regenerate_pending:
        return 1

    fingerprint = fingerprint_fn(root, day)
    previous_fingerprint = str((state.get("multi_wave") or {}).get("progress_fingerprint") or "")
    retry_at = _aware(state.get("retry_after"))
    current_time = now()
    if state.get("status") == "recovery_pending" and retry_at and retry_at > current_time:
        if not _can_bypass_recorded_retry(
            state, previous_fingerprint, fingerprint, root=root, day=day, now=now
        ):
            return RETRY_EXIT_CODE

    total_seconds = int(overall_seconds if overall_seconds is not None else attempt_seconds())
    total_seconds = max(1, total_seconds)
    limit = int(wave_limit if wave_limit is not None else max_waves())
    limit = max(1, limit)
    wait_limit = int(cooldown_limit if cooldown_limit is not None else max_wait_seconds())
    wait_limit = max(0, wait_limit)
    deadline = monotonic() + total_seconds
    runner = wave_runner or partial(
        invoke_generator,
        discovery_dir=str(_discovery_path(root, day)),
    )
    initial_metadata = state.get("multi_wave") if isinstance(state.get("multi_wave"), Mapping) else {}
    prior_total = int(initial_metadata.get("waves_total", 0) or 0)
    initial_decisions = _decision_cache_fingerprint(root, day)
    initial_runtime_state = _runtime_json(root, day)
    initial_runtime_events = (len(initial_runtime_state.get("events", []))
                              if isinstance(initial_runtime_state.get("events", []), list) else 0)
    initial_routing_skips = initial_runtime_state.get("routing_skips", {})
    try:
        initial_runtime_requests = max(0, int(initial_runtime_state.get("requests", 0) or 0))
    except (TypeError, ValueError):
        initial_runtime_requests = 0
    attempt_waits: list[dict[str, Any]] = []
    recorded_decisions = str(initial_metadata.get("decision_cache_fingerprint") or "")
    try:
        cpu_no_progress_waves = int(initial_metadata.get("cpu_no_progress_waves", 0) or 0)
    except (TypeError, ValueError):
        cpu_no_progress_waves = 0
    if not recorded_decisions or recorded_decisions != initial_decisions:
        cpu_no_progress_waves = 0
    provider_block_counts: dict[str, int] = {}

    def fail_on_fragmentation(runtime_state: dict[str, Any], wave: int, current_fingerprint: str) -> bool:
        runtime_path = root / "temp_pregen" / "editorial_runtime" / f"{day.isoformat()}.json"
        quality = summarize_fragmentation(
            runtime_path, attempt_waits, event_start=initial_runtime_events,
            routing_baseline=initial_routing_skips,
            request_baseline=initial_runtime_requests,
        )
        if quality["status"] != "error":
            return False
        runtime_state["runtime_quality"] = quality
        _write_attention(
            runtime_state,
            state_path,
            error="runtime_limits_too_tight",
            wave=wave,
            fingerprint=current_fingerprint,
            reason="repeated batch splitting, model rotation, or quota pauses show that stage limits are too tight",
        )
        print("[Editorial] Falha de estabilidade: os limites atuais causaram fragmentação repetida.", flush=True)
        return True

    for local_wave in range(1, limit + 1):
        remaining = deadline - monotonic()
        if remaining <= 0:
            _write_recovery(
                state,
                state_path,
                error="deadline",
                retry_after=_default_retry_after("deadline", now),
                wave=local_wave - 1,
                fingerprint=fingerprint,
                reason="overall editorial attempt wall budget exhausted",
            )
            return RETRY_EXIT_CODE

        state = _load_json(state_path, state)
        if not isinstance(state, dict):
            state = {}
        before = fingerprint_fn(root, day)
        decisions_before = _decision_cache_fingerprint(root, day)
        cpu_event_count = _runtime_event_count(root, day)
        # The generator installs its own alarm after importing the pipeline.
        # Allow it time to save its state before enforcing the outer timeout.
        timeout = min(float(_generator_seconds() + 120), max(0.1, remaining))
        print(f"[Editorial] Edição {day}, ronda {local_wave}/{limit}.", flush=True)
        try:
            result = _normalise_result(runner(
                day,
                regenerate_pending=regenerate_pending,
                timeout_seconds=timeout,
                root=root,
            ))
        except KeyboardInterrupt:
            interrupted = _load_json(state_path, state)
            if not isinstance(interrupted, dict):
                interrupted = state
            interrupted_fingerprint = fingerprint_fn(root, day)
            _write_recovery(
                interrupted,
                state_path,
                error="deadline",
                retry_after=_default_retry_after("deadline", now),
                wave=local_wave,
                fingerprint=interrupted_fingerprint,
                reason="editorial attempt interrupted while a wave was running",
            )
            return RETRY_EXIT_CODE
        except Exception as exc:
            failed = _load_json(state_path, state)
            if not isinstance(failed, dict):
                failed = state
            failed_fingerprint = fingerprint_fn(root, day)
            _write_attention(
                failed,
                state_path,
                error=type(exc).__name__,
                wave=local_wave,
                fingerprint=failed_fingerprint,
                reason="orchestrator could not start or complete the generator wave",
            )
            return 1
        after_state = _load_json(state_path, {})
        if not isinstance(after_state, dict):
            after_state = {}
        after = fingerprint_fn(root, day)
        decisions_after = _decision_cache_fingerprint(root, day)
        decision_progress = decisions_before != decisions_after
        progress = before != after
        total_wave = prior_total + local_wave
        print(f"[Editorial] Ronda {local_wave} terminou com código {result.returncode}; "
              f"progresso guardado: {'sim' if progress else 'não'}.", flush=True)

        if fail_on_fragmentation(after_state, local_wave, after):
            return 1

        if _state_ready(after_state) and result.returncode == 0:
            metadata = dict(after_state.get("multi_wave") or {})
            metadata.update({
                "wave": local_wave,
                "waves_total": total_wave,
                "progress_fingerprint": after,
                "progress": progress,
                "cpu_event_count": _runtime_event_count(root, day),
                "decision_cache_fingerprint": decisions_after,
                "cpu_no_progress_waves": 0 if decision_progress else cpu_no_progress_waves,
            })
            after_state["multi_wave"] = metadata
            _write_json(state_path, after_state)
            return 0

        # Do not let a stale ready file mask a failed child process.  A
        # requested regeneration may leave the old audit in place while the
        # new wave is suspended, so the child result still controls success.
        if _state_ready(after_state):
            child_error = f"child_exit_{result.returncode}"
            if result.returncode == RETRY_EXIT_CODE:
                _write_recovery(
                    after_state,
                    state_path,
                    error=child_error,
                    retry_after=str(after_state.get("retry_after") or _default_retry_after(child_error, now)),
                    wave=local_wave,
                    fingerprint=after,
                    reason="generator exited recoverably without replacing the prior ready state",
                )
                return RETRY_EXIT_CODE
            _write_attention(
                after_state,
                state_path,
                error=child_error,
                wave=local_wave,
                fingerprint=after,
                reason=f"one-wave generator failed with exit code {result.returncode}",
            )
            return 1

        if result.timed_out or result.terminated:
            after_state = _write_recovery(
                after_state,
                state_path,
                error="deadline",
                retry_after=_default_retry_after("deadline", now),
                wave=local_wave,
                fingerprint=after,
                reason="one-wave generator timed out and was terminated",
            )
            # A stalled child may still have saved useful work. Continue within
            # this attempt when time remains, keeping the partial cache.
            if progress and deadline - monotonic() > 120 and local_wave < limit:
                state = after_state
                fingerprint = after
                continue
            return RETRY_EXIT_CODE

        # A recoverable child exit without a durable status usually means the
        # process was interrupted between its work and its final state write.
        # Preserve that as a retryable suspension instead of misclassifying it
        # as no-progress.
        if result.returncode == RETRY_EXIT_CODE and after_state.get("status") in {None, "in_progress"}:
            missing_state_error = str(after_state.get("error") or "child_exit_75")
            _write_recovery(
                after_state,
                state_path,
                error=missing_state_error,
                retry_after=str(after_state.get("retry_after") or _default_retry_after(missing_state_error, now)),
                wave=local_wave,
                fingerprint=after,
                reason="generator returned recoverably without a final durable status",
            )
            return RETRY_EXIT_CODE

        error = _state_error(after_state, root=root, day=day)
        if result.returncode != RETRY_EXIT_CODE or error not in RECOVERABLE_ERRORS:
            # A child exit of 1 is a hard editorial/technical failure.  Keep
            # the generator's error for diagnosis, but make automatic
            # schedulers stop retrying it.
            hard_error = error if error not in RECOVERABLE_ERRORS else "hard_failure"
            _write_attention(
                after_state,
                state_path,
                error=hard_error,
                wave=local_wave,
                fingerprint=after,
                reason=f"one-wave generator failed with exit code {result.returncode}",
            )
            return 1

        # ``insufficient_verified_candidates`` is only worth another wave if
        # the previous one actually added durable replay/cache work.  This is
        # the key guard against a scheduled infinite retry loop.
        if error == "insufficient_verified_candidates" and not progress:
            archive_retry = _archive_retry_at(root, now)
            if archive_retry is not None:
                # A deferred archive response can become available later.
                error = "temporary"
                after_state["error"] = error
                after_state["archive_retry"] = True
                after_state["retry_after"] = archive_retry.isoformat()
            else:
                _write_attention(
                    after_state,
                    state_path,
                    error="no_progress",
                    wave=local_wave,
                    fingerprint=after,
                    reason="no new verified candidates or cached replay progress",
                )
                return 1

        # An archive outage can keep adding retry bookkeeping without adding
        # one verified article. Keep any title decisions already cached, but
        # do not spend the rest of this workflow repeating the same remote
        # replay. A later workflow can resume after the archive's retry time.
        if error == "archive_scan_incomplete" and not decision_progress:
            archive_retry = _archive_retry_at(root, now)
            minimum_retry = now() + timedelta(minutes=30)
            retry_at = max(archive_retry, minimum_retry) if archive_retry else minimum_retry
            _write_recovery(
                after_state,
                state_path,
                error=error,
                retry_after=retry_at.isoformat(),
                wave=local_wave,
                fingerprint=after,
                reason="archive replay added no new verified editorial decisions",
                decision_fingerprint=decisions_after,
            )
            print("[Editorial] O arquivo não trouxe novas notícias verificadas; "
                  "progresso guardado para uma próxima execução.", flush=True)
            return RETRY_EXIT_CODE

        cpu_limit = _cpu_wave_limited(root, day, after_state, since=cpu_event_count)
        # Replaying archive metadata or touching provider counters is not a new
        # editorial decision. Repeated outages should leave the next scheduled
        # recovery to retry rather than rescan the entire archive indefinitely.
        deferred = _runtime_json(root, day).get("deferred_provider_failure") or {}
        recoverable_provider_errors = {"temporary", "rate_limit", "invalid_json", "model_unavailable",
                                       "record_timeout", "record_invalid"}
        # A caller may detect incomplete validation after the provider has
        # returned, without recording a deferred failure. Retrying an identical
        # invalid result repeatedly cannot advance the editorial decision cache.
        provider_block = (error in recoverable_provider_errors and
                          ((isinstance(deferred, dict) and deferred.get("kind") == error)
                           or error == "invalid_json"))
        provider_signature = ""
        if provider_block:
            stage = str(deferred.get("stage") or after_state.get("stage") or "unknown")
            events = _runtime_json(root, day).get("events", [])
            model = ""
            if isinstance(events, list):
                for event in reversed(events):
                    if (isinstance(event, dict) and event.get("stage") == stage
                            and event.get("result") not in {None, "ok"}):
                        model = str(event.get("model") or "")
                        break
            provider = "cpu" if deferred.get("source_local") else model.partition(":")[0]
            provider_signature = f"{stage}|{error}|{provider or 'unknown'}"
            # Keep failures isolated by stage, error and provider. Progress in
            # another stage or an attempted fallback must not reset a blocked
            # comparison, but distinct failures should get their own retry.
            provider_block_counts[provider_signature] = provider_block_counts.get(provider_signature, 0) + 1
        # A CPU fallback can be restarted after its per-process run limit, but
        # two waves that only replay archive rows or update provider counters
        # must yield to the scheduler. Persist the decision fingerprint so a
        # fresh workflow invocation cannot reset this guard.
        cpu_wave = cpu_limit or (
            error == "budget_exhausted" and _cpu_fallback_enabled() and _cpu_daily_headroom(root)
        )
        if cpu_wave:
            if decision_progress:
                cpu_no_progress_waves = 0
            else:
                cpu_no_progress_waves += 1
        if cpu_wave and cpu_no_progress_waves >= 2:
            minimum_retry = now() + timedelta(minutes=15)
            child_retry = _aware(after_state.get("retry_after"))
            retry_at = max(minimum_retry, child_retry) if child_retry else minimum_retry
            _write_recovery(
                after_state, state_path, error=error, retry_after=retry_at.isoformat(),
                wave=local_wave, fingerprint=after,
                reason="CPU fallback made two waves without new validated editorial decisions",
                decision_fingerprint=decisions_after,
                cpu_no_progress_waves=cpu_no_progress_waves,
            )
            return RETRY_EXIT_CODE
        if provider_signature and provider_block_counts[provider_signature] >= 2:
            minimum_retry = now() + timedelta(minutes=15)
            child_retry = _aware(after_state.get("retry_after"))
            retry_at = max(minimum_retry, child_retry) if child_retry else minimum_retry
            _write_recovery(
                after_state, state_path, error=error, retry_after=retry_at.isoformat(),
                wave=local_wave, fingerprint=after,
                reason=("same provider failure repeated in stage "
                        f"{provider_signature.split('|', 1)[0]}"),
                decision_fingerprint=decisions_after,
                cpu_no_progress_waves=cpu_no_progress_waves,
            )
            return RETRY_EXIT_CODE
        immediate = (
            (error == "insufficient_verified_candidates" and progress)
            or (cpu_limit and _cpu_daily_headroom(root))
            or (error == "budget_exhausted" and _cpu_daily_headroom(root)
                and _cpu_fallback_enabled())
            or (error == "deadline" and progress)
        )
        if not immediate:
            # Short provider cooldowns are safe to absorb within this attempt;
            # daily quotas and long outages return 75 with the child's durable
            # retry_after so the scheduler can resume later.
            # A single exhausted provider does not prevent another provider
            # recovering from a temporary outage during this attempt.
            quota_block = error in {"daily_quota", "budget_exhausted"} and _has_provider_quota_block(root, day, now)
            wait_started = monotonic()
            short_waited = False if quota_block else _short_cooldown(
                after_state,
                now=now,
                sleep=sleep,
                max_wait=wait_limit,
                remaining=deadline - monotonic(),
            )
            if short_waited:
                attempt_waits.append({"error": error,
                                      "seconds": max(0, round(monotonic() - wait_started))})
                if fail_on_fragmentation(after_state, local_wave, after):
                    return 1
            if not short_waited:
                retry_after_value = str(after_state.get("retry_after") or _default_retry_after(error, now))
                _write_recovery(
                    after_state,
                    state_path,
                    error=error,
                    retry_after=retry_after_value,
                    wave=local_wave,
                    fingerprint=after,
                    reason="provider cooldown or daily quota remains active",
                )
                return RETRY_EXIT_CODE

        metadata = dict(after_state.get("multi_wave") or {})
        metadata.update({
            "wave": local_wave,
            "waves_total": total_wave,
            "progress_fingerprint": after,
            "progress": progress,
            "cpu_event_count": _runtime_event_count(root, day),
            "decision_cache_fingerprint": decisions_after,
            "cpu_no_progress_waves": cpu_no_progress_waves,
        })
        after_state["multi_wave"] = metadata
        _write_json(state_path, after_state)
        state = after_state
        fingerprint = after

    state = _load_json(state_path, state)
    if not isinstance(state, dict):
        state = {}
    retry_error = _state_error(state, root=root, day=day)
    retry_value = str(state.get("retry_after") or _default_retry_after(retry_error, now))
    _write_recovery(
        state,
        state_path,
        error=retry_error,
        retry_after=retry_value,
        wave=limit,
        fingerprint=fingerprint_fn(root, day),
        reason="maximum waves reached before the edition became ready",
    )
    return RETRY_EXIT_CODE


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True, type=date.fromisoformat)
    parser.add_argument("--regenerate-pending", action="store_true")
    args = parser.parse_args(argv)
    # Keep one canonical snapshot per edition under temp_pregen. The workflow
    # cache restores this directory on a later recovery, while pregenerator
    # validates the archive/config identity before reusing its completed file.
    directory = _discovery_path(ROOT, args.date)
    return run_attempt(
        args.date,
        regenerate_pending=args.regenerate_pending,
        wave_runner=partial(invoke_generator, discovery_dir=str(directory)),
    )


if __name__ == "__main__":
    sys.exit(main())
