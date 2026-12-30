"""Check selected date-specific editorial outcomes in an isolated edition."""

from __future__ import annotations

import argparse
import json
import re
from datetime import date
from pathlib import Path
from typing import Any


ACCEPTANCE = {
    "2027-03-12": {
        "label": "encerramento nacional das escolas em março de 2020",
        "event_terms": ("escola", "aula", "ensino"),
        "change_terms": ("fecha", "fechamento", "encerr", "suspens"),
        "announcement_terms": ("oficial", "anunci", "decret", "decid", "ordena", "determina"),
        "scope_groups": (("até a pascoa",), ("todas as escolas",), ("todo o pais",), ("nacional",)),
        "source_date": "2020-03-12",
    },
    "2027-04-28": {
        "label": "apagão de abril de 2025",
        "event_terms": ("apag", "eletric", "energia", "luz", "escuras"),
        "change_terms": ("apag", "blackout", "corte eletrico", "falha eletrica"),
        "scope_groups": (("portugal", "espanha"), ("peninsula iberica",), ("apagao nacional",),
                         ("todo o pais",)),
        "source_date": "2025-04-28",
    },
}
MIN_VERIFIED_ARCHIVE_SOURCES = 500
MIN_EXTERNALLY_TRIAGED_ARCHIVE_SOURCES = 500


def _fold(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").casefold().replace("ã", "a").replace("á", "a")
                  .replace("é", "e").replace("í", "i").replace("ó", "o").replace("ú", "u")
                  .replace("ç", "c"))


def _contains(text: str, terms: tuple[str, ...]) -> bool:
    return any(_fold(term) in text for term in terms)


def _has_scope(text: str, groups: tuple[tuple[str, ...], ...]) -> bool:
    return any(all(_fold(term) in text for term in group) for group in groups)


def _recommendation_identity(recommendation: dict[str, Any], option: dict[str, Any]) -> tuple[str, ...]:
    """Return stable source identity signals for a persisted recommendation."""
    url = str(option.get("article_url") or option.get("canonical_url") or "").strip()
    url = re.sub(r"[?#].*$", "", url).rstrip("/").casefold()
    duplicate = _fold(option.get("duplicate_key") or option.get("source_duplicate_key"))
    headline = _fold(option.get("source_headline") or option.get("_source_headline")
                     or option.get("title") or recommendation.get("title"))
    return tuple(value for value in ("url:" + url if url else "",
                                     "duplicate:" + duplicate if duplicate else "",
                                     "headline:" + headline if headline else "") if value)


