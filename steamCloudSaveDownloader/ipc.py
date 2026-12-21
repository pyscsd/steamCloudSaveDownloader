import asyncio
import json
import logging
import os
import secrets
import sqlite3
from contextlib import aclosing, closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from multiprocessing import AuthenticationError, get_context
from multiprocessing.connection import Client, Connection
from multiprocessing.managers import BaseManager, RemoteError
from pathlib import Path
from socket import socket
from tempfile import mkstemp
from threading import Condition, Thread

import psutil

from .db import DB_FILENAME, has_table
from .err import ERR_INFO, err_enum


ENDPOINT_FILE = ".scsd-ipc.json"
DISABLED_FILE = ".scsd.disabled"
LOCALHOST = "127.0.0.1"
ERROR_TABLE = "WEB_LAST_ERROR"
_CONNECTION_ERRORS = (OSError, EOFError, AuthenticationError, RemoteError)
logger = logging.getLogger("scsd")
_progress_reporter = ContextVar("progress_reporter", default=None)


@contextmanager
def report_download(destination: str | Path):
    report = _progress_reporter.get()
    if report is None:
        yield
        return

    report(current_file=Path(destination).name)
    try:
        yield
    finally:
        report(current_file=None)


class DownloadProgress:
    """Track games and their downloads through the web client yielded to the loop."""

    def __init__(self, games, web_client, total_games):
        self._games = games
        self._web = web_client
        self._total_games = total_games
        self._report = _progress_reporter.get()

    def __iter__(self):
        if self._report is None:
            yield from ((game, self._web) for game in self._games)
            return

        completed_games = 0
        self._report(total_games=self._total_games, completed_games=0, current_game=None, current_file=None)
        for game in self._games:
            self._game = game
            self._checking_game = False
            yield game, self
            if self._checking_game:
                completed_games += 1
                self._report(completed_games=completed_games, current_game=None)

    def get_game_save(self, game_link):
        self._checking_game = True
        self._report(current_game=self._game['name'] or f"App {self._game['app_id']}")
        return self._web.get_game_save(game_link)

    def download_game_save(self, link, store_location, mtime):
        return self._web.download_game_save(link, store_location, mtime)


class _ProgressState:
    def __init__(self):
        self._condition = Condition()
        self._revision = 0
        self._snapshot = None

    def update(self, snapshot):
        with self._condition:
            self._snapshot = snapshot
            self._revision += 1
            self._condition.notify_all()

    def wait_after(self, revision):
        with self._condition:
            self._condition.wait_for(lambda: self._revision != revision, timeout=1)
            return self._revision, self._snapshot


_progress = _ProgressState()


def _get_progress():
    return _progress


class _StatusManager(BaseManager):
    pass


_StatusManager.register("progress", callable=_get_progress, exposed=("wait_after",))


def _watch_downloader(reader: Connection) -> None:
    def receive_progress():
        try:
            with reader:
                while True:
                    _progress.update(reader.recv())
        except (EOFError, OSError):
            os._exit(0)

    Thread(target=receive_progress, daemon=True).start()


def _publish_endpoint(path: Path, details: dict) -> None:
    fd, name = mkstemp(dir=path.parent, prefix=".scsd-ipc-", suffix=".tmp")
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(details, file)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def serve(save_dir: str | Path):
    endpoint = Path(save_dir) / ENDPOINT_FILE
    authkey = secrets.token_bytes(32)
    context = get_context("spawn")
    manager = _StatusManager(address=(LOCALHOST, 0), authkey=authkey, serializer="xmlrpclib", ctx=context)
    reader, writer = context.Pipe(duplex=False)
    snapshot = {}

    def report_progress(**changes):
        if writer.closed:
            return
        snapshot.update(changes)
        try:
            writer.send(snapshot)
        except (EOFError, OSError) as exc:
            logger.warning("Could not report downloader progress: %s", exc)
            writer.close()

    with reader, writer:
        manager.start(initializer=_watch_downloader, initargs=(reader,))
        reader.close()
        try:
            process = psutil.Process()
            _publish_endpoint(endpoint, {
                "pid": process.pid,
                "started": process.create_time(),
                "port": manager.address[1],
                "authkey": authkey.hex(),
            })
            token = _progress_reporter.set(report_progress)
            try:
                yield
            finally:
                _progress_reporter.reset(token)
                try:
                    endpoint.unlink(missing_ok=True)
                except OSError as exc:
                    logger.warning("Could not remove the downloader IPC endpoint: %s", exc)
        finally:
            manager.shutdown()


@dataclass(frozen=True)
class _Endpoint:
    pid: int
    address: tuple[str, int]
    authkey: bytes


def _read_endpoint(save_dir: str | Path) -> _Endpoint | None:
    try:
        details = json.loads((Path(save_dir) / ENDPOINT_FILE).read_text(encoding="utf-8"))
        process = psutil.Process(details["pid"])
        if process.create_time() != details["started"]:
            return None
        port = details["port"]
        authkey = bytes.fromhex(details["authkey"])
    except (OSError, psutil.Error, KeyError, TypeError, ValueError, OverflowError):
        return None
    if not isinstance(port, int) or not 1 <= port <= 65535 or len(authkey) != 32:
        return None
    return _Endpoint(process.pid, (LOCALHOST, port), authkey)


