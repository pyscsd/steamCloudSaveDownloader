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
    first = datetime.datetime(2025, 1, 1)
    folder = "saves/slot2"
    latest = tmp_path / "123" / folder / "slot2.dat"
    latest.parent.mkdir()
    latest.write_text("older")
    archive.add_new_files([("slot2.dat", folder, 123, first)])
    file_id = archive.get_file_id(123, folder, "slot2.dat")
    storage(tmp_path, archive).rotate_file(123, "slot2.dat", folder, file_id, first + datetime.timedelta(days=1))
    latest.write_text("latest")

    result = run_compact(["-d", str(tmp_path), "--compact", "123,456"], answer)

    assert result.returncode == 0, result.stderr
    assert result.stdout.count("Game 123 (123):") == 1
    assert "Game 456 (456)" in result.stdout
    assert "Game 789" not in result.stdout
    game_preview = result.stdout.split("Game 456 (456):")[0]
    primary = latest.parent.parent / "save.dat"
    assert f"  {primary}\n    Keep: 2025-01-03 00:00:00\n    Remove: 2 older versions" in game_preview
    assert f"  {latest}\n    Keep: 2025-01-02 00:00:00\n    Remove: 1 older version" in game_preview
    assert ".scsd_1" not in result.stdout
    assert result.stdout.index("Remove: 1 older version") < result.stdout.index("[y/n]")
    assert "Compaction cancelled." in result.stdout
    assert latest.with_name("slot2.dat.scsd_1").is_file()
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


def test_web_compaction_requires_current_preview_and_shares_run_lock(tmp_path, archive):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from steamCloudSaveDownloader.__main__ import create_lock_file, delete_lock_file
    from steamCloudSaveDownloader.api.app import create_app

    selected = {"app_ids": [123, 456]}
    all_games = {"app_ids": None}
    compact = "/api/v1/apps/compact"
    with TestClient(create_app(tmp_path), base_url="http://scsd.test") as client:
        response = client.post(compact, json=selected)
        assert response.status_code == 200
        assert response.json()["count"] == 4
        text = response.json()["text"]
        assert "Game 123 (123)" in text and "Game 456 (456)" in text and "Game 789" not in text
        assert "Keep: 2025-01-03 00:00:00" in text and "Remove: 2 older versions" in text
        revision = {"If-Match": response.headers["etag"]}
        assert client.post(compact, json={"app_ids": []}, headers=revision).status_code == 422
        assert client.post(compact, json=all_games, headers=revision).status_code == 412
        assert client.post(compact, json=selected, headers={**revision, "Origin": "https://other.test"}).status_code == 403
        create_lock_file(tmp_path)
        try:
            assert client.post(compact, json=selected).status_code == 409
            assert client.post(compact, json=selected, headers=revision).status_code == 409
        finally:
            delete_lock_file(tmp_path)

        file_id = archive.get_file_id(123, "saves", "save.dat")
        with archive.con:
            archive.con.execute(
                "UPDATE VERSION SET time = ? WHERE file_id = ? AND version_num = 1",
                (datetime.datetime(2025, 1, 4), file_id),
            )
        assert client.post(compact, json=selected, headers=revision).status_code == 412
        for app_id in (123, 456, 789):
            assert_versions(tmp_path, archive, app_id, 3)

        response = client.post(compact, json=selected)
        result = client.post(compact, json=selected, headers={"If-Match": response.headers["etag"]})
        assert result.status_code == 200
        assert result.json() == {"removed": 4}
        for app_id in (123, 456):
            assert_versions(tmp_path, archive, app_id, 1)
        assert_versions(tmp_path, archive, 789, 3)

        response = client.post(compact, json=all_games)
        assert response.json()["count"] == 2
        result = client.post(compact, json=all_games, headers={"If-Match": response.headers["etag"]})
        assert result.status_code == 200
        assert result.json() == {"removed": 2}
        assert_versions(tmp_path, archive, 789, 1)
        assert client.post(compact, json=all_games).json()["count"] == 0
