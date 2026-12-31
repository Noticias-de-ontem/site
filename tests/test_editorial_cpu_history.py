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
        {"g": 0, "c": [{"id": "C0", "m": ["H0"]}, {"id": "C1", "m": []}]},
    ]})}}]}
    prompt = "Long instructions.\n" + json.dumps([_record()])
    with patch.object(cpu, "endpoint", return_value="http://127.0.0.1:1234"), \
            patch.object(cpu, "HISTORICAL_CPU_HISTORY_BATCH_SIZE", 24), \
            patch.object(cpu, "HISTORICAL_CPU_MAX_SPLIT_DEPTH", 0), \
            patch.object(cpu, "seconds_remaining", return_value=None), \
            patch("requests.post", return_value=response) as post:
        result = json.loads(cpu.ask(prompt, stage="historical_dedup"))
    payload = post.call_args.kwargs["json"]
    sent = payload["messages"][0]["content"]
    wire = json.loads(sent.rsplit("\n", 1)[-1])
    assert len(wire[0]["finalists"]) == len(wire[0]["published"]) == 2
    assert wire[0]["published"][0]["s"] == "Primeiro facto."
    assert "source_url" not in sent and "Long instructions." not in sent
    assert payload["max_tokens"] == 384
    first, second = result["items"][0]["comparisons"]
    assert first["matches"] == [15] and first["same_event"] and first["same_central_information"]
    assert second["matches"] == [] and not second["same_central_information"]


@pytest.mark.parametrize("matches", [["H2"], ["H0", "H0"], [True], [-1]])
def test_cpu_history_rejects_invalid_indices(matches):
    rows = [{"g": 0, "c": [{"id": "C0", "m": matches}]}]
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
        {"g": 1, "c": [{"id": "C0", "m": ["H0"]}, {"id": "C1", "m": []}]},
        {"g": 0, "c": [{"id": "C0", "m": []}, {"id": "C1", "m": ["H1"]}]},
    ]}), metadata)["items"]
    assert result[0]["comparisons"][1]["matches"] == [27]
    assert result[1]["comparisons"][0]["matches"] == [88]
    with pytest.raises(cpu.CPUInvalidResponse):
        cpu._expand_historical_response('{"items":[{"i":0,"c":[{"i":0,"m":[]}]}]}', metadata)


def test_cpu_history_supports_four_finalists_in_one_complete_group():
    group = _record()
    group["finalists"] = [
        {"candidate_idx": index, "record": {
            "headline": f"Finalista {index}", "summary": f"Facto {index}",
            "source_date": "2020-03-12", "headline_kind": "source", "story_phase": "outcome",
        }}
        for index in range(4)
    ]
    compact, metadata = cpu.compact_historical_prompt("Instructions.\n" + json.dumps([group]))
    wire = json.loads(compact.rsplit("\n", 1)[-1])
    assert [row["id"] for row in wire[0]["finalists"]] == ["C0", "C1", "C2", "C3"]
    schema = cpu._compact_historical_schema(metadata)
    assert schema["properties"]["items"]["items"]["properties"]["c"]["maxItems"] == 4
    assert "C3" in schema["properties"]["items"]["items"]["properties"]["c"]["items"][
        "properties"]["id"]["enum"]
    result = cpu._expand_historical_response(json.dumps({"items": [{
        "g": 0,
        "c": [{"id": f"C{index}", "m": ["H0"] if index == 3 else []} for index in range(4)],
    }]}), metadata)
    assert result["items"][0]["comparisons"][3]["matches"] == [15]


def test_cpu_history_compares_every_history_record_in_compact_chunks():
    group = _record()
    group["published_history"] = [
        {"headline": f"Registo histórico {index}", "summary": f"Facto antigo {index}",
         "source_date": "2020-03-12", "headline_kind": "source", "story_phase": "outcome",
         "history_idx": 100 + index}
        for index in range(17)
    ]
    group["idx"] = 0
    prompt = "Instructions.\n" + json.dumps([group], ensure_ascii=False)
    calls = []
    json_module = json

    def post(url, timeout, json):
        wire = json_module.loads(json["messages"][0]["content"].rsplit("\n", 1)[-1])
        calls.append(len(wire[0]["published"]))
        chunk_number = len(calls)
        matches = {1: ["H1"], 3: ["H0"]}.get(chunk_number, [])
        body = {"items": [{"g": 0, "c": [
            {"id": "C0", "m": matches if chunk_number in {1, 3} else []},
            {"id": "C1", "m": ["H0"] if chunk_number == 2 else []},
        ]}]}
        response = Mock()
        response.json.return_value = {"choices": [{"message": {"content": json_module.dumps(body)}}]}
        return response

    with patch.object(cpu, "endpoint", return_value="http://127.0.0.1:1234"), \
            patch.object(cpu, "HISTORICAL_CPU_HISTORY_BATCH_SIZE", 4), \
            patch.object(cpu, "seconds_remaining", return_value=None), \
            patch("requests.post", side_effect=post):
        result = json.loads(cpu.ask(prompt, stage="historical_dedup"))

    comparisons = result["items"][0]["comparisons"]
    assert calls == [4, 4, 4, 4, 1]
    assert comparisons[0]["matches"] == [101, 108]
    assert comparisons[1]["matches"] == [104]
    assert all(row["same_event"] and row["same_central_information"] for row in comparisons)