def is_running(save_dir: str | Path) -> bool:
    endpoint = _read_endpoint(save_dir)
    if endpoint is None:
        return False
    try:
        BaseManager(address=endpoint.address, authkey=endpoint.authkey, serializer="xmlrpclib").connect()
    except _CONNECTION_ERRORS:
        return False
    return True


def is_disabled(save_dir: str | Path) -> bool:
    return (Path(save_dir) / DISABLED_FILE).is_file()


def set_enabled(save_dir: str | Path, enabled: bool) -> None:
    marker = Path(save_dir) / DISABLED_FILE
    if enabled:
        marker.unlink(missing_ok=True)
    else:
        marker.parent.mkdir(parents=True, exist_ok=True)
        try:
            with marker.open("xb"):
                pass
        except FileExistsError:
            if not marker.is_file():
                raise


def _connect_progress(endpoint: _Endpoint):
    manager = _StatusManager(address=endpoint.address, authkey=endpoint.authkey, serializer="xmlrpclib")
    try:
        manager.connect()
        return manager.progress()
    except _CONNECTION_ERRORS:
        return None


def _open_status_socket(endpoint: _Endpoint) -> socket | None:
    try:
        with Client(endpoint.address, authkey=endpoint.authkey) as connection:
            # The authenticated manager connection stays open until either side exits.
            borrowed = socket(fileno=connection.fileno())
            try:
                return borrowed.dup()
            finally:
                borrowed.detach()
    except (OSError, EOFError, AuthenticationError):
        return None


async def _watch_endpoint(endpoint: _Endpoint):
    progress = await asyncio.to_thread(_connect_progress, endpoint)
    if progress is None:
        # Older downloader processes provide only a liveness connection.
        connection = await asyncio.to_thread(_open_status_socket, endpoint)
        if connection is not None:
            with connection:
                connection.setblocking(False)
                while True:
                    yield {"running": True, "pid": endpoint.pid}
                    try:
                        await asyncio.wait_for(asyncio.get_running_loop().sock_recv(connection, 1), timeout=1)
                    except TimeoutError:
                        continue
                    except OSError:
                        pass
                    break
        return

    revision = -1
    while True:
        try:
            revision, snapshot = await asyncio.to_thread(progress.wait_after, revision)
        except _CONNECTION_ERRORS:
            return
        # The web service also checks the disable file when progress is unchanged.
        update = {"running": True, "pid": endpoint.pid}
        if snapshot is not None:
            update["progress"] = snapshot
        yield update


async def watch_status(save_dir: str | Path):
    while True:
        endpoint = await asyncio.to_thread(_read_endpoint, save_dir)
        if endpoint is not None:
            async with aclosing(_watch_endpoint(endpoint)) as updates:
                async for update in updates:
                    yield update
        yield {"running": False}
        await asyncio.sleep(0.5)


@dataclass(frozen=True)
class LastError:
    code: int
    message: str
    occurred_at: str


def save_last_error(save_dir: str | Path, error: err_enum | None) -> None:
    """Record a failed run, or clear the error when a new run starts."""
    try:
        database = Path(save_dir) / DB_FILENAME
        if error is None and not database.is_file():
            return

        with closing(sqlite3.connect(database, timeout=1)) as connection, connection:
            if error is None:
                if has_table(connection, ERROR_TABLE):
                    connection.execute("DELETE FROM WEB_LAST_ERROR WHERE id = 1")
                return

            connection.execute("""
                CREATE TABLE IF NOT EXISTS WEB_LAST_ERROR (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    code INTEGER NOT NULL,
                    occurred_at TEXT NOT NULL
                )
            """)
            connection.execute("""
                INSERT INTO WEB_LAST_ERROR (id, code, occurred_at) VALUES (1, ?, ?)
                ON CONFLICT(id) DO UPDATE SET code = excluded.code, occurred_at = excluded.occurred_at
            """, (error.value, datetime.now(UTC).isoformat()))
    except (OSError, ValueError, sqlite3.Error) as exc:
        logger.warning("Could not update the last downloader error: %s", exc)


def read_last_error(save_dir: Path) -> LastError | None:
    database = save_dir / DB_FILENAME
    try:
        if not database.is_file():
            return None

        with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True, timeout=1)) as connection:
            if not has_table(connection, ERROR_TABLE):
                return None
            row = connection.execute("SELECT code, occurred_at FROM WEB_LAST_ERROR WHERE id = 1").fetchone()
    except (OSError, sqlite3.Error):
        return None

    if row is None:
        return None
    code, occurred_at = row
    message = ERR_INFO.get(code, ERR_INFO[err_enum.UNKNOWN_EXCEPTION])[1].strip()
    return LastError(code, message, occurred_at)
