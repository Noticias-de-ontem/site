import urllib.error

import pytest

from scripts import smoke_editorial_models as smoke
from scripts.smoke_editorial_models import valid_triage


def test_smoke_checks_score_and_required_fields():
    assert valid_triage('{"items":[{"idx":0,"score":4,"reason":"Impacto coletivo"}]}')
    assert valid_triage('```json\n{"items":[{"idx":0,"score":4,"reason":"Impacto"}]}\n```')
    assert valid_triage('[{"idx":0,"score":4,"reason":"Impacto"}]')
    assert not valid_triage('[{"idx":0,"score":6,"reason":"Impacto"}]')
    assert not valid_triage('{"items":[{"idx":0,"score":6,"reason":"Impacto"}]}')
    assert not valid_triage('{"items":[{"idx":0,"score":4}]}')
    assert not valid_triage("invalid")


def test_smoke_retries_temporary_failures_once(monkeypatch):
    calls = []
    monkeypatch.setattr(smoke.time, "sleep", lambda seconds: None)

    def call():
        calls.append(1)
        if len(calls) == 1:
            raise urllib.error.HTTPError("https://example.org", 503, "temporary", {}, None)
        return "ok"

    assert smoke.probe_with_retry(call) == "ok"
    assert len(calls) == 2


@pytest.mark.parametrize("status", [401, 403, 429])
def test_smoke_does_not_retry_credentials_or_quota(monkeypatch, status):
    monkeypatch.setattr(smoke.time, "sleep", lambda seconds: pytest.fail("unexpected retry"))

    def call():
        raise smoke.ProviderFailure("rate_limit" if status == 429 else "credentials", status=status)

    with pytest.raises(smoke.ProviderFailure):
        smoke.probe_with_retry(call)
