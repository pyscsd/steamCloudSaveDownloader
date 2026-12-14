import datetime
import subprocess
import sys

import pytest

from steamCloudSaveDownloader.db import db
from steamCloudSaveDownloader.storage import storage


@pytest.fixture
def archive(tmp_path):
    database = db(tmp_path, rotation=3)
    saves = storage(tmp_path, database)
    first_save_time = datetime.datetime(2025, 1, 1)

    for app_id in (123, 456, 789):
        game_name = f"Game {app_id}"
        database.add_new_game(app_id, game_name)
        saves.create_game_folder(game_name, app_id)
        database.add_new_files([("save.dat", "saves", app_id, first_save_time)])
        file_id = database.get_file_id(app_id, "saves", "save.dat")
        latest = tmp_path / str(app_id) / "saves" / "save.dat"
        latest.parent.mkdir()
        latest.write_text("0")
        for day in (1, 2):
            saves.rotate_file(app_id, "save.dat", "saves", file_id,
                              first_save_time + datetime.timedelta(days=day))
            latest.write_text(str(day))

    return database


def run_compact(cli_args, answer):
    return subprocess.run([sys.executable, "scsd", *cli_args], input=answer,
                          text=True, capture_output=True, timeout=10)


def assert_versions(save_dir, database, app_id, count):
    file_id = database.get_file_id(app_id, "saves", "save.dat")
    versions = database.get_file_version_by_file_id(file_id)
    assert [version for _, version in versions] == list(range(count))
    folder = save_dir / str(app_id) / "saves"
    assert (folder / "save.dat").read_text() == "2"
    assert {path.name for path in folder.glob("*.scsd_*")} == {
        f"save.dat.scsd_{version}" for version in range(1, count)
    }


@pytest.mark.parametrize("answer", ["n\n", ""])
def test_compaction_cancellation(tmp_path, archive, answer):
    result = run_compact(["-d", str(tmp_path), "--compact", "123,456"], answer)

    assert result.returncode == 0, result.stderr
    assert "Game 123 (123)" in result.stdout
    assert "Game 456 (456)" in result.stdout
    assert "Game 789" not in result.stdout
    assert result.stdout.index("save.dat.scsd_1") < result.stdout.index("[y/n]")
    assert "Compaction cancelled." in result.stdout
    for app_id in (123, 456, 789):
        assert_versions(tmp_path, archive, app_id, 3)


def test_compact_selected_then_all(tmp_path, archive):
    result = run_compact(["-d", str(tmp_path), "-c", "123,456"], "y\n")

    assert result.returncode == 0, result.stderr
    assert_versions(tmp_path, archive, 123, 1)
    assert_versions(tmp_path, archive, 456, 1)
    assert_versions(tmp_path, archive, 789, 3)

    conf = tmp_path / "scsd.conf"
    conf.write_text(f"[General]\nsave_dir = {tmp_path}\n[Rotation]\nrotation = 3\n")
    result = run_compact(["-f", str(conf), "--compact", "all"], "Y\n")

    assert result.returncode == 0, result.stderr
    assert "Removed 2 older save version(s)." in result.stdout
    assert_versions(tmp_path, archive, 789, 1)

    result = run_compact(["-f", str(conf), "--compact", "all"], "")
    assert result.returncode == 0, result.stderr
    assert "No older save versions to remove." in result.stdout
    assert "[y/n]" not in result.stdout


def test_compact_keeps_backups_when_latest_is_missing(tmp_path, archive):
    latest = tmp_path / "123" / "saves" / "save.dat"
    latest.unlink()

    result = run_compact(["-d", str(tmp_path), "--compact", "123"], "y\n")

    assert result.returncode == 0, result.stderr
    assert "latest version is unavailable" in result.stderr
    assert "[y/n]" not in result.stdout
    latest.write_text("2")
    assert_versions(tmp_path, archive, 123, 3)


def test_compact_can_retry_after_failed_deletion(tmp_path, archive):
    older_backup = tmp_path / "123" / "saves" / "save.dat.scsd_1"
    older_backup.unlink()
    older_backup.mkdir()

    result = run_compact(["-d", str(tmp_path), "--compact", "123"], "y\n")

    assert result.returncode != 0
    assert "Cannot remove outdated file" in result.stderr
    assert_versions(tmp_path, archive, 123, 2)
    older_backup.rmdir()

    result = run_compact(["-d", str(tmp_path), "--compact", "123"], "y\n")

    assert result.returncode == 0, result.stderr
    assert_versions(tmp_path, archive, 123, 1)


def test_compact_preserves_current_save_with_backup_suffix(tmp_path, archive):
    archive.add_new_files([("save.dat.scsd_1", "saves", 123, datetime.datetime(2025, 1, 4))])

    result = run_compact(["-d", str(tmp_path), "--compact", "123"], "y\n")

    assert result.returncode == 0, result.stderr
    assert "a backup path is also a current save" in result.stderr
    assert_versions(tmp_path, archive, 123, 3)
