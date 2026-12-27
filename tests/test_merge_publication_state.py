from scripts.merge_publication_state import (
    merge_carousel_state,
    merge_json_map,
    merge_publish_state,
    merge_social_metrics,
)


def test_publish_state_keeps_flags_from_both_runs_and_latest_timestamp():
    base = {
        "pt": {
            "date": "2026-12-27",
            "instagram": {"morning_posted": False, "evening_posted": False,
                           "last_post_time": None},
        }
    }
    current = {
        "pt": {
            "date": "2026-12-27",
            "instagram": {"morning_posted": True, "evening_posted": False,
                           "last_post_time": "2026-12-27T13:02:00+00:00"},
        }
    }
    generated = {
        "pt": {
            "date": "2026-12-27",
            "instagram": {"morning_posted": False, "evening_posted": True,
                           "last_post_time": "2026-12-27T20:04:00+00:00"},
        }
    }

    result = merge_publish_state(base, current, generated)

    assert result["pt"]["instagram"]["morning_posted"] is True
    assert result["pt"]["instagram"]["evening_posted"] is True
    assert result["pt"]["instagram"]["last_post_time"] == "2026-12-27T20:04:00+00:00"


def test_publish_state_uses_newer_calendar_date():
    base = {"pt": {"date": "2026-12-26", "instagram": {"morning_posted": True}}}
    current = {"pt": {"date": "2026-12-27", "instagram": {"morning_posted": False}}}
    generated = {"pt": {"date": "2026-12-28", "instagram": {"morning_posted": True}}}

    result = merge_publish_state(base, current, generated)

    assert result["pt"]["date"] == "2026-12-28"
    assert result["pt"]["instagram"]["morning_posted"] is True


def test_carousel_retirement_wins_over_older_active_entry():
    base = {"active": {"post-a": "2026-12-26T10:00:00+00:00"}, "retired": {}}
    current = {"active": {"post-a": "2026-12-26T10:00:00+00:00"}, "retired": {}}
    generated = {"active": {}, "retired": {"post-a": "2026-12-27T10:00:00+00:00"}}

    result = merge_carousel_state(base, current, generated)

    assert result["active"] == {}
    assert result["retired"] == {"post-a": "2026-12-27T10:00:00+00:00"}


def test_social_metrics_union_publication_ids_from_both_runs():
    base = {
        "publications": {"count": 1, "post_ids": ["pt_1"]},
        "networks": {"instagram": {"followers": 10, "updated_at": "2026-12-27T10:00:00+00:00"}},
    }
    current = {
        "publications": {"count": 2, "post_ids": ["pt_1", "pt_2"]},
        "networks": {"instagram": {"followers": 11, "updated_at": "2026-12-27T11:00:00+00:00"}},
    }
    generated = {
        "publications": {"count": 2, "post_ids": ["pt_1", "en_2"]},
        "networks": {"instagram": {"followers": 12, "updated_at": "2026-12-27T12:00:00+00:00"}},
    }

    result = merge_social_metrics(base, current, generated)

    assert result["publications"]["post_ids"] == ["pt_1", "pt_2", "en_2"]
    assert result["publications"]["count"] == 3
    assert result["networks"]["instagram"]["followers"] == 12


def test_json_map_keeps_independent_cache_entries_and_remote_conflicts():
    base = {"shared": {"value": "base"}}
    current = {"shared": {"value": "remote"}, "remote-only": {"value": 1}}
    generated = {"shared": {"value": "generated"}, "generated-only": {"value": 2}}

    result = merge_json_map(base, current, generated)

    assert result == {
        "shared": {"value": "remote"},
        "remote-only": {"value": 1},
        "generated-only": {"value": 2},
    }
