from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
import pickle
import subprocess
import sys

import psutil
import pytest

from steamCloudSaveDownloader.db import DB_FILENAME, db
from steamCloudSaveDownloader.config import config
from steamCloudSaveDownloader.err import ERR_INFO, err_enum
from steamCloudSaveDownloader.ipc import DISABLED_FILE, ENDPOINT_FILE, read_last_error, save_last_error
from steamCloudSaveDownloader.storage import storage


@pytest.fixture
def backup_client(monkeypatch, authenticated_client):
    monkeypatch.delenv("CRON_VAR", raising=False)
    return authenticated_client


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_web_auth_setup_cookie_basic_and_logout(tmp_path, monkeypatch, scheme):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    from steamCloudSaveDownloader.api.app import create_app
    from steamCloudSaveDownloader.api.web_auth import COOKIE

    monkeypatch.delenv("SCSD_WEB_PUBLIC_URL", raising=False)
    save_dir = tmp_path / "backups"
    config_path = tmp_path / "scsd.conf"
    config_path.write_text(f"[General]\nsave_dir = {save_dir}\n", encoding="utf-8")
    app = create_app(save_dir, config_path=config_path)
    password = "abcdef"
    base_url = f"{scheme}://scsd.test"
    origin = {"Origin": base_url}
    websocket_url = f"{'wss' if scheme == 'https' else 'ws'}://scsd.test/api/v1/status"

    with TestClient(app, base_url=base_url) as client:
        assert client.get("/", follow_redirects=False).headers["Location"] == "/setup"
        setup_page = client.get("/setup").text
        assert "Set up scsd-web" in setup_page and setup_page.count('minlength="6"') == 2
        for path in ("/api/v1/apps", "/api/v1/settings", "/api/v1/logs", "/api/v1/about",
                     "/api/v1/apps/10/files/1/download"):
            assert client.get(path).status_code == 401
        assert client.get("/docs", follow_redirects=False).headers["Location"] == "/setup"
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(websocket_url):
                pass
        assert client.post("/setup", json={"password": password}, headers={"Origin": "https://other.test"}).status_code == 403
        assert client.post("/setup", json={"password": "short"}, headers=origin).status_code == 422
        assert not app.state.web_auth.path.exists()

        setup = client.post("/setup", json={"password": password}, headers={**origin, "X-Forwarded-Proto": "https"})
        assert setup.status_code == 200
        assert "HttpOnly" in setup.headers["Set-Cookie"]
        assert ("Secure" in setup.headers["Set-Cookie"]) == (scheme == "https")
        assert "SameSite=strict" in setup.headers["Set-Cookie"]
        assert app.state.web_auth.path == save_dir / ".scsd-web-auth.json"
        assert not (config_path.parent / ".scsd-web-auth.json").exists()
        stored = app.state.web_auth.path.read_text()
        assert "scrypt-65536-8-2" in stored and password not in stored and client.cookies[COOKIE] not in stored
        assert client.post("/setup", json={"password": "some-other-test-password"}, headers=origin).status_code == 409
        assert app.state.web_auth.path.read_text() == stored
        assert client.get("/api/v1/apps").json() == []
        assert client.get("/openapi.json").status_code == 200
        assert client.post("/api/v1/session-status").status_code == 403
        with client.websocket_connect(websocket_url, headers=origin) as websocket:
            assert not websocket.receive_json()["running"]
            assert client.post("/logout", headers=origin, follow_redirects=False).status_code == 303
            with pytest.raises(WebSocketDisconnect):
                websocket.receive_json()
        assert client.get("/api/v1/apps").status_code == 401
        assert client.get("/", follow_redirects=False).headers["Location"] == "/login"
        assert client.get("/api/v1/apps", auth=("", password)).json() == []
        assert client.get("/api/v1/apps", auth=("", "wrong-password")).status_code == 401
        assert client.post("/login", json={"password": password}, headers=origin).status_code == 200
        assert client.get("/api/v1/apps").status_code == 200

    # The web process can restart behind a trusted TLS-terminating reverse proxy.
    restarted = ProxyHeadersMiddleware(create_app(save_dir, config_path=config_path), trusted_hosts="testclient")
    with TestClient(restarted, base_url="http://scsd.test") as client:
        response = client.post("/login", json={"password": password}, headers={
            "Origin": "https://scsd.test", "X-Forwarded-Proto": "https",
        })
        assert response.status_code == 200
        assert "Secure" in response.headers["Set-Cookie"]


