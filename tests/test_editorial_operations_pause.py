from datetime import date

from editorial_calendar import EDITORIAL_PIPELINE_VERSION
from scripts.audit_editorial_operations import _deployed_publication_issue, _paused_legacy_queue


def test_only_complete_unapproved_legacy_pairs_are_deferred():
    target = date(2026, 12, 22)
    posts = [{"id": f"pt_{target}_{slot}", "date": str(target), "slot": slot,
              "status": "pending"} for slot in (1, 2)]
    assert _paused_legacy_queue(posts, target)
    assert not _paused_legacy_queue(posts[:1], target)
    posts[1]["status"] = "approved"
    assert not _paused_legacy_queue(posts, target)
    posts[1]["status"] = "pending"
    posts[1]["editorial_pipeline_version"] = EDITORIAL_PIPELINE_VERSION
    assert not _paused_legacy_queue(posts, target)


def test_english_publication_is_checked_on_the_merged_portuguese_card():
    post = {"id": "en_2026-12-20_1"}
    card = {"title_en": "Title", "body_en": "Body", "url_path_en": "english-page"}
    live = {"pt_2026-12-20_1": card}
    assert _deployed_publication_issue(post, live) is None
    card.pop("body_en")
    assert _deployed_publication_issue(post, live) == "missing_deployed_english:en_2026-12-20_1"
    assert _deployed_publication_issue(post, {}) == "not_on_deployed_site:en_2026-12-20_1"
