import subprocess
import sys
from datetime import datetime, timedelta

import pytest

from steamCloudSaveDownloader.auto_exclude import STEAM_TIME_ZONE, inactivity_cutoff, plan_exclusions
from steamCloudSaveDownloader.config import config
from steamCloudSaveDownloader.db import db


@pytest.fixture
def catalog(tmp_path):
    database = db(tmp_path)
    now = datetime.now(STEAM_TIME_ZONE).replace(tzinfo=None)
    old = now - timedelta(days=200)
    for app_id, name in ((11, "Inactive"), (12, "Mixed"), (13, "No files"), (14, "Missing time")):
        database.add_new_game(app_id, name)
    database.add_new_files([
        ("first", "", 11, old), ("second", "", 11, old + timedelta(days=1)),
        ("first", "", 12, old), ("second", "", 12, now),
        ("first", "", 14, old), ("second", "", 14, old),
    ])
    with database.con:
        file_id = database.get_file_id(14, "", "second")
        database.con.execute("DELETE FROM VERSION WHERE file_id = ?", (file_id,))
    yield database
    database.close()


def test_periods_use_calendar_months_and_reject_invalid_input():
    now = datetime(2024, 3, 31, 12, tzinfo=STEAM_TIME_ZONE)
    assert inactivity_cutoff("1m", now=now) == datetime(2024, 2, 29, 12, tzinfo=STEAM_TIME_ZONE)
    assert inactivity_cutoff("2w", now=now) == now - timedelta(days=14)
    assert inactivity_cutoff("10d", now=now) == now - timedelta(days=10)
    for period in ("0m", "2", "-1w", "2.5m", "99999m"):
        with pytest.raises(ValueError):
            inactivity_cutoff(period, now=now)


def test_plan_requires_every_file_to_have_an_older_save(tmp_path, catalog):
    cutoff = inactivity_cutoff("3m")
    catalog.add_new_game(15, "At cutoff")
    catalog.add_new_files([("same", "", 15, cutoff)])
    plan = plan_exclusions(tmp_path, cutoff, "exclude", [999])
    assert [game.app_id for game in plan.games] == [11]
    assert plan.mode == "exclude" and plan.app_ids == [999, 11]
    assert not plan_exclusions(tmp_path, cutoff, "exclude", [11]).games


def test_cli_auto_exclude_prompts_and_saves(tmp_path, catalog):
    conf = tmp_path / "scsd.conf"
    original = f"[General]\nsave_dir = {tmp_path}\n[Rotation]\nrotation = 7\n"
    conf.write_text(original)
    command = [sys.executable, "scsd", "-f", str(conf), "-z", "3m"]
    cancelled = subprocess.run(command, input="n\n", text=True, capture_output=True, timeout=10)
    assert cancelled.returncode == 0, cancelled.stderr
    assert "Inactive (11)" in cancelled.stdout and "Mixed (12)" not in cancelled.stdout
    assert "cancelled" in cancelled.stdout
    assert conf.read_text() == original

    applied = subprocess.run(command, input="y\n", text=True, capture_output=True, timeout=10)
    assert applied.returncode == 0, applied.stderr
    assert "Excluded 1 game" in applied.stdout
    values = config(conf).get_conf()
    assert values["Target"] == {"mode": "exclude", "list": [11]}
    assert values["Rotation"]["rotation"] == 7


def test_web_auto_exclude_rechecks_preview_and_preserves_include_mode(tmp_path, catalog):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from steamCloudSaveDownloader.api.app import create_app

    conf = tmp_path / "scsd.conf"
    conf.write_text(f"[General]\nsave_dir = {tmp_path}\n[Target]\nmode = include\nlist = 11, 12, 999\n")
    url = "/api/v1/apps/auto-exclude"
    with TestClient(create_app(tmp_path, config_path=conf), base_url="http://scsd.test") as client:
        assert client.post(url, json={"period": "0m"}).status_code == 422
        assert client.post(url, json={"period": "3m"}, headers={"Origin": "https://other.test"}).status_code == 403
        preview = client.post(url, json={"period": "3m"})
        assert preview.status_code == 200
        assert [game["app_id"] for game in preview.json()["games"]] == [11]
        assert config(conf).get_conf()["Target"]["list"] == [11, 12, 999]

        with conf.open("a") as file:
            file.write("\n[Rotation]\nrotation = 8\n")
        stale = client.post(url, json={"period": "3m"}, headers={"If-Match": preview.headers["ETag"]})
        assert stale.status_code == 412
        preview = client.post(url, json={"period": "3m"})
        saved = client.post(url, json={"period": "3m"}, headers={"If-Match": preview.headers["ETag"]})
        assert saved.status_code == 200, saved.text
        assert saved.json()["count"] == 1
        saved_config = config(conf).get_conf()
        assert saved_config["Target"] == {"mode": "include", "list": [12, 999]}
        assert saved_config["Rotation"]["rotation"] == 8