def test_web_auth_migrates_existing_hash_to_save_directory(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from steamCloudSaveDownloader.api.app import create_app
    from steamCloudSaveDownloader.api.web_auth import WebAuth

    monkeypatch.delenv("SCSD_WEB_PUBLIC_URL", raising=False)
    config_path = tmp_path / "scsd.conf"
    save_dir = tmp_path / "backups"
    config_path.write_text(f"[General]\nsave_dir = {save_dir}\n", encoding="utf-8")
    legacy = WebAuth(tmp_path / ".scsd-web-auth.json")
    password = "test-password-only"
    stored = legacy.set_password(password)

    app = create_app(save_dir, config_path=config_path)
    assert app.state.web_auth.path == save_dir / ".scsd-web-auth.json"
    assert app.state.web_auth.read()["password_hash"] == stored
    assert not legacy.path.exists()
    with TestClient(app, base_url="http://scsd.test") as client:
        assert client.get("/", follow_redirects=False).headers["Location"] == "/login"
        assert client.post("/login", json={"password": password}, headers={"Origin": "http://scsd.test"}).status_code == 200


@pytest.mark.parametrize(("public_url", "origin"), [
    ("https://SCSD.example.test:8443/", "https://scsd.example.test:8443"),
    ("http://192.0.2.10:80", "http://192.0.2.10"),
])
def test_web_public_url_matches_browser_origin_behind_proxy(tmp_path, monkeypatch, public_url, origin):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    from steamCloudSaveDownloader.api.app import create_app

    monkeypatch.setenv("SCSD_WEB_PUBLIC_URL", public_url)
    config_path = tmp_path / "scsd.conf"
    config_path.write_text("[General]\n", encoding="utf-8")
    app = create_app(tmp_path, config_path=config_path)

    with TestClient(app, base_url="http://scsd.internal:8000") as client:
        wrong_origin = {"Origin": f"{origin}.other" if origin.startswith("http:") else "https://scsd.example.test"}
        assert "SCSD_WEB_PUBLIC_URL" in client.get("/setup").text
        mismatch = client.post("/setup", json={"password": "abcdef"}, headers=wrong_origin)
        assert mismatch.status_code == 403
        assert "SCSD_WEB_PUBLIC_URL" in mismatch.json()["detail"]
        setup = client.post("/setup", json={"password": "abcdef"}, headers={"Origin": origin})
        assert setup.status_code == 200
        assert ("Secure" in setup.headers["Set-Cookie"]) == origin.startswith("https://")

        # The proxy forwards the browser cookie even when the upstream connection uses HTTP.
        cookie = setup.headers["Set-Cookie"].split(";", 1)[0]
        headers = {"Origin": origin, "Cookie": cookie}
        assert client.post("/api/v1/session-status", headers=headers).status_code == 200
        settings = client.get("/api/v1/settings", headers=headers)
        assert settings.status_code == 200
        save = client.put("/api/v1/settings", json=settings.json(), headers={**headers, "If-Match": settings.headers["ETag"]})
        assert save.status_code == 200
        assert client.post("/api/v1/steam-login", json={}, headers=headers).status_code == 422
        assert client.get("/api/v1/settings", headers={**headers, **wrong_origin}).status_code == 403
        assert client.post("/api/v1/session-status", headers={**headers, **wrong_origin}).status_code == 403
        with client.websocket_connect("ws://scsd.internal:8000/api/v1/status", headers=headers) as socket:
            assert socket.receive_json()["running"] is False
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("ws://scsd.internal:8000/api/v1/status", headers={**headers, **wrong_origin}):
                pass


def test_settings_save_values_for_next_run(tmp_path, backup_client):
    path = tmp_path / "scsd.conf"
    path.write_text("[General]\n2fa = mail\n[Notifier]\nnotify_if_no_change = false\n"
                    "[Danger Zone]\nwait_interval = 1, 2\n[Extra]\nkeep = 100%%\n")
    with backup_client(tmp_path, config_path=path) as client:
        response = client.get("/api/v1/settings")
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        values = response.json()
        assert values["notify_if_no_change"] is False
        assert values["rotation"] == 15
        original_revision = response.headers["ETag"]
        values.update(
            save_dir="./new back%ups", rotation=5, log_level=3, mode="include",
            app_ids=[7, 12], notifier="discord", webhook="https://discord.test/webhook?id=a%20b",
            notify_if_no_change=True, level=3,
        )
        headers = {"Origin": "http://scsd.test", "If-Match": original_revision}
        saved = client.put("/api/v1/settings", headers=headers, json=values)
        assert saved.status_code == 200
        assert saved.json() == values

        headers["If-Match"] = saved.headers["ETag"]
        values.update(notifier="script", path="./notify.sh", notify_if_no_change=False)
        rejected = client.put("/api/v1/settings", headers=headers, json={**values, "path": ""})
        assert rejected.status_code == 422
        assert client.put("/api/v1/settings", headers=headers, json=values).status_code == 200
        headers["If-Match"] = original_revision
        assert client.put("/api/v1/settings", headers=headers, json=values).status_code == 412

    loaded = config(path).get_conf()
    assert loaded["General"] == {"2fa": "mail", "save_dir": "./new back%ups"}
    assert loaded["Rotation"]["rotation"] == 5
    assert loaded["Log"]["log_level"] == 3
    assert loaded["Target"] == {"mode": "include", "list": [7, 12]}
    assert loaded["Notifier"] == {
        "notifier": "script", "path": "./notify.sh", "webhook": "https://discord.test/webhook?id=a%20b",
        "notify_if_no_change": False, "level": 3,
    }
    assert loaded["Danger Zone"]["wait_interval"] == [1, 2]
    assert "keep = 100%%" in path.read_text()


def test_settings_requires_a_config_and_rejects_cross_origin_requests(tmp_path, backup_client):
    path = tmp_path / "scsd.conf"
    original = "[Notifier]\nwebhook = https://discord.test/secret\n"
    path.write_text(original)
    with backup_client(tmp_path) as client:
        assert client.get("/api/v1/settings").status_code == 403
    with backup_client(tmp_path, config_path=path) as client:
        response = client.get("/api/v1/settings")
        assert response.status_code == 200
        cross_site = {"Origin": "http://other.test", "If-Match": response.headers["ETag"]}
        assert client.get("/api/v1/settings", headers=cross_site).status_code == 403
        assert client.put("/api/v1/settings", headers=cross_site, json={**response.json(), "rotation": 7}).status_code == 403
        assert client.get("/api/v1/apps").status_code == 200
    assert path.read_text() == original


def test_empty_backup_directory_is_not_created(tmp_path, backup_client):
    save_dir = tmp_path / "missing"
    with backup_client(save_dir) as client:
        assert client.get("/api/v1/apps").json() == []
        assert client.get("/api/v1/status").json() == {"running": False}
        assert client.get("/api/v1/logs").json() == []
        assert client.get("/api/v1/apps/10/files").status_code == 404
        page = client.get("/").text
        assert '<table id="games"' in page
        assert 'aria-expanded="false"' in page
        for script in ("api", "browser", "dom", "logs", "settings", "theme"):
            asset = client.get(f"/assets/js/{script}.js")
            assert asset.status_code == 200
            assert asset.headers["Cache-Control"] == "no-cache"
        assert './assets/js/browser.js' in page
        assert './assets/js/theme.js' in page
        assert client.get("/assets/styles.css").status_code == 200
        assert client.get("/openapi.json").status_code == 200

    assert not save_dir.exists()


def test_about_reports_installed_core_running_web_and_image_tag(tmp_path, backup_client, monkeypatch):
    from steamCloudSaveDownloader.ver import __version__

    monkeypatch.setattr("steamCloudSaveDownloader.api.router.version", lambda _: "2.8.1")
    monkeypatch.setenv("SCSD_IMAGE_TAG", "web-v2.8.0")
    with backup_client(tmp_path) as client:
        response = client.get("/api/v1/about")
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        assert response.json() == {
            "core_version": "2.8.1",
            "web_version": __version__,
            "docker_image_tag": "web-v2.8.0",
        }
        monkeypatch.delenv("SCSD_IMAGE_TAG")
        assert client.get("/api/v1/about").json()["docker_image_tag"] is None


@pytest.mark.parametrize("state", ["refreshed", "expired", "unavailable"])
def test_session_status_checks_once_and_rechecks_after_cache_expiry(tmp_path, backup_client, monkeypatch, state):
    from requests.exceptions import Timeout

    from steamCloudSaveDownloader.auth import auth
    from steamCloudSaveDownloader.err import err, err_enum

    session_file = tmp_path / auth.s_session_filename
    clock = 0
    running = False
    calls = []

    def refresh(login, *, timeout):
        assert Path(login.get_session_path()) == session_file
        assert timeout > 0
        calls.append(timeout)
        if state == "expired":
            raise err(err_enum.REFRESH_FAIL)
        if state == "unavailable":
            raise err(err_enum.REFRESH_FAIL) from Timeout()
        session_file.write_bytes(b"refreshed session")

    monkeypatch.setattr(auth, "refresh_session", refresh)
    monkeypatch.setattr("steamCloudSaveDownloader.api.session.monotonic", lambda: clock)
    monkeypatch.setattr("steamCloudSaveDownloader.api.session.is_running", lambda _: running)
    with backup_client(tmp_path) as client:
        assert client.post("/api/v1/session-status").json() == {"status": "not_logged_in"}
        assert not calls

        session_file.write_bytes(b"saved session")
        assert client.post("/api/v1/session-status", headers={"Origin": "http://other.test"}).status_code == 403
        assert client.get("/api/v1/status").json() == {"running": False}
        with client.websocket_connect("ws://scsd.test/api/v1/status") as updates:
            assert updates.receive_json() == {"running": False}
        assert not calls

        running = True
        assert client.post("/api/v1/session-status").json() == {"status": "skipped"}
        assert not calls

        running = False
        response = client.post("/api/v1/session-status", headers={"Origin": "http://scsd.test"})
        assert response.json() == {"status": state}
        assert response.headers["Cache-Control"] == "no-store"
        assert client.post("/api/v1/session-status").json() == {"status": state}
        assert len(calls) == 1

        running = True
        assert client.post("/api/v1/session-status").json() == {"status": state}
        clock += 31
        assert client.post("/api/v1/session-status").json() == {"status": "skipped"}
        assert len(calls) == 1

        running = False
        assert client.post("/api/v1/session-status").json() == {"status": state}
        assert len(calls) == 2

        session_file.unlink()
        assert client.post("/api/v1/session-status").json() == {"status": "not_logged_in"}
        assert len(calls) == 2


def test_web_steam_login_requires_consent_and_saves_only_session(tmp_path, backup_client, monkeypatch):
    from steampy.login import LoginExecutor

    from steamCloudSaveDownloader.auth import auth

    password = "test-password-never-persist"
    username = "test-steam-account"
    code = "QVX91"
    credentials = {"username": username, "password": password, "code": code}
    calls = []

    def login(executor):
        calls.append(executor.username)
        assert executor._update_steam_guard.__name__ == "_update_steam_guard_mail_override"
        if executor.password != password:
            raise ValueError(executor.password)
        assert executor.shared_secret == code
        executor.one_time_code = code
        executor.refresh_token = "test-refresh-token"
        executor.session.cookies.set("steamLoginSecure", "test-auth-cookie")
        return executor.session

    monkeypatch.setattr(LoginExecutor, "login", login)
    login_url = "/api/v1/steam-login"
    https_login_url = "https://scsd.test/api/v1/steam-login"
    http_origin = {"Origin": "http://scsd.test"}
    https_origin = {"Origin": "https://scsd.test"}
    session_path = tmp_path / auth.s_session_filename
    with backup_client(tmp_path, two_factor_method="mail") as client:
        assert client.post(login_url, json=credentials, headers={"Origin": "null"}).status_code == 403
        assert client.post(login_url, json=credentials, headers={"Origin": "https://other.test"}).status_code == 403
        assert client.post(login_url, json=credentials, headers={**http_origin, "X-Forwarded-Proto": "https"}).status_code == 403

        invalid = client.post(https_login_url, json={**credentials, "code": "invalid-secret-code"}, headers=https_origin)
        assert invalid.status_code == 422
        assert "invalid-secret-code" not in invalid.text and password not in invalid.text
        assert not session_path.exists()
        assert not calls

        response = client.post(https_login_url, json=credentials, headers=https_origin)
        assert response.status_code == 200
        assert response.json() == {"status": "signed_in"}
        assert response.headers["Cache-Control"] == "no-store"
        assert client.post("/api/v1/session-status").json() == {"status": "signed_in"}
        assert calls == [username]

        contents = session_path.read_bytes()
        assert all(value.encode() not in contents for value in (username, password, code))
        stored = pickle.loads(contents)
        assert stored.session.cookies["steamLoginSecure"] == "test-auth-cookie"
        assert stored.refresh_token == "test-refresh-token"

        failed_password = "an-incorrect-private-password"
        failure = client.post(https_login_url, json={**credentials, "password": failed_password}, headers=https_origin)
        assert failure.status_code == 401
        assert failed_password not in failure.text
        assert session_path.read_bytes() == contents

        assert client.post(login_url, json={**credentials, "allow_insecure": True}, headers=http_origin).status_code == 200
        assert calls == [username, username, username]

        monkeypatch.setattr("steamCloudSaveDownloader.api.session.is_running", lambda _: True)
        assert client.post(https_login_url, json=credentials, headers=https_origin).status_code == 409
        assert calls == [username, username, username]


def test_session_refresh_drops_credentials_from_legacy_session(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from requests import Session
    from steampy.login import LoginExecutor

    from steamCloudSaveDownloader.auth import auth

    session = Session()
    session.cookies.set("steamLoginSecure", "test-auth-cookie")
    legacy = LoginExecutor("test-steam-account", "test-password", "QVX91", session)
    legacy.refresh_token = "test-refresh-token"
    path = tmp_path / auth.s_session_filename
    path.write_bytes(pickle.dumps(legacy))
    monkeypatch.setattr(LoginExecutor, "_finalize_login", lambda *_, **__: SimpleNamespace(json=lambda: {}))
    monkeypatch.setattr(LoginExecutor, "_perform_redirects", lambda *_, **__: None)

    auth(tmp_path, "mobile").refresh_session()

    payload = path.read_bytes()
    assert all(value not in payload for value in (b"test-steam-account", b"test-password", b"QVX91"))
    stored = pickle.loads(payload)
    assert stored.refresh_token == "test-refresh-token"
    assert stored.session.cookies["steamLoginSecure"] == "test-auth-cookie"


def test_list_and_read_logs(tmp_path, backup_client):
    for name in ["scsd.log", "scsd.log.10", "scsd.log.2", "scsd.log.0", "scsd.log.config", "other.log"]:
        (tmp_path / name).write_bytes(f"Contents of {name}\n".encode())
    (tmp_path / "scsd.log.3").mkdir()

    with backup_client(tmp_path) as client:
        response = client.get("/api/v1/logs")
        assert response.json() == ["scsd.log", "scsd.log.0", "scsd.log.2", "scsd.log.10"]
        assert response.headers["cache-control"] == "no-store"
        response = client.get("/api/v1/logs/scsd.log.0")
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["text"] == "Contents of scsd.log.0\n"
        for name in ["scsd.log.3", "scsd.log.config", "other.log", "..%2Fscsd.log"]:
            assert client.get(f"/api/v1/logs/{name}").status_code == 404


def test_log_tail_follows_appends_rotation_and_truncation(tmp_path, backup_client):
    log = tmp_path / "scsd.log"
    log.write_bytes(b"first\n")
    url = "/api/v1/logs/scsd.log"

    def follow(client, chunk):
        return client.get(url, params={"file_id": chunk["file_id"], "offset": chunk["offset"]}).json()

    with backup_client(tmp_path) as client:
        first = client.get(url).json()
        assert first["text"] == "first\n" and first["reset"] is True
        assert follow(client, first)["text"] == ""

        with log.open("ab") as output:
            output.write(b"appended\n")
        appended = follow(client, first)
        assert appended["text"] == "appended\n" and appended["reset"] is False

        log.rename(tmp_path / "scsd.log.1")
        log.write_bytes(b"new file after rotation\n")
        rotated = follow(client, appended)
        assert rotated["text"] == "new file after rotation\n" and rotated["reset"] is True
        assert client.get("/api/v1/logs").json() == ["scsd.log", "scsd.log.1"]

        log.write_bytes(b"short\n")
        truncated = follow(client, rotated)
        assert truncated["text"] == "short\n" and truncated["reset"] is True


def test_log_chunks_preserve_multibyte_characters(tmp_path, backup_client, monkeypatch):
    from steamCloudSaveDownloader.api import logs

    monkeypatch.setattr(logs, "LOG_CHUNK_SIZE", 5)
    monkeypatch.setattr(logs.locale, "getpreferredencoding", lambda _: "utf-8")
    (tmp_path / "scsd.log").write_bytes("abc貓\n".encode())
    url = "/api/v1/logs/scsd.log"

    with backup_client(tmp_path) as client:
        first = client.get(url).json()
        assert first["text"] == "abc" and first["offset"] == 3 and first["more"] is True
        second = client.get(url, params={"file_id": first["file_id"], "offset": first["offset"]}).json()
        assert second["text"] == "貓\n" and second["reset"] is False and second["more"] is False


@pytest.mark.parametrize(
    ("schedule", "timezone", "now", "expected"),
    [
        ("39 */2 * * *", "UTC", "2026-12-16T12:38:00Z", "2026-12-16T12:39:00Z"),
        ("39 */2 * * *", "UTC", "2026-12-16T12:39:00Z", "2026-12-16T14:39:00Z"),
        ("15 3 * * mon", "Asia/Taipei", "2026-12-16T00:00:00Z", "2026-12-20T19:15:00Z"),
        ("30 2 * * *", "America/New_York", "2026-03-08T05:00:00Z", "2026-03-09T06:30:00Z"),
        ("30 1 * * *", "America/New_York", "2026-11-01T05:45:00Z", "2026-11-01T06:30:00Z"),
    ],
)
def test_cron_next_run(schedule, timezone, now, expected):
    pytest.importorskip("croniter")
    from steamCloudSaveDownloader.api.schedule import _next_run_after

    next_run = _next_run_after(schedule, datetime.fromisoformat(now), timezone)
    assert next_run == datetime.fromisoformat(expected)


@pytest.mark.parametrize("schedule", ["@reboot", "not a cron expression at all", "0 0 31 2 *"])
def test_unavailable_cron_schedule(tmp_path, backup_client, monkeypatch, schedule):
    monkeypatch.setenv("CRON_VAR", schedule)
    with backup_client(tmp_path) as client:
        assert client.get("/api/v1/status").json() == {"running": False}


def test_next_run_updates_while_idle(tmp_path, backup_client, monkeypatch):
    next_run = datetime(2026, 12, 16, 12, 39, tzinfo=UTC)
    monkeypatch.setattr("steamCloudSaveDownloader.api.router.next_scheduled_run", lambda: next_run)
    with ThreadPoolExecutor(max_workers=1) as reader, backup_client(tmp_path) as client:
        response = client.get("/api/v1/status").json()
        assert response["running"] is False
        assert datetime.fromisoformat(response["next_run_at"]) == next_run
        with client.websocket_connect("ws://scsd.test/api/v1/status") as status:
            assert reader.submit(status.receive_json).result(timeout=10) == {
                "running": False, "next_run_at": next_run.isoformat(),
            }
            next_run = next_run.replace(hour=14)
            assert reader.submit(status.receive_json).result(timeout=10) == {
                "running": False, "next_run_at": next_run.isoformat(),
            }


def test_disabling_downloader_updates_status_and_skips_download_runs(tmp_path, backup_client, monkeypatch):
    save_dir = tmp_path / "backups"
    config_path = tmp_path / "scsd.conf"
    config_path.write_text(f"[General]\nsave_dir = {save_dir}\n", encoding="utf-8")
    marker = save_dir / DISABLED_FILE
    lock = save_dir / ".scsd.lock"
    next_run = datetime(2026, 12, 16, 12, 39, tzinfo=UTC)
    monkeypatch.setattr("steamCloudSaveDownloader.api.router.next_scheduled_run", lambda: next_run)
    command = [
        sys.executable, "-c",
        "from steamCloudSaveDownloader import __main__ as cli\n"
        "cli.main = lambda *_: print('Reached main')\n"
        "cli.__main__()\n",
        "-f", str(config_path),
    ]
    enabled_status = {"running": False, "next_run_at": next_run.isoformat()}
    disabled_status = {"running": False, "disabled": True}
    toggle_url = "/api/v1/status/enabled"

    with ThreadPoolExecutor(max_workers=1) as reader, backup_client(save_dir) as client:
        with client.websocket_connect("ws://scsd.test/api/v1/status") as updates:
            assert reader.submit(updates.receive_json).result(timeout=10) == enabled_status
            rejected = client.put(toggle_url, json={"enabled": False}, headers={"Origin": "https://other.test"})
            assert rejected.status_code == 403
            assert not marker.exists()

            for _ in range(2):
                response = client.put(toggle_url, json={"enabled": False})
                assert response.status_code == 200
                assert response.json() == {"enabled": False}
            assert marker.is_file()
            assert client.get("/api/v1/status").json() == disabled_status
            assert reader.submit(updates.receive_json).result(timeout=10) == disabled_status

            lock.write_text(str(psutil.Process().pid))
            skipped = subprocess.run([*command, "--ipc"], capture_output=True, text=True, timeout=10)
            assert skipped.returncode == 0, skipped.stderr
            assert "Skipping download run." in skipped.stderr
            assert "Reached main" not in skipped.stdout
            assert lock.read_text() == str(psutil.Process().pid)
            assert not (save_dir / ENDPOINT_FILE).exists()
            lock.unlink()

            local = subprocess.run([*command, "-s"], capture_output=True, text=True, timeout=10)
            assert local.returncode == 0, local.stderr
            assert "Reached main" in local.stdout
            assert marker.is_file()

            response = client.put(toggle_url, json={"enabled": True})
            assert response.status_code == 200
            assert response.json() == {"enabled": True}
            assert not marker.exists()
            assert reader.submit(updates.receive_json).result(timeout=10) == enabled_status
            resumed = subprocess.run(command, capture_output=True, text=True, timeout=10)
            assert resumed.returncode == 0, resumed.stderr
            assert "Reached main" in resumed.stdout


@pytest.mark.parametrize("error", [err_enum.NO_SESSION, err_enum.UNKNOWN_EXCEPTION])
def test_downloader_saves_last_error_before_backup_catalog_exists(tmp_path, backup_client, error):
    conf = tmp_path / "scsd.conf"
    conf.write_text(f"[General]\nsave_dir = {tmp_path}\n", encoding="utf-8")
    script = "from steamCloudSaveDownloader import __main__ as cli\n"
    if error == err_enum.UNKNOWN_EXCEPTION:
        script += "def fail(*_): raise RuntimeError('private diagnostic details')\ncli.main = fail\n"
    script += "cli.__main__()\n"

    with ThreadPoolExecutor(max_workers=1) as reader, backup_client(tmp_path) as client:
        with client.websocket_connect("ws://scsd.test/api/v1/status") as status:
            assert reader.submit(status.receive_json).result(timeout=10) == {"running": False}
            started_at = datetime.now(UTC)
            result = subprocess.run([sys.executable, "-c", script, "-f", str(conf)], capture_output=True, timeout=10)
            expected_exit = error.value & 255 if sys.platform != "win32" else error.value
            assert result.returncode == expected_exit, result.stderr

            update = reader.submit(status.receive_json).result(timeout=10)
            assert update == client.get("/api/v1/status").json()
            assert update["running"] is False
            last_error = update["last_error"]
            assert last_error["code"] == error.value
            assert last_error["message"] == ERR_INFO[error][1]
            assert started_at <= datetime.fromisoformat(last_error["occurred_at"]) <= datetime.now(UTC)

        assert client.get("/api/v1/apps").json() == []
        catalog = db(tmp_path)
        catalog.add_new_game(42, "Example Game")
        catalog.con.close()
        assert client.get("/api/v1/apps").json() == [{"app_id": 42, "name": "Example Game"}]
        assert client.get("/api/v1/status").json()["last_error"] == last_error


@pytest.mark.parametrize("abrupt", [False, True], ids=["normal-exit", "abrupt-exit"])
def test_downloader_status_follows_ipc_lifetime(tmp_path, backup_client, monkeypatch, abrupt):
    from steamCloudSaveDownloader.auth import auth

    next_run = datetime(2026, 12, 16, 12, 39, tzinfo=UTC)
    monkeypatch.setattr("steamCloudSaveDownloader.api.router.next_scheduled_run", lambda: next_run)
    idle_status = {"running": False, "next_run_at": next_run.isoformat()}
    conf = tmp_path / "scsd.conf"
    conf.write_text(f"[General]\nsave_dir = {tmp_path}\n", encoding="utf-8")
    save_last_error(tmp_path, err_enum.NO_SESSION)
    # Keep the real CLI waiting on stdin without contacting Steam.
    script = (
        "import os\n"
        "from steamCloudSaveDownloader import __main__ as cli\n"
        "print(os.getpid(), flush=True)\n"
        "cli.main = lambda *_: input()\n"
        "cli.__main__()\n"
    )
    with ThreadPoolExecutor(max_workers=1) as reader, backup_client(tmp_path) as client:
        with client.websocket_connect("ws://scsd.test/api/v1/status", headers={"Origin": "http://scsd.test"}) as status:
            initial = reader.submit(status.receive_json).result(timeout=10)
            last_error = client.get("/api/v1/status").json()["last_error"]
            assert initial == {**idle_status, "last_error": last_error}
            assert last_error["code"] == err_enum.NO_SESSION.value
            process = subprocess.Popen(
                [sys.executable, "-c", script, "-f", str(conf), "--ipc"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            try:
                # Windows virtualenv launchers can run Python in a child process.
                downloader_pid = int(reader.submit(process.stdout.readline).result(timeout=10))
                assert reader.submit(status.receive_json).result(timeout=10) == {"running": True, "pid": downloader_pid}
                assert read_last_error(tmp_path) is None
                response = client.get("/api/v1/status")
                assert response.json() == {"running": True}
                assert response.headers["cache-control"] == "no-store"
                (tmp_path / auth.s_session_filename).write_bytes(b"test session")
                assert client.post("/api/v1/session-status").json() == {"status": "skipped"}

                if abrupt:
                    psutil.Process(downloader_pid).kill()
                _, stderr = process.communicate(None if abrupt else "done\n", timeout=10)
                if not abrupt:
                    assert process.returncode == 0, stderr
                    assert not (tmp_path / ENDPOINT_FILE).exists()
                assert reader.submit(status.receive_json).result(timeout=10) == idle_status
                response = client.get("/api/v1/status").json()
                assert response["running"] is False
                assert datetime.fromisoformat(response["next_run_at"]) == next_run
            finally:
                if process.poll() is None:
                    process.kill()
                process.communicate(timeout=10)


def test_downloader_status_rejects_cross_origin_websocket(tmp_path, backup_client):
    from fastapi import WebSocketDisconnect

    with backup_client(tmp_path) as client:
        with pytest.raises(WebSocketDisconnect) as closed:
            with client.websocket_connect("ws://scsd.test/api/v1/status", headers={"Origin": "http://other.test"}):
                pytest.fail("Cross-origin WebSocket was accepted")
        assert closed.value.code == 1008


def test_downloader_reports_current_download_and_overall_progress(tmp_path, backup_client):
    conf = tmp_path / "scsd.conf"
    conf.write_text(f"[General]\nsave_dir = {tmp_path}\n[Target]\nmode = include\nlist = 20,30\n", encoding="utf-8")
    script = """
from contextlib import nullcontext
from datetime import datetime
from io import BytesIO
import os
from requests.exceptions import ConnectionError
from types import SimpleNamespace
from steamCloudSaveDownloader import __main__ as cli

class SteamFixture(cli.web.web):
    def __init__(self, *_):
        self.session = SimpleNamespace(get=self.get)
        self.first_attempt = True

    def get_list(self):
        return [
            {'app_id': 10, 'name': 'Ignored', 'link': 'ignored'},
            {'app_id': 20, 'name': 'First game', 'link': 'slot.sav'},
            {'app_id': 30, 'name': 'Second game', 'link': 'settings.sav'},
        ]

    def get_game_save(self, link):
        assert link != 'ignored'
        return [{'filename': link, 'path': 'profile', 'time': datetime(2025, 1, 1), 'link': link}]

    def get(self, link, *, stream):
        assert stream
        input()
        if link == 'slot.sav' and self.first_attempt:
            self.first_attempt = False
            raise ConnectionError('retry the first download')
        return nullcontext(SimpleNamespace(raw=BytesIO(b'fake save')))

cli.auth = lambda *_: SimpleNamespace(refresh_session=lambda: None, get_session_path=lambda: '')
cli.web.web = SteamFixture
cli.web.time = SimpleNamespace(sleep=lambda _: input())
cli.notifier.create_instance = lambda *_, **__: SimpleNamespace(send=lambda *_: input() or True)
print(os.getpid(), flush=True)
cli.__main__()
"""

    with ThreadPoolExecutor(max_workers=1) as reader, backup_client(tmp_path) as client:
        with client.websocket_connect("ws://scsd.test/api/v1/status") as status:
            assert reader.submit(status.receive_json).result(timeout=10) == {"running": False}
            process = subprocess.Popen(
                [sys.executable, "-c", script, "-f", str(conf), "--ipc"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            try:
                downloader_pid = int(reader.submit(process.stdout.readline).result(timeout=10))
                for completed, game, file in [
                    (0, "First game", None),
                    (0, "First game", "slot.sav"),
                    (0, "First game", None),
                    (0, "First game", "slot.sav"),
                    (1, "Second game", None),
                    (1, "Second game", "settings.sav"),
                    (2, None, None),
                ]:
                    expected = {
                        "total_games": 2, "completed_games": completed,
                        "current_game": game, "current_file": file,
                    }
                    for _ in range(12):
                        event = reader.submit(status.receive_json).result(timeout=10)
                        assert event["running"]
                        assert event["pid"] == downloader_pid
                        if event.get("progress") == expected:
                            break
                    else:
                        pytest.fail(f"Did not receive progress {expected}")

                    if completed == 1:
                        with client.websocket_connect("ws://scsd.test/api/v1/status") as reopened:
                            assert reader.submit(reopened.receive_json).result(timeout=10) == event
                    process.stdin.write("continue\n")
                    process.stdin.flush()

                _, stderr = process.communicate(timeout=10)
                assert process.returncode == 0, stderr
                assert reader.submit(status.receive_json).result(timeout=10) == {"running": False}
            finally:
                if process.poll() is None:
                    process.kill()
                process.communicate(timeout=10)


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
