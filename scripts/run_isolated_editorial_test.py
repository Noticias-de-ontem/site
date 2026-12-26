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


def _run(command: list[str], *, cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    # Keep normal progress visible in the Actions log.  Only stderr is held so
    # an eventual diagnostic can be truncated and scrubbed before it enters
    # the artifact report.
    return subprocess.run(command, cwd=str(cwd), env=env, text=True,
                          stdout=None, stderr=subprocess.PIPE)


def _validate_discovery_cache(sandbox: Path, target: date, env: dict[str, str],
                              requested_key: str, matched_key: str):
    """Validate restored discovery state; discard unsafe automatic fallbacks."""
    if not requested_key and not matched_key:
        return None, False
    if requested_key and matched_key != requested_key:
        return subprocess.CompletedProcess([], 1, "", "requested discovery cache was not restored"), False

    check = _run([
        sys.executable, str(sandbox / "scripts" / "check_editorial_discovery_cache.py"),
        target.isoformat(),
    ], cwd=sandbox, env=env)
    if check.returncode == 0:
        return check, False
    if requested_key:
        return check, False

    # A default restore may select a snapshot left by a cancelled run. Remove
    # only this edition's snapshot and state so generation starts a clean
    # discovery pass instead of failing or reusing partial results.
    discovery_dir = sandbox / "temp_pregen" / "editorial_discovery" / target.isoformat()
    state_path = sandbox / "editorial_runs" / f"{target.isoformat()}.json"
    shutil.rmtree(discovery_dir, ignore_errors=True)
    state_path.unlink(missing_ok=True)
    print(f"[isolated] Ignoring invalid automatic discovery cache for {target}; starting fresh.")
    return check, True


def _safe_tail(value: str | None, env: dict[str, str], limit: int = 2000) -> str:
    text = str(value or "")
    for key in ("HF_TOKEN", "GEMINI_API_KEY", "CLOUDFLARE_API_TOKEN",
                "EDITORIAL_DISPATCH_TOKEN", "GITHUB_TOKEN"):
        secret = str(env.get(key) or "")
        if secret:
            text = text.replace(secret, "[redacted]")
    return text[-limit:]


def _write_report(path: Path, report: dict, markdown: str | None = None,
                  markdown_path: Path | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")
    if markdown_path is not None and markdown is not None:
        markdown_path.parent.mkdir(parents=True, exist_ok=True)
        markdown_path.write_text(markdown, encoding="utf-8")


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
        # Validate explicit and automatic restores before any model calls.
        # An invalid default restore is discarded so the edition can rebuild
        # discovery; an explicitly requested cache fails closed.
        discovery_check = None
        discovery_cache_discarded = False
        requested_discovery = os.getenv("INPUT_REUSE_DISCOVERY_KEY", "")
        matched_discovery = os.getenv("RESTORED_DISCOVERY_KEY", "")
        if restore_ok:
            discovery_check, discovery_cache_discarded = _validate_discovery_cache(
                sandbox, target, env, requested_discovery, matched_discovery
            )
            if requested_discovery and discovery_check and discovery_check.returncode != 0:
                restore_ok = False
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
        if restore_ok:
            try:
                retry_window = max(600, min(18000, int(
                    env.get("EDITORIAL_ISOLATED_RETRY_TOTAL_SECONDS", "18000"))))
            except ValueError:
                retry_window = 18000
            retry_deadline = time.monotonic() + retry_window
            generation_command = [
                sys.executable, str(sandbox / "scripts" / "run_editorial_attempt.py"),
                "--date", target.isoformat(), "--regenerate-pending",
            ]
            generation_env = dict(env)
            attempt_limit = max(600, min(18000, int(env.get("EDITORIAL_ATTEMPT_SECONDS", "18000"))))
            retry_wave = 0
            while True:
                remaining = int(retry_deadline - time.monotonic())
                if remaining < 600:
                    print("[Editorial] Terminou a janela desta execução; progresso guardado para retomar.",
                          flush=True)
                    break
                generation_env["EDITORIAL_ATTEMPT_SECONDS"] = str(min(attempt_limit, remaining))
                retry_wave += 1
                print(f"[Editorial] A iniciar ronda {retry_wave}.", flush=True)
                generation = _run(generation_command, cwd=sandbox, env=generation_env)
                if generation.returncode != 75:
                    break

                state_path = sandbox / "editorial_runs" / f"{target.isoformat()}.json"
                try:
                    retry_state = json.loads(state_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    retry_state = {}
                retry_value = retry_state.get("retry_after") if isinstance(retry_state, dict) else None
                retry_at = None
                try:
                    retry_at = datetime.fromisoformat(str(retry_value).replace("Z", "+00:00"))
                    if retry_at.tzinfo is None:
                        retry_at = retry_at.replace(tzinfo=timezone.utc)
                    wait_seconds = max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds())
                except (TypeError, ValueError):
                    wait_seconds = 60.0
                remaining = retry_deadline - time.monotonic()
                if wait_seconds >= remaining:
                    print("[Editorial] A próxima retentativa fica fora da janela desta execução; "
                          "o progresso foi guardado.", flush=True)
                    break
                if wait_seconds > 0:
                    retry_label = (retry_at.astimezone(timezone.utc).strftime("%H:%M UTC")
                                   if retry_at is not None else "daqui a um minuto")
                    print(f"[Editorial] Próxima ronda às {retry_label}; retoma neste workflow com o cache guardado.",
                          flush=True)
                    time.sleep(wait_seconds)
                else:
                    print("[Editorial] A retomar já com os resultados validados em cache.", flush=True)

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
        draft_path = sandbox / "editorial_runs" / f"{target.isoformat()}-isolated-draft.json"
        if draft_path.is_file() and (generation is None or generation.returncode != 0):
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
        # Importing the report code from this source checkout is safe: it is
        # read-only and receives only sandbox data.
        sys.path.insert(0, str(source_root / "scripts"))
        from summarize_editorial_progress import render_markdown, summarize_progress
        report = summarize_progress(posts, target, state, workflow_status=workflow_status)
        report.update({
            "isolated": True,
            "draft_only": draft_only,
            "source_checkout_unchanged": True,
            "hf_restore": {"returncode": restore.returncode, "ok": hf_restore_ok},
            "generation": {
                "returncode": generation.returncode if generation else None,
                "ok": bool(generation and generation.returncode == 0),
                "pending": bool(generation and generation.returncode == 75),
            },
        })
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
