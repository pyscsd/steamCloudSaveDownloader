import os
import sqlite3
import stat
from contextlib import ExitStack, aclosing, closing, contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from hashlib import sha256
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Annotated, Literal

from anyio import create_task_group, to_thread
from fastapi import APIRouter, Depends, Header, HTTPException, Path as PathParameter, Query, Request, Response
from fastapi import WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ..__main__ import create_lock_file, delete_lock_file
from ..auto_exclude import STEAM_TIME_ZONE, inactivity_cutoff, plan_exclusions
from ..db import DB_FILENAME, db, has_table
from ..err import err, err_enum
from ..ipc import LastError, is_disabled, is_running, read_last_error, set_enabled, watch_status
from ..storage import VersionRemoval, storage
from ..ver import __version__ as web_version
from .schedule import next_scheduled_run
from .settings import APP_ID, ConfigSettings, get_config_settings


router = APIRouter(tags=["Backups"])
SQLITE_MAX_INTEGER = (1 << 63) - 1
RecordId = Annotated[int, PathParameter(gt=0, le=SQLITE_MAX_INTEGER)]
VersionNumber = Annotated[int, Query(ge=0, le=SQLITE_MAX_INTEGER)]


class SteamApp(BaseModel):
    app_id: int
    name: str


class AboutInfo(BaseModel):
    core_version: str
    web_version: str
    docker_image_tag: str | None


class CompactSelection(BaseModel, strict=True, extra="forbid"):
    app_ids: Annotated[list[APP_ID], Field(min_length=1)] | None


class AutoExcludeRequest(BaseModel, strict=True, extra="forbid"):
    period: Annotated[str, Field(min_length=1, max_length=32)]


class DownloaderStatus(BaseModel):
    running: bool
    disabled: Literal[True] | None = None
    next_run_at: datetime | None = None
    last_error: LastError | None = None


class DownloaderEnabled(BaseModel, strict=True, extra="forbid"):
    enabled: bool


class SaveFile(BaseModel):
    file_id: int
    filename: str
    path: str


class SaveVersion(BaseModel):
    version_num: int
    saved_at: datetime


class SaveFileInfo(SaveFile):
    app_id: int
    versions: list[SaveVersion]


