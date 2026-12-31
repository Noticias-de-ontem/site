"""Build a small, read-only Portuguese report for one editorial edition.

The report is intentionally independent from the review page.  It is useful
for scheduled runs, recovery runs and the isolated generation test because it
keeps three outcomes distinct:

``ready``
    The saved state says the edition is ready and its audit is complete.
``pending``
    Work is resumable (or has not started yet) and should not be described as
    a failed edition.
``failure``
    The state records a hard/manual-attention failure, or the workflow itself
    reported a hard failure.

No input file is written.  The optional Markdown output is suitable for
``GITHUB_STEP_SUMMARY`` and the JSON output is suitable for an artifact.
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Mapping
from zoneinfo import ZoneInfo


READY_STATES = {"ready", "completed"}
PENDING_STATES = {
    "", "pending", "in_progress", "recovery_pending", "incomplete",
    "waiting", "paused", "manual_pending",
}
FAILURE_STATES = {
    "failed", "failure", "attention_required", "error", "cancelled",
}
STAGE_LABELS = {
    "discovery": "pesquisa no arquivo",
    "triage": "análise dos títulos",
    "triage_priority": "priorização editorial",
    "analysis": "análise aprofundada das notícias",
    "analysis_relevance": "avaliação da relevância",
    "analysis_interest": "avaliação do interesse público",
    "audit": "revisão editorial",
    "audit_single": "revisão editorial de uma notícia",
    "draft": "redação das opções",
    "draft_repair": "correção dos textos",
    "proofread": "revisão dos textos",
    "headline_audit": "validação dos títulos",
    "shadow_comparison": "comparação das opções por slot",
    "suggestions_context": "preparação das sugestões externas",
    "conditional_audit": "verificação das sugestões externas",
}
SLOT_STATUS_LABELS = {
    "pending": "pendente",
    "ready": "pronto",
    "approved": "aprovado",
    "published": "publicado",
    "recovery_pending": "recuperação pendente",
    "manual_pending": "à espera do editor",
    "incomplete": "incompleto",
    "in_progress": "em curso",
    "paused": "pausado",
    "waiting": "à espera",
    "failed": "falhou",
    "failure": "falhou",
    "skipped": "dispensado",
}


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return default


def _normal_status(value: Any) -> str:
    return str(value or "").strip().lower()


def classify_status(state: Mapping[str, Any] | None, *, workflow_status: str = "") -> str:
    """Return ``ready``, ``pending`` or ``failure`` for a saved run state.

    A workflow failure is authoritative when explicitly supplied.  A state
    with a recoverable error remains pending; hard errors are failures even if
    a caller omitted the workflow status.
    """

    state = state if isinstance(state, Mapping) else {}
    explicit = _normal_status(workflow_status)
    if explicit in {"failure", "failed", "error"}:
        return "failure"
    if explicit == "skipped":
        return "pending"
    if explicit in {"pending", "recovery_pending", "in_progress", "paused"}:
        return "pending"
    archive_complete = state.get("archive_scan_complete") is not False and state.get("archive_retry") is not True
    if explicit in {"ready", "completed"}:
        return "ready" if archive_complete else "pending"
    status = _normal_status(state.get("status"))
    if status in FAILURE_STATES:
        return "failure"
    audit = state.get("audit") if isinstance(state.get("audit"), Mapping) else {}
    if status in READY_STATES and audit.get("complete") is True and archive_complete:
        return "ready"
    if status in READY_STATES:
        # A legacy ready state without an audit is still useful context, but
        # must not be presented as a verified edition.
        return "pending"
    error = _normal_status(state.get("error"))
    recoverable = {
        "temporary", "record_timeout", "record_invalid", "rate_limit", "daily_quota",
        "budget_exhausted", "invalid_json", "model_unavailable", "deadline",
        "insufficient_verified_candidates", "interrupted", "no_progress",
    }
    if error and error not in recoverable:
        return "failure"
    return "pending"


def _safe_selected(post: Mapping[str, Any]) -> tuple[int | None, Mapping[str, Any] | None]:
    options = post.get("options")
    if not isinstance(options, list) or not options:
        return None, None
    try:
        index = int(post.get("selected_option", 0) or 0)
    except (TypeError, ValueError):
        return None, None
    if not 0 <= index < len(options) or not isinstance(options[index], Mapping):
        return None, None
    return index, options[index]


def _option_summary(option: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not option:
        return None
    return {
        "title": str(option.get("title") or "").strip(),
        "description": str(option.get("overlay_description") or option.get("summary") or "").strip(),
        "year": str(option.get("year") or "").strip(),
        "article_url": str(option.get("article_url") or "").strip(),
        "source_news_date": str(option.get("source_news_date") or "").strip(),
        "source_date_verified": option.get("source_news_date_verified") is True,
    }


def _recommendation_summary(
    recommendation: Mapping[str, Any] | None,
    options: list[Any],
) -> dict[str, Any] | None:
    """Report the recommendation with the source evidence of its matched option."""
    if not isinstance(recommendation, Mapping):
        return None
    index = recommendation.get("selected_option")
    if type(index) is int and 0 <= index < len(options):
        option = options[index]
        if isinstance(option, Mapping):
            recommendation_url = str(recommendation.get("article_url") or "").strip()
            option_url = str(option.get("article_url") or "").strip()
            if not recommendation_url or recommendation_url == option_url:
                return _option_summary(option)
    return _option_summary(recommendation)


def _recommendation_issue(post: Mapping[str, Any], target: date | None) -> str | None:
    """Use the audit's persisted-recommendation validator without mutation."""
    if target is None:
        return "missing_target_date"
    try:
        from audit_editorial_day import shadow_recommendation_issue
    except ModuleNotFoundError:  # Imported as ``scripts.summarize...`` in tests.
        from scripts.audit_editorial_day import shadow_recommendation_issue
    return shadow_recommendation_issue(
        post.get("shadow_recommendation"), post.get("options"), target, slot=post.get("slot"),
    )