def test_cpu_history_retries_an_invalid_history_chunk_once_and_merges_halves():
    group = _record()
    group["finalists"] = group["finalists"][:1]
    group["published_history"] = [
        {"headline": f"Registo histórico {index}", "summary": f"Facto antigo {index}",
         "source_date": "2020-03-12", "headline_kind": "source", "story_phase": "outcome",
         "history_idx": 200 + index}
        for index in range(8)
    ]
    prompt = "Instructions.\n" + json.dumps([group], ensure_ascii=False)
    calls = []
    json_module = json

    def post(url, timeout, json):
        wire = json_module.loads(json["messages"][0]["content"].rsplit("\n", 1)[-1])
        published = wire[0]["published"]
        calls.append([row["h"] for row in published])
        response = Mock()
        if len(published) > 4:
            content = "{}"
        else:
            match = "H1" if published[0]["h"].endswith("0") else "H2"
            content = json_module.dumps({"items": [{"g": 0, "c": [{"id": "C0", "m": [match]}]}]})
        response.json.return_value = {"choices": [{"message": {"content": content}}]}
        return response

    with patch.object(cpu, "endpoint", return_value="http://127.0.0.1:1234"), \
            patch.object(cpu, "HISTORICAL_CPU_HISTORY_BATCH_SIZE", 24), \
            patch.object(cpu, "HISTORICAL_CPU_MAX_SPLIT_DEPTH", 1), \
            patch.object(cpu, "seconds_remaining", return_value=None), \
            patch("requests.post", side_effect=post):
        result = json.loads(cpu.ask(prompt, stage="historical_dedup"))

    assert [len(group) for group in calls] == [8, 4, 4]
    assert result["items"][0]["comparisons"][0]["matches"] == [201, 206]


def test_cpu_history_failure_log_identifies_bounded_split(capsys):
    group = _record()
    group["finalists"] = group["finalists"][:1]
    group["published_history"] = [
        {"headline": f"Registo histórico {index}", "summary": f"Facto antigo {index}",
         "source_date": "2020-03-12", "headline_kind": "source", "story_phase": "outcome",
         "history_idx": 300 + index}
        for index in range(8)
    ]
    prompt = "Instructions.\n" + json.dumps([group], ensure_ascii=False)
    json_module = json

    def post(url, timeout, json):
        wire = json_module.loads(json["messages"][0]["content"].rsplit("\n", 1)[-1])
        published_count = len(wire[0]["published"])
        response = Mock()
        if published_count >= 2:
            response.json.return_value = {"choices": [{"message": {"content": "{}"}}]}
        else:
            response.json.return_value = {"choices": [{"message": {"content": json_module.dumps({
                "items": [{"g": 0, "c": [{"id": "C0", "m": []}]}]
            })}}]}
        return response

    with patch.object(cpu, "endpoint", return_value="http://127.0.0.1:1234"), \
            patch.object(cpu, "HISTORICAL_CPU_HISTORY_BATCH_SIZE", 24), \
            patch.object(cpu, "HISTORICAL_CPU_MAX_SPLIT_DEPTH", 1), \
            patch.object(cpu, "seconds_remaining", return_value=None), \
            patch("requests.post", side_effect=post):
        with pytest.raises(cpu.CPUInvalidResponse):
            cpu.ask(prompt, stage="historical_dedup", request_tag="historical_dedup-042-n1")

    lines = [line for line in capsys.readouterr().out.splitlines()
             if "Verificação de repetição histórica" in line]
    assert len(lines) == 1
    assert "pedido=historical_dedup-042-n1" in lines[0]
    assert "grupo=1/1" in lines[0]
    assert "bloco inicial 8 registos" in lines[0]
    assert "divisão limitada tentada" in lines[0]
    assert "caminho=" not in lines[0]


