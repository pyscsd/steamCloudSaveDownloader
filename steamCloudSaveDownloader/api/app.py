import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from ..config import Defaults
from .logs import router as logs_router
from .origin import configured_origin
from .router import router
from .session import SessionStatus, router as session_router
from .settings import ConfigSettings, router as settings_router
from .web_auth import RequireWebAuth, WebAuth, auth_file, router as auth_router


STATIC_DIR = Path(__file__).with_name("static")


class BrowserAssets(StaticFiles):
    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if path.endswith(".js"):
            response.headers["Cache-Control"] = "no-cache"
        return response


def create_app(
    save_dir: str | Path = Defaults["General"]["save_dir"][1],
    *,
    config_path: Path | None = None,
    two_factor_method: str = Defaults["General"]["2fa"][1],
) -> FastAPI:
    app = FastAPI(title="Steam Cloud Save Downloader API", version="1.0.0")
    app.state.public_origin = configured_origin(os.getenv("SCSD_WEB_PUBLIC_URL"))
    app.state.save_dir = Path(save_dir).resolve()
    app.state.config_settings = ConfigSettings(config_path) if config_path is not None else None
    app.state.session_status = SessionStatus(app.state.save_dir, two_factor_method)
    app.state.web_auth = WebAuth(auth_file(save_dir, config_path))
    app.add_middleware(RequireWebAuth, auth=app.state.web_auth)
    app.include_router(auth_router)
    app.include_router(router, prefix="/api/v1")
    app.include_router(logs_router, prefix="/api/v1")
    app.include_router(settings_router, prefix="/api/v1")
    app.include_router(session_router, prefix="/api/v1")
    app.mount("/assets", BrowserAssets(directory=STATIC_DIR), name="assets")

    @app.get("/", include_in_schema=False, response_class=FileResponse)
    def backup_browser():
        return FileResponse(
            STATIC_DIR / "index.html",
            media_type="text/html",
            headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": (
                    "default-src 'self'; "
                    "script-src 'self' https://cdn.jsdelivr.net/npm/fuse.js@7.5.0/dist/fuse.basic.min.mjs; "
                    "frame-ancestors 'none'; base-uri 'none'"
                ),
            },
        )

    return app
