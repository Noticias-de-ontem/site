import json
from unittest.mock import Mock, patch

import pytest

import editorial_cpu as cpu


def _record():
    def evidence(title, summary, **extra):
        return dict(headline=title, summary=summary, source_date="2020-03-12",
                    headline_kind="source", story_phase="outcome", source_url="https://example.invalid/", **extra)
    return {
        "idx": 0,
        "finalists": [{"candidate_idx": 0, "record": evidence("Primeiro título", "Primeiro facto.")},
                      {"candidate_idx": 1, "record": evidence("Segundo título", "Segundo facto.")}],
        "published_history": [evidence("Primeira fonte", "Primeiro facto.", history_idx=15),
                              evidence("Outra fonte", "Outro facto.", history_idx=27)],
        "history_indices": [15, 27], "candidate_indices": [0, 1],
    }


def test_cpu_history_preserves_evidence_and_maps_all_matches():
    response = Mock()
    response.json.return_value = {"choices": [{"message": {"content": json.dumps({"items": [
        {"i": 0, "c": [{"i": 0, "m": [0]}, {"i": 1, "m": []}]},
    ]})}}]}
    prompt = "Long instructions.\n" + json.dumps([_record()])
    with patch.object(cpu, "endpoint", return_value="http://127.0.0.1:1234"), \
            patch.object(cpu, "seconds_remaining", return_value=None), \
            patch("requests.post", return_value=response) as post:
        result = json.loads(cpu.ask(prompt, stage="historical_dedup"))
    payload = post.call_args.kwargs["json"]
    sent = payload["messages"][0]["content"]
    wire = json.loads(sent.rsplit("\n", 1)[-1])
    assert len(wire[0]["c"]) == len(wire[0]["h"]) == 2
    assert wire[0]["h"][0]["s"] == "Primeiro facto."
    assert "source_url" not in sent and "Long instructions." not in sent
    assert payload["max_tokens"] == 384
    first, second = result["items"][0]["comparisons"]
    assert first["matches"] == [15] and first["same_event"] and first["same_central_information"]
    assert second["matches"] == [] and not second["same_central_information"]


@pytest.mark.parametrize("matches", [[2], [0, 0], [True], [-1]])
def test_cpu_history_rejects_invalid_indices(matches):
    rows = [{"i": 0, "c": [{"i": 0, "m": matches}]}]
    with pytest.raises(cpu.CPUInvalidResponse):
        cpu._expand_historical_response(json.dumps({"items": rows}), [([15, 27], 1)])


def test_cpu_history_rejects_missing_candidate():
    with pytest.raises(cpu.CPUInvalidResponse):
        cpu._expand_historical_response('{"items":[]}', [([15], 1)])


def test_cpu_history_batches_groups_without_mixing_indices():
    first = _record()
    second = _record()
    second["published_history"][0]["history_idx"] = 88
    prompt = "Instructions.\n" + json.dumps([first, second])
    compact, metadata = cpu.compact_historical_prompt(prompt)
    assert len(json.loads(compact.rsplit("\n", 1)[-1])) == 2
    result = cpu._expand_historical_response(json.dumps({"items": [
        {"i": 1, "c": [{"i": 0, "m": [0]}, {"i": 1, "m": []}]},
        {"i": 0, "c": [{"i": 0, "m": []}, {"i": 1, "m": [1]}]},
    ]}), metadata)["items"]
    assert result[0]["comparisons"][1]["matches"] == [27]
    assert result[1]["comparisons"][0]["matches"] == [88]
    with pytest.raises(cpu.CPUInvalidResponse):
        cpu._expand_historical_response('{"items":[{"i":0,"c":[{"i":0,"m":[]}]}]}', metadata)
