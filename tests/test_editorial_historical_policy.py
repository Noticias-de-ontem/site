from pathlib import Path

import editorial_cpu as cpu
from historical_relevance import relevance_prompt_rules


def test_completed_events_can_matter_without_ongoing_effects():
    pt = Path("perfil_editorial_pt.txt").read_text(encoding="utf-8")
    en = Path("perfil_editorial_en.txt").read_text(encoding="utf-8")
    assert "impacto coletivo documentado na época" in pt
    assert "Não exige efeitos ainda ativos ou desenvolvimentos posteriores" in pt
    assert "documented collective impact at the time" in en
    assert "Ongoing effects and later developments are unnecessary" in en
    assert "Exclui etapas meramente formais" in pt
    assert "Exclude purely formal steps" in en
    assert "even when its effects ended" in relevance_prompt_rules()


def test_cpu_contract_separates_historical_interest_and_source_support():
    assert "collective impact at the time" in cpu._compact_triage_instructions("Target edition date: 2029-01-02")
    assert cpu.CPU_EDITORIAL_PROMPT_VERSION >= 4
    assert cpu.CPU_AUDIT_PROMPT_VERSION >= 2


def test_editorial_profile_keeps_the_best_safe_fallback_per_slot():
    pt = Path("perfil_editorial_pt.txt").read_text(encoding="utf-8")
    en = Path("perfil_editorial_en.txt").read_text(encoding="utf-8")
    assert "recomenda a melhor disponível em cada slot" in pt
    assert "interesse moderado" in pt
    assert "always recommend the best available option for each slot" in en
    assert "keep their lower tier explicit" in en
