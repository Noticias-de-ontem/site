import json
import os
from collections import Counter
from types import SimpleNamespace
import nvidia_client as nv
import tempfile
import unittest
from contextlib import chdir, redirect_stdout
from datetime import date
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from editorial_steps import _queue_missing_batches, decisions, unique_rows


class StubPool:
    models = ["local-test"]

    def __init__(self):
        self.batches = []

    def chat_json(self, prompt, timeout):
        data = json.loads(prompt.splitlines()[-1])
        self.batches.append([row["name"] for row in data])
        results = [{"idx": row["idx"], "score": 4} for row in data]
        if len(self.batches) == 1:
            results.pop()
            results.append({"idx": 0, "score": 1})
        return json.dumps({"items": results})


class EditorialStepsTests(unittest.TestCase):
    def test_isolated_deep_cpu_batch_timeout_defers_group_without_splitting(self):
        from editorial_runtime import ProviderFailure

        class Runtime:
            def __init__(self):
                self.calls = []
                self.state = {"events": []}

            def cache_counts(self, *args):
                pass

            def request(self, stage, prompt, pool, **kwargs):
                rows = json.loads(prompt.splitlines()[-1])
                self.calls.append(len(rows))
                self.state["events"].append({"stage": stage, "model": "cpu:test", "result": "record_timeout"})
                raise ProviderFailure("record_timeout")

        runner, unresolved, timed_out, failures = Runtime(), [], [], []
        records = [{"name": "first"}, {"name": "second"}]
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp), \
             patch.dict(os.environ, EDITORIAL_RUNTIME_ENABLED="1"), \
             patch("editorial_runtime.get_runtime", return_value=runner):
            rows = decisions(StubPool(), "analysis_relevance", date(2027, 3, 12), "pt", "test",
                             records, lambda row: row.get("relevant") is True, 2,
                             allow_unresolved=True, unresolved_indices=unresolved,
                             timed_out_indices=timed_out, record_failure_indices=failures)

        self.assertEqual(runner.calls, [2])
        self.assertEqual(rows, [])
        self.assertEqual(unresolved, [0, 1])
        self.assertEqual(timed_out, [0, 1])
        self.assertEqual(failures, [0, 1])

    def test_cooling_records_keep_remote_fallback_without_splitting_healthy_batches(self):
        batches = _queue_missing_batches(list(range(8)), 4, {1: 1, 6: 1})
        self.assertEqual(batches, [[0, 2, 3, 4], [5, 7], [1, 6]])

    def test_retry_progress_logs_suppress_unchanged_batches(self):
        class NoProgressPool:
            models = ["local-test"]

            def chat_json(self, prompt, timeout):
                return '{"items": []}'

        output = StringIO()
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp), redirect_stdout(output):
            rows = decisions(NoProgressPool(), "historical_dedup", date(2026, 12, 20), "pt", "test",
                             [{"name": "first"}, {"name": "second"}],
                             lambda row: row.get("score") == 4, 2, allow_unresolved=True)

        self.assertEqual(rows, [])
        retry_lines = [line for line in output.getvalue().splitlines() if "A retomar (tentativa" in line]
        self.assertEqual(len(retry_lines), 3)
        self.assertIn("0/2", retry_lines[0])
        self.assertIn("0/2", retry_lines[1])
        self.assertIn("tentativa 1", retry_lines[0])
        self.assertIn("tentativa 2", retry_lines[1])
        self.assertIn("tentativa 3", retry_lines[2])

    def test_headline_triage_defers_source_evidence_to_the_next_stage(self):
        from editorial_steps import triage

        captured = {}

        def fake_decisions(pool, stage, day, lang, instruction, records, valid, size, *, log_progress=True):
            captured.update(instruction=instruction, records=records, log_progress=log_progress)
            return [{"idx": 0, "score": 4, "priority_score": 86,
                     "reason": "Impacto coletivo"}]

        article = {"title": "Decisão anunciada", "source_published_at": "2020-01-01",
                   "summary": "Decisão confirmada para toda a população. " * 30}
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp), \
             patch("editorial_steps.decisions", side_effect=fake_decisions):
            selected, _ = triage(StubPool(), [article], "pt", date(2026, 1, 1), "perfil",
                                 already_prepared=True, headline_only=True,
                                 evidence_fn=lambda row: row["summary"])
        self.assertEqual(len(selected), 1)
        self.assertNotIn("source_excerpt", captured["records"][0])
        self.assertNotIn("toda a população", captured["instruction"])
        self.assertIn("source evidence will be assessed in the", captured["instruction"])
        self.assertFalse(captured["log_progress"])

        with tempfile.TemporaryDirectory() as tmp, chdir(tmp), \
             patch("editorial_steps.decisions", side_effect=fake_decisions):
            triage(StubPool(), [article], "pt", date(2026, 1, 1), "perfil",
                   already_prepared=True, headline_only=True, log_progress=True)
        self.assertTrue(captured["log_progress"])

    def test_invalid_cpu_record_does_not_reject_or_block_other_sources(self):
        from editorial_runtime import ProviderFailure

        class Runtime:
            state = {"events": []}

            def cache_counts(self, *args):
                pass

            def request(self, stage, prompt, pool, **kwargs):
                row = json.loads(prompt.splitlines()[-1])[0]
                if row["name"] == "invalid":
                    raise ProviderFailure("record_invalid")
                self.state["events"].append({"model": "cpu:test"})
                return '{"items":[{"idx":0,"score":4}]}'

        runner, unresolved, skipped, failures = Runtime(), [], [], []
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp), \
             patch.dict(os.environ, EDITORIAL_RUNTIME_ENABLED="1"), \
             patch("editorial_runtime.get_runtime", return_value=runner):
            rows = decisions(StubPool(), "analysis", date(2026, 12, 20), "pt", "test",
                             [{"name": "invalid"}, {"name": "valid"}], lambda row: row.get("score") == 4,
                             1, allow_unresolved=True, unresolved_indices=unresolved,
                             timed_out_indices=skipped, record_failure_indices=failures,
                             defer_provider_failure=True)
        self.assertEqual([row["idx"] for row in rows], [1])
        self.assertEqual(unresolved, [0])
        self.assertEqual(skipped, [0])
        self.assertEqual(failures, [0])
        self.assertEqual(runner.state["deferred_provider_failure"]["kind"], "record_invalid")
        self.assertTrue(runner.state["deferred_provider_failure"]["source_local"])

    def test_cpu_analysis_timeout_defers_only_that_source(self):
        from editorial_runtime import ProviderFailure

        class Runtime:
            def __init__(self):
                self.state = {"events": []}
                self.calls = []

            def cache_counts(self, *args):
                pass

            def request(self, stage, prompt, pool, **kwargs):
                row = json.loads(prompt.splitlines()[-1])[0]
                self.calls.append(row["name"])
                if row["name"] == "slow" and "cpu" not in kwargs.get("exclude_providers", ()):
                    raise ProviderFailure("record_timeout")
                self.state["events"].append({"model": "gemini:test" if kwargs.get("exclude_providers") else "cpu:test"})
                return '{"items":[{"idx":0,"score":4}]}'

        runner, unresolved, timed_out = Runtime(), [], []
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp), \
             patch.dict(os.environ, EDITORIAL_RUNTIME_ENABLED="1"), \
             patch("editorial_runtime.get_runtime", return_value=runner):
            rows = decisions(StubPool(), "analysis", date(2026, 12, 20), "pt", "test",
                             [{"name": name} for name in ("slow", "fast", "other")],
                             lambda row: row.get("score") == 4, 1, allow_unresolved=True,
                             unresolved_indices=unresolved, timed_out_indices=timed_out,
                             defer_provider_failure=True)
            recovered = decisions(StubPool(), "analysis", date(2026, 12, 20), "pt", "test",
                                  [{"name": name} for name in ("slow", "fast", "other")],
                                  lambda row: row.get("score") == 4, 1, allow_unresolved=True,
                                  defer_provider_failure=True)
        self.assertEqual(runner.calls, ["slow", "fast", "other", "slow"])
        self.assertEqual([row["idx"] for row in rows], [1, 2])
        self.assertEqual([row["idx"] for row in recovered], [0, 1, 2])
        self.assertEqual(unresolved, [0])
        self.assertEqual(timed_out, [0])

    def test_cpu_timeout_splits_only_the_unresolved_batch_and_keeps_cache_progress(self):
        from editorial_runtime import ProviderFailure

        class Runtime:
            def __init__(self):
                self.state = {"events": []}
                self.calls = []

            def cache_counts(self, *args):
                pass

            def request(self, stage, prompt, pool, **kwargs):
                rows = json.loads(prompt.splitlines()[-1])
                self.calls.append(len(rows))
                if len(self.calls) == 2:
                    self.state["events"].append({"stage": stage, "model": "cpu:test",
                                                 "result": "record_timeout"})
                    raise ProviderFailure("record_timeout")
                self.state["events"].append({"stage": stage, "model": "cpu:test", "result": "ok"})
                return json.dumps({"items": [{"idx": row["idx"], "score": 4} for row in rows]})

        runner = Runtime()
        records = [{"name": str(i)} for i in range(8)]
        cached_files = 0
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp), \
             patch.dict(os.environ, EDITORIAL_RUNTIME_ENABLED="1"), \
             patch("editorial_runtime.get_runtime", return_value=runner):
            rows = decisions(StubPool(), "triage", date(2026, 12, 16), "pt", "test",
                             records, lambda row: row.get("score") == 4, 4)
            cached_files = len(list(Path("temp_pregen/editorial_batches").rglob("*.json")))

        self.assertEqual(runner.calls, [4, 4, 2, 2])
        self.assertEqual([row["idx"] for row in rows], list(range(8)))
        self.assertEqual(cached_files, 8)

    def test_cpu_timeout_in_multiple_sibling_batches_keeps_the_next_split_size(self):
        """Two failed siblings must produce one smaller recovery wave.

        A mutable split size used to switch to single rows when the second
        sibling timed out.  That made a large discovery wave spend the next
        attempt on unnecessarily expensive individual requests.
        """
        from editorial_runtime import ProviderFailure

        class Runtime:
            def __init__(self):
                self.sizes = []
                self.state = {"events": []}

            def cache_counts(self, *args):
                pass

            def request(self, stage, prompt, pool, **kwargs):
                rows = json.loads(prompt.splitlines()[-1])
                self.sizes.append(len(rows))
                if len(rows) == 4:
                    self.state["events"].append({"stage": stage, "model": "cpu:test",
                                                 "result": "record_timeout"})
                    raise ProviderFailure("record_timeout")
                self.state["events"].append({"stage": stage, "model": "cpu:test", "result": "ok"})
                return json.dumps({"items": [{"idx": row["idx"], "score": 4} for row in rows]})

        runner = Runtime()
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp), \
             patch.dict(os.environ, EDITORIAL_RUNTIME_ENABLED="1"), \
             patch("editorial_runtime.get_runtime", return_value=runner):
            rows = decisions(StubPool(), "triage", date(2026, 12, 16), "pt", "test",
                             [{"name": str(i)} for i in range(8)],
                             lambda row: row.get("score") == 4, 4)

        self.assertEqual(runner.sizes, [4, 2, 2, 4, 2, 2])
        self.assertEqual([row["idx"] for row in rows], list(range(8)))

    def test_cpu_recovery_reaches_singletons_after_initial_oversized_rejection(self):
        """A failed branch is split through every bounded CPU recovery level."""
        from editorial_runtime import ProviderFailure

        class Runtime:
            def __init__(self):
                self.sizes = []
                self.names = []
                self.state = {"events": []}

            def cache_counts(self, *args):
                pass

            def request(self, stage, prompt, pool, **kwargs):
                rows = json.loads(prompt.splitlines()[-1])
                names = [int(row["name"]) for row in rows]
                self.sizes.append(len(rows))
                # The first branch is deliberately slow at every batch size.
                # Its sibling records remain successful and are never queued
                # again after validation.
                branch = 0 in names
                if len(rows) == 24:
                    raise ProviderFailure("split_required")
                self.names.extend(names)
                if branch and len(rows) > 1:
                    self.state["events"].append({"stage": stage, "model": "cpu:test",
                                                 "result": "record_timeout"})
                    raise ProviderFailure("record_timeout")
                self.state["events"].append({"stage": stage, "model": "cpu:test", "result": "ok"})
                return json.dumps({"items": [{"idx": row["idx"], "score": 4} for row in rows]})

        runner = Runtime()
        records = [{"name": str(i)} for i in range(24)]
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp), \
             patch.dict(os.environ, EDITORIAL_RUNTIME_ENABLED="1"), \
             patch("editorial_runtime.get_runtime", return_value=runner):
            rows = decisions(StubPool(), "triage", date(2026, 12, 16), "pt", "test",
                             records, lambda row: row.get("score") == 4, 24)

        self.assertEqual(runner.sizes, [24, 8, 4, 2, 1, 1, 2, 4, 8, 8])
        self.assertEqual([row["idx"] for row in rows], list(range(24)))
        self.assertLessEqual(max(Counter(runner.names).values()), 4)

    def test_cpu_audit_splits_into_individual_rows(self):
        from editorial_runtime import ProviderFailure

        class Runtime:
            def __init__(self):
                self.sizes = []
                self.state = {"events": []}

            def cache_counts(self, *args):
                pass

            def request(self, stage, prompt, pool, **kwargs):
                rows = json.loads(prompt.splitlines()[-1])
                self.sizes.append(len(rows))
                if len(rows) > 1:
                    raise ProviderFailure("split_required")
                self.state["events"].append({"model": "cpu:test"})
                return json.dumps({"items": [{"idx": row["idx"], "score": 4} for row in rows]})

        runner = Runtime()
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp), \
             patch.dict(os.environ, EDITORIAL_RUNTIME_ENABLED="1"), \
             patch("editorial_runtime.get_runtime", return_value=runner):
            rows = decisions(StubPool(), "audit", date(2026, 12, 16), "pt", "test",
                             [{"name": str(i)} for i in range(4)], lambda row: row.get("score") == 4, 4,
                             defer_provider_failure=True)
        self.assertEqual(len(rows), 4)
        self.assertEqual(runner.sizes, [4, 1, 1, 1, 1])

    def test_isolated_cpu_audit_accepts_two_independent_rows(self):
        from editorial_cpu import max_items

        self.assertEqual(max_items("audit"), 1)
        with patch.dict(os.environ, EDITORIAL_ISOLATED_ROUTING="1"):
            self.assertEqual(max_items("audit"), 2)

    def test_cpu_historical_oversize_group_opens_stage_circuit_without_splitting(self):
        from editorial_runtime import ProviderFailure

        class Runtime:
            def __init__(self):
                self.sizes = []
                self.state = {"events": []}

            def cache_counts(self, *args):
                pass

            def request(self, stage, prompt, pool, **kwargs):
                rows = json.loads(prompt.splitlines()[-1])
                self.sizes.append(len(rows))
                if len(rows) > 1:
                    raise ProviderFailure("split_required")
                self.state["events"].append({"model": "cpu:test"})
                return json.dumps({"items": [{"idx": row["idx"], "score": 4} for row in rows]})

        runner, unresolved, failures = Runtime(), [], []
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp), \
             patch.dict(os.environ, EDITORIAL_RUNTIME_ENABLED="1",
                        EDITORIAL_ISOLATED_HISTORICAL_DEDUP_BROAD="1"), \
             patch("editorial_runtime.get_runtime", return_value=runner):
            rows = decisions(StubPool(), "historical_dedup", date(2026, 12, 16), "pt", "test",
                             [{"name": str(i)} for i in range(2)], lambda row: row.get("score") == 4, 2,
                             allow_unresolved=True, unresolved_indices=unresolved,
                             record_failure_indices=failures)
        self.assertEqual(rows, [])
        self.assertEqual(runner.sizes, [2])
        self.assertEqual(unresolved, [0, 1])
        self.assertEqual(failures, [0, 1])

    def test_isolated_historical_record_failure_keeps_processing_sibling_groups(self):
        from editorial_runtime import ProviderFailure

        class Runtime:
            def __init__(self):
                self.calls = []
                self.state = {"events": []}

            def cache_counts(self, *args):
                pass

            def request(self, stage, prompt, pool, **kwargs):
                row = json.loads(prompt.splitlines()[-1])[0]
                self.calls.append(row["name"])
                if row["name"] == "invalid":
                    raise ProviderFailure("record_invalid")
                self.state["events"].append({"stage": stage, "model": "cpu:test"})
                return '{"items":[{"idx":0,"score":4}]}'

        runner, unresolved, failures = Runtime(), [], []
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp), \
             patch.dict(os.environ, EDITORIAL_RUNTIME_ENABLED="1",
                        EDITORIAL_ISOLATED_HISTORICAL_DEDUP_BROAD="1"), \
             patch("editorial_runtime.get_runtime", return_value=runner):
            rows = decisions(StubPool(), "historical_dedup", date(2027, 3, 12), "pt", "test",
                             [{"name": "invalid"}, {"name": "valid"}],
                             lambda row: row.get("score") == 4, 1,
                             allow_unresolved=True, unresolved_indices=unresolved,
                             record_failure_indices=failures, defer_provider_failure=True)

        self.assertEqual(runner.calls, ["invalid", "valid"])
        self.assertEqual([row["idx"] for row in rows], [1])
        self.assertEqual(unresolved, [0])
        self.assertEqual(failures, [0])

    def test_bare_arrays_still_require_valid_unique_rows(self):
        rows = [{"idx": 0, "score": 4}, {"idx": 1, "score": 4},
                {"idx": 1, "score": 2}, {"idx": 2, "score": 0}, "invalid"]
        self.assertEqual(unique_rows(rows, range(3), lambda row: row["score"] == 4), {0: rows[0]})

    def test_chained_transport_error_is_deferred_as_provider_failure(self):
        from editorial_runtime import ProviderFailure

        class Runtime:
            state = {"events": []}

            def cache_counts(self, *args):
                pass

            def request(self, *args, **kwargs):
                try:
                    raise TimeoutError("transport timeout")
                except TimeoutError as exc:
                    raise ProviderFailure("temporary", 120) from exc

        runner, unresolved = Runtime(), []
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp), \
             patch.dict(os.environ, EDITORIAL_RUNTIME_ENABLED="1"), \
             patch("editorial_runtime.get_runtime", return_value=runner):
            rows = decisions(StubPool(), "analysis", date(2026, 12, 16), "pt", "test",
                             [{"name": "one"}], lambda row: True, 1, allow_unresolved=True,
                             unresolved_indices=unresolved, defer_provider_failure=True)
        self.assertEqual(rows, [])
        self.assertEqual(unresolved, [0])
        self.assertEqual(runner.state["deferred_provider_failure"]["kind"], "temporary")

    def test_draft_provider_failure_preserves_validated_rows(self):
        from editorial_runtime import ProviderFailure

        class Runtime:
            state = {"events": []}

            def cache_counts(self, *args):
                pass

            def request(self, stage, prompt, pool, **kwargs):
                if self.state["events"]:
                    raise ProviderFailure("temporary")
                self.state["events"].append({"model": "gemini:test"})
                return '{"items":[{"idx":0,"score":4}]}'

        unresolved = []
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp), \
             patch.dict(os.environ, EDITORIAL_RUNTIME_ENABLED="1"), \
             patch("editorial_runtime.get_runtime", return_value=Runtime()):
            rows = decisions(StubPool(), "draft", date(2026, 12, 16), "pt", "test",
                             [{"name": str(i)} for i in range(3)], lambda row: row.get("score") == 4,
                             1, allow_unresolved=True, unresolved_indices=unresolved,
                             defer_provider_failure=True)
        self.assertEqual([row["idx"] for row in rows], [0])
        self.assertEqual(unresolved, [1, 2])

    def test_truncated_runtime_responses_retry_only_in_smaller_groups(self):
        from editorial_runtime import ProviderFailure

        class Runtime:
            def __init__(self):
                self.sizes = []
                self.state = {"events": []}

            def cache_counts(self, *args):
                pass

            def request(self, stage, prompt, pool, **kwargs):
                rows = json.loads(prompt.splitlines()[-1])
                self.sizes.append(len(rows))
                if len(rows) > 2:
                    raise ProviderFailure("invalid_json")
                self.state["events"].append({"model": "test:model"})
                return json.dumps({"items": [{"idx": row["idx"], "score": 4} for row in rows]})

        runner = Runtime()
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp), \
             patch.dict(os.environ, EDITORIAL_RUNTIME_ENABLED="1"), \
             patch("editorial_runtime.get_runtime", return_value=runner):
            rows = decisions(StubPool(), "analysis", date(2026, 12, 16), "pt", "test",
                             [{"name": str(i)} for i in range(8)], lambda row: row.get("score") == 4, 8)
        self.assertEqual(len(rows), 8)
        self.assertEqual(runner.sizes, [8, 2, 2, 2, 2])

    def test_temporary_outage_stops_without_splitting_and_preserves_cause(self):
        from editorial_runtime import ProviderFailure

        class Runtime:
            calls = 0

            def cache_counts(self, *args):
                pass

            def request(self, stage, prompt, pool, **kwargs):
                self.calls += 1
                raise ProviderFailure("temporary", retry_at=90, status=503)

        runner = Runtime()
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp), \
             patch.dict(os.environ, EDITORIAL_RUNTIME_ENABLED="1"), \
             patch("editorial_runtime.get_runtime", return_value=runner):
            with self.assertRaises(RuntimeError) as error:
                decisions(StubPool(), "triage", date(2026, 12, 17), "pt", "test",
                          [{"name": str(i)} for i in range(8)], lambda row: True, 8)
        self.assertIsInstance(error.exception.__cause__, ProviderFailure)
        self.assertEqual(error.exception.__cause__.kind, "temporary")
        self.assertEqual(error.exception.__cause__.retry_at, 90)
        self.assertEqual(runner.calls, 1)

    def test_unrecovered_invalid_json_split_preserves_provider_failure(self):
        from editorial_runtime import ProviderFailure

        class Runtime:
            def cache_counts(self, *args):
                pass

            def request(self, stage, prompt, pool, **kwargs):
                raise ProviderFailure("invalid_json")

        with tempfile.TemporaryDirectory() as tmp, chdir(tmp), \
             patch.dict(os.environ, EDITORIAL_RUNTIME_ENABLED="1"), \
             patch("editorial_runtime.get_runtime", return_value=Runtime()):
            with self.assertRaises(RuntimeError) as error:
                decisions(StubPool(), "triage", date(2026, 12, 17), "pt", "test",
                          [{"name": str(i)} for i in range(8)], lambda row: True, 8)
        self.assertIsInstance(error.exception.__cause__, ProviderFailure)
        self.assertEqual(error.exception.__cause__.kind, "invalid_json")

    def test_alternate_provider_can_run_during_regular_nvidia_cooldown(self):
        reply = SimpleNamespace(status_code=200,
                                json=lambda: {"choices": [{"message": {"content": "{}"}}]})
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test", "EDITORIAL_AI_PROVIDER": "nvidia"}), \
             patch.object(nv, "_NVIDIA_RETRY_AT", 0), patch.object(nv, "_NVIDIA_INTERVAL", 60), \
             patch.object(nv, "_NVIDIA_LAST_REQUEST_STARTED", 495), \
             patch.object(nv, "_GEMINI_LAST_REQUEST_STARTED", 0), \
             patch.object(nv.requests, "post", return_value=reply) as nvidia, \
             patch.object(nv, "_gemini_chat_json", return_value="{}") as gemini, \
             patch("time.monotonic", return_value=500), patch("time.sleep") as sleep:
            self.assertEqual(nv.NvidiaKeyPool(["test"]).chat_json("one"), "{}")
            nvidia.assert_called_once()
            gemini.assert_not_called()
            sleep.assert_called_once_with(55)

    def test_rate_limit_defers_nvidia_while_gemini_is_available(self):
        replies = [
            SimpleNamespace(status_code=429, headers={"Retry-After":"120"},
                             json=lambda: {"error": {"message":"rate limit"}}),
            SimpleNamespace(status_code=200,
                             json=lambda: {"choices": [{"message": {"content": "{}"}}]}),
        ]
        clock = [500.0]
        def sleep(seconds):
            clock[0] += seconds
        with patch.dict(os.environ, {"GEMINI_API_KEY":"test", "EDITORIAL_AI_PROVIDER":"nvidia"}), \
             patch.object(nv, "_NVIDIA_RETRY_AT", 0), patch.object(nv,"_NVIDIA_INTERVAL",None), \
             patch.object(nv, "_NVIDIA_LAST_REQUEST_STARTED",0), \
             patch.object(nv.requests,"post",side_effect=lambda *args, **kwargs: replies.pop(0)) as nvidia, \
             patch.object(nv,"_gemini_chat_json",return_value="{}") as gemini, \
             patch("time.monotonic",side_effect=lambda: clock[0]), patch("time.sleep",side_effect=sleep) as sleeper:
            pool = nv.NvidiaKeyPool(["test"])
            self.assertEqual(pool.chat_json("one"), "{}")
            self.assertGreaterEqual(nv._NVIDIA_RETRY_AT,620)
            self.assertEqual(nvidia.call_count,2)
            gemini.assert_not_called()
            self.assertEqual(sleeper.call_count,2)
            self.assertGreaterEqual(max(call.args[0] for call in sleeper.call_args_list),120)

    def test_network_timeout_and_failed_fallback_do_not_rotate_all_models(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY":"test", "EDITORIAL_AI_PROVIDER":"nvidia"}), \
             patch.object(nv, "_NVIDIA_RETRY_AT", 0), patch.object(nv, "_NVIDIA_INTERVAL", None), \
             patch.object(nv, "_NVIDIA_LAST_REQUEST_STARTED", 0), \
             patch.object(nv.requests, "post", side_effect=nv.requests.exceptions.ReadTimeout()) as nvidia, \
             patch.object(nv, "_gemini_chat_json", side_effect=RuntimeError("unavailable")), \
             patch("time.monotonic", return_value=500), patch("time.sleep"):
            pool = nv.NvidiaKeyPool(["test"])
            with self.assertRaises(RuntimeError):
                pool.chat_json("one")
            self.assertEqual(nvidia.call_count, 1)
            self.assertEqual(pool.current_model_index, 0)
            self.assertGreater(nv._NVIDIA_RETRY_AT, 500)
            with self.assertRaises(nv.NvidiaModelError):
                pool.chat_json("two")
            self.assertEqual(nvidia.call_count, 1)

    def test_failed_alternative_during_normal_cooldown_can_wait_for_nvidia(self):
        reply = SimpleNamespace(status_code=200, json=lambda: {"choices": [{"message": {"content": "{}"}}]})
        with patch.dict(os.environ, {"GEMINI_API_KEY":"test", "EDITORIAL_AI_PROVIDER":"nvidia"}), \
             patch.object(nv, "_NVIDIA_RETRY_AT", 0), patch.object(nv, "_NVIDIA_INTERVAL", 60), \
             patch.object(nv, "_NVIDIA_LAST_REQUEST_STARTED", 495), \
             patch.object(nv, "_gemini_chat_json", side_effect=RuntimeError("unavailable")), \
             patch.object(nv.requests, "post", return_value=reply) as nvidia, \
             patch("time.monotonic", return_value=500), patch("time.sleep") as sleep:
            self.assertEqual(nv.NvidiaKeyPool(["test"]).chat_json("one"), "{}")
            nvidia.assert_called_once()
            sleep.assert_called_once()

    def test_triage_retries_use_compact_batches(self):
        class IncompletePool:
            models = ["test"]
            def __init__(self): self.sizes = []
            def chat_json(self, prompt, timeout):
                rows = json.loads(prompt.splitlines()[-1])
                self.sizes.append(len(rows))
                if len(self.sizes) == 1: return '{"items":[]}'
                return json.dumps({"items": [{"idx": r["idx"], "score": 4} for r in rows]})
        pool = IncompletePool()
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            result = decisions(pool, "triage", date(2026, 12, 15), "pt", "rank",
                               [{"name": str(i)} for i in range(24)], lambda r: r.get("score") == 4, 24)
        self.assertEqual(len(result), 24)
        self.assertEqual(pool.sizes, [24, 12, 12])

    def test_proofreading_accepts_numeric_string_index(self):
        class Pool:
            models = ["test"]
            def chat_json(self, prompt, timeout):
                return '{"items":[{"idx":"0","verdict":"keep"}]}'
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            rows = decisions(Pool(), "proofread", date(2026, 12, 15), "pt", "proofread",
                             [{"name": "A"}], lambda r: r.get("verdict") == "keep", 1)
        self.assertEqual(rows[0]["idx"], 0)

    def test_analysis_cache_ignores_changing_ranking_hints(self):
        class Pool:
            models = ["test"]

            def __init__(self):
                self.calls = 0

            def chat_json(self, prompt, timeout):
                self.calls += 1
                return '{"items":[{"idx":0,"score":4}]}'

        pool = Pool()
        record = {"headline": "A", "excerpt": "Source", "local_score": 50,
                  "selection_lane": "strong", "initial_score": 4, "from_triage": "first"}
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            args = (pool, "analysis", date(2026, 12, 16), "pt", "rank")
            decisions(*args, [record], lambda r: r.get("score") == 4, 1)
            changed = dict(record, local_score=75, selection_lane="coverage", initial_score=3, from_triage="other")
            rows = decisions(*args, [changed], lambda r: r.get("score") == 4, 1)
        self.assertEqual(len(rows), 1)
        self.assertEqual(pool.calls, 1)

    def test_triage_cache_reuses_stable_source_identity_across_metadata_and_order_changes(self):
        class Pool:
            models = ["test"]

            def __init__(self):
                self.calls = []

            def chat_json(self, prompt, timeout):
                rows = json.loads(prompt.splitlines()[-1])
                self.calls.append(rows)
                return json.dumps({"items": [
                    {"idx": row["idx"], "score": 4, "reason": row["headline"]}
                    for row in rows
                ]})

        pool = Pool()
        first = [
            {"headline": "A", "published": "2020-01-01", "source_excerpt": "old A",
             "lead": "old lead A", "_cache_identity": {"source_url": "https://example.test/a",
                                                            "title": "A", "published": "2020-01-01"}},
            {"headline": "B", "published": "2020-01-02", "source_excerpt": "old B",
             "lead": "old lead B", "_cache_identity": {"source_url": "https://example.test/b",
                                                            "title": "B", "published": "2020-01-02"}},
        ]
        second = [
            dict(first[1], source_excerpt="refreshed B", lead="new lead B", source="new source"),
            dict(first[0], source_excerpt="refreshed A", lead="new lead A", source="new source"),
        ]
        cache_stats = {}
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            first_rows = decisions(pool, "triage", date(2026, 12, 16), "pt", "rank",
                                   first, lambda row: row.get("score") == 4, 10)
            second_rows = decisions(pool, "triage", date(2026, 12, 16), "pt", "rank",
                                    second, lambda row: row.get("score") == 4, 10,
                                    cache_stats=cache_stats)

        self.assertEqual(len(pool.calls), 1)
        self.assertEqual([row["reason"] for row in first_rows], ["A", "B"])
        self.assertEqual([row["reason"] for row in second_rows], ["B", "A"])
        self.assertEqual(cache_stats, {"cache_hits": 2, "cache_misses": 0})
        self.assertTrue(all(not key.startswith("_cache_") for key in pool.calls[0][0]))

    def test_triage_cache_rejects_changed_identity_prompt_and_cpu_prompt_version(self):
        class Pool:
            models = ["test"]

            def __init__(self):
                self.calls = 0

            def chat_json(self, prompt, timeout):
                self.calls += 1
                rows = json.loads(prompt.splitlines()[-1])
                return json.dumps({"items": [{"idx": row["idx"], "score": 4, "reason": "ok"}
                                             for row in rows]})

        pool = Pool()
        record = {"headline": "A", "published": "2020-01-01", "source_excerpt": "evidence",
                  "_cache_identity": {"source_url": "https://example.test/a", "title": "A",
                                       "published": "2020-01-01"}}
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp), \
             patch.dict(os.environ, {"EDITORIAL_RUNTIME_ENABLED": "0", "EDITORIAL_PRODUCTION": "0"}), \
             patch("editorial_cpu.CPU_EDITORIAL_PROMPT_VERSION", "v1", create=True):
            decisions(pool, "triage", date(2026, 12, 16), "pt", "rank", [record],
                      lambda row: row.get("score") == 4, 10)
            decisions(pool, "triage", date(2026, 12, 16), "pt", "rank",
                      [dict(record, headline="A revised")], lambda row: row.get("score") == 4, 10)
            decisions(pool, "triage", date(2026, 12, 16), "pt", "rank",
                      [dict(record, published="2020-01-02")], lambda row: row.get("score") == 4, 10)
            decisions(pool, "triage", date(2026, 12, 16), "pt", "rank",
                      [dict(record, _cache_identity={"source_url": "https://example.test/other",
                                                     "title": "A", "published": "2020-01-01"})],
                      lambda row: row.get("score") == 4, 10)
            decisions(pool, "triage", date(2026, 12, 16), "pt", "changed rules", [record],
                      lambda row: row.get("score") == 4, 10)
            with patch("editorial_cpu.CPU_EDITORIAL_PROMPT_VERSION", "v2", create=True):
                decisions(pool, "triage", date(2026, 12, 16), "pt", "rank", [record],
                          lambda row: row.get("score") == 4, 10)

        self.assertEqual(pool.calls, 6)

    def test_triage_cache_falls_back_to_full_evidence_when_identity_is_incomplete(self):
        class Pool:
            models = ["test"]

            def __init__(self):
                self.calls = 0

            def chat_json(self, prompt, timeout):
                self.calls += 1
                rows = json.loads(prompt.splitlines()[-1])
                return json.dumps({"items": [{"idx": row["idx"], "score": 4, "reason": "ok"}
                                             for row in rows]})

        pool = Pool()
        first = {"headline": "A", "published": "2020-01-01", "source_excerpt": "old",
                 "_cache_identity": {"title": "A", "published": "2020-01-01"}}
        changed = dict(first, source_excerpt="different source evidence")
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            decisions(pool, "triage", date(2026, 12, 16), "pt", "rank", [first],
                      lambda row: row.get("score") == 4, 10)
            decisions(pool, "triage", date(2026, 12, 16), "pt", "rank", [changed],
                      lambda row: row.get("score") == 4, 10)

        self.assertEqual(pool.calls, 2)

    def test_production_rejects_a_non_production_triage_cache(self):
        class Pool:
            models = ["test"]

            def __init__(self):
                self.calls = 0

            def chat_json(self, prompt, timeout):
                self.calls += 1
                rows = json.loads(prompt.splitlines()[-1])
                return json.dumps({"items": [{"idx": row["idx"], "score": 4, "reason": "remote"}
                                             for row in rows]})

        class Runtime:
            def __init__(self):
                self.calls = 0
                self.state = {"events": []}

            def cache_counts(self, *args):
                pass

            def request(self, stage, prompt, pool, **kwargs):
                self.calls += 1
                rows = json.loads(prompt.splitlines()[-1])
                self.state["events"].append({"stage": stage, "model": "gemini:gemma-4-26b-a4b-it"})
                return json.dumps({"items": [{"idx": row["idx"], "score": 5, "reason": "production"}
                                             for row in rows]})

        pool, runner = Pool(), Runtime()
        record = {"headline": "A", "published": "2020-01-01", "source_excerpt": "evidence",
                  "_cache_identity": {"source_url": "https://example.test/a", "title": "A",
                                       "published": "2020-01-01"}}
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp), \
             patch.dict(os.environ, {"EDITORIAL_RUNTIME_ENABLED": "0", "EDITORIAL_PRODUCTION": "0"}), \
             patch("editorial_runtime.get_runtime", return_value=runner):
            decisions(pool, "triage", date(2026, 12, 16), "pt", "rank", [record],
                      lambda row: row.get("score") in {4, 5}, 10)
            with patch.dict(os.environ, {"EDITORIAL_PRODUCTION": "1"}):
                rows = decisions(pool, "triage", date(2026, 12, 16), "pt", "rank", [record],
                                 lambda row: row.get("score") in {4, 5}, 10)

        self.assertEqual(pool.calls, 1)
        self.assertEqual(runner.calls, 1)
        self.assertEqual(rows[0]["score"], 5)
        self.assertEqual(rows[0]["_model"], "gemini:gemma-4-26b-a4b-it")

    def test_analysis_cache_survives_batch_year_changes_and_migrates_old_rows(self):
        class Pool:
            models = ["test"]

            def __init__(self):
                self.calls = 0

            def chat_json(self, prompt, timeout):
                self.calls += 1
                return '{"items":[{"idx":0,"score":4}]}'

        pool = Pool()
        record = [{"headline": "A", "excerpt": "Source", "publication_year": 2020}]
        valid = lambda row: row.get("score") == 4
        def run(instruction):
            return decisions(pool, "analysis", date(2026, 12, 16), "pt", instruction, record, valid, 1)

        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            # Simulate the cache written before the batch-year normalization.
            with patch("editorial_steps._analysis_cache_instruction", side_effect=lambda text: text):
                run("Rules. Years represented in this analysis batch: 2020, 2021.\nFeedback.")
            self.assertEqual(len(run("Rules. Years represented in this analysis batch: 2020, 2021.\nFeedback.")), 1)
            self.assertEqual(len(run("Rules. Years represented in this analysis batch: 2020, 2022.\nFeedback.")), 1)
            self.assertEqual(pool.calls, 1)
            run("Different rules. Years represented in this analysis batch: 2020, 2022.\nFeedback.")
        self.assertEqual(pool.calls, 2)

    def test_duplicates_bad_ids_and_omissions_are_never_valid(self):
        rows = [{"idx": 0}, {"idx": 0}, {"idx": 2}, {"idx": True}, {"idx": 5}, {"idx": "1"}]
        self.assertEqual(unique_rows({"items": rows}, range(4), lambda r: True), {2: {"idx": 2}})

    def test_retry_only_unresolved_and_cache_only_for_same_edition(self):
        pool = StubPool()
        records = [{"name": x} for x in "ABC"]
        def run(day=11, prompt="rank"):
            return decisions(pool, "trial", date(2026, 12, day), "pt", prompt,
                             records, lambda r: r.get("score") in range(1,6), 12)
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            rows = run()
            self.assertEqual(pool.batches, [["A","B","C"], ["A","C"]])
            self.assertEqual([r["idx"] for r in rows], [0,1,2])
            records.reverse()
            self.assertEqual(rows, run())
            self.assertEqual(len(pool.batches), 2)
            run(12)
            run(12, "new rules")
            self.assertEqual(len(pool.batches), 4)

    def test_fully_cached_batch_exits_without_retry_log_or_provider_call(self):
        class Pool:
            models = ["test"]

            def __init__(self):
                self.calls = 0

            def chat_json(self, prompt, timeout):
                self.calls += 1
                return '{"items":[{"idx":0,"score":4,"reason":"ok"}]}'

        pool = Pool()
        record = [{"name": "cached"}]
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            args = (pool, "triage", date(2026, 12, 15), "pt", "rank", record,
                    lambda row: row.get("score") == 4, 1)
            decisions(*args)
            with patch("builtins.print") as output:
                rows = decisions(*args)

        self.assertEqual(rows[0]["score"], 4)
        self.assertEqual(pool.calls, 1)
        output.assert_not_called()

    def test_unresolved_items_block_completion(self):
        pool = StubPool()
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp), patch.object(pool, "chat_json", return_value='{"items":[]}'):
            with self.assertRaises(RuntimeError):
                decisions(pool, "trial", date(2026, 12, 11), "pt", "test",
                          [{"name": "a"}], lambda r: True, 10)

    def test_unresolved_item_can_be_recorded_without_becoming_a_rejection(self):
        pool = StubPool()
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp), \
             patch.object(pool, "chat_json", return_value='{"items":[]}'):
            rows = decisions(pool, "trial", date(2026, 12, 11), "pt", "test",
                             [{"name": "a"}], lambda r: True, 10, allow_unresolved=True)
            self.assertEqual(rows, [])
            marker = next(Path("temp_pregen/editorial_batches").rglob("unresolved.json"))
            self.assertEqual(json.loads(marker.read_text(encoding="utf-8"))[0]["record"], {"name": "a"})
