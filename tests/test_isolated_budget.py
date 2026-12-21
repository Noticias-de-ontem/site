import json

from scripts.run_isolated_editorial_test import _seed_shared_budget


def test_isolated_budget_accounts_for_production_and_prior_tests(tmp_path):
    source, sandbox = tmp_path / "source", tmp_path / "sandbox"
    for root in (source, sandbox):
        (root / "editorial_runs").mkdir(parents=True)
    original = source / "editorial_runs" / "provider_budget.json"
    working = sandbox / "editorial_runs" / "provider_budget.json"
    original.write_text(json.dumps({"budget_day": "2026-12-21", "requests": 10}), encoding="utf-8")
    _seed_shared_budget(source, sandbox)
    working.write_text(json.dumps({"budget_day": "2026-12-21", "requests": 15}), encoding="utf-8")
    original.write_text(json.dumps({"budget_day": "2026-12-21", "requests": 13}), encoding="utf-8")
    _seed_shared_budget(source, sandbox)
    assert json.loads(working.read_text(encoding="utf-8"))["requests"] == 18
    assert json.loads(original.read_text(encoding="utf-8"))["requests"] == 13
