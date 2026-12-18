import json
from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from scripts import approve_editorial_day
from scripts.merge_imgbb_registry import merge_registry


def test_approval_run_preserves_rejections_without_an_approved_choice(tmp_path):
    queue = tmp_path / "posts.json"
    queue.write_text(json.dumps([{"id": "pt_test", "status": "pending"}]), encoding="utf-8")

    def reject(posts, *args, **kwargs):
        posts[0]["automatic_rejected_urls"] = ["https://example.org/article"]
        return []

    with patch("sys.argv", ["approve", "--posts", str(queue), "--apply"]), \
            patch.object(approve_editorial_day, "certify_automatic_approval"), \
            patch.object(approve_editorial_day, "approval_mode", return_value="autonomous"), \
            patch.object(approve_editorial_day, "approval_plan", side_effect=reject):
        approve_editorial_day.main()
    result = json.loads(queue.read_text(encoding="utf-8"))
    assert result[0]["status"] == "pending"
    assert result[0]["automatic_rejected_urls"] == ["https://example.org/article"]


def test_read_only_approval_does_not_save_rejections(tmp_path):
    queue = tmp_path / "posts.json"
    original = [{"id": "pt_test", "status": "pending"}]
    queue.write_text(json.dumps(original), encoding="utf-8")

    def reject(posts, *args, **kwargs):
        posts[0]["automatic_rejected_urls"] = ["https://example.org/article"]
        return []

    with patch("sys.argv", ["approve", "--posts", str(queue)]), \
            patch.object(approve_editorial_day, "approval_mode", return_value="autonomous"), \
            patch.object(approve_editorial_day, "approval_plan", side_effect=reject):
        approve_editorial_day.main()
    assert json.loads(queue.read_text(encoding="utf-8")) == original


def test_approval_uses_requested_edition_and_certifies_only_as_of_today(tmp_path):
    queue = tmp_path / "posts.json"
    queue.write_text("[]", encoding="utf-8")
    today = datetime.now(ZoneInfo("Europe/Lisbon")).date()
    target = today + timedelta(days=2)
    with patch("sys.argv", ["approve", "--posts", str(queue), "--apply", "--date", str(target)]), \
            patch.object(approve_editorial_day, "certify_automatic_approval") as certify, \
            patch.object(approve_editorial_day, "approval_mode", return_value="autonomous"), \
            patch.object(approve_editorial_day, "approval_plan", return_value=[]) as plan:
        approve_editorial_day.main()
    assert certify.call_args.args[1] == today
    assert plan.call_args.args[1] == target


def test_image_registry_preserves_concurrent_changes_and_removals():
    first = {"image_url": "first", "delete_status": ""}
    removed = {"image_url": "removed"}
    updated = {"image_url": "first", "delete_status": "deleted"}
    remote = {"image_url": "remote"}
    generated = {"image_url": "generated"}
    result = merge_registry([first, removed], [updated, remote], [first, removed, generated])
    assert result == [updated, remote, generated]
