import hashlib
from unittest.mock import patch

import pytest

import editorial_cpu as cpu


def test_cpu_fallback_requires_explicit_hosted_runner(monkeypatch, tmp_path):
    monkeypatch.setenv("EDITORIAL_CPU_FALLBACK", "1")
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "github-hosted")
    monkeypatch.setenv("EDITORIAL_REPOSITORY_VISIBILITY", "public")
    monkeypatch.setenv("GITHUB_ACTIONS", "false")
    monkeypatch.setattr(cpu.sys, "platform", "linux")
    assert not cpu.enabled()
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert cpu.enabled()
    monkeypatch.setenv("EDITORIAL_REPOSITORY_VISIBILITY", "private")
    assert not cpu.enabled()
    monkeypatch.setenv("EDITORIAL_CPU_FALLBACK", "0")
    assert not cpu.enabled()


def test_download_checks_digest_before_using_file(tmp_path):
    data = b"model data"
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def raise_for_status(self): pass
        def iter_content(self, size): return [data]
    destination = tmp_path / "model.gguf"
    with patch("requests.get", return_value=Response()):
        with pytest.raises(cpu.CPUUnavailable):
            cpu.download("https://example.test/model", destination, "wrong")
        assert not destination.exists()
        cpu.download("https://example.test/model", destination, hashlib.sha256(data).hexdigest())
    assert destination.read_bytes() == data


def test_cpu_schema_matches_editorial_validators():
    historical = cpu.response_schema("historical_dedup", 1)
    historical_row = historical["properties"]["items"]["items"]
    comparison = historical_row["properties"]["comparisons"]["items"]
    assert cpu.max_items("historical_dedup") == 1
    assert cpu.output_tokens("historical_dedup") == 2048
    assert historical_row["properties"]["comparisons"]["maxItems"] == 10
    assert comparison["properties"]["matches"]["maxItems"] == 24
    selection = cpu.response_schema("global_selection", 14)["properties"]["selected"]
    assert selection["minItems"] == selection["maxItems"] == 10
    assert selection["items"]["maximum"] == 13
    coverage = cpu.response_schema("global_coverage", 4, 8)["properties"]["items"]["items"]
    choices = coverage["properties"]["matches"]["anyOf"]
    assert choices[0]["maxItems"] == 0
    assert choices[1]["minItems"] == choices[1]["maxItems"] == 3
    assert choices[1]["items"]["maximum"] == 7
    proofread = cpu.response_schema("proofread", 1)["properties"]["items"]["items"]["anyOf"]
    assert "title" not in proofread[0]["properties"] and "title" in proofread[1]["properties"]
    assert cpu.output_tokens("global_selection") == 256
    analysis = cpu.response_schema("analysis", 2)["properties"]["items"]
    assert analysis["minItems"] == analysis["maxItems"] == 2
    rejected, accepted = analysis["items"]["anyOf"]
    assert rejected["properties"]["eligible"]["enum"] == [False]
    fields = accepted["properties"]
    assert fields["idx"]["maximum"] == 1
    assert fields["eligible"]["type"] == "boolean"
    assert fields["audience_interest_score"]["maximum"] == 100
    assert "justification" in fields["relevance"]["properties"]
    assert fields["fact"]["maxLength"] == 260
    audit = cpu.response_schema("audit_single", 1)["properties"]["items"]["items"]
    assert audit["properties"]["verdict"]["enum"] == ["accept", "reject", "uncertain"]
    assert audit["properties"]["source_match"]["type"] == "boolean"
    draft = cpu.response_schema("draft", 1)["properties"]["items"]["items"]["properties"]
    assert draft["title"]["maxLength"] == 70
    triage = cpu.response_schema("triage", 24)["properties"]["scores"]
    assert triage["minItems"] == triage["maxItems"] == 24
    assert triage["items"] == {"type": "integer", "minimum": 1, "maximum": 5}
    for stage in ("draft", "draft_repair", "proofread", "headline_audit",
                  "anniversary_audit", "anniversary_reconsider", "suggestions_context",
                  "conditional_audit", "translation_audit"):
        assert cpu.response_schema(stage, 1)["properties"]["items"]["minItems"] == 1
    assert "body" in cpu.response_schema("draft_article", 0)["properties"]
    assert "ai_suggestions" in cpu.response_schema("suggestions", 0)["properties"]
    assert cpu.response_schema("unknown", 1) is None
    assert cpu.response_schema("analysis", 0) is None


