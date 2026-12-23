import json

import pytest

from editorial_cpu import CPUInvalidResponse, _expand_shadow_response, compact_shadow_prompt


def test_fixed_slot_schema_and_evidence_are_preserved():
    records = [{"slot": slot, "idx": idx, "headline": f"Documento {slot}-{idx}"}
               for slot in (1, 2) for idx in range(5)]
    prompt = ("Target edition date: 2027-01-15. Compare the source evidence. "
              "Return JSON only in this schema: old contract.\n" + json.dumps(records))
    compact, schema, indices = compact_shadow_prompt(prompt)
    assert "2027-01-15" in compact and "Documento 2-4" in compact
    assert set(schema["required"]) == {"slot_1", "slot_2"}
    assert schema["properties"]["slot_2"]["properties"]["selected_option"]["enum"] == list(range(5))
    payload = {f"slot_{slot}": {"selected_option": slot, "reason": "A consequência documentada é mais ampla.",
                              "fact": "A fonte confirma a decisão pública."} for slot in (1, 2)}
    expanded = _expand_shadow_response(json.dumps(payload), indices)
    assert [row["slot"] for row in expanded["recommendations"]] == [1, 2]
    assert [row["selected_option"] for row in expanded["recommendations"]] == [1, 2]
    for bad in ({"slot_1": payload["slot_1"]},
                {**payload, "slot_2": {**payload["slot_2"], "selected_option": 5}},
                {**payload, "slot_2": {**payload["slot_2"], "reason": "curto"}}):
        with pytest.raises(CPUInvalidResponse):
            _expand_shadow_response(json.dumps(bad), indices)


def test_single_slot_and_duplicate_evidence():
    row = {"slot": 2, "idx": 0, "headline": "Documento público"}
    _, schema, indices = compact_shadow_prompt("Target date.\n" + json.dumps([row]))
    assert schema["required"] == ["slot_2"]
    assert indices == {2: {0}}
    with pytest.raises(CPUInvalidResponse):
        compact_shadow_prompt("Target date.\n" + json.dumps([row, row]))
