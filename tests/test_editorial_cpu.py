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
