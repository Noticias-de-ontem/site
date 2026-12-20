
from editorial_shortlist import rank_verified_candidates


def make_candidates(count=12):
    return [
        {"article_url": f"https://example.test/{i}", "title": f"Story {i}",
         "year": str(2000 + i), "category": "news", "source_profile": "paper-a"}
        for i in range(count)
    ]


def test_evaluates_every_lot_and_globally_ranks_winners():
    candidates = make_candidates()
    calls = []

    def evaluate(rows):
        calls.append([row["article_url"] for row in rows])
        return [dict(row, _triage_score=5 - (int(row["year"]) % 5), _triage_reason="impact") for row in rows]

    shortlist, reserve = rank_verified_candidates(candidates, evaluate, batch_size=4, per_batch=2, limit=5)

    assert [len(call) for call in calls] == [4, 4, 4]
    assert len(shortlist) == 5
    assert len(shortlist) + len(reserve) == 12
    assert len({row["article_url"] for row in shortlist + reserve}) == 12
    assert [row["_triage_score"] for row in shortlist] == sorted(
        (row["_triage_score"] for row in shortlist), reverse=True
    )


def test_duplicate_sources_are_evaluated_but_returned_once_with_best_score():
    candidates = [
        {"canonical_url": "https://example.test/story", "title": "Story", "year": "2010"},
        {"canonical_url": "https://example.test/story/", "title": "Story duplicate", "year": "2010"},
        {"canonical_url": "https://example.test/other", "title": "Other", "year": "2011"},
    ]

    def evaluate(rows):
        return [dict(row, _triage_score=2 if "duplicate" in row["title"] else 5,
                     _triage_reason="reason") for row in rows]

    shortlist, reserve = rank_verified_candidates(candidates, evaluate, per_batch=2, limit=10)

    assert len(shortlist) == 2
    assert len({row["canonical_url"].rstrip("/") for row in shortlist + reserve}) == 2
    assert next(row for row in shortlist if row["canonical_url"].rstrip("/") == "https://example.test/story")["_triage_score"] == 5


def test_failed_or_incomplete_evaluation_stays_unscored_in_reserve():
    candidates = make_candidates(4)

    def evaluate(rows):
        if rows[0]["article_url"].endswith("/2"):
            raise RuntimeError("provider unavailable")
        return [dict(rows[0], _triage_score=5, _triage_reason="strong")] if rows else []

    shortlist, reserve = rank_verified_candidates(candidates, evaluate, batch_size=2, per_batch=1, limit=10)

    assert [row["article_url"] for row in shortlist] == ["https://example.test/0"]
    unresolved = {row["article_url"] for row in reserve}
    assert unresolved == {"https://example.test/1", "https://example.test/2", "https://example.test/3"}
    assert all("_triage_score" not in row for row in reserve)


def test_per_batch_keeps_a_novel_bucket_for_exploration():
    candidates = make_candidates(6)
    for row in candidates[:5]:
        row["category"] = "routine"
    candidates[5]["category"] = "public-impact"

    def evaluate(rows):
        return [dict(row, _triage_score=5 - int(row["year"]) % 5, _triage_reason="reason") for row in rows]

    shortlist, _ = rank_verified_candidates(candidates, evaluate, batch_size=6, per_batch=3, limit=3)

    assert len(shortlist) == 3
    assert any(row["category"] == "public-impact" for row in shortlist)


def test_limits_are_explicit_and_zero_limit_preserves_everything():
    candidates = make_candidates(3)

    def evaluate(rows):
        return [dict(row, _triage_score=3, _triage_reason="ok") for row in rows]

    shortlist, reserve = rank_verified_candidates(candidates, evaluate, limit=0)
    assert shortlist == []
    assert len(reserve) == 3

    for kwargs in ({"batch_size": 0}, {"per_batch": 0}, {"limit": -1}):
        try:
            rank_verified_candidates(candidates, evaluate, **kwargs)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid limits must fail explicitly")


