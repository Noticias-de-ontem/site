from contextlib import chdir
from datetime import date
import json
from unittest.mock import patch

import pytest

import pregenerator as p


def test_context_batches_resume_without_repeating_completed_requests(tmp_path):
    history = [dict(pool_index=i, title=f"Notícia histórica {i}", context="Contexto histórico", source_url="https://example.org")
               for i in range(20)]
    current = [dict(current_index=i, title=f"Notícia atual {i}", summary="Contexto atual", url="https://example.org")
               for i in range(20)]

    class Runtime:
        calls = 0

        def request(self, stage, prompt, pool):
            self.calls += 1
            if self.calls == 2:
                raise RuntimeError("temporary")
            h = json.loads(prompt.split("\nBolsa histórica:\n")[1].split("\nNotícias atuais:\n")[0])
            c = json.loads(prompt.split("\nNotícias atuais:\n")[1])
            assert len(h) <= 16 and len(c) <= 16
            assert "source_url" not in h[0] and "url" not in c[0]
            return json.dumps({"matches": [{"pool_index": h[0]["pool_index"], "current_index": c[0]["current_index"]}]})

    runner = Runtime()
    with chdir(tmp_path), patch("editorial_runtime.get_runtime", return_value=runner):
        with pytest.raises(RuntimeError):
            p._contextual_match_batches(date(2026, 12, 16), "test", history, current)
        matches = p._contextual_match_batches(date(2026, 12, 16), "test", history, current)
    assert len(matches) == 2
    assert runner.calls == 3
