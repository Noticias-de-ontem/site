from scripts.merge_pending_posts import _merge


def test_concurrent_approval_keeps_the_approved_options():
    base = [{"id": "pt_2026-12-15_1", "status": "pending", "selected_option": 1,
             "options": [{"title": "Original"}]}]
    current = [{"id": base[0]["id"], "status": "approved", "selected_option": 0,
                "options": [{"title": "Original"}]}]
    generated = [{"id": base[0]["id"], "status": "pending", "selected_option": 0,
                  "options": [{"title": "New"}]}]
    assert _merge(base, current, generated) == current