def test_cpu_timeout_stops_server_and_is_recoverable():
    import requests

    from editorial_runtime import EditorialRuntime, ProviderFailure

    with patch.object(cpu, "endpoint", return_value="http://127.0.0.1:1234"), \
            patch.object(cpu, "_started", 10**12), patch.object(cpu, "stop") as stop, \
            patch("requests.post", side_effect=requests.Timeout), pytest.raises(ProviderFailure) as failure:
        EditorialRuntime._send("cpu", cpu.MODEL, "prompt", None, stage="audit")
    assert failure.value.kind == "record_timeout"
    stop.assert_called_once()


def test_cpu_prompt_batch_limits():
    assert cpu.prompt_item_count('instructions\n[{"idx":0},{"idx":1}]') == 2
    assert cpu.prompt_item_count("instructions") == 0
    assert cpu.max_items("historical_dedup") == 1
    assert cpu.max_items("triage") == 24
    assert cpu.max_items("analysis") == 1
    assert cpu.max_items("audit") == cpu.max_items("audit_reconsider") == 2
    assert cpu.max_items("audit_single") == 1
    assert cpu.max_items("suggestions_context") == 3
    assert cpu.max_items("anniversary_audit") == 2
    assert cpu.output_tokens("triage") == 192
    assert cpu.output_tokens("historical_dedup") == 2048
    assert cpu.output_tokens("analysis") == 1024
    assert cpu.output_tokens("audit") == 768
    assert cpu.output_tokens("draft_article") == 3072


def test_cpu_triage_scores_every_source_in_order_without_generated_explanations():
    import json
    from unittest.mock import Mock

    response = Mock()
    response.json.return_value = {"choices": [{"message": {"content": '{"scores":[5,2,4]}'}}]}
    with patch.object(cpu, "endpoint", return_value="http://127.0.0.1:1234"), \
            patch.object(cpu, "seconds_remaining", return_value=None), \
            patch("requests.post", return_value=response):
        rows = json.loads(cpu.ask('Instructions\n[{"idx":0},{"idx":1},{"idx":2}]', stage="triage"))["items"]
    assert [(row["idx"], row["score"]) for row in rows] == [(0, 5), (1, 2), (2, 4)]
    assert all(row["reason"] for row in rows)


@pytest.mark.parametrize("scores", [[5], [5, 0, 4], [5, True, 4]])
def test_cpu_triage_rejects_incomplete_or_invalid_scores(scores):
    import json
    from unittest.mock import Mock

    response = Mock()
    response.json.return_value = {"choices": [{"message": {"content": json.dumps({"scores": scores})}}]}
    with patch.object(cpu, "endpoint", return_value="http://127.0.0.1:1234"), \
            patch.object(cpu, "seconds_remaining", return_value=None), \
            patch("requests.post", return_value=response), pytest.raises(cpu.CPUUnavailable):
        cpu.ask('Instructions\n[{"idx":0},{"idx":1},{"idx":2}]', stage="triage")


def test_cpu_suggestion_prompt_preserves_verified_original_indices():
    import json
    candidates = [{"index": i, "source_verified": i % 2 == 0} for i in range(24)]
    prompt = "Wikipedia candidates:\n" + json.dumps(candidates) + "\nOther data"
    compact = cpu.compact_suggestion_candidates(prompt)
    rows = json.loads(compact.splitlines()[1])
    assert [row["index"] for row in rows] == list(range(0, 24, 2))
    assert compact.endswith("Other data")


def test_cpu_draft_assigns_formatting_without_model_generation():
    import json
    from unittest.mock import Mock

    response = Mock()
    response.json.return_value = {"choices": [{"message": {"content": json.dumps({"items": [
        {"idx": 0, "title": "Título", "summary": "Facto", "overlay_description": "Descrição",
         "caption": "Legenda", "image_theme": "Tema", "rejected": False}]})}}]}
    with patch.object(cpu, "endpoint", return_value="http://127.0.0.1:1234"), \
            patch.object(cpu, "seconds_remaining", return_value=None), \
            patch("requests.post", return_value=response) as post:
        row = json.loads(cpu.ask('instructions\n[{"idx":0}]', stage="draft"))["items"][0]
    fields = post.call_args.kwargs["json"]["response_format"]["json_schema"]["schema"]["properties"]["items"]["items"]["properties"]
    assert "networks" not in fields and "caption" in fields
    assert row["layout_preference"] == "template_1" and row["networks"] == []
