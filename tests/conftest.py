import pytest


@pytest.fixture
def authenticated_client(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from steamCloudSaveDownloader.api.app import create_app
    from steamCloudSaveDownloader.api.web_auth import COOKIE

    monkeypatch.delenv("SCSD_WEB_PUBLIC_URL", raising=False)
    monkeypatch.setattr("steamCloudSaveDownloader.api.app.auth_file", lambda *_: tmp_path / ".test-auth.json")

    def make_client(save_dir, **options):
        app = create_app(save_dir, **options)
        auth = app.state.web_auth
        stored = "fixture-password-hash"
        auth.write({"password_hash": stored})
        return TestClient(
            app, base_url="http://scsd.test", headers={"Origin": "http://scsd.test"},
            cookies={COOKIE: auth.issue_session(stored)},
        )

    return make_client
