import asyncio
import json
import logging
import os
import secrets
from contextlib import contextmanager
from contextvars import ContextVar
from multiprocessing import AuthenticationError, get_context
from multiprocessing.connection import Client, Connection
from multiprocessing.managers import BaseManager, RemoteError
from pathlib import Path
from socket import socket
from tempfile import mkstemp
from threading import Condition, Thread

import psutil


ENDPOINT_FILE = ".scsd-ipc.json"
LOCALHOST = "127.0.0.1"
_CONNECTION_ERRORS = (OSError, EOFError, AuthenticationError, RemoteError)
logger = logging.getLogger("scsd")
_progress_reporter = ContextVar("progress_reporter", default=None)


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
        self._report(current_file=Path(store_location).name)
        try:
            return self._web.download_game_save(link, store_location, mtime)
        finally:
            self._report(current_file=None)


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


def _read_endpoint(save_dir: str | Path) -> tuple[tuple[str, int], bytes] | None:
    try:
        details = json.loads((Path(save_dir) / ENDPOINT_FILE).read_text(encoding="utf-8"))
        if psutil.Process(details["pid"]).create_time() != details["started"]:
            return None
        port = details["port"]
        authkey = bytes.fromhex(details["authkey"])
    except (OSError, psutil.Error, KeyError, TypeError, ValueError, OverflowError):
        return None
    if not isinstance(port, int) or not 1 <= port <= 65535 or len(authkey) != 32:
        return None
    return (LOCALHOST, port), authkey


def is_running(save_dir: str | Path) -> bool:
    endpoint = _read_endpoint(save_dir)
    if endpoint is None:
        return False
    address, authkey = endpoint
    try:
        BaseManager(address=address, authkey=authkey, serializer="xmlrpclib").connect()
    except _CONNECTION_ERRORS:
        return False
    return True


def _connect_progress(save_dir: str | Path):
    endpoint = _read_endpoint(save_dir)
    if endpoint is None:
        return None
    address, authkey = endpoint
    manager = _StatusManager(address=address, authkey=authkey, serializer="xmlrpclib")
    try:
        manager.connect()
        return manager.progress()
    except _CONNECTION_ERRORS:
        return None


def open_status_socket(save_dir: str | Path) -> socket | None:
    endpoint = _read_endpoint(save_dir)
    if endpoint is None:
        return None
    address, authkey = endpoint
    try:
        with Client(address, authkey=authkey) as connection:
            # The authenticated manager connection stays open until either side exits.
            borrowed = socket(fileno=connection.fileno())
            try:
                return borrowed.dup()
            finally:
                borrowed.detach()
    except (OSError, EOFError, AuthenticationError):
        return None


async def _progress_updates(progress):
    revision = -1
    while True:
        try:
            latest, snapshot = await asyncio.to_thread(progress.wait_after, revision)
        except _CONNECTION_ERRORS:
            return
        if latest != revision:
            revision = latest
            update = {"running": True}
            if snapshot is not None:
                update["progress"] = snapshot
            yield update


async def watch_status(save_dir: str | Path):
    loop = asyncio.get_running_loop()
    reported_stopped = False
    while True:
        progress = await asyncio.to_thread(_connect_progress, save_dir)
        if progress is not None:
            async for update in _progress_updates(progress):
                yield update
        else:
            connection = await asyncio.to_thread(open_status_socket, save_dir)
            if connection is None:
                if not reported_stopped:
                    yield {"running": False}
                    reported_stopped = True
                await asyncio.sleep(0.5)
                continue

            # Older downloader processes provide only a liveness connection.
            with connection:
                connection.setblocking(False)
                yield {"running": True}
                try:
                    await loop.sock_recv(connection, 1)
                except OSError:
                    pass
        yield {"running": False}
        reported_stopped = True