def test_cpu_history_keeps_complete_sibling_groups_when_one_group_is_unresolved():
    failed = _record()
    failed["finalists"] = failed["finalists"][:1]
    failed["published_history"] = [
        {"headline": f"Falha {index}", "summary": f"Facto falhado {index}",
         "source_date": "2020-03-12", "headline_kind": "source", "story_phase": "outcome",
         "history_idx": 400 + index}
        for index in range(8)
    ]
    successful = _record()
    successful["idx"] = 1
    successful["finalists"] = successful["finalists"][:1]
    successful["finalists"][0]["record"]["headline"] = "Grupo confirmado"
    successful["published_history"] = [
        {"headline": f"Confirmado {index}", "summary": f"Facto confirmado {index}",
         "source_date": "2020-03-12", "headline_kind": "source", "story_phase": "outcome",
         "history_idx": 500 + index}
        for index in range(8)
    ]
    prompt = "Instructions.\n" + json.dumps([failed, successful], ensure_ascii=False)
    calls = []
    json_module = json

    def post(url, timeout, json):
        wire = json_module.loads(json["messages"][0]["content"].rsplit("\n", 1)[-1])
        published = wire[0]["published"]
        headline = wire[0]["finalists"][0]["h"]
        calls.append((headline, len(published), timeout))
        response = Mock()
        if headline == "Primeiro título":
            response.json.return_value = {"choices": [{"message": {"content": "{}"}}]}
        else:
            response.json.return_value = {"choices": [{"message": {"content": json_module.dumps({
                "items": [{"g": 0, "c": [{"id": "C0", "m": []}]}]
            })}}]}
        return response

    with patch.object(cpu, "endpoint", return_value="http://127.0.0.1:1234"), \
            patch.object(cpu, "HISTORICAL_CPU_HISTORY_BATCH_SIZE", 24), \
            patch.object(cpu, "HISTORICAL_CPU_MAX_SPLIT_DEPTH", 1), \
            patch.object(cpu, "seconds_remaining", return_value=None), \
            patch("requests.post", side_effect=post):
        result = json.loads(cpu.ask(prompt, stage="historical_dedup"))

    assert [item["idx"] for item in result["items"]] == [1]
    assert [(headline, size) for headline, size, _timeout in calls] == [
        ("Primeiro título", 8), ("Primeiro título", 4), ("Primeiro título", 4),
        ("Grupo confirmado", 8),
    ]


def test_cpu_history_discards_earlier_chunk_when_a_later_chunk_fails():
    partial = _record()
    partial["finalists"] = partial["finalists"][:1]
    partial["finalists"][0]["record"]["headline"] = "Grupo parcial"
    partial["published_history"] = [
        {"headline": f"Parcial {index}", "summary": f"Facto parcial {index}",
         "source_date": "2020-03-12", "headline_kind": "source", "story_phase": "outcome",
         "history_idx": 600 + index}
        for index in range(16)
    ]
    successful = _record()
    successful["idx"] = 1
    successful["finalists"] = successful["finalists"][:1]
    successful["finalists"][0]["record"]["headline"] = "Grupo completo"
    successful["published_history"] = [
        {"headline": f"Completo {index}", "summary": f"Facto completo {index}",
         "source_date": "2020-03-12", "headline_kind": "source", "story_phase": "outcome",
         "history_idx": 700 + index}
        for index in range(8)
    ]
    prompt = "Instructions.\n" + json.dumps([partial, successful], ensure_ascii=False)
    calls = []
    json_module = json

    def post(url, timeout, json):
        wire = json_module.loads(json["messages"][0]["content"].rsplit("\n", 1)[-1])
        published = wire[0]["published"]
        headline = wire[0]["finalists"][0]["h"]
        calls.append((headline, published[0]["h"]))
        response = Mock()
        if headline == "Grupo parcial" and published[0]["h"] == "Parcial 8":
            response.json.return_value = {"choices": [{"message": {"content": "{}"}}]}
        else:
            response.json.return_value = {"choices": [{"message": {"content": json_module.dumps({
                "items": [{"g": 0, "c": [{"id": "C0", "m": []}]}]
            })}}]}
        return response

    with patch.object(cpu, "endpoint", return_value="http://127.0.0.1:1234"), \
            patch.object(cpu, "HISTORICAL_CPU_HISTORY_BATCH_SIZE", 4), \
            patch.object(cpu, "HISTORICAL_CPU_MAX_SPLIT_DEPTH", 0), \
            patch.object(cpu, "seconds_remaining", return_value=None), \
            patch("requests.post", side_effect=post):
        result = json.loads(cpu.ask(prompt, stage="historical_dedup"))

    assert [item["idx"] for item in result["items"]] == [1]
    assert calls == [
        ("Grupo parcial", "Parcial 0"),
        ("Grupo parcial", "Parcial 4"),
        ("Grupo parcial", "Parcial 8"),
        ("Grupo completo", "Completo 0"),
        ("Grupo completo", "Completo 4"),
    ]


def test_cpu_history_timeout_is_bounded_and_configurable(monkeypatch):
    monkeypatch.setattr(cpu, "HISTORICAL_CPU_REQUEST_TIMEOUT_SECONDS", 300)
    assert cpu._historical_cpu_request_timeout() == 300
    monkeypatch.setenv("EDITORIAL_CPU_HISTORICAL_TIMEOUT_SECONDS", "42")
    assert cpu._historical_cpu_request_timeout() == 42
    monkeypatch.setenv("EDITORIAL_CPU_HISTORICAL_TIMEOUT_SECONDS", "999")
    assert cpu._historical_cpu_request_timeout() == 300
    monkeypatch.setenv("EDITORIAL_CPU_HISTORICAL_TIMEOUT_SECONDS", "invalid")
    assert cpu._historical_cpu_request_timeout() == 300