def _target_date(value: date | str | None) -> date | None:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value or ""))
    except (TypeError, ValueError):
        return None


def _has_verified_target_date(option: Mapping[str, Any], target: date | None) -> bool:
    if target is None:
        return False
    try:
        from audit_editorial_day import has_verified_target_date
    except ModuleNotFoundError:  # Imported as ``scripts.summarize...`` in tests.
        from scripts.audit_editorial_day import has_verified_target_date
    return has_verified_target_date(option, target)


def _slot_number(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def summarize_progress(
    posts: list[Any],
    target: date | str | None,
    state: Mapping[str, Any] | None = None,
    *,
    workflow_status: str = "",
) -> dict[str, Any]:
    """Return a deterministic progress/choice/coverage report.

    ``posts`` is normally the isolated sandbox queue, but the function also
    accepts a normal queue.  Non-PT and non-target entries are ignored.
    """

    target_date = _target_date(target)
    target_text = target_date.isoformat() if target_date else str(target or "")
    entries = [
        post for post in posts
        if isinstance(post, Mapping)
        and target_text and str(post.get("date") or "") == target_text
        and str(post.get("lang", "pt")).lower() == "pt"
    ]
    slots: list[dict[str, Any]] = []
    option_count = 0
    verified_dates = 0
    source_urls = 0
    recommendations = 0
    valid_recommendations = 0
    recommendation_issues: list[str] = []
    for post in sorted(
        entries,
        key=lambda item: (_slot_number(item.get("slot"))
                          if _slot_number(item.get("slot")) is not None else 99,
                          str(item.get("id") or "")),
    ):
        options = post.get("options") if isinstance(post.get("options"), list) else []
        option_count += len(options)
        verified_dates += sum(
            1 for option in options
            if isinstance(option, Mapping)
            and _has_verified_target_date(option, target_date)
        )
        source_urls += sum(
            1 for option in options
            if isinstance(option, Mapping) and str(option.get("article_url") or "").strip()
        )
        recommendation = post.get("shadow_recommendation")
        if isinstance(recommendation, Mapping) and str(recommendation.get("title") or "").strip():
            recommendations += 1
        recommendation_issue = _recommendation_issue(post, target_date)
        if recommendation_issue is None:
            valid_recommendations += 1
        else:
            recommendation_issues.append(
                f"slot_{post.get('slot')}_{recommendation_issue}"
            )
        selected_index, selected = _safe_selected(post)
        approved = _normal_status(post.get("status")) in {"approved", "published"}
        recommendation_index = None
        if isinstance(recommendation, Mapping):
            try:
                recommendation_index = int(recommendation.get("selected_option"))
            except (TypeError, ValueError):
                recommendation_index = None
        improved_after_approval = bool(
            approved and recommendation_issue is None and selected is not None
            and recommendation_index is not None and recommendation_index != selected_index
        )
        slots.append({
            "slot": post.get("slot"),
            "id": post.get("id"),
            "status": _normal_status(post.get("status", "pending")) or "pending",
            "options": len(options),
            "option_details": [
                _option_summary(option) for option in options if isinstance(option, Mapping)
            ],
            "selected_option": selected_index,
            "selected": _option_summary(selected),
            "recommendation": _recommendation_summary(recommendation, options),
            "recommendation_reason": str(recommendation.get("reason") or "").strip()
            if isinstance(recommendation, Mapping) else "",
            "recommendation_fact": str(recommendation.get("factual_justification") or "").strip()
            if isinstance(recommendation, Mapping) else "",
            "approved": approved,
            "recommendation_improved_after_approval": improved_after_approval,
            "approved_title": str(selected.get("title") or "") if selected else "",
            "approved_source": str(selected.get("article_url") or "") if selected else "",
            "recommendation_valid": recommendation_issue is None,
            "recommendation_issue": recommendation_issue,
            "external_suggestions": len(post.get("external_suggestions") or [])
            if isinstance(post.get("external_suggestions"), list) else 0,
        })

    complete_slots = sum(1 for item in slots if item["options"] >= 5)
    status_counts: dict[str, int] = {}
    for item in slots:
        slot_status = item["status"]
        status_counts[slot_status] = status_counts.get(slot_status, 0) + 1
    derived_state = state if isinstance(state, Mapping) else {}
    status = classify_status(derived_state, workflow_status=workflow_status)
    slot_numbers = []
    for post in entries:
        slot_numbers.append(_slot_number(post.get("slot")))
    target_slots_complete = (
        len(entries) == 2 and all(slot is not None for slot in slot_numbers)
        and sorted(slot_numbers) == [1, 2]
    )
    recommendation_integrity = target_slots_complete and valid_recommendations == 2
    partial_archive = (any(post.get("archive_scan_pending") is True for post in entries)
                       or derived_state.get("archive_scan_complete") is False
                       or derived_state.get("archive_retry") is True)
    integrity_note = ""
    if status == "ready" and (partial_archive or derived_state.get("archive_scan_complete") is False
                               or derived_state.get("archive_retry") is True):
        status = "pending"
        integrity_note = "O estado pronto foi rebaixado: a pesquisa do arquivo ainda está incompleta."
    if status == "ready" and not recommendation_integrity:
        status = "pending"
        if not target_slots_complete:
            integrity_note = "O estado pronto foi rebaixado: a edição não contém exatamente os dois slots da data-alvo."
        else:
            integrity_note = "O estado pronto foi rebaixado: faltam recomendações comparativas válidas nos dois slots."
    ready_slots = (len(slots) if status == "ready" else
                   sum(1 for item in slots if item["status"] in {"ready", "approved", "published"}))
    status_label = {"ready": "pronto", "pending": "pendente", "failure": "falha"}[status]
    execution_status = _normal_status(workflow_status)
    if execution_status == "paused":
        status_label = "pausado"
    elif execution_status == "skipped":
        status_label = "dispensado"
    report = {
        "target_date": target_text,
        "status": status,
        "status_pt": status_label,
        "state": {
            "status": _normal_status(derived_state.get("status")) or None,
            "error": derived_state.get("error"),
            "stage": derived_state.get("stage"),
            "execution_status": execution_status or None,
            "retry_after": derived_state.get("retry_after"),
            "finished_at": derived_state.get("finished_at"),
            "elapsed_seconds": derived_state.get("elapsed_seconds"),
            "audit_complete": (derived_state.get("audit") or {}).get("complete") is True
            if isinstance(derived_state.get("audit"), Mapping) else False,
            "audit_issues": list((derived_state.get("audit") or {}).get("issues") or [])
            if isinstance(derived_state.get("audit"), Mapping) else [],
            "metadata_artifacts": list((derived_state.get("audit") or {}).get("metadata_artifacts") or [])
            if isinstance(derived_state.get("audit"), Mapping) else [],
        },
        "progress": {
            "slots_found": len(slots),
            "slots_expected": 2,
            "slots_with_five_options": complete_slots,
            "slots_remaining": max(0, 2 - len(entries)),
            "slots_ready": ready_slots,
            "slot_status_counts": status_counts,
            "options_total": option_count,
            "options_expected": 10,
            "options_remaining": max(0, 10 - option_count),
            "verified_target_dates": verified_dates,
            "source_urls": source_urls,
            "recommendations": recommendations,
            "valid_recommendations": valid_recommendations,
            "recommendation_integrity": recommendation_integrity,
            "archive_scan_complete": not partial_archive,
        },
        "slots": slots,
        "notes": [
            "Relatório somente de leitura; não aprova, publica nem altera a fila.",
            "As escolhas indicadas são a opção guardada e a recomendação independente, quando existem.",
        ],
    }
    if recommendation_issues:
        report["notes"].append(
            "Recomendações inválidas: " + ", ".join(sorted(set(recommendation_issues))) + "."
        )
    state_improvements = derived_state.get("approval_improvement_alerts")
    improvements = state_improvements if isinstance(state_improvements, list) else []
    if improvements:
        report["approval_improvements"] = improvements
    if integrity_note:
        report["notes"].append(integrity_note)
    if partial_archive:
        report["notes"].append("A pesquisa do arquivo continua; novas notícias verificadas podem atualizar as opções.")
    return report


def render_markdown(report: Mapping[str, Any]) -> str:
    """Render a compact Portuguese workflow summary."""

    status_pt = str(report.get("status_pt") or report.get("status") or "desconhecido")
    target = str(report.get("target_date") or "data não selecionada")
    progress = report.get("progress") if isinstance(report.get("progress"), Mapping) else {}
    lines = [
        "## Estado editorial",
        "",
        f"- Data: `{target}`",
        f"- Estado: **{status_pt}**",
        f"- Progresso: {progress.get('slots_found', 0)}/{progress.get('slots_expected', 2)} slots; "
        f"{progress.get('options_total', 0)}/{progress.get('options_expected', 10)} opções; "
        f"{progress.get('verified_target_dates', 0)} datas verificadas",
        f"- Em falta: {progress.get('slots_remaining', 0)} slots e "
        f"{progress.get('options_remaining', 0)} opções",
        "- Estados dos slots: " + (", ".join(
            f"{SLOT_STATUS_LABELS.get(name, name)} {count}" for name, count in sorted(
                (progress.get("slot_status_counts") or {}).items()
            )
        ) or "nenhum slot") + ".",
        f"- Cobertura: {progress.get('source_urls', 0)} opções com fonte e "
        f"{progress.get('valid_recommendations', progress.get('recommendations', 0))} recomendações válidas",
        "",
        "### Escolhas e recomendações",
        "",
    ]
    state = report.get("state") if isinstance(report.get("state"), Mapping) else {}
    if state.get("execution_status") in {"paused", "skipped"}:
        execution_label = "pausado" if state["execution_status"] == "paused" else "dispensado"
        lines.insert(4, f"- Workflow: **{execution_label}**")
    if isinstance(state.get("elapsed_seconds"), int):
        seconds = max(0, state["elapsed_seconds"])
        lines.insert(4, f"- Duração da tentativa: **{seconds // 60} min {seconds % 60} s**")
    if progress.get("archive_scan_complete") is False:
        lines.extend(["A pesquisa do arquivo continua. As escolhas aprovadas permanecem guardadas.", ""])
    slots = report.get("slots") if isinstance(report.get("slots"), list) else []
    if not slots:
        lines.append("Nenhum slot encontrado para esta data.")
    for slot in slots:
        selected = slot.get("selected") if isinstance(slot.get("selected"), Mapping) else {}
        recommendation = slot.get("recommendation") if isinstance(slot.get("recommendation"), Mapping) else {}
        selected_title = selected.get("title") or "não selecionada"
        recommendation_title = recommendation.get("title") or "sem recomendação"
        lines.extend([
            f"- Slot {slot.get('slot')}: {slot.get('status')}; {slot.get('options', 0)} opções",
            f"  - Escolha guardada: {selected_title}",
            f"  - Recomendação: {recommendation_title}",
        ])
        if slot.get("recommendation_reason"):
            lines.append(f"  - Justificação: {slot['recommendation_reason']}")
        if slot.get("recommendation_fact"):
            lines.append(f"  - Facto de suporte: {slot['recommendation_fact']}")
        details = slot.get("option_details") if isinstance(slot.get("option_details"), list) else []
        for index, option in enumerate(details, 1):
            if not isinstance(option, Mapping):
                continue
            title = str(option.get("title") or "sem título").replace("\n", " ")
            description = str(option.get("description") or "").replace("\n", " ")
            url = str(option.get("article_url") or "")
            lines.append(f"  {index}. {title}" + (f" — {description}" if description else ""))
            if url.startswith(("https://", "http://")):
                lines.append(f"     - Fonte: {url}")
    selection = report.get("selection") if isinstance(report.get("selection"), Mapping) else {}
    if selection:
        lines.extend([
            "",
            "### Pesquisa e seleção",
            f"- Fontes verificadas: {selection.get('verified_sources', 0)}; "
            f"títulos triados: {selection.get('externally_triaged', 0)}; "
            f"opções reutilizadas: {selection.get('occupied_sources_reused', 0)}; "
            f"lotes concluídos: {selection.get('triage_lots_completed', 0)}.",
            f"- Análises aprofundadas: {selection.get('deep_analyses', 0)}; "
            f"revisões independentes: {selection.get('independent_reviews', 0)}; "
            f"finalistas: {selection.get('finalists', 0)}; reservas: {selection.get('reserve', 0)}.",
        ])
        lanes = selection.get("lanes") if isinstance(selection.get("lanes"), Mapping) else {}
        if lanes:
            lines.append("- Distribuição da triagem: " + ", ".join(
                f"{str(name)} {count}" for name, count in sorted(lanes.items())
            ) + ".")
        score_counts = selection.get("triage_scores") if isinstance(selection.get("triage_scores"), Mapping) else {}
        if score_counts:
            lines.append("- Pontuações da triagem (1–5): " + ", ".join(
                f"{str(score)}: {count}" for score, count in sorted(score_counts.items())
            ) + ".")
        filters = selection.get("discovery_filters") if isinstance(selection.get("discovery_filters"), Mapping) else {}
        if filters:
            lines.append("- Registos não enviados à triagem: " + ", ".join(
                f"{str(reason)} {count}" for reason, count in sorted(filters.items())
            ) + ".")
        editorial_exclusions = (selection.get("editorial_exclusions")
                                if isinstance(selection.get("editorial_exclusions"), Mapping) else {})
        if editorial_exclusions:
            lines.append("- Exclusões editoriais após análise: " + ", ".join(
                f"{str(reason)} {count}" for reason, count in sorted(editorial_exclusions.items())
            ) + ".")
        if selection.get("archive_scan_complete") is False:
            lines.append(f"- Pesquisa do arquivo incompleta: `{selection.get('archive_scan_error') or 'motivo não registado'}`.")
    provider = report.get("provider_diagnostics") if isinstance(report.get("provider_diagnostics"), Mapping) else {}
    if provider:
        lines.extend(["", "### Modelos e tentativas"])
        outcomes = provider.get("outcomes") if isinstance(provider.get("outcomes"), list) else []
        total_requests = sum(int(item.get("count", 0) or 0) for item in outcomes
                             if isinstance(item, Mapping))
        lines.append(f"- Chamadas registadas: {total_requests}; eventos por etapa, modelo e resultado:")
        for item in outcomes:
            if not isinstance(item, Mapping):
                continue
            lines.append(
                f"  - {item.get('stage', 'desconhecida')} · {item.get('model', 'desconhecido')} · "
                f"{item.get('result', 'desconhecido')} · HTTP {item.get('http_status', 'n/d')}: "
                f"{item.get('count', 0)}"
            )
        skips = provider.get("routing_skips") if isinstance(provider.get("routing_skips"), list) else []
        if skips:
            lines.append("- Modelos ignorados por limite ou configuração:")
            for item in skips:
                if isinstance(item, Mapping):
                    lines.append(
                        f"  - {item.get('stage', 'desconhecida')} · {item.get('model', 'desconhecido')} · "
                        f"{item.get('reason', 'motivo desconhecido')}: {item.get('count', 0)}"
                    )
        saved = provider.get("saved_decisions") if isinstance(provider.get("saved_decisions"), list) else []
        cache_total = sum(int(item.get("count", 0) or 0) for item in saved
                          if isinstance(item, Mapping))
        if saved:
            lines.append(f"- Decisões guardadas na cache: {cache_total}.")
        cache_counts = provider.get("cache_counts") if isinstance(provider.get("cache_counts"), Mapping) else {}
        if cache_counts:
            hits = sum(int(item.get("hits", 0) or 0) for item in cache_counts.values()
                       if isinstance(item, Mapping))
            misses = sum(int(item.get("misses", 0) or 0) for item in cache_counts.values()
                         if isinstance(item, Mapping))
            lines.append(f"- Cache: {hits} acertos e {misses} avaliações sem decisão guardada.")
            for stage, item in sorted(cache_counts.items()):
                if isinstance(item, Mapping):
                    lines.append(f"  - {stage}: {item.get('hits', 0)} acertos, "
                                 f"{item.get('misses', 0)} avaliações sem cache.")
        budget = provider.get("shared_budget") if isinstance(provider.get("shared_budget"), Mapping) else {}
        if budget:
            visible_budget = [f"{name} {value}" for name, value in sorted(budget.items())]
            lines.append("- Utilização observada da quota: " + ", ".join(visible_budget) + ".")
    generation = report.get("generation") if isinstance(report.get("generation"), Mapping) else {}
    quality = report.get("runtime_quality") if isinstance(report.get("runtime_quality"), Mapping) else {}
    if quality:
        lines.extend(["", "### Qualidade da execução",
                      f"- Splits: {quality.get('split_events', 0)} ({quality.get('split_rate', 0):.1%}); "
                      f"trocas de modelo: {quality.get('model_switches', 0)}; "
                      f"pausas de quota: {quality.get('quota_pauses', 0)} "
                      f"({quality.get('quota_pause_seconds', 0)} s)."])
        if quality.get("error"):
            lines.append("- Estado: limites/etapas demasiado apertados; "
                         + ", ".join(str(reason) for reason in quality.get("reasons", [])) + ".")
    if generation:
        lines.extend(["", "### Tentativas de execução",
                      f"- Tentativas: {generation.get('attempts', 0)}; "
                      f"esperas aplicadas: {len(generation.get('waits') or [])}."])
        for wait in generation.get("waits") or []:
            if isinstance(wait, Mapping):
                lines.append(
                    f"  - {wait.get('seconds', 0)} s · "
                    f"{wait.get('error', wait.get('reason', 'retoma'))}"
                )
    state = report.get("state") if isinstance(report.get("state"), Mapping) else {}
    stage = str(state.get("stage") or "").strip()
    if stage:
        stage_label = STAGE_LABELS.get(stage, stage.replace("_", " "))
        lines.extend(["", f"Etapa registada: **{stage_label}**."])
    retry_after = str(state.get("retry_after") or "").strip()
    if retry_after:
        try:
            retry_at = datetime.fromisoformat(retry_after.replace("Z", "+00:00"))
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=timezone.utc)
            retry_label = retry_at.astimezone(ZoneInfo("Europe/Lisbon")).strftime(
                "%d/%m/%Y às %H:%M (hora de Lisboa)"
            )
        except (ValueError, OverflowError):
            retry_label = retry_after
        lines.append(f"Nova tentativa prevista: **{retry_label}**.")
    if state.get("error"):
        lines.extend(["", f"Motivo registado: `{state['error']}`."])
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", type=date.fromisoformat)
    parser.add_argument("--posts", default="pending_posts.json", type=Path)
    parser.add_argument("--state", type=Path)
    parser.add_argument("--workflow-status", default=os.getenv("EDITORIAL_WORKFLOW_STATUS", ""))
    parser.add_argument("--workflow-outcome", default=os.getenv("EDITORIAL_WORKFLOW_OUTCOME", ""))
    parser.add_argument("--selection-metrics", type=Path)
    parser.add_argument("--provider-runtime", type=Path)
    parser.add_argument("--provider-budget", type=Path)
    parser.add_argument("--cache-root", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--markdown", type=Path)
    parser.add_argument("--acknowledge-improvements", action="store_true")
    args = parser.parse_args(argv)
    posts = _read_json(args.posts, [])
    if not isinstance(posts, list):
        parser.error("pending_posts.json deve conter uma lista")
    target = args.date
    target_text = target.isoformat() if target else ""
    state_path = args.state or (args.posts.parent / "editorial_runs" / f"{target.isoformat()}.json" if target else None)
    state = _read_json(state_path, {}) if state_path else {}
    report = summarize_progress(posts, target, state, workflow_status=args.workflow_status)
    report["state"]["execution_status"] = (_normal_status(args.workflow_status)
                                             or _normal_status(args.workflow_outcome) or None)
    if args.selection_metrics:
        metrics = _read_json(args.selection_metrics, {})
        report["selection"] = metrics if isinstance(metrics, Mapping) else {"available": False}
    if args.provider_runtime:
        try:
            from summarize_editorial_diagnostics import summarize as summarize_provider_usage
            from summarize_editorial_diagnostics import summarize_cache as summarize_saved_decisions
        except ModuleNotFoundError:
            from scripts.summarize_editorial_diagnostics import summarize as summarize_provider_usage
            from scripts.summarize_editorial_diagnostics import summarize_cache as summarize_saved_decisions
        provider_report = summarize_provider_usage(args.provider_runtime, args.provider_budget)
        if args.cache_root and target_text:
            provider_report["saved_decisions"] = summarize_saved_decisions(args.cache_root, target_text)
        report["provider_diagnostics"] = provider_report
    payload = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    markdown = render_markdown(report)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(payload, encoding="utf-8")
    else:
        print(payload, end="")
    if args.markdown:
        args.markdown.parent.mkdir(parents=True, exist_ok=True)
        args.markdown.write_text(markdown, encoding="utf-8")
    if args.acknowledge_improvements and state_path and state.get("approval_improvement_alerts"):
        state["approval_improvement_alerts"] = []
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
