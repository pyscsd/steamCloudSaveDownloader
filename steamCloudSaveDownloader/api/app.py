from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from ..config import Defaults
from .logs import router as logs_router
from .router import router


STATIC_DIR = Path(__file__).with_name("static")


def create_app(save_dir: str | Path = Defaults["General"]["save_dir"][1]) -> FastAPI:
    app = FastAPI(title="Steam Cloud Save Downloader API", version="1.0.0")
    app.state.save_dir = Path(save_dir).resolve()
    app.include_router(router, prefix="/api/v1")
    app.include_router(logs_router, prefix="/api/v1")
    app.mount("/assets", StaticFiles(directory=STATIC_DIR), name="assets")

    @app.get("/", include_in_schema=False, response_class=FileResponse)
    def backup_browser():
        return FileResponse(
            STATIC_DIR / "index.html",
            media_type="text/html",
            headers={
                "Content-Security-Policy": (
                    "default-src 'self'; "
                    "script-src 'self' https://cdn.jsdelivr.net/npm/fuse.js@7.5.0/dist/fuse.basic.min.mjs; "
                    "frame-ancestors 'none'; base-uri 'none'"
                ),
            },
        )

    return app
