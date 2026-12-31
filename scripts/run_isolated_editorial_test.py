"""Run one production editorial generation in a disposable sandbox.

This command is workflow-facing and deliberately has no publication or Git
write path.  It copies the checkout to a temporary directory, restores the
verified Arquivo.pt index there, invokes the same generation entry point used
by the daily workflow, and writes only a JSON/Markdown report outside the
checkout.  The source checkout is fingerprinted before and after the run so a
future change that accidentally writes to it is reported as a failure.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
# Direct script execution places only ``scripts/`` on sys.path.
sys.path.insert(0, str(ROOT))
PROTECTED_PATHS = (
    "pending_posts.json", "pregeneration_state.json", "publish_state.json",
    "carrossel_estado.json", "social_metrics.json", "review_pt.html",
    "editorial_runs", "site/data/news.json", "tools/editorial-test-scheduler",
)
COPY_IGNORES = {
    ".git", ".github", ".zcode", ".pytest_cache", ".ruff_cache",
    "__pycache__", "arquivo_cdxj", "site", "images", "pt", "en",
    "newsletter_previews", "temp_pregen", "editorial_runs_backup",
    "editorial_runs",
    ".venv", "venv", ".cache", "node_modules",
}
LOCAL_ONLY_PATTERNS = (".env*", "*.session", "*.local.*", "*.log", "*.db", "*.db-*",
                       "*.sqlite", "*.sqlite3", "current_api_status.json")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _manifest(root: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    for relative in PROTECTED_PATHS:
        path = root / relative
        if path.is_file():
            result[relative] = _sha256(path)
        elif path.is_dir():
            for child in sorted(path.rglob("*")):
                if child.is_file():
                    result[str(child.relative_to(root)).replace(os.sep, "/")] = _sha256(child)
        else:
            result[relative] = "<missing>"
    return result


def _ignore(_directory: str, names: list[str]) -> set[str]:
    ignored = {name for name in names if name in COPY_IGNORES}
    # Local credentials and generated logs are never needed by the generator.
    ignored.update(name for name in names if any(fnmatch.fnmatch(name, pattern) for pattern in LOCAL_ONLY_PATTERNS))
    return ignored


def _copy_checkout(source: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    for child in source.iterdir():
        if child.name in _ignore(str(source), [child.name]):
            continue
        target = destination / child.name
        if child.is_dir():
            shutil.copytree(child, target, ignore=_ignore)
        elif child.is_file():
            # The sandbox report must contain only a review rendered by this
            # run.  Reusing the checkout's existing file can make a missing
            # target look like a successful review for an older edition.
            if child.name == "review_pt.html":
                continue
            # The workflow may have restored this result cache before the
            # checkout is copied.  Keep it so a pending retry reuses valid
            # batches instead of charging the same provider again.
            if child.name == "gemini_photo_cache.json" and target.exists():
                continue
            shutil.copy2(child, target)
    (destination / "arquivo_cdxj").mkdir(parents=True, exist_ok=True)
    (destination / "temp_pregen").mkdir(parents=True, exist_ok=True)
    # Editorial run history and certificates are intentionally not copied.
    # The production entry point creates only the target state in this
    # disposable directory; no real history can be overwritten or resumed.
    (destination / "editorial_runs").mkdir(parents=True, exist_ok=True)


def _seed_shared_budget(source: Path, sandbox: Path) -> None:
    """Account for production usage and previous isolated runs without writing main."""
    from scripts.merge_editorial_state import merge_budget

    original = source / "editorial_runs" / "provider_budget.json"
    working = sandbox / "editorial_runs" / "provider_budget.json"
    baseline = sandbox / "editorial_runs" / "isolated_budget_base.json"

    def read(path):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    current, previous, generated = read(original), read(baseline), read(working)
    if generated and previous:
        budget = merge_budget(previous, current, generated)
    else:
        budget = current or generated
    working.write_text(json.dumps(budget, indent=2) + "\n", encoding="utf-8")
    baseline.write_text(json.dumps(current, indent=2) + "\n", encoding="utf-8")


def _run(command: list[str], *, cwd: Path, env: dict[str, str],
         capture_stdout: bool = False) -> subprocess.CompletedProcess[str]:
    # Keep normal progress visible in the Actions log. Specific checks may
    # capture stdout when the caller must parse a machine-readable result.
    return subprocess.run(command, cwd=str(cwd), env=env, text=True,
                          stdout=subprocess.PIPE if capture_stdout else None,
                          stderr=subprocess.PIPE)


def _read_generation_state(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _generation_budget_seconds(env: dict[str, str]) -> int:
    """Honor the configured attempt budget while preserving job cleanup time."""
    raw = env.get("EDITORIAL_ISOLATED_MAX_GENERATION_SECONDS")
    if raw is None:
        raw = env.get("EDITORIAL_ATTEMPT_SECONDS", "10800")
    try:
        requested = int(raw)
    except (TypeError, ValueError):
        requested = 10800
    # The workflow has a 240-minute timeout. Keep at least one hour for
    # artifact/cache persistence and job cleanup, even if an input asks for more.
    return min(10800, max(60, requested))


_TERMINAL_NO_PROGRESS_REASONS = {
    "archive replay added no new verified editorial decisions",
    "no new verified candidates or cached replay progress",
}


def _recovery_progress_signature(state: dict) -> tuple[str, str, str, str] | None:
    """Return the durable editorial progress identity for one retry wave."""
    metadata = state.get("multi_wave")
    if not isinstance(metadata, dict):
        return None
    progress = str(metadata.get("progress_fingerprint") or "").strip()
    decisions = str(metadata.get("decision_cache_fingerprint") or "").strip()
    if not progress and not decisions:
        return None
    stage = str(state.get("stage") or "").strip()
    error = str(state.get("error") or metadata.get("last_error") or "").strip()
    if stage.startswith("audit") and error in {"invalid_json", "record_invalid"}:
        # Audit failures are recoverable only when a validated decision was
        # actually added. Archive/runtime fingerprints can change during a
        # replay even when the same malformed audit rows remain unresolved;
        # comparing those volatile fingerprints would keep the workflow
        # sleeping and rerunning the whole selection indefinitely.
        progress = "decision-cache"
    return (
        stage,
        error,
        progress,
        decisions,
    )


def _terminal_no_progress_recovery(state: dict) -> bool:
    """Recognize child stop reasons that have no useful same-run retry."""
    metadata = state.get("multi_wave")
    if not isinstance(metadata, dict):
        return False
    reason = str(metadata.get("stop_reason") or "").strip()
    if reason in _TERMINAL_NO_PROGRESS_REASONS:
        return True
    if reason in {
        "maximum waves reached before the edition became ready",
        "one-wave generator timed out and was terminated",
    }:
        return not bool(metadata.get("progress"))
    return False


def _run_generation_until_ready(
    command: list[str], *, cwd: Path, env: dict[str, str], state_path: Path,
) -> tuple[subprocess.CompletedProcess[str], int, list[dict]]:
    """Retry recoverable pauses in this workflow while reusing the sandbox cache."""
    # Leave room for setup, artifact saving, and cleanup inside the workflow's
    # 360-minute job timeout. A pause longer than this remains durable for a
    # later manual/ scheduled run instead of letting Actions kill the job.
    max_seconds = _generation_budget_seconds(env)
    deadline = time.monotonic() + max_seconds
    attempts = 0
    waits: list[dict] = []
    previous_recovery_signature = None

    while True:
        remaining = int(deadline - time.monotonic())
        if remaining <= 0:
            print("[Editorial] Tempo desta execução esgotado; progresso guardado para retomar.",
                  flush=True)
            return subprocess.CompletedProcess(command, 75, "", ""), attempts, waits

        attempt_env = dict(env)
        attempt_env["EDITORIAL_ATTEMPT_SECONDS"] = str(max(60, remaining))
        result = _run(command, cwd=cwd, env=attempt_env)
        attempts += 1
        if result.returncode != 75:
            return result, attempts, waits

        state = _read_generation_state(state_path)
        if state.get("status") != "recovery_pending":
            print("[Editorial] A edição exige intervenção antes de repetir; estado guardado.",
                  flush=True)
            return result, attempts, waits

        if _terminal_no_progress_recovery(state):
            reason = str((state.get("multi_wave") or {}).get("stop_reason") or "sem progresso")
            print(f"[Editorial] O runner terminou {reason}; estado guardado para outra execução.",
                  flush=True)
            return result, attempts, waits

        recovery_signature = _recovery_progress_signature(state)
        if (recovery_signature is not None
                and recovery_signature == previous_recovery_signature):
            print("[Editorial] A mesma etapa voltou a falhar sem novas decisões guardadas; "
                  "a próxima tentativa fica para outro workflow.", flush=True)
            return result, attempts, waits
        if recovery_signature is not None:
            previous_recovery_signature = recovery_signature

        retry_at = None
        raw_retry_at = str(state.get("retry_after") or "").strip()
        if raw_retry_at:
            try:
                retry_at = datetime.fromisoformat(raw_retry_at.replace("Z", "+00:00"))
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
                retry_at = retry_at.astimezone(timezone.utc)
            except ValueError:
                retry_at = None
        delay = max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds()) if retry_at else 900.0
        remaining = max(0.0, deadline - time.monotonic())
        # A retry that leaves only a moment before the overall generation
        # deadline cannot make useful progress and can keep Actions occupied
        # for almost the entire remaining budget. Preserve enough runway for
        # one resumed attempt before choosing an external workflow instead.
        minimum_resume_window = max(
            120, int(env.get("EDITORIAL_ISOLATED_MIN_RESUME_WINDOW_SECONDS", "120"))
        )
        if delay + minimum_resume_window >= remaining:
            print("[Editorial] A próxima tentativa fica fora do tempo disponível; progresso guardado.",
                  flush=True)
            return result, attempts, waits

        if delay > 0:
            resume_at = datetime.now(timezone.utc).timestamp() + delay
            resume_label = datetime.fromtimestamp(resume_at, timezone.utc).strftime("%H:%M UTC")
            error = str(state.get("error") or "temporary")
            print(f"[Editorial] {error}: pausa até {resume_label}; retoma usando o progresso guardado.",
                  flush=True)
            waits.append({"retry_after": retry_at.isoformat() if retry_at else None,
                          "seconds": int(delay), "error": error})
            time.sleep(delay)
        else:
            # Avoid a tight loop if a provider returns a stale retry timestamp.
            time.sleep(min(5.0, remaining))


def _validate_discovery_cache(sandbox: Path, target: date, env: dict[str, str],
                              requested_key: str, matched_key: str):
    """Validate any restored cache; a missing/invalid hint falls back to fresh discovery."""
    if not matched_key:
        if requested_key:
            print(f"[isolated] Requested discovery cache is unavailable for {target}; starting fresh.")
        return None, False

    # This check is the one isolated step whose stdout must be both visible in
    # Actions and parsed below.  `_run` streams stdout directly to the runner,
    # leaving `CompletedProcess.stdout` as None and silently bypassing the
    # partial-checkpoint preservation branch.
    check = _run([
        sys.executable, str(sandbox / "scripts" / "check_editorial_discovery_cache.py"),
        target.isoformat(),
    ], cwd=sandbox, env=env, capture_stdout=True)
    if check.stdout:
        print(check.stdout, end="" if check.stdout.endswith("\n") else "\n", flush=True)
    if check.returncode == 0:
        return check, False

    # A cancellation checkpoint is useful evidence and may retain verified
    # source rows, but it cannot prove that discovery covered the full archive.
    # Keep only a structurally valid partial snapshot and discard its stale
    # run state; the next attempt must perform a complete discovery scan.
    try:
        check_payload = json.loads(check.stdout)
    except (TypeError, ValueError):
        check_payload = {}
    partial = check_payload.get("partial_snapshot") if isinstance(check_payload, dict) else None
    if isinstance(partial, dict) and partial.get("valid") is True:
        state_path = sandbox / "editorial_runs" / f"{target.isoformat()}.json"
        state_path.unlink(missing_ok=True)
        print(f"[Cache isolada] Checkpoint parcial preservado: {partial.get('rows', 0)} "
              "registos verificados. A pesquisa integral será concluída nesta tentativa.", flush=True)
        return check, True

    # A restored snapshot may be partial, stale, or left by a cancelled run.
    # Remove only this edition's snapshot and state so generation starts a
    # clean discovery pass instead of failing or reusing unverified results.
    discovery_dir = sandbox / "temp_pregen" / "editorial_discovery" / target.isoformat()
    state_path = sandbox / "editorial_runs" / f"{target.isoformat()}.json"
    shutil.rmtree(discovery_dir, ignore_errors=True)
    state_path.unlink(missing_ok=True)
    print(f"[isolated] Ignoring invalid discovery cache for {target}; starting fresh.")
    return check, True


def _safe_tail(value: str | None, env: dict[str, str], limit: int = 2000) -> str:
    text = str(value or "")
    for key in ("HF_TOKEN", "GEMINI_API_KEY", "CLOUDFLARE_API_TOKEN",
                "EDITORIAL_DISPATCH_TOKEN", "GITHUB_TOKEN"):
        secret = str(env.get(key) or "")
        if secret:
            text = text.replace(secret, "[redacted]")
    return text[-limit:]


def _file_signature(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size


def _file_was_updated(path: Path, previous: tuple[int, int] | None) -> bool:
    current = _file_signature(path)
    return current is not None and current != previous


def _write_report(path: Path, report: dict, markdown: str | None = None,
                  markdown_path: Path | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")
    if markdown_path is not None and markdown is not None:
        markdown_path.parent.mkdir(parents=True, exist_ok=True)
        markdown_path.write_text(markdown, encoding="utf-8")


def _cache_restore_summary(root: Path, key: str) -> dict:
    """Describe files already present from an explicitly restored isolated cache."""
    files = [path for path in root.rglob("*") if path.is_file()] if root.is_dir() else []
    return {"key": key or None, "files": len(files),
            "bytes": sum(path.stat().st_size for path in files)}


def _read_quality_waits(path: Path) -> list[dict]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    waits = value.get("waits") if isinstance(value, dict) else None
    return [dict(wait) for wait in waits if isinstance(wait, dict)] if isinstance(waits, list) else []


def _write_quality_waits(path: Path, waits: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"waits": waits}, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")


def run_isolated(
    target: date,
    *,
    source_root: Path = ROOT,
    dataset: str,
    report_path: Path,
    markdown_path: Path | None = None,
    sandbox_path: Path | None = None,
    preflight_only: bool = False,
) -> int:
    """Run restore + production generation and return its workflow-style code."""

    source_root = source_root.resolve()
    before = _manifest(source_root)
    temporary = sandbox_path is None
    context = tempfile.TemporaryDirectory(prefix="editorial-isolated-") if temporary else None
    sandbox = Path(context.name) if context else Path(sandbox_path).resolve()
    try:
        _copy_checkout(source_root, sandbox)
        _seed_shared_budget(source_root, sandbox)
        editorial_cache = _cache_restore_summary(
            sandbox / "temp_pregen" / "editorial_batches", os.getenv("RESTORED_EDITORIAL_KEY", ""))
        discovery_cache = _cache_restore_summary(
            sandbox / "temp_pregen" / "editorial_discovery", os.getenv("RESTORED_DISCOVERY_KEY", ""))
        if editorial_cache["key"]:
            print(f"[Cache isolada] Decisões editoriais restauradas: {editorial_cache['files']} ficheiros, "
                  f"{editorial_cache['bytes']} bytes. Os logs dos passos antigos não serão repetidos.",
                  flush=True)
        if discovery_cache["key"]:
            print(f"[Cache isolada] Pesquisa de arquivo restaurada: {discovery_cache['files']} ficheiros, "
                  f"{discovery_cache['bytes']} bytes. Só serão registados passos executados nesta tentativa.",
                  flush=True)
        env = os.environ.copy()
        env.update({
            "EDITORIAL_ISOLATED_TEST_BYPASS_PAUSE": "1",
            "EDITORIAL_GENERATION_BYPASS_PAUSE": "1",
            "EDITORIAL_RUNTIME_ENABLED": "1",
            "EDITORIAL_PRODUCTION": "1",
            "PREGENERATOR_SKIP_HF_SYNC": "1",
            "PYTHONUNBUFFERED": "1",
            "HF_DATASET": dataset,
            "EDITORIAL_SHARED_BUDGET_PATH": "editorial_runs/provider_budget.json",
        })
        restore = _run([
            sys.executable, str(sandbox / "archive_semantic_index.py"),
            "--root", str(sandbox / "arquivo_cdxj"),
            "--dataset", dataset,
            "--restore-dataset", "--restore-day", target.strftime("%m-%d"),
            "--skip-embeddings",
        ], cwd=sandbox, env=env)
        hf_restore_ok = restore.returncode == 0
        restore_ok = hf_restore_ok
        from archive_semantic_index import model_status
        e5_status = model_status(sandbox / "arquivo_cdxj")
        print(f"[E5] Modelo fixado {'disponível' if e5_status['ready'] else 'indisponível'}; "
              f"ficheiros em falta: {', '.join(e5_status['missing']) or 'nenhum'}.", flush=True)
        # Validate explicit and automatic restores before any model calls.
        # Invalid snapshots are discarded and rebuilt from verified archive
        # records, whether their key was selected automatically or explicitly.
        discovery_check = None
        discovery_cache_discarded = False
        requested_discovery = os.getenv("INPUT_REUSE_DISCOVERY_KEY", "")
        matched_discovery = os.getenv("RESTORED_DISCOVERY_KEY", "")
        if restore_ok:
            discovery_check, discovery_cache_discarded = _validate_discovery_cache(
                sandbox, target, env, requested_discovery, matched_discovery
            )
        if preflight_only:
            check = None
            diagnostics = None
            rank_diagnostics = None
            if restore_ok:
                check = _run([
                    sys.executable, str(sandbox / "scripts" / "verify_editorial_index.py"), target.isoformat(),
                ], cwd=sandbox, env=env)
                query = os.getenv("INPUT_DIAGNOSTIC_QUERY", "")
                if query:
                    result = subprocess.run([
                        sys.executable, str(sandbox / "scripts" / "inspect_editorial_sources.py"),
                        "--edition", target.isoformat(), "--source-date", os.getenv("INPUT_DIAGNOSTIC_SOURCE_DATE", ""),
                        "--query", query,
                    ], cwd=sandbox, env=env, text=True, capture_output=True)
                    if result.returncode == 0:
                        diagnostics = json.loads(result.stdout)
                    else:
                        diagnostics = {"error": _safe_tail(result.stderr, env)}
                if os.getenv("INPUT_DIAGNOSTIC_RANK", "").lower() == "true":
                    requested_cache = os.getenv("INPUT_REUSE_CACHE_KEY", "")
                    if not requested_cache or os.getenv("RESTORED_EDITORIAL_KEY", "") != requested_cache:
                        rank_diagnostics = {"error": "A cache editorial pedida não foi restaurada."}
                    else:
                        diagnostic_env = dict(env, EDITORIAL_DIAGNOSTIC_CACHE_ONLY="1")
                        result = subprocess.run([
                            sys.executable, str(sandbox / "scripts" / "inspect_editorial_rank.py"),
                            "--edition", target.isoformat(), "--query", query,
                        ], cwd=sandbox, env=diagnostic_env, text=True, capture_output=True)
                        rank_diagnostics = (json.loads(result.stdout) if result.returncode == 0
                                            else {"error": _safe_tail(result.stderr, env)})
            ok = restore_ok and check is not None and check.returncode == 0 and before == _manifest(source_root)
            report = {"target_date": target.isoformat(), "status": "preflight" if ok else "failure",
                      "isolated": True, "source_checkout_unchanged": before == _manifest(source_root),
                      "hf_restore_ok": hf_restore_ok, "index_check_ok": bool(check and check.returncode == 0),
                      "semantic_model": e5_status,
                      "discovery_cache_ok": (discovery_check.returncode == 0 if discovery_check else None),
                      "provider_calls": 0}
            if discovery_cache_discarded:
                report["discovery_cache_discarded"] = True
            if diagnostics is not None:
                report["source_diagnostics"] = diagnostics
            if rank_diagnostics is not None:
                report["rank_diagnostics"] = rank_diagnostics
            if not restore_ok or (check and check.returncode != 0):
                failed = discovery_check if discovery_check and discovery_check.returncode else restore if not restore_ok else check
                report["error_tail"] = _safe_tail(failed.stderr, env)
            _write_report(report_path, report, "## Pré-verificação editorial\n\n"
                          f"- Data `{target.isoformat()}`\n- Estado `{'validado' if ok else 'falha'}`\n"
                          "- Sem chamadas a modelos de IA.\n", markdown_path)
            return 0 if ok else 1
        generation = None
        generation_attempts = 0
        generation_waits: list[dict] = []
        draft_path = sandbox / "editorial_runs" / f"{target.isoformat()}-isolated-draft.json"
        draft_before = _file_signature(draft_path)
        runtime_path = (sandbox / "temp_pregen" / "editorial_runtime"
                        / f"{target.isoformat()}.json")
        quality_waits_path = (sandbox / "temp_pregen" / "editorial_runtime"
                              / f"{target.isoformat()}-quality-waits.json")
        cumulative_quality_waits = _read_quality_waits(quality_waits_path)
        try:
            runtime_before = json.loads(runtime_path.read_text(encoding="utf-8"))
            runtime_event_start = len(runtime_before.get("events", [])) if isinstance(runtime_before, dict) else 0
            routing_baseline = runtime_before.get("routing_skips", {}) if isinstance(runtime_before, dict) else {}
            request_baseline = runtime_before.get("requests", 0) if isinstance(runtime_before, dict) else 0
        except (OSError, ValueError, TypeError):
            runtime_event_start = 0
            routing_baseline = {}
            request_baseline = 0
        if restore_ok:
            generation_command = [
                sys.executable, str(sandbox / "scripts" / "run_editorial_attempt.py"),
                "--date", target.isoformat(), "--regenerate-pending",
            ]
            generation_env = dict(env)
            state_path = sandbox / "editorial_runs" / f"{target.isoformat()}.json"
            generation, generation_attempts, generation_waits = _run_generation_until_ready(
                generation_command, cwd=sandbox, env=generation_env, state_path=state_path,
            )

        state_path = sandbox / "editorial_runs" / f"{target.isoformat()}.json"
        try:
            state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}
        except (OSError, ValueError):
            state = {}
        posts_path = sandbox / "pending_posts.json"
        try:
            posts = json.loads(posts_path.read_text(encoding="utf-8")) if posts_path.is_file() else []
        except (OSError, ValueError):
            posts = []
        if not isinstance(posts, list):
            posts = []
        draft_only = False
        draft_updated = _file_was_updated(draft_path, draft_before)
        if (generation is not None and generation.returncode != 0 and draft_updated):
            try:
                draft_posts = json.loads(draft_path.read_text(encoding="utf-8"))
                if isinstance(draft_posts, list):
                    posts = draft_posts
                    draft_only = True
            except (OSError, ValueError):
                pass

        if not restore_ok:
            state = {"status": "failure", "error": ("discovery_cache_invalid" if discovery_check
                      and discovery_check.returncode else "hf_restore_failed")}
            workflow_status = "failure"
        elif generation is None or generation.returncode not in {0, 75}:
            workflow_status = "failure"
        elif generation.returncode == 75:
            workflow_status = "pending"
        else:
            workflow_status = "ready"
        # Render the exact list used by the report.  In recovery runs this can
        # be an isolated draft loaded from editorial_runs, while
        # pending_posts.json still contains the previous (or empty) queue.
        target_entries = sum(
            1 for post in posts if isinstance(post, dict)
            and post.get("lang") == "pt" and post.get("date") == target.isoformat()
        )
        review_result = None
        review_rendered = False
        review_skip_reason = "no_target_entries" if target_entries == 0 else ""
        if target_entries:
            review_input = sandbox / ".isolated-review-input.json"
            review_input.write_text(json.dumps(posts, ensure_ascii=False), encoding="utf-8")
            review_script = (
                "import json; from pathlib import Path; from pregenerator import generate_review_files; "
                "posts=json.loads(Path('.isolated-review-input.json').read_text(encoding='utf-8')); "
                f"generate_review_files(posts, focus_months={{'pt': '{target:%Y-%m}'}}, langs=['pt'], "
                "include_hidden_drafts=True)"
            )
            review_result = _run([sys.executable, "-c", review_script], cwd=sandbox, env=env)
            review_input.unlink(missing_ok=True)
            review_rendered = review_result.returncode == 0 and (sandbox / "review_pt.html").is_file()
            if not review_rendered:
                workflow_status = "failure"
        elif workflow_status == "ready":
            # A successful generation with no entries for the requested date
            # is a real failure. A pending generation may have saved only a
            # partial draft, so keep its pending status and never replace the
            # existing review with an empty page.
            workflow_status = "failure"
        # Importing the report code from this source checkout is safe: it is
        # read-only and receives only sandbox data.
        sys.path.insert(0, str(source_root / "scripts"))
        from summarize_editorial_progress import render_markdown, summarize_progress
        report = summarize_progress(posts, target, state, workflow_status=workflow_status)
        report.update({
            "isolated": True,
            "draft_only": draft_only,
            "source_checkout_unchanged": True,
            "cache_restore": {"editorial": editorial_cache, "discovery": discovery_cache},
            "semantic_model": e5_status,
            "hf_restore": {"returncode": restore.returncode, "ok": hf_restore_ok},
            "generation": {
                "returncode": generation.returncode if generation else None,
                "ok": bool(generation and generation.returncode == 0),
                "pending": bool(generation and generation.returncode == 75),
                "attempts": generation_attempts,
                "waits": generation_waits,
            },
            "review": {"rendered": review_rendered, "target_entries": target_entries},
        })
        if review_skip_reason:
            report["review"]["skipped"] = review_skip_reason
        if not review_rendered and review_result is not None:
            report["review"]["error_tail"] = _safe_tail(review_result.stderr, env)
        metrics_path = (sandbox / "temp_pregen" / "editorial_batches"
                        / target.isoformat() / "selection_metrics.json")
        try:
            selection_metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
            if isinstance(selection_metrics, dict):
                report["selection"] = selection_metrics
        except (OSError, ValueError):
            report["selection"] = {"available": False}
        budget_path = sandbox / "editorial_runs" / "provider_budget.json"
        try:
            from summarize_editorial_diagnostics import (
                summarize as summarize_provider_usage,
                summarize_cache as summarize_saved_decisions,
                summarize_fragmentation,
            )
            provider_report = summarize_provider_usage(runtime_path, budget_path)
            cumulative_quality_waits.extend(generation_waits)
            _write_quality_waits(quality_waits_path, cumulative_quality_waits)
            fragmentation = summarize_fragmentation(
                runtime_path, generation_waits, event_start=runtime_event_start,
                routing_baseline=routing_baseline, request_baseline=request_baseline,
            )
            cumulative_fragmentation = summarize_fragmentation(
                runtime_path, cumulative_quality_waits, event_start=0,
                routing_baseline={}, request_baseline=0,
            )
            fragmentation["scope"] = "current_execution"
            cumulative_fragmentation["scope"] = "cumulative_cached_and_current_execution"
            cumulative_fragmentation["cached_quota_pause_records"] = (
                len(cumulative_quality_waits) - len(generation_waits)
            )
            provider_report["saved_decisions"] = summarize_saved_decisions(
                sandbox / "temp_pregen" / "editorial_batches", target.isoformat(),
            )
            report["provider_diagnostics"] = provider_report
            report["runtime_quality"] = fragmentation
            report["runtime_quality_history"] = cumulative_fragmentation
            if fragmentation["status"] == "error":
                report["status"] = "failure"
                report["status_pt"] = "falha"
                report["state"]["status"] = "failure"
                report["state"]["error"] = "limits_too_tight"
                report["state"]["runtime_quality_reasons"] = fragmentation["reasons"]
        except (OSError, ValueError, TypeError):
            report["provider_diagnostics"] = {"available": False, "outcomes": []}
        # Optional diagnostics are collected only in the disposable sandbox.
        # The query is never supplied to an editorial prompt or selection rule.
        trace_path = sandbox / "editorial_runs" / f"{target.isoformat()}-isolated-trace.jsonl"
        if os.getenv("EDITORIAL_DIAGNOSTIC_TRACE_QUERY") and trace_path.is_file():
            try:
                report["editorial_trace"] = [json.loads(line) for line in
                                             trace_path.read_text(encoding="utf-8").splitlines() if line]
            except (OSError, ValueError):
                report["editorial_trace_error"] = "Não foi possível ler o diagnóstico isolado."
        if not restore_ok and restore.stderr:
            report["hf_restore"]["error_tail"] = _safe_tail(restore.stderr, env)
        if discovery_check is not None:
            report["discovery_cache"] = {"ok": discovery_check.returncode == 0}
            if discovery_check.returncode:
                report["discovery_cache"]["error_tail"] = _safe_tail(discovery_check.stderr, env)
        if generation is not None and generation.stderr:
            report["generation"]["error_tail"] = _safe_tail(generation.stderr, env)
        markdown = render_markdown(report)
        cache_lines = ["", "### Cache reutilizada nesta execução isolada", ""]
        for label, item in (("Decisões editoriais", editorial_cache),
                            ("Pesquisa de arquivo", discovery_cache)):
            if item["key"]:
                cache_lines.append(
                    f"- {label}: {item['files']} ficheiros, {item['bytes']} bytes; "
                    f"chave `{item['key']}`. Os logs dos passos antigos foram omitidos."
                )
        if len(cache_lines) > 3:
            markdown += "\n".join(cache_lines) + "\n"
        after = _manifest(source_root)
        if before != after:
            report["source_checkout_unchanged"] = False
            report["status"] = "failure"
            report["status_pt"] = "falha"
            markdown += "\n- **Falha de isolamento:** o checkout original foi alterado.\n"
        _write_report(report_path, report, markdown, markdown_path)
        if report["status"] == "ready":
            return 0
        if report["status"] == "pending":
            return 75
        return 1
    finally:
        if context is not None:
            context.cleanup()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", default=os.getenv("EDITORIAL_ISOLATED_TARGET_DATE", ""))
    parser.add_argument("--dataset", default=os.getenv("HF_DATASET", "MaNmAxImO/arquivo-pt-news-index"))
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--markdown", type=Path)
    parser.add_argument("--sandbox", type=Path,
                        help="Diretório descartável explícito (fora do checkout).")
    parser.add_argument("--preflight-only", action="store_true", help="Verifica o índice sem chamar IA.")
    args = parser.parse_args(argv)
    try:
        target = date.fromisoformat(str(args.date).strip())
    except (TypeError, ValueError):
        parser.error("--date/EDITORIAL_ISOLATED_TARGET_DATE deve usar YYYY-MM-DD.")
    if target.year < 1900:
        parser.error("A data tem de ser uma data editorial válida.")
    return run_isolated(target, dataset=args.dataset, report_path=args.report,
                        markdown_path=args.markdown, sandbox_path=args.sandbox,
                        preflight_only=args.preflight_only)


if __name__ == "__main__":
    raise SystemExit(main())
