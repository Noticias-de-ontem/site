"""Check generic editorial acceptance invariants in an isolated edition."""

from __future__ import annotations

import argparse
import json
import re
from datetime import date
from pathlib import Path
from typing import Any


MIN_VERIFIED_ARCHIVE_SOURCES = 500
MIN_EXTERNALLY_TRIAGED_ARCHIVE_SOURCES = 500

# These criteria validate only the two user-requested isolated test editions.
# They are a post-generation acceptance check and are never passed to the
# prompts or ranking functions.
EXPECTED_TEST_RECOMMENDATIONS = {
    "2027-03-12": {
        "source_date": "2020-03-12",
        "required_groups": (("escolas",), ("fech", "encerr", "fecha", "fecho")),
        "description": "o anúncio nacional do fecho das escolas publicado em 12/03/2020",
    },
    "2027-04-28": {
        "source_date": "2025-04-28",
        "required_groups": (("apagao", "blackout"), ("portugal", "espanha", "iberica")),
        "description": "o apagão em Portugal e Espanha de 28/04/2025",
    },
}


def _fold(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").casefold().replace("ã", "a").replace("á", "a")
                  .replace("é", "e").replace("í", "i").replace("ó", "o").replace("ú", "u")
                  .replace("ç", "c"))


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


def _expected_recommendation_issue(option: dict[str, Any], target_text: str) -> str | None:
    expected = EXPECTED_TEST_RECOMMENDATIONS.get(target_text)
    if not expected:
        return None
    source_date = str(option.get("source_news_date") or option.get("source_published_at") or "")[:10]
    if source_date != expected["source_date"]:
        return f"A edição exige {expected['description']} com data de fonte {expected['source_date']}."
    evidence = _fold(" ".join(str(option.get(key) or "") for key in (
        "title", "source_headline", "_source_headline", "summary", "article_url", "canonical_url")))
    if not all(any(term in evidence for term in group) for group in expected["required_groups"]):
        return f"A recomendação não identifica {expected['description']}."
    return None


def check_acceptance(posts: list[Any], target: date | str,
                     state: dict[str, Any] | None = None,
                     selection: dict[str, Any] | None = None) -> dict[str, Any]:
    target_text = target.isoformat() if isinstance(target, date) else str(target)
    try:
        target_day = date.fromisoformat(target_text)
    except (TypeError, ValueError):
        return {"date": target_text, "applicable": True, "passed": False,
                "recommended_slots": [], "archive_coverage": {},
                "failures": ["A data da edição é inválida."]}
    slots = [post for post in posts if isinstance(post, dict)
             and post.get("date") == target_text and post.get("lang", "pt") == "pt"]
    failures: list[str] = []
    if len(slots) != 2 or {post.get("slot") for post in slots} != {1, 2}:
        failures.append("A edição não contém exatamente os dois turnos.")
    state = state if isinstance(state, dict) else {}
    audit = state.get("audit") if isinstance(state.get("audit"), dict) else {}
    if state.get("status") != "ready" or audit.get("complete") is not True:
        failures.append("A auditoria final da edição não está completa.")
    isolated_triage_accepted = state.get("isolated_triage_accepted") is True
    if state.get("archive_scan_complete") is not True and not isolated_triage_accepted:
        failures.append("A pesquisa do arquivo ainda não está completa.")
    selection = selection if isinstance(selection, dict) else {}
    verified_sources = selection.get("verified_sources")
    externally_triaged = selection.get("externally_triaged")
    occupied_sources_reused = selection.get("occupied_sources_reused", 0)
    if (selection.get("complete") is not True
            or (selection.get("archive_scan_complete") is not True and not isolated_triage_accepted)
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
    valid_recommendation_slots: list[int] = []
    recommended_stories: dict[int, tuple[str, ...]] = {}
    recommended_options: dict[int, dict[str, Any]] = {}
    expected_recommendation_found = False
    try:
        from audit_editorial_day import has_verified_target_date, shadow_recommendation_issue
    except ModuleNotFoundError:
        from scripts.audit_editorial_day import has_verified_target_date, shadow_recommendation_issue
    for post in slots:
        slot = post.get("slot")
        recommendation = post.get("shadow_recommendation")
        options = post.get("options") if isinstance(post.get("options"), list) else []
        if not isinstance(recommendation, dict):
            failures.append(f"O turno {slot} não tem uma recomendação comparativa.")
            continue
        issue = shadow_recommendation_issue(recommendation, options, target_day, slot=slot)
        if issue:
            failures.append(f"A recomendação do turno {slot} é inválida: {issue}.")
            continue
        index = recommendation.get("selected_option")
        if type(index) is not int or not 0 <= index < len(options):
            failures.append(f"A recomendação do turno {slot} não aponta para uma opção válida.")
            continue
        option = options[index]
        if not isinstance(option, dict):
            failures.append(f"A recomendação do turno {slot} não aponta para uma opção válida.")
            continue
        if not has_verified_target_date(option, target_day):
            failures.append(
                f"A recomendação do turno {slot} não tem prova verificada da data no mesmo dia e mês."
            )
            continue
        expected_issue = _expected_recommendation_issue(option, target_text)
        if target_text in EXPECTED_TEST_RECOMMENDATIONS and expected_issue is None:
            expected_recommendation_found = True
        slot_number = int(slot) if isinstance(slot, int) else slot
        valid_recommendation_slots.append(slot_number)
        recommended_stories[slot_number] = _recommendation_identity(recommendation, option)
        recommended_options[slot_number] = option
    if set(valid_recommendation_slots) != {1, 2}:
        failures.append("Cada turno tem de apontar para uma recomendação com data verificada.")
    expected = EXPECTED_TEST_RECOMMENDATIONS.get(target_text)
    if expected and not expected_recommendation_found:
        failures.append(f"Nenhum turno recomenda {expected['description']} com data de fonte "
                        f"{expected['source_date']}.")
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
            "recommended_slots": sorted(valid_recommendation_slots),
            "expected_test_recommendation": EXPECTED_TEST_RECOMMENDATIONS.get(target_text),
            "archive_coverage": {"verified_sources": verified_sources,
                                 "externally_triaged": externally_triaged,
                                 "occupied_sources_reused": occupied_sources_reused,
                                 "isolated_triage_accepted": isolated_triage_accepted,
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
    isolated_triage_accepted = (
        isinstance(state, dict) and state.get("isolated_triage_accepted") is True
        and isinstance(selection, dict) and selection.get("complete") is True
        and type(selection.get("verified_sources")) is int
        and selection["verified_sources"] >= MIN_VERIFIED_ARCHIVE_SOURCES
        and type(selection.get("externally_triaged")) is int
        and selection["externally_triaged"] >= MIN_EXTERNALLY_TRIAGED_ARCHIVE_SOURCES
    )
    if state_status in {"", "pending", "in_progress", "recovery_pending", "incomplete",
                        "waiting", "paused", "manual_pending", "attention_required"} or (
            state_status == "ready" and (
                (isinstance(state, dict) and state.get("archive_scan_complete") is False
                 and not isolated_triage_accepted)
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
