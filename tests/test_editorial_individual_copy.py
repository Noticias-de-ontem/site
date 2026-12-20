"""Regression checks for one-story editorial copy calls.

These tests deliberately inspect the call-site contract instead of invoking a
provider. They keep the property stable without spending an API quota.
"""

import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _function_calls(function_name, callee="decisions"):
    tree = ast.parse((ROOT / "pregenerator.py").read_text(encoding="utf-8"))
    functions = [node for node in ast.walk(tree)
                 if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                 and node.name == function_name]
    assert len(functions) == 1, function_name
    return [node for node in ast.walk(functions[0])
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == callee]


def _literal_batch_sizes(function_name):
    calls = _function_calls(function_name)
    assert calls, f"{function_name} must call decisions"
    sizes = []
    for call in calls:
        # decisions(..., valid, size, ...) has the batch size at positional 8
        # because the first positional argument is the pool.
        assert len(call.args) > 7, ast.unparse(call)
        value = call.args[7]
        if isinstance(value, ast.Constant) and isinstance(value.value, int):
            sizes.append(value.value)
    return sizes


def test_draft_and_repair_are_one_story_per_provider_call():
    # One call writes the draft and the optional alignment audit also receives
    # one story at a time.
    assert _literal_batch_sizes("_draft_selected_once") == [1, 1]


def test_proofreading_is_one_story_per_provider_call():
    assert _literal_batch_sizes("_proofread_drafts") == [1]


def test_copy_alignment_audits_are_one_story_per_provider_call():
    assert _literal_batch_sizes("_draft_selected_once") == [1, 1]
    # The source-excerpt recovery lives in _draft_selected and has its own
    # headline audit call. Check it as well without invoking any provider.
    assert _literal_batch_sizes("_draft_selected") == [1]
