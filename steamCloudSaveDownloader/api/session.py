from pathlib import Path
from pickle import UnpicklingError
from threading import Lock
from time import monotonic
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from filelock import Timeout as LockTimeout
from requests.exceptions import ConnectionError, Timeout

from ..auth import auth
from ..config import Defaults
from ..err import err, err_enum
from ..ipc import is_running


router = APIRouter(tags=["Status"])
CACHE_SECONDS = 30
REFRESH_TIMEOUT = 10

SessionState = Literal["not_logged_in", "expired", "refreshed", "unavailable", "skipped"]


def _session_revision(path: Path) -> tuple[int, int, int, int]:
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size


class SessionStatus:
    def __init__(self, save_dir: Path):
        self._save_dir = save_dir
        self._lock = Lock()
        self._cached: tuple[tuple[int, int, int, int], float, SessionState] | None = None

    def check(self) -> SessionState:
        login = auth(self._save_dir, Defaults["General"]["2fa"][1])
        path = Path(login.get_session_path())
        with self._lock:
            try:
                revision = _session_revision(path)
            except FileNotFoundError:
                self._cached = None
                return "not_logged_in"
            except OSError:
                return "unavailable"

            if self._cached is not None:
                cached_revision, expires, state = self._cached
                if revision == cached_revision and monotonic() < expires:
                    return state

            if is_running(self._save_dir):
                return "skipped"

            state = self._refresh(login)
            if state == "refreshed":
                # A successful refresh replaces the session file.
                try:
                    revision = _session_revision(path)
                except OSError:
                    state = "unavailable"
            self._cached = revision, monotonic() + CACHE_SECONDS, state
            return state

    @staticmethod
    def _refresh(login: auth) -> SessionState:
        try:
            login.refresh_session(timeout=REFRESH_TIMEOUT)
        except err as exc:
            if exc.err_enum == err_enum.NO_SESSION:
                return "not_logged_in"
            if exc.err_enum == err_enum.REFRESH_FAIL and not isinstance(exc.__cause__, (ConnectionError, Timeout)):
                return "expired"
            return "unavailable"
        except (LockTimeout, OSError, UnpicklingError, EOFError, AttributeError, ImportError, ValueError):
            return "unavailable"
        return "refreshed"


@router.post("/session-status")
def steam_session_status(request: Request, response: Response) -> dict[str, SessionState]:
    host = request.url.netloc
    origin = request.headers.get("origin")
    if origin is not None and origin not in {f"http://{host}", f"https://{host}"}:
        raise HTTPException(status_code=403, detail="Session status requests must come from the same site.")

    response.headers["Cache-Control"] = "no-store"
    return {"status": request.app.state.session_status.check()}
