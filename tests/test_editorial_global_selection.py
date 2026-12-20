from datetime import date
import json
import pregenerator as p


def test_global_selection_compares_all_groups_and_caches(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("EDITORIAL_RUNTIME_ENABLED", raising=False)
    calls = []

    def respond(prompt, **kwargs):
        records = json.loads(prompt.rsplit("\n", 1)[-1])
        calls.append(records)
        return json.dumps({"selected": list(range(len(records) - 10, len(records)))})

    monkeypatch.setattr(p.nvidia_pool, "chat_json", respond)
    items = [dict(title=f"Notícia {i}", summary=f"Facto {i}", year="2020") for i in range(25)]
    result = p._choose_global_editorial_candidates(items, date(2026, 12, 21), "pt")
    assert len(result) == 10
    assert [len(group) for group in calls] == [20, 15]
    assert p._choose_global_editorial_candidates(items, date(2026, 12, 21), "pt") == result
    assert len(calls) == 2


def test_url_only_and_unverified_dates_never_reach_triage(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(p.nvidia_pool, "has_keys", lambda: True)
    monkeypatch.setattr(p, "_source_publication_date_matches",
                        lambda item, day: "" if item.get("wrong_date") else "2020-12-21")

    def unexpected(*args, **kwargs):
        raise AssertionError("Invalid source reached AI")

    monkeypatch.setattr(p, "_triage_all_dated_candidates", unexpected)
    rows = [dict(url="https://example.org/a"),
            dict(title="https://example.org/b", url="https://example.org/b"),
            dict(title="Slug", title_source="url", url="https://example.org/c"),
            dict(title="Outra notícia", wrong_date=True, url="https://example.org/d")]
    assert p.rank_all_stories_for_day(rows, "pt", current_date=date(2026, 12, 21)) == []