@contextmanager
def _read_database(save_dir: Path):
    database_path = save_dir / DB_FILENAME
    if not database_path.is_file():
        yield None
        return

    # Open one read-only snapshot per request, including when both file and version rows are read.
    with closing(sqlite3.connect(f"{database_path.as_uri()}?mode=ro", uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("BEGIN")
        # An early downloader failure can create the database before the backup catalog.
        yield connection if has_table(connection, "GAMES") else None


def _get_file(connection: sqlite3.Connection | None, app_id: int, file_id: int) -> sqlite3.Row:
    row = None
    if connection is not None:
        row = connection.execute(
            """SELECT f.file_id, f.filename, f.path, g.dir_name
               FROM FILES AS f JOIN GAMES AS g ON g.app_id = f.app_id
               WHERE f.app_id = ? AND f.file_id = ?""",
            (app_id, file_id),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Save file not found")
    return row


def _get_download(save_dir: Path, file: sqlite3.Row, version: int) -> FileResponse:
    game_folder = file["dir_name"]
    if not game_folder or Path(game_folder).name != game_folder:
        raise HTTPException(status_code=404, detail="Backup file is unavailable")

    try:
        game_dir = (save_dir / game_folder).resolve(strict=True)
        filename = file["filename"]
        if game_dir != save_dir / game_folder or Path(filename).name != filename:
            raise FileNotFoundError
        version_filename = f"{filename}{storage.s_version_prefix}{version}" if version else filename
        backup = (game_dir / file["path"] / version_filename).resolve(strict=True)
        if not backup.is_relative_to(game_dir):
            raise FileNotFoundError
        backup_stat = backup.stat()
        if not stat.S_ISREG(backup_stat.st_mode):
            raise FileNotFoundError
    except (OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=404, detail="Backup file is unavailable") from exc

    return FileResponse(
        backup,
        media_type="application/octet-stream",
        filename=filename,
        stat_result=backup_stat,
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/about", tags=["About"])
def about(response: Response) -> AboutInfo:
    response.headers["Cache-Control"] = "no-store"
    try:
        core_version = version("scsd")
    except PackageNotFoundError:
        core_version = web_version
    return AboutInfo(
        core_version=core_version,
        web_version=web_version,
        docker_image_tag=os.getenv("SCSD_IMAGE_TAG") or None,
    )


@router.get("/status", response_model_exclude_none=True)
def downloader_status(request: Request, response: Response) -> DownloaderStatus:
    response.headers["Cache-Control"] = "no-store"
    save_dir = request.app.state.save_dir
    disabled = True if is_disabled(save_dir) else None
    if is_running(save_dir):
        return DownloaderStatus(running=True, disabled=disabled)
    return DownloaderStatus(
        running=False, disabled=disabled, next_run_at=None if disabled else next_scheduled_run(),
        last_error=read_last_error(save_dir),
    )


@router.put("/status/enabled")
def set_downloader_enabled(state: DownloaderEnabled, request: Request, response: Response) -> DownloaderEnabled:
    origin = request.headers.get("origin")
    host = request.url.netloc
    if origin is not None and origin not in {f"http://{host}", f"https://{host}"}:
        raise HTTPException(403, "Downloader settings requests must come from the same site.")
    try:
        set_enabled(request.app.state.save_dir, state.enabled)
    except OSError:
        raise HTTPException(503, "Could not update the downloader's enabled status. Check save directory permissions.") from None
    response.headers["Cache-Control"] = "no-store"
    return state


async def _send_downloader_updates(websocket: WebSocket) -> None:
    save_dir = websocket.app.state.save_dir
    previous = None
    async with aclosing(watch_status(save_dir)) as updates:
        async for update in updates:
            update = update.copy()
            disabled = await to_thread.run_sync(is_disabled, save_dir)
            if disabled:
                update["disabled"] = True
            if not update["running"]:
                if not disabled and (next_run := next_scheduled_run()) is not None:
                    update["next_run_at"] = next_run.isoformat()
                if (last_error := await to_thread.run_sync(read_last_error, save_dir)) is not None:
                    update["last_error"] = asdict(last_error)
            if update != previous:
                await websocket.send_json(update)
                previous = update


@router.websocket("/status")
async def downloader_status_updates(websocket: WebSocket) -> None:
    origin = websocket.headers.get("origin")
    host = websocket.url.netloc
    if origin is not None and origin not in {f"http://{host}", f"https://{host}"}:
        await websocket.close(code=1008)
        return

    await websocket.accept()
    async with create_task_group() as tasks:
        async def send_updates():
            try:
                await _send_downloader_updates(websocket)
            except WebSocketDisconnect:
                tasks.cancel_scope.cancel()

        tasks.start_soon(send_updates)
        while (await websocket.receive())["type"] != "websocket.disconnect":
            pass
        tasks.cancel_scope.cancel()


@router.get("/apps")
def list_apps(request: Request) -> list[SteamApp]:
    with _read_database(request.app.state.save_dir) as connection:
        if connection is None:
            return []
        rows = connection.execute(
            "SELECT app_id, game_name AS name FROM GAMES ORDER BY game_name COLLATE NOCASE, app_id"
        )
        return [SteamApp(**row) for row in rows]


@router.post("/apps/compact")
def compact_backups(
    selection: CompactSelection, request: Request, response: Response, if_match: Annotated[str | None, Header()] = None
) -> dict[str, int | str]:
    origin = request.headers.get("origin")
    if origin is not None and origin not in {f"http://{request.url.netloc}", f"https://{request.url.netloc}"}:
        raise HTTPException(403, "Compaction requests must come from the same site.")

    save_dir = request.app.state.save_dir
    if is_running(save_dir):
        raise HTTPException(409, "Compaction is available only while scsd is idle.")

    preview = {"text": "No older save versions to remove.", "count": 0}
    app_ids = sorted(set(selection.app_ids or []))
    revision = ""

    def confirm(text: str, removals: list[VersionRemoval]) -> bool:
        nonlocal revision
        preview.update(text=text, count=len(removals))
        revision = '"' + sha256(repr((app_ids, text, removals)).encode()).hexdigest() + '"'
        return if_match == revision

    removed = 0
    try:
        with _read_database(save_dir) as connection:
            has_backups = connection is not None
        if has_backups:
            create_lock_file(save_dir)
            try:
                with closing(db(save_dir)) as catalog:
                    removed = storage(save_dir, catalog).compact(app_ids, confirm=confirm)
            finally:
                delete_lock_file(save_dir)
        else:
            confirm("No older save versions to remove.", [])
    except err as exc:
        if exc.err_enum == err_enum.LOCKED:
            raise HTTPException(409, "Compaction is available only while scsd is idle.") from None
        exc.log()
        raise HTTPException(409, "Compaction stopped. Open a new preview to see what remains.") from None
    except (OSError, sqlite3.Error):
        raise HTTPException(503, "Could not access the backup catalog or files.") from None

    response.headers["Cache-Control"] = "no-store"
    if if_match is None:
        response.headers["ETag"] = revision
        return preview
    if if_match != revision:
        raise HTTPException(412, "The backups changed since the preview. Open a new preview before compacting.")
    return {"removed": removed}


@router.post("/apps/auto-exclude")
def auto_exclude(
    selection: AutoExcludeRequest, request: Request, response: Response,
    target: Annotated[ConfigSettings, Depends(get_config_settings)],
    if_match: Annotated[str | None, Header()] = None,
):
    period = selection.period.strip().lower()
    try:
        cutoff = inactivity_cutoff(period)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None

    save_dir = request.app.state.save_dir
    with ExitStack() as lock:
        if if_match is not None:
            try:
                create_lock_file(save_dir)
            except err as exc:
                if exc.err_enum == err_enum.LOCKED:
                    raise HTTPException(409, "Wait for scsd to finish before saving exclusions.") from None
                raise
            except OSError:
                raise HTTPException(503, "Could not access the backup directory.") from None
            lock.callback(delete_lock_file, save_dir)

        revision, _, values = target.read()
        try:
            plan = plan_exclusions(save_dir, cutoff, values["mode"], values["app_ids"])
        except (OSError, sqlite3.Error):
            raise HTTPException(503, "Could not read the backup catalog.") from None
        preview_revision = '"' + sha256(repr((period, revision, plan)).encode()).hexdigest() + '"'
        response.headers["Cache-Control"] = "no-store"
        if if_match is None:
            response.headers["ETag"] = preview_revision
            return {"games": [asdict(game) for game in plan.games], "cutoff": cutoff.isoformat(timespec="seconds")}
        if if_match != preview_revision:
            raise HTTPException(412, "The settings or matching games changed. Run the preview again.")

        saved_revision, _, saved = target.save_targets(plan.mode, plan.app_ids, revision) if plan.games else (revision, None, values)
        response.headers["ETag"] = saved_revision
        return {"count": len(plan.games), "previousRevision": revision, "values": saved}


@router.get("/apps/{app_id}/files", responses={404: {"description": "Steam app not found"}})
def list_files(request: Request, app_id: RecordId) -> list[SaveFile]:
    with _read_database(request.app.state.save_dir) as connection:
        if connection is None or connection.execute(
            "SELECT 1 FROM GAMES WHERE app_id = ?", (app_id,)
        ).fetchone() is None:
            raise HTTPException(status_code=404, detail="Steam app not found")
        rows = connection.execute(
            """SELECT file_id, filename, path FROM FILES WHERE app_id = ?
               ORDER BY path COLLATE NOCASE, filename COLLATE NOCASE, file_id""",
            (app_id,),
        )
        return [SaveFile(**row) for row in rows]


@router.get("/apps/{app_id}/files/{file_id}", responses={404: {"description": "Save file not found"}})
def get_file_info(request: Request, app_id: RecordId, file_id: RecordId) -> SaveFileInfo:
    with _read_database(request.app.state.save_dir) as connection:
        file = _get_file(connection, app_id, file_id)
        versions = connection.execute(
            "SELECT version_num, time FROM VERSION WHERE file_id = ? ORDER BY version_num",
            (file_id,),
        )
        return SaveFileInfo(
            app_id=app_id,
            file_id=file_id,
            filename=file["filename"],
            path=file["path"],
            versions=[
                SaveVersion(
                    version_num=number,
                    # The downloader stores Steam's Pacific wall time without a timezone.
                    saved_at=datetime.fromisoformat(saved_at).replace(tzinfo=STEAM_TIME_ZONE).astimezone(UTC),
                )
                for number, saved_at in versions
            ],
        )


@router.get(
    "/apps/{app_id}/files/{file_id}/download",
    response_class=FileResponse,
    responses={
        200: {"content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}},
        404: {"description": "Save file or backup version unavailable"},
    },
)
def download_file(request: Request, app_id: RecordId, file_id: RecordId, version: VersionNumber = 0):
    save_dir = request.app.state.save_dir
    with _read_database(save_dir) as connection:
        file = _get_file(connection, app_id, file_id)
        if connection.execute(
            "SELECT 1 FROM VERSION WHERE file_id = ? AND version_num = ?", (file_id, version)
        ).fetchone() is None:
            raise HTTPException(status_code=404, detail="Backup version not found")
        return _get_download(save_dir, file, version)
