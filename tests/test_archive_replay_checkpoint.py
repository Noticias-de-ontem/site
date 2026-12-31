import sqlite3
import shutil
import subprocess
import sys
from pathlib import Path

from archive_news_index import ArchiveNewsIndex
from scripts.checkpoint_archive_replay import export_checkpoint, restore_checkpoint


def _index(root):
    return ArchiveNewsIndex(root / "arquivo_cdxj" / "archive_news_metadata.sqlite")


def test_replay_checkpoint_restores_deferred_attempt_and_cursor(tmp_path):
    source, resumed = tmp_path / "source", tmp_path / "resumed"
    index = _index(source)
    key = "capture-key"
    index.put_many([], attempts=[(key, "archive_ReadTimeout", 5000)])
    index.set_replay_cursor("edition-config", "boundary-key")

    saved = export_checkpoint(source, "2027-03-12")
    assert saved["status"] == "saved"
    assert saved["attempts"] == 1
    assert saved["cursors"] == 1

    resumed_sidecar = resumed / "temp_pregen" / "editorial_discovery" / "2027-03-12" / "replay_checkpoint.json"
    resumed_sidecar.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source / "temp_pregen" / "editorial_discovery" / "2027-03-12" / "replay_checkpoint.json",
                 resumed_sidecar)
    restored = restore_checkpoint(resumed, "2027-03-12")
    assert restored["status"] == "restored"
    resumed_index = _index(resumed)
    assert resumed_index.replay_state([key], now=4999) == (set(), {key})
    assert resumed_index.replay_due([key], now=4999) == set()
    assert resumed_index.replay_due([key], now=5000) == {key}
    assert resumed_index.get_replay_cursor("edition-config") == "boundary-key"


def test_replay_checkpoint_merge_keeps_newer_local_retry_and_cursor(tmp_path):
    source, resumed = tmp_path / "source", tmp_path / "resumed"
    source_index = _index(source)
    source_index.put_many([], attempts=[("capture-key", "archive_ReadTimeout", 5000)])
    source_index.set_replay_cursor("edition-config", "older-boundary")
    export_checkpoint(source, "2027-04-28")
    resumed_sidecar = resumed / "temp_pregen" / "editorial_discovery" / "2027-04-28" / "replay_checkpoint.json"
    resumed_sidecar.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source / "temp_pregen" / "editorial_discovery" / "2027-04-28" / "replay_checkpoint.json",
                 resumed_sidecar)

    resumed_index = _index(resumed)
    resumed_index.put_many([], attempts=[("capture-key", "archive_ConnectionError", 9000)])
    resumed_index.set_replay_cursor("edition-config", "newer-boundary")
    with sqlite3.connect(str(resumed / "arquivo_cdxj" / "archive_news_metadata.sqlite")) as db:
        db.execute("UPDATE live_discovery_cursors SET updated_at=9999999999 WHERE cursor_key='replay:edition-config'")

    assert restore_checkpoint(resumed, "2027-04-28")["status"] == "restored"
    assert resumed_index.replay_state(["capture-key"], now=8999) == (set(), {"capture-key"})
    assert resumed_index.get_replay_cursor("edition-config") == "newer-boundary"


def test_replay_checkpoint_rejects_checkpoint_for_another_date(tmp_path):
    source, resumed = tmp_path / "source", tmp_path / "resumed"
    source_index = _index(source)
    source_index.put_many([], attempts=[("capture-key", "archive_ReadTimeout", 5000)])
    export_checkpoint(source, "2027-03-12")

    assert restore_checkpoint(resumed, "2027-04-28")["status"] == "missing_checkpoint"
    assert _index(resumed).replay_state(["capture-key"], now=1000) == (set(), set())


def test_replay_checkpoint_script_restores_when_run_outside_repository(tmp_path):
    source, resumed = tmp_path / "source", tmp_path / "resumed"
    _index(source).put_many([], attempts=[("capture-key", "archive_ReadTimeout", 5000)])
    export_checkpoint(source, "2027-03-12")
    destination = resumed / "temp_pregen" / "editorial_discovery" / "2027-03-12"
    destination.mkdir(parents=True)
    shutil.copy2(source / "temp_pregen" / "editorial_discovery" / "2027-03-12" / "replay_checkpoint.json",
                 destination / "replay_checkpoint.json")

    script = Path(__file__).resolve().parents[1] / "scripts" / "checkpoint_archive_replay.py"
    completed = subprocess.run(
        [sys.executable, str(script), "--mode", "restore", "--root", str(resumed), "--date", "2027-03-12"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert "'status': 'restored'" in completed.stdout
    assert _index(resumed).replay_state(["capture-key"], now=4999) == (set(), {"capture-key"})
