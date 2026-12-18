from scripts.smoke_editorial_models import valid_triage


def test_smoke_checks_score_and_required_fields():
    assert valid_triage('{"items":[{"idx":0,"score":4,"reason":"Impacto coletivo"}]}')
    assert valid_triage('```json\n{"items":[{"idx":0,"score":4,"reason":"Impacto"}]}\n```')
    assert valid_triage('[{"idx":0,"score":4,"reason":"Impacto"}]')
    assert not valid_triage('[{"idx":0,"score":6,"reason":"Impacto"}]')
    assert not valid_triage('{"items":[{"idx":0,"score":6,"reason":"Impacto"}]}')
    assert not valid_triage('{"items":[{"idx":0,"score":4}]}')
    assert not valid_triage("invalid")
