from datetime import UTC, datetime

import pytest

from steamCloudSaveDownloader.db import DB_FILENAME, db
from steamCloudSaveDownloader.storage import storage


@pytest.fixture
def backup_client():
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from steamCloudSaveDownloader.api.app import create_app

    def client_for(save_dir):
        return TestClient(create_app(save_dir), base_url="http://scsd.test")

    return client_for


def test_empty_backup_directory_is_not_created(tmp_path, backup_client):
    save_dir = tmp_path / "missing"
    with backup_client(save_dir) as client:
        assert client.get("/api/v1/apps").json() == []
        assert client.get("/api/v1/apps/10/files").status_code == 404
        page = client.get("/").text
        assert '<table id="games"' in page
        assert 'aria-expanded="false"' in page
        assert client.get("/assets/browser.js").status_code == 200
        assert client.get("/assets/styles.css").status_code == 200
        assert client.get("/openapi.json").status_code == 200

    assert not save_dir.exists()


def test_browse_and_download_existing_backups(tmp_path, backup_client):
    save_dir = tmp_path / "saves & backups"
    save_dir.mkdir()
    catalog = db(save_dir)
    files = storage(save_dir, catalog)
    catalog.add_new_game(10, "Example Game")
    catalog.add_new_game(20, "Empty Game")
    files.create_game_folder("Example Game", 10)
    filename = "save slot.dat"
    file_path = "profile/slot"
    previous_time = datetime(2025, 1, 1, 12, tzinfo=UTC)
    latest_time = datetime(2025, 7, 1, 12, tzinfo=UTC)
    catalog.add_new_files([(filename, file_path, 10, previous_time)])
    file_id = catalog.get_file_id(10, file_path, filename)
    catalog.update_file_update_time_to_now(file_id, latest_time)
    catalog.add_new_files([("unavailable.dat", "missing", 10, latest_time)])
    missing_id = catalog.get_file_id(10, "missing", "unavailable.dat")
    latest = save_dir / files.get_filename_location(10, filename, file_path, 0)
    older = save_dir / files.get_filename_location(10, filename, file_path, 1)
    latest.write_bytes(b"current save")
    older.write_bytes(b"older save")
    catalog.con.close()

    database_before = (save_dir / DB_FILENAME).read_bytes()
    with backup_client(save_dir) as client:
        assert client.get("/api/v1/apps").json() == [
            {"app_id": 20, "name": "Empty Game"},
            {"app_id": 10, "name": "Example Game"},
        ]
        assert client.get("/api/v1/apps/20/files").json() == []
        file_info = {"file_id": file_id, "filename": filename, "path": file_path}
        assert client.get("/api/v1/apps/10/files").json() == [
            {"file_id": missing_id, "filename": "unavailable.dat", "path": "missing"},
            file_info,
        ]

        url = f"/api/v1/apps/10/files/{file_id}"
        info = client.get(url).json()
        assert info == {
            "app_id": 10,
            **file_info,
            "versions": [
                {"version_num": 0, "saved_at": "2025-07-01T19:00:00Z"},
                {"version_num": 1, "saved_at": "2025-01-01T20:00:00Z"},
            ],
        }
        download = client.get(f"{url}/download")
        assert download.status_code == 200
        assert download.content == b"current save"
        assert download.headers["content-type"] == "application/octet-stream"
        assert download.headers["content-disposition"].startswith("attachment;")
        assert client.get(f"{url}/download?version=1").content == b"older save"
        assert client.get(f"{url}/download?version=2").status_code == 404
        assert client.get(f"{url}/download?version=-1").status_code == 422
        assert client.get(f"/api/v1/apps/20/files/{file_id}").status_code == 404
        assert client.get(f"/api/v1/apps/20/files/{file_id}/download").status_code == 404
        assert client.get(f"/api/v1/apps/10/files/{missing_id}/download").status_code == 404

    assert (save_dir / DB_FILENAME).read_bytes() == database_before
    assert not (save_dir / "10" / "missing").exists()


def test_download_rejects_paths_outside_the_app_directory(tmp_path, backup_client):
    catalog = db(tmp_path)
    catalog.add_new_game(10, "Example Game")
    catalog.set_game_dir(10, "10")
    (tmp_path / "10").mkdir()
    (tmp_path / "private.dat").write_bytes(b"private file")
    catalog.add_new_files([("private.dat", "..", 10, datetime.now(UTC))])
    file_id = catalog.get_file_id(10, "..", "private.dat")
    catalog.con.close()

    with backup_client(tmp_path) as client:
        response = client.get(f"/api/v1/apps/10/files/{file_id}/download")
        assert response.status_code == 404
