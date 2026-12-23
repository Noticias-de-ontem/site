"""Bounded CPU-only benchmark for the optional editorial fallback.

This script is intended for a manually dispatched GitHub Actions run.  It
starts the same pinned llama.cpp server used by production fallback routing,
submits a small synthetic triage batch, and optionally submits one compact
source-analysis record or one independent audit record.  It never calls a
remote editorial provider.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path

# Direct script execution places only ``scripts/`` on ``sys.path``.
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import editorial_cpu


def _configured_profile() -> str:
    candidates = [ROOT / "perfil_editorial_pt.txt"]
    module_root = Path(editorial_cpu.__file__).resolve().parent
    if module_root not in candidates:
        candidates.append(module_root / "perfil_editorial_pt.txt")
    for path in candidates:
        if path.exists():
            return path.read_text(encoding="utf-8").strip()
    raise FileNotFoundError("perfil_editorial_pt.txt não encontrado")


def _records(count: int) -> list[dict[str, object]]:
    """Build neutral source-shaped rows without referring to a real event."""
    return [
        {
            "idx": index,
            "published": "2024-01-15",
            "headline": f"Instituição nacional anuncia medida pública {index + 1}",
            "lead": "A decisão altera um serviço utilizado por muitas pessoas e foi comunicada por fonte oficial.",
            "source": "Arquivo histórico com título, data e contexto editorial verificáveis.",
            "type_hint": "notícia factual",
            "source_excerpt": "O anúncio descreve a medida, o seu alcance e os efeitos previstos.",
            "selection_lane": "arquivo diário",
            "local_editorial_score": 0.5,
            "semantic_match": 0.5,
        }
        for index in range(count)
    ]


def _triage_prompt(target_date: str, count: int) -> str:
    rows = _records(count)
    instructions = (
        f"Target edition date: {target_date}.\n"
        f"{_configured_profile()}\n"
        "Avalia cada registo para uma edição histórica em português. Usa a data "
        "original da notícia, considera consequências públicas documentadas e "
        "mantém os registos ambíguos disponíveis. Devolve apenas JSON."
    )
    return instructions + "\n" + json.dumps(rows, ensure_ascii=False, separators=(",", ":"))


def _analysis_prompt(target_date: str) -> str:
    row = {
        "idx": 0,
        "publication_year": 2024,
        "years_before_edition": 3,
        "headline": "Instituição nacional anuncia medida pública",
        "excerpt": "A decisão altera um serviço utilizado por muitas pessoas e foi comunicada por fonte oficial.",
        "source": "Arquivo histórico com título, data e contexto editorial verificáveis.",
        "topics": ["sociedade"],
        "names": [],
        "institutions": ["Instituição nacional"],
    }
    instructions = (
        f"Target edition date: {target_date}.\n"
        f"{_configured_profile()}\n"
        "Analisa a evidência da fonte para uma edição histórica em português. "
        "Devolve apenas o esquema JSON pedido pelo programa e não inventes factos."
    )
    return instructions + "\n" + json.dumps([row], ensure_ascii=False, separators=(",", ":"))


def _audit_prompt(target_date: str) -> str:
    """Build one neutral, source-grounded record for the audit stage.

    The row mirrors the evidence contract used by the independent editorial
    audit.  It deliberately describes a generic public decision so the smoke
    test verifies the response shape without rewarding a real event.
    """
    row = {
        "idx": 0,
        "source": "Arquivo histórico com título, data e contexto editorial verificáveis.",
        "excerpt": "A fonte oficial documenta uma decisão pública com alcance nacional.",
        "fact": "A decisão pública foi documentada pela fonte indicada.",
        "publication_year": 2024,
        "years_before_edition": 3,
        "risk": "",
        "domain": "sociedade",
        "story_phase": "outcome",
        "collective_impact_score": 72,
        "factual_surprise_score": 55,
        "nostalgia_score": 20,
    }
    instructions = (
        f"Target edition date: {target_date}.\n"
        f"{_configured_profile()}\n"
        "Audita esta evidência de forma independente para uma edição histórica "
        "em português. Compara exclusivamente a fonte com o facto proposto, "
        "devolve o esquema JSON pedido pelo programa e não inventes informação."
    )
    return instructions + "\n" + json.dumps([row], ensure_ascii=False, separators=(",", ":"))


def _historical_prompt(target_date: str) -> str:
    """Exercise a bounded comparison of synthetic published records."""
    facts = [
        ("Observatório conclui mapa celeste", "A equipa concluiu a primeira versão do mapa celeste."),
        ("Museu abre nova galeria", "O museu abriu uma galeria dedicada ao património industrial."),
        ("Universidade inaugura laboratório", "A universidade inaugurou um laboratório de materiais."),
        ("Porto recebe navio de investigação", "Um navio de investigação chegou ao porto para uma campanha."),
        ("Biblioteca disponibiliza coleção digital", "A biblioteca disponibilizou uma coleção digital de manuscritos."),
        ("Arquivo recupera fotografias antigas", "O arquivo recuperou uma coleção de fotografias do século passado."),
        ("Município termina restauro do mercado", "O município concluiu o restauro do mercado municipal."),
        ("Centro publica levantamento geológico", "O centro publicou um levantamento geológico regional."),
    ]

    def evidence(pair, index):
        return {"headline": pair[0], "summary": pair[1], "source_date": "2020-01-15",
                "headline_kind": "source", "story_phase": "outcome", "history_idx": index}

    row = {
        "idx": 0,
        "finalists": [{"candidate_idx": i, "record": evidence(pair, i)}
                      for i, pair in enumerate(facts[:2])],
        "published_history": [evidence(pair, i + 20) for i, pair in enumerate([facts[0], *facts[2:], facts[3]])],
    }
    second = dict(row, idx=1, published_history=list(reversed(row["published_history"])))
    return f"Target edition date: {target_date}.\n" + json.dumps([row, second], ensure_ascii=False, separators=(",", ":"))


def _shadow_prompt(target_date: str) -> str:
    records = [{"slot": slot, "idx": idx, "headline": f"Instituição {slot}-{idx} anuncia decisão pública",
                "fact": "A decisão documentada altera um serviço utilizado por várias pessoas.",
                "source_excerpt": "A instituição confirmou a medida e explicou o seu alcance.",
                "year": str(2000 + idx), "story_phase": "outcome"}
               for slot in (1, 2) for idx in range(5)]
    return (f"Target edition date: {target_date}. Compare the documented consequences for Portuguese readers. "
            "Return JSON only in this schema: original format.\n"
            + json.dumps(records, ensure_ascii=False, separators=(",", ":")))


def _validate_shadow(raw: str) -> dict[str, object]:
    rows = json.loads(raw).get("recommendations")
    if not isinstance(rows, list) or [row.get("slot") for row in rows] != [1, 2]:
        raise ValueError("shadow comparison did not cover both slots")
    for row in rows:
        if (type(row.get("selected_option")) is not int or not 0 <= row["selected_option"] < 5
                or not isinstance(row.get("reason"), str) or len(row["reason"].strip()) < 20
                or not isinstance(row.get("fact"), str) or len(row["fact"].strip()) < 12):
            raise ValueError("invalid shadow recommendation")
    return {"slots": len(rows), "selected_options": [row["selected_option"] for row in rows]}


def _metadata_prompt(target_date: str) -> str:
    row = {"idx": 0, "field": "relevance", "source": "Instituição anuncia medida pública",
           "excerpt": "A decisão altera um serviço utilizado por várias pessoas.",
           "fact": "A instituição confirmou a medida e explicou o seu alcance.", "score": 75}
    return (f"Target edition date: {target_date}. Rewrite the specified editorial rationale in concise "
            "Portuguese using Latin script. Use only the source and documented fact. Return idx and reason.\n"
            + json.dumps([row], ensure_ascii=False, separators=(",", ":")))


def _validate_metadata(raw: str) -> dict[str, object]:
    from editorial_copy_rules import has_editorial_metadata_artifact
    rows = json.loads(raw).get("items")
    if (not isinstance(rows, list) or len(rows) != 1 or rows[0].get("idx") != 0
            or not isinstance(rows[0].get("reason"), str) or len(rows[0]["reason"].strip()) < 12
            or has_editorial_metadata_artifact(rows[0]["reason"])):
        raise ValueError("invalid metadata rationale")
    return {"valid": True}


def _validate_historical(raw: str) -> dict[str, object]:
    data = json.loads(raw)
    rows = data.get("items") if isinstance(data, dict) else None
    if not isinstance(rows, list) or len(rows) != 2:
        raise ValueError("historical comparison did not return both groups")
    for row in rows:
        comparisons = row.get("comparisons")
        if not isinstance(comparisons, list) or [item.get("candidate_idx") for item in comparisons] != [0, 1]:
            raise ValueError("historical comparison did not cover both finalists")
        if 20 not in comparisons[0]["matches"] or comparisons[1]["matches"]:
            raise ValueError(f"historical comparison did not distinguish the synthetic facts: {comparisons!r}")
    return {"groups": len(rows), "candidates_per_group": 2}


def _validate_triage(raw: str, count: int) -> dict[str, object]:
    data = json.loads(raw)
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list) or len(items) != count:
        raise ValueError(f"triage returned {len(items) if isinstance(items, list) else 'invalid'} items")
    if any(not isinstance(item, dict) or type(item.get("score")) is not int
           or not 1 <= item["score"] <= 5 for item in items):
        raise ValueError("triage returned an invalid score")
    return {"items": len(items), "scores": [item["score"] for item in items]}


def _validate_analysis(raw: str) -> dict[str, object]:
    data = json.loads(raw)
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list) or len(items) != 1:
        raise ValueError("analysis did not return one complete item")
    if type(items[0].get("idx")) is not int:
        raise ValueError("analysis item has no valid index")
    return {"items": len(items), "eligible": items[0].get("eligible")}


def _validate_audit(raw: str) -> dict[str, object]:
    """Validate the expanded independent-audit result, not just its JSON shape."""
    data = json.loads(raw)
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list) or len(items) != 1:
        raise ValueError("audit did not return one complete item")
    item = items[0]
    required = {"idx", "verdict", "source_match", "current_relevance",
                "independent_interest", "reason"}
    if not isinstance(item, dict) or not required.issubset(item):
        raise ValueError("audit item is missing required fields")
    if type(item["idx"]) is not int or item["idx"] != 0:
        raise ValueError("audit item has no valid index")
    if item["verdict"] not in {"accept", "reject", "uncertain"}:
        raise ValueError("audit item has an invalid verdict")
    if type(item["source_match"]) is not bool or type(item["current_relevance"]) is not bool:
        raise ValueError("audit boolean fields are invalid")
    if type(item["independent_interest"]) is not int or not 0 <= item["independent_interest"] <= 100:
        raise ValueError("audit interest is invalid")
    if not isinstance(item["reason"], str) or not item["reason"].strip():
        raise ValueError("audit reason is empty")
    return {
        "items": len(items),
        "verdict": item["verdict"],
        "source_match": item["source_match"],
        "current_relevance": item["current_relevance"],
        "independent_interest": item["independent_interest"],
    }


def _write_report(path: Path, report: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target-date", default="2027-01-15")
    parser.add_argument("--records", type=int, default=8)
    parser.add_argument("--analysis", action="store_true")
    parser.add_argument("--audit", action="store_true",
                        help="Measure one independent source-audit record")
    parser.add_argument("--historical", action="store_true",
                        help="Measure a bounded historical comparison")
    parser.add_argument("--shadow", action="store_true", help="Measure comparison of both slots")
    parser.add_argument("--metadata", action="store_true", help="Measure selected-rationale repair")
    parser.add_argument("--timeout-seconds", type=int, default=900)
    parser.add_argument("--report", type=Path,
                        default=Path(os.environ.get("RUNNER_TEMP", ".")) / "editorial-cpu-smoke.json")
    parser.add_argument("--dry-run", action="store_true", help="Validate prompt construction without starting llama.cpp")
    args = parser.parse_args(argv)
    if not 1 <= args.records <= 24:
        parser.error("--records must be between 1 and 24")
    try:
        if date.fromisoformat(args.target_date).isoformat() != args.target_date:
            raise ValueError
    except ValueError:
        parser.error("--target-date must use YYYY-MM-DD")

    triage_prompt = _triage_prompt(args.target_date, args.records)
    analysis_prompt = _analysis_prompt(args.target_date) if args.analysis else None
    audit_prompt = _audit_prompt(args.target_date) if args.audit else None
    historical_prompt = _historical_prompt(args.target_date) if args.historical else None
    shadow_prompt = _shadow_prompt(args.target_date) if args.shadow else None
    metadata_prompt = _metadata_prompt(args.target_date) if args.metadata else None
    if args.dry_run:
        editorial_cpu.prompt_item_count(triage_prompt)
        if analysis_prompt:
            editorial_cpu.prompt_item_count(analysis_prompt)
        if audit_prompt:
            editorial_cpu.prompt_item_count(audit_prompt)
        if historical_prompt:
            editorial_cpu.compact_historical_prompt(historical_prompt)
        if shadow_prompt:
            editorial_cpu.compact_shadow_prompt(shadow_prompt)
        if metadata_prompt:
            editorial_cpu.prompt_item_count(metadata_prompt)
        _write_report(args.report, {
            "status": "dry_run",
            "target_date": args.target_date,
            "records": args.records,
            "analysis_requested": bool(args.analysis),
            "audit_requested": bool(args.audit),
            "historical_requested": bool(args.historical),
            "shadow_requested": bool(args.shadow),
            "created_at": datetime.now(timezone.utc).isoformat(),
        })
        return 0

    editorial_cpu.MAX_SECONDS = args.timeout_seconds
    started = time.monotonic()
    report: dict[str, object] = {
        "status": "running",
        "target_date": args.target_date,
        "records": args.records,
        "analysis_requested": bool(args.analysis),
        "audit_requested": bool(args.audit),
        "historical_requested": bool(args.historical),
        "shadow_requested": bool(args.shadow),
        "model": editorial_cpu.MODEL,
        "prompt_version": editorial_cpu.CPU_EDITORIAL_PROMPT_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        triage_started = time.monotonic()
        triage_result = editorial_cpu.ask(triage_prompt, stage="triage")
        report["triage"] = {
            "elapsed_seconds": round(time.monotonic() - triage_started, 3),
            **_validate_triage(triage_result, args.records),
        }
        if analysis_prompt:
            analysis_started = time.monotonic()
            analysis_result = editorial_cpu.ask(analysis_prompt, stage="analysis")
            report["analysis"] = {
                "elapsed_seconds": round(time.monotonic() - analysis_started, 3),
                **_validate_analysis(analysis_result),
            }
        if audit_prompt:
            audit_started = time.monotonic()
            audit_result = editorial_cpu.ask(audit_prompt, stage="audit")
            report["audit"] = {
                "elapsed_seconds": round(time.monotonic() - audit_started, 3),
                **_validate_audit(audit_result),
            }
        if historical_prompt:
            history_started = time.monotonic()
            history_result = editorial_cpu.ask(historical_prompt, stage="historical_dedup")
            report["historical"] = {
                "elapsed_seconds": round(time.monotonic() - history_started, 3),
                **_validate_historical(history_result),
            }
        if shadow_prompt:
            shadow_started = time.monotonic()
            shadow_result = editorial_cpu.ask(shadow_prompt, stage="shadow_comparison")
            report["shadow"] = {"elapsed_seconds": round(time.monotonic() - shadow_started, 3),
                                **_validate_shadow(shadow_result)}
        if metadata_prompt:
            metadata_started = time.monotonic()
            metadata_result = editorial_cpu.ask(metadata_prompt, stage="audit_metadata_repair")
            report["metadata"] = {"elapsed_seconds": round(time.monotonic() - metadata_started, 3),
                                  **_validate_metadata(metadata_result)}
        report["status"] = "ok"
        return_code = 0
    except Exception as exc:  # noqa: BLE001 - report the bounded smoke failure
        report["status"] = "failure"
        report["error"] = f"{type(exc).__name__}: {exc}"
        return_code = 1
    finally:
        report["elapsed_seconds"] = round(time.monotonic() - started, 3)
        _write_report(args.report, report)
        editorial_cpu.stop()
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    return return_code


if __name__ == "__main__":
    sys.exit(main())