def check_acceptance(posts: list[Any], target: date | str,
                     state: dict[str, Any] | None = None,
                     selection: dict[str, Any] | None = None) -> dict[str, Any]:
    target_text = target.isoformat() if isinstance(target, date) else str(target)
    requirement = ACCEPTANCE.get(target_text)
    if requirement is None:
        return {"date": target_text, "applicable": False, "passed": True}
    slots = [post for post in posts if isinstance(post, dict)
             and post.get("date") == target_text and post.get("lang", "pt") == "pt"]
    failures: list[str] = []
    if len(slots) != 2 or {post.get("slot") for post in slots} != {1, 2}:
        failures.append("A edição não contém exatamente os dois turnos.")
    state = state if isinstance(state, dict) else {}
    audit = state.get("audit") if isinstance(state.get("audit"), dict) else {}
    if state.get("status") != "ready" or audit.get("complete") is not True:
        failures.append("A auditoria final da edição não está completa.")
    if state.get("archive_scan_complete") is not True:
        failures.append("A pesquisa do arquivo ainda não está completa.")
    selection = selection if isinstance(selection, dict) else {}
    verified_sources = selection.get("verified_sources")
    externally_triaged = selection.get("externally_triaged")
    occupied_sources_reused = selection.get("occupied_sources_reused", 0)
    if (selection.get("complete") is not True or selection.get("archive_scan_complete") is not True
            or type(verified_sources) is not int or type(externally_triaged) is not int
            or type(occupied_sources_reused) is not int
            or verified_sources != externally_triaged + occupied_sources_reused):
        failures.append("A triagem não confirma cobertura de todos os títulos elegíveis do arquivo.")
    elif verified_sources < MIN_VERIFIED_ARCHIVE_SOURCES:
        failures.append(
            f"Foram verificadas apenas {verified_sources} fontes; são necessárias pelo menos "
            f"{MIN_VERIFIED_ARCHIVE_SOURCES} para confirmar a análise alargada."
        )
    elif externally_triaged < MIN_EXTERNALLY_TRIAGED_ARCHIVE_SOURCES:
        failures.append(
            f"Foram analisadas externamente apenas {externally_triaged} fontes; são necessárias pelo menos "
            f"{MIN_EXTERNALLY_TRIAGED_ARCHIVE_SOURCES} para confirmar a análise alargada."
        )
    matched_slots: list[int] = []
    recommended_stories: dict[int, tuple[str, ...]] = {}
    recommended_options: dict[int, dict[str, Any]] = {}
    try:
        from audit_editorial_day import has_verified_target_date, shadow_recommendation_issue
    except ModuleNotFoundError:
        from scripts.audit_editorial_day import has_verified_target_date, shadow_recommendation_issue
    target_day = date.fromisoformat(target_text)
    for post in slots:
        recommendation = post.get("shadow_recommendation")
        options = post.get("options") if isinstance(post.get("options"), list) else []
        if not isinstance(recommendation, dict):
            continue
        if shadow_recommendation_issue(recommendation, options, target_day, slot=post.get("slot")):
            continue
        index = recommendation.get("selected_option")
        if type(index) is not int or not 0 <= index < len(options):
            continue
        option = options[index]
        if not isinstance(option, dict):
            continue
        recommended_stories[int(post["slot"])] = _recommendation_identity(recommendation, option)
        recommended_options[int(post["slot"])] = option
        if not has_verified_target_date(option, target_day):
            continue
        source_date = str(option.get("source_news_date") or "")[:10]
        evidence = _fold(" ".join(str(option.get(key) or "") for key in (
            "title", "source_headline", "summary", "description", "editorial_source_excerpt",
            "source_date_evidence", "source_url",
        )))
        recommendation_text = _fold(" ".join(str(recommendation.get(key) or "") for key in (
            "title", "reason", "factual_justification",
        )))
        has_announcement = ("announcement_terms" not in requirement or
                            _contains(evidence, requirement["announcement_terms"]))
        has_scope = (_has_scope(evidence, requirement["scope_groups"]) and
                     _has_scope(recommendation_text, requirement["scope_groups"]))
        if (source_date == requirement["source_date"] and has_announcement and has_scope and
                _contains(evidence, requirement["event_terms"]) and
                _contains(evidence, requirement["change_terms"]) and
                _contains(recommendation_text, requirement["event_terms"]) and
                _contains(recommendation_text, requirement["change_terms"])):
            matched_slots.append(int(post["slot"]))
    if not matched_slots:
        failures.append(f"A notícia sobre {requirement['label']} não foi recomendada num turno.")
    first_story = set(recommended_stories.get(1, ()))
    second_story = set(recommended_stories.get(2, ()))
    same_event = False
    if 1 in recommended_options and 2 in recommended_options:
        try:
            from pregenerator import _same_reported_event
        except ModuleNotFoundError:
            from ..pregenerator import _same_reported_event
        same_event = _same_reported_event(recommended_options[1], recommended_options[2])
    if first_story & second_story or same_event:
        failures.append("Os dois turnos recomendam a mesma notícia.")
    return {"date": target_text, "applicable": True, "passed": not failures,
            "event": requirement["label"], "recommended_slots": matched_slots,
            "archive_coverage": {"verified_sources": verified_sources,
                                 "externally_triaged": externally_triaged,
                                 "occupied_sources_reused": occupied_sources_reused,
                                 "minimum_verified_sources": MIN_VERIFIED_ARCHIVE_SOURCES,
                                 "minimum_externally_triaged_sources": MIN_EXTERNALLY_TRIAGED_ARCHIVE_SOURCES},
            "failures": failures}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True, type=date.fromisoformat)
    parser.add_argument("--posts", required=True, type=Path)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--selection-metrics", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        posts = json.loads(args.posts.read_text(encoding="utf-8"))
        state = json.loads(args.state.read_text(encoding="utf-8"))
        selection = json.loads(args.selection_metrics.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"Falha na verificação editorial: não foi possível ler a fila ({type(exc).__name__}).")
        return 1
    result = check_acceptance(posts if isinstance(posts, list) else [], args.date,
                              state if isinstance(state, dict) else {},
                              selection if isinstance(selection, dict) else {})
    state_status = str(state.get("status") or "").lower() if isinstance(state, dict) else ""
    if state_status in {"", "pending", "in_progress", "recovery_pending", "incomplete",
                        "waiting", "paused", "manual_pending", "attention_required"} or (
            state_status == "ready" and (
                (isinstance(state, dict) and state.get("archive_scan_complete") is False)
                or (isinstance(state, dict) and state.get("archive_retry") is True)
            )
    ):
        result["status"] = "pending"
        result["passed"] = False
        result["failures"] = ["A execução ainda não concluiu; a aceitação fica pendente."]
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 75
    result["status"] = "passed" if result["passed"] else "failed"
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
