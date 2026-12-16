import json
import logging
import os
import secrets
from contextlib import contextmanager
from multiprocessing import AuthenticationError, get_context
from multiprocessing.connection import Client, Connection
from multiprocessing.managers import BaseManager, RemoteError
from pathlib import Path
from socket import socket
from tempfile import mkstemp
from threading import Thread

import psutil


ENDPOINT_FILE = ".scsd-ipc.json"
LOCALHOST = "127.0.0.1"
logger = logging.getLogger("scsd")


def _watch_downloader(reader: Connection) -> None:
    def wait_for_exit():
        with reader:
            # Closing the downloader's end also wakes this thread after an abrupt exit.
            reader.poll(None)
        os._exit(0)

    Thread(target=wait_for_exit, daemon=True).start()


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
    manager = BaseManager(address=(LOCALHOST, 0), authkey=authkey, serializer="xmlrpclib", ctx=context)
    reader, writer = context.Pipe(duplex=False)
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
            try:
                yield
            finally:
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
    except (OSError, EOFError, AuthenticationError, RemoteError):
        return False
    return True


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
