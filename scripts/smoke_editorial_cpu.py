"""Bounded CPU-only benchmark for the optional editorial fallback.

This script is intended for a manually dispatched GitHub Actions run.  It
starts the same pinned llama.cpp server used by production fallback routing,
submits a small synthetic triage batch, and optionally submits one compact
source-analysis record.  It never calls a remote editorial provider.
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
    return (ROOT / "perfil_editorial_pt.txt").read_text(encoding="utf-8").strip()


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


def _write_report(path: Path, report: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target-date", default="2027-01-15")
    parser.add_argument("--records", type=int, default=8)
    parser.add_argument("--analysis", action="store_true")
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
    if args.dry_run:
        editorial_cpu.prompt_item_count(triage_prompt)
        if analysis_prompt:
            editorial_cpu.prompt_item_count(analysis_prompt)
        _write_report(args.report, {
            "status": "dry_run",
            "target_date": args.target_date,
            "records": args.records,
            "analysis_requested": bool(args.analysis),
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
