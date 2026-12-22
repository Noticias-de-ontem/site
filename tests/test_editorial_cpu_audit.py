import json
from unittest.mock import Mock, patch

import pytest

import editorial_cpu as cpu


@pytest.mark.parametrize("stage", ["audit", "audit_single", "audit_reconsider", "audit_reconsider_single"])
def test_cpu_audit_preserves_evidence_and_expands_strict_decisions(stage):
    records = [{
        "idx": 0, "source": "Título da fonte", "excerpt": "A fonte descreve uma decisão.",
        "fact": "Foi tomada uma decisão.", "publication_year": 2018, "years_before_edition": 9,
        "risk": "", "domain": "jornal", "story_phase": "outcome",
        "_analysis_model": "other", "previous_review": {"verdict": "uncertain", "reason": "Verificar o alcance.",
                                                     "_model": "private-model"},
    }]
    response = Mock()
    response.json.return_value = {"choices": [{"message": {"content": json.dumps({"items": [
        {"i": 0, "v": "accept", "s": True, "c": True, "a": 83, "r": "A decisão teve impacto documentado."}
    ]})}}]}
    prompt = "Target edition date: 2027-03-12. Long redundant instructions.\n" + json.dumps(records)
    with patch.object(cpu, "endpoint", return_value="http://127.0.0.1:1234"), \
            patch.object(cpu, "seconds_remaining", return_value=None), \
            patch("requests.post", return_value=response) as post:
        result = json.loads(cpu.ask(prompt, stage=stage))
    payload = post.call_args.kwargs["json"]
    sent = payload["messages"][0]["content"]
    assert "2027-03-12" in sent and "Long redundant instructions" not in sent
    assert "private-model" not in sent and "_analysis_model" not in sent
    assert json.loads(sent.rsplit("\n", 1)[-1])[0]["excerpt"] == records[0]["excerpt"]
    assert payload["max_tokens"] == 256
    fields = payload["response_format"]["json_schema"]["schema"]["properties"]["items"]["items"]["properties"]
    assert set(fields) == {"i", "v", "s", "c", "a", "r"}
    assert result["items"] == [{"idx": 0, "verdict": "accept", "source_match": True,
                                "current_relevance": True, "independent_interest": 83,
                                "reason": "A decisão teve impacto documentado."}]
    assert cpu.max_items(stage) == 1


@pytest.mark.parametrize("row", [
    {"i": 0, "v": "accept", "s": True, "c": True, "a": True, "r": "Razão."},
    {"i": 0, "v": "accept", "s": True, "c": True, "a": 101, "r": "Razão."},
    {"i": 0, "v": "accept", "s": True, "c": True, "a": 80, "r": ""},
    {"i": 0, "v": "accept", "s": True, "a": 80, "r": "Razão."},
])
def test_cpu_audit_rejects_incomplete_or_invalid_decisions(row):
    with pytest.raises(cpu.CPUInvalidResponse):
        cpu._expand_audit_response(json.dumps({"items": [row]}), 1)


def test_cpu_audit_rejects_duplicate_indices():
    row = {"i": 0, "v": "reject", "s": False, "c": False, "a": 20, "r": "Sem suporte."}
    with pytest.raises(cpu.CPUInvalidResponse):
        cpu._expand_audit_response(json.dumps({"items": [row, row]}), 2)


@pytest.mark.parametrize(("configured", "expected"), [("14400", 14390), ("99999", 16790),
                                                       ("invalid", 7190), ("0", 0)])
def test_cpu_window_respects_generator_budget(monkeypatch, configured, expected):
    monkeypatch.setenv("EDITORIAL_RUN_SECONDS", configured)
    monkeypatch.setattr(cpu, "_started", 100)
    monkeypatch.setattr(cpu.time, "monotonic", lambda: 110)
    assert cpu.seconds_remaining() == expected
